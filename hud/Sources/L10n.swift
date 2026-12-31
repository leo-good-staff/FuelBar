import Foundation
import Darwin

enum LocaleCode {
    static func isValid(_ value: String) -> Bool {
        value.range(of: #"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*\z"#, options: .regularExpression) != nil
    }
}

// Parse the entire template before accepting a translation. Slot IDs stay decimal
// strings so even an index larger than Int.max is safe to compare and render.
struct LocaleTemplate {
    private enum Part { case text(String), slot(String) }
    private var parts: [Part] = []
    private(set) var slots: Set<String> = []

    init?(_ text: String) {
        let bytes = Array(text.utf8)
        var i = 0
        var start = 0
        while i < bytes.count {
            let brace = bytes[i]
            guard brace == 123 || brace == 125 else { i += 1; continue }
            if start < i { parts.append(.text(String(decoding: bytes[start..<i], as: UTF8.self))) }
            i += 1
            guard i < bytes.count else { return nil }
            if bytes[i] == brace {
                parts.append(.text(brace == 123 ? "{" : "}"))
            } else {
                guard brace == 123 else { return nil }
                let first = i
                while i < bytes.count && (48...57).contains(bytes[i]) { i += 1 }
                guard first < i, i < bytes.count, bytes[i] == 125,
                      i == first + 1 || bytes[first] != 48 else { return nil }
                let slot = String(decoding: bytes[first..<i], as: UTF8.self)
                slots.insert(slot)
                parts.append(.slot(slot))
            }
            i += 1
            start = i
        }
        if start < i { parts.append(.text(String(decoding: bytes[start..<i], as: UTF8.self))) }
    }

    func render(_ arguments: [String]) -> String {
        var result = ""
        for part in parts {
            switch part {
            case .text(let text): result += text
            case .slot(let id):
                if let index = Int(id), index < arguments.count { result += arguments[index] }
            }
        }
        return result
    }
}

struct LocalePack {
    let code: String
    let displayName: String
    let matchPrefixes: [String]
    let fallback: String?
    let isUser: Bool
    var messages: [String: String] = [:]
    var periodsCompact: [String: String] = [:]
    var periodsFull: [String: String] = [:]

    fileprivate init?(_ json: [String: Any], user: Bool) {
        guard let code = json["code"] as? String,
              let name = json["display_name"] as? String, (1...40).contains(name.count),
              let prefixes = (json["match_prefixes"] ?? [code]) as? [String] else { return nil }
        self.code = code
        displayName = name
        matchPrefixes = prefixes
        isUser = user
        if json["fallback"] is NSNull {
            fallback = nil
        } else {
            guard let other = (json["fallback"] ?? "en") as? String, LocaleCode.isValid(other),
                  other.lowercased() != code.lowercased() else { return nil }
            fallback = other
        }
    }

    fileprivate mutating func overlay(_ json: [String: Any]) {
        func entries(_ field: String) -> [String: String] {
            let raw = json[field] as? [String: Any] ?? [:]
            return raw.compactMapValues { $0 as? String }.filter { key, value in
                guard !value.isEmpty, let source = LocaleTemplate(key), let target = LocaleTemplate(value)
                else { return false }
                return source.slots == target.slots
            }
        }
        messages.merge(entries("messages")) { _, new in new }
        periodsCompact.merge(entries("periods_compact")) { _, new in new }
        periodsFull.merge(entries("periods_full")) { _, new in new }
    }
}

struct ResolvedLocaleSnapshot {
    let pack: LocalePack
    let fallback: LocalePack?
}

enum LocaleFiles {
    static let directoryFlags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC
    static let fileFlags = O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC

    static func validVersion(_ json: [String: Any]) -> Bool {
        guard let version = json["version"] as? NSNumber else { return false }
        return CFGetTypeID(version) != CFBooleanGetTypeID() && !CFNumberIsFloatType(version) && version == 1
    }

    static func read(_ fd: Int32, limit: Int) throws -> [String: Any] {
        var info = stat()
        let invalid = CocoaError(.fileReadCorruptFile)
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG else { throw invalid }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 16384)
        while data.count <= limit {
            let count = Darwin.read(fd, &buffer, min(buffer.count, limit + 1 - data.count))
            if count == 0 { break }
            if count < 0 && errno == EINTR { continue }
            guard count > 0 else { throw invalid }
            data.append(buffer, count: count)
        }
        guard data.count <= limit,
              let json = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              validVersion(json) else { throw invalid }
        return json
    }

    static func names(_ fd: Int32) -> [String] {
        let copy = dup(fd)
        guard copy >= 0 else { return [] }
        guard let stream = fdopendir(copy) else { close(copy); return [] }
        defer { closedir(stream) }
        var result: [String] = []
        while let entry = readdir(stream) {
            let length = Int(entry.pointee.d_namlen)
            if let name = withUnsafeBytes(of: entry.pointee.d_name, { String(bytes: $0.prefix(length), encoding: .utf8) }) {
                result.append(name)
            }
        }
        return result
    }
}

struct LocaleSignature: Equatable {
    struct File: Equatable {
        let inode: ino_t
        let size: off_t
        let seconds: Int
        let nanoseconds: Int
    }

    var directories: [String: ino_t] = [:]
    var files: [String: File] = [:]

    mutating func directory(_ fd: Int32, _ path: String) {
        var info = stat()
        if fstat(fd, &info) == 0 { directories[path] = info.st_ino }
    }

    mutating func file(_ fd: Int32, _ name: String, _ path: String) {
        var info = stat()
        if fstatat(fd, name, &info, AT_SYMLINK_NOFOLLOW) == 0 {
            files[path] = File(inode: info.st_ino, size: info.st_size,
                               seconds: info.st_mtimespec.tv_sec, nanoseconds: info.st_mtimespec.tv_nsec)
        }
    }
}

final class LocaleCatalog {
    let builtinRoot: URL
    let userRoot: URL
    private(set) var packs: [String: LocalePack] = [:]

    static var home: URL {
        if let path = ProcessInfo.processInfo.environment["AI_QUOTA_HOME"], !path.isEmpty {
            return URL(fileURLWithPath: path, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/ai-quota-hud", isDirectory: true)
    }

    static var defaultBuiltin: URL {
        var roots: [URL] = []
        if let path = ProcessInfo.processInfo.environment["AI_QUOTA_BUILTIN_LOCALES"], !path.isEmpty {
            roots.append(URL(fileURLWithPath: path, isDirectory: true))
        }
        if let resources = Bundle.main.resourceURL {
            roots.append(resources.appendingPathComponent("locales", isDirectory: true))
        }
        let source = URL(fileURLWithPath: "../locales", isDirectory: true)
        for root in roots {
            let fd = Darwin.open(root.path, LocaleFiles.directoryFlags)
            if fd >= 0 { close(fd); return root }
        }
        return source
    }

    init(builtinRoot: URL = LocaleCatalog.defaultBuiltin,
         userRoot: URL = LocaleCatalog.home.appendingPathComponent("locales", isDirectory: true)) {
        self.builtinRoot = builtinRoot
        self.userRoot = userRoot
        rescan()
    }

    var availableLanguages: [(code: String, displayName: String)] {
        packs.keys.sorted().compactMap { packs[$0].map { ($0.code, $0.displayName) } }
    }

    private struct Layer {
        var mains: [String: [String: Any]] = [:]
        var shards: [String: [[String: Any]]] = [:]
    }

    // Both signatures and loading traverse the same capped set. Only pass a
    // directory descriptor and a single entry name to openat, including watches.
    typealias Watch = (Int32, String, Bool) -> Void

    private func scan(user: Bool, load: Bool, signature: inout LocaleSignature, watch: Watch?) -> Layer {
        var layer = Layer()
        let root = user ? userRoot : builtinRoot
        let parent = user ? root.deletingLastPathComponent() : root
        let base = Darwin.open(parent.path, LocaleFiles.directoryFlags)
        guard base >= 0 else {
            // The configured home may not exist on first launch. Follow directory
            // creation events down from the nearest existing ancestor.
            var ancestor = parent
            while errno == ENOENT && ancestor.path != "/" {
                ancestor = ancestor.deletingLastPathComponent()
                let fd = Darwin.open(ancestor.path, LocaleFiles.directoryFlags)
                if fd >= 0 {
                    defer { close(fd) }
                    signature.directory(fd, (user ? "home-parent/" : "builtin-parent/") + ancestor.path)
                    watch?(fd, ".", true)
                    break
                }
            }
            return layer
        }
        defer { close(base) }
        let prefix = user ? "user/" : "builtin/"
        if user {
            signature.directory(base, "home")
            signature.file(base, "ui-preferences.json", "ui-preferences.json")
            watch?(base, ".", true)
            watch?(base, "ui-preferences.json", false)
        }
        let fd = openat(base, user ? root.lastPathComponent : ".", LocaleFiles.directoryFlags)
        guard fd >= 0 else { return layer }
        defer { close(fd) }
        signature.directory(fd, prefix)
        watch?(fd, ".", true)
        var paths: [String] = []
        for name in LocaleFiles.names(fd) {
            if name.hasSuffix(".json"), LocaleCode.isValid(String(name.dropLast(5))) {
                paths.append(name)
            } else if name.hasSuffix(".d"), LocaleCode.isValid(String(name.dropLast(2))) {
                let dir = openat(fd, name, LocaleFiles.directoryFlags)
                guard dir >= 0 else { continue }
                defer { close(dir) }
                signature.directory(dir, prefix + name)
                watch?(dir, ".", true)
                for part in LocaleFiles.names(dir) where part.hasSuffix(".json") {
                    paths.append(name + "/" + part)
                }
            }
        }

        var seen: Set<String> = []
        let sorted = paths.sorted { ($0.lowercased(), $0) < ($1.lowercased(), $1) }
        for path in sorted.prefix(64) {
            let parts = path.components(separatedBy: "/")
            let shard = parts.count == 2
            let key = parts[0].dropLast(shard ? 2 : 5).lowercased()
            let name = parts.last!
            let dir = shard ? openat(fd, parts[0], LocaleFiles.directoryFlags) : fd
            guard dir >= 0 else { continue }
            defer { if shard { close(dir) } }
            signature.file(dir, name, prefix + path)
            watch?(dir, name, false)
            guard load, shard || seen.insert(key).inserted else { continue }
            let file = openat(dir, name, LocaleFiles.fileFlags)
            guard file >= 0 else { continue }
            defer { close(file) }
            guard let json = try? LocaleFiles.read(file, limit: 512 * 1024),
                  let code = json["code"] as? String, LocaleCode.isValid(code),
                  code.lowercased() == key else { continue }
            if shard { layer.shards[key, default: []].append(json) }
            else { layer.mains[key] = json }
        }
        return layer
    }

    var signature: LocaleSignature {
        var result = LocaleSignature()
        _ = scan(user: false, load: false, signature: &result, watch: nil)
        _ = scan(user: true, load: false, signature: &result, watch: nil)
        return result
    }

    @discardableResult
    func rescan(watch: Watch? = nil) -> LocaleSignature {
        var result = LocaleSignature()
        let builtin = scan(user: false, load: true, signature: &result, watch: watch)
        let user = scan(user: true, load: true, signature: &result, watch: watch)
        var next: [String: LocalePack] = [:]
        for code in Set(builtin.mains.keys).union(user.mains.keys) {
            let base = builtin.mains[code].flatMap { LocalePack($0, user: false) }
            let custom = user.mains[code].flatMap { LocalePack($0, user: true) }
            guard var pack = custom ?? base else { continue }
            if base != nil, let main = builtin.mains[code] {
                pack.overlay(main)
                for shard in builtin.shards[code] ?? [] { pack.overlay(shard) }
            }
            for shard in user.shards[code] ?? [] { pack.overlay(shard) }
            if custom != nil, let main = user.mains[code] { pack.overlay(main) }
            next[code] = pack
        }
        packs = next
        return result
    }

    func resolve(env: String?, preference: String?, preferred: @autoclosure () -> [String]) -> String? {
        if env != "system" {
            for choice in [env, preference].compactMap({ $0 }) {
                if let pack = packs[choice.lowercased()] { return pack.code }
            }
        }
        func normalize(_ value: String) -> String {
            value.replacingOccurrences(of: "_", with: "-").lowercased()
        }
        let tags = preferred().filter { !$0.isEmpty }
        for tag in tags {
            let target = normalize(tag)
            var best: LocalePack?
            var longest = 0
            for key in packs.keys.sorted() {
                guard let pack = packs[key] else { continue }
                for prefix in [pack.code] + pack.matchPrefixes {
                    let p = normalize(prefix)
                    guard !p.isEmpty, target == p || target.hasPrefix(p + "-") else { continue }
                    if p.count > longest || (p.count == longest && pack.isUser && best?.isUser == false) {
                        best = pack
                        longest = p.count
                    }
                }
            }
            if let best { return best.code }
        }
        return tags.isEmpty ? nil : packs["en"]?.code
    }

    func snapshot(for code: String?) -> ResolvedLocaleSnapshot? {
        guard let code, let pack = packs[code.lowercased()] else { return nil }
        return ResolvedLocaleSnapshot(pack: pack, fallback: pack.fallback.flatMap { packs[$0.lowercased()] })
    }
}

enum L10n {
    private static let lock = NSLock()
    private static var installed: ResolvedLocaleSnapshot? = {
        let catalog = LocaleCatalog()
        let code = catalog.resolve(env: ProcessInfo.processInfo.environment["AI_QUOTA_LANG"],
                                   preference: nil, preferred: Locale.preferredLanguages)
        return catalog.snapshot(for: code)
    }()

    static func install(_ snapshot: ResolvedLocaleSnapshot?) {
        lock.withLock { installed = snapshot }
    }

    static var languageCode: String {
        lock.withLock { installed?.pack.code ?? "zh-Hans" }
    }

    static func publicationDate(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: languageCode)
        formatter.timeZone = .current
        formatter.dateStyle = .medium
        formatter.timeStyle = .long
        return formatter.string(from: date)
    }

    static func tr(_ zh: String) -> String { fmt(zh, arguments: []) }

    static func fmt(_ zhTemplate: String, _ args: String...) -> String { fmt(zhTemplate, arguments: args) }

    static func fmt(_ zhTemplate: String, arguments: [String]) -> String {
        let snapshot = lock.withLock { installed }
        let text = snapshot?.pack.messages[zhTemplate] ?? snapshot?.fallback?.messages[zhTemplate] ?? zhTemplate
        if !text.contains("{") && !text.contains("}") { return text }
        return LocaleTemplate(text)?.render(arguments) ?? zhTemplate
    }

    static func period(key: String, label: String, compact: Bool) -> String {
        let snapshot = lock.withLock { installed }
        let table = compact ? \LocalePack.periodsCompact : \LocalePack.periodsFull
        return snapshot?.pack[keyPath: table][key] ?? snapshot?.fallback?[keyPath: table][key] ?? label
    }
}
