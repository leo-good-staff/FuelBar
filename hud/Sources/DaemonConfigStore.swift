import Foundation
import CoreFoundation
import Darwin

enum DaemonProvider {
    static func isValidID(_ raw: String) -> Bool {
        let chars = Array(raw)
        guard !chars.isEmpty, chars.count <= 48 else { return false }
        guard let first = chars.first, first.isASCII && (first.isLowercase || first.isNumber) else {
            return false
        }
        return chars.allSatisfy { ch in
            ch.isASCII && (ch.isLowercase || ch.isNumber || ch == "_" || ch == "-")
        }
    }

    static func canonical(_ raw: String, registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) -> String? {
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return isValidID(cleaned) ? DaemonProviderMeta.canonical(cleaned, in: registry) : nil
    }
}

enum DaemonConfigError: LocalizedError, Equatable {
    case corrupt(path: String)
    case invalid(String)

    var errorDescription: String? {
        switch self {
        case .corrupt(let path):
            return L10n.fmt("采集配置文件格式损坏，已保留原文件（{0}），请修复后重试。", path)
        case .invalid(let reason):
            return reason
        }
    }
}

struct PollingLane: Identifiable, Equatable {
    let id: String
    var name: String
    var intervalSec: Double

    var minutes: Int { Int((intervalSec / 60).rounded()) }
    static func normalized(_ raw: String) -> String {
        raw.trimmingCharacters(in: .whitespacesAndNewlines)
            .folding(options: .caseInsensitive, locale: nil).lowercased()
    }

    static func validName(_ name: String) -> Bool {
        (1...24).contains(name.unicodeScalars.count) && name.unicodeScalars.allSatisfy {
            switch $0.properties.generalCategory {
            case .control, .format, .unassigned, .privateUse, .surrogate,
                 .lineSeparator, .paragraphSeparator, .spaceSeparator: return $0 == " "
            default: return true
            }
        }
    }
}

struct ProviderProxySetting: Equatable {
    var enabled = false
    var port = 7890
    static let portRange = 1...65535

    static func parsePort(_ text: String) -> Int? {
        guard text.utf8.allSatisfy({ (48...57).contains($0) }),
              let port = Int(text), portRange.contains(port) else { return nil }
        return port
    }
}

private struct ProxyDocument {
    private static let forbidden: Set<String> = ["host", "url", "socks", "auth"]
    private static let reserved: Set<String> = ["enabled", "port", "providers", "reset_radar"]
    private var groups: [String: [String: [String: Any]]] = [:]
    private var needsReset = false
    private var repairs: Set<String> = []
    private(set) var values: [String: ProviderProxySetting] = [:]

    private static func normalized(_ raw: String) -> String {
        raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    static func providerID(_ raw: String, registry: [DaemonProviderMeta]) -> String? {
        let key = normalized(raw)
        guard !forbidden.contains(key), !reserved.contains(key) else { return nil }
        return DaemonProvider.canonical(key, registry: registry)
    }

    private static func port(_ raw: Any?) -> Int? {
        guard let n = raw as? NSNumber, CFGetTypeID(n) == CFNumberGetTypeID(), !CFNumberIsFloatType(n),
              (1...65535).contains(n.doubleValue) else { return nil }
        return n.intValue
    }

    init(_ document: [String: Any], registry: [DaemonProviderMeta]) {
        for (key, entry) in document["proxy"] as? [String: Any] ?? [:] {
            if Self.forbidden.contains(Self.normalized(key)) { continue }
            guard let id = Self.providerID(key, registry: registry) else {
                needsReset = true
                continue
            }
            let row = entry as? [String: Any] ?? [:]
            groups[id, default: [:]][key] = row.filter { !Self.forbidden.contains(Self.normalized($0.key)) }
        }
        for (id, group) in groups {
            var switches = Set<Bool>()
            var ports = Set<Int>()
            var primary: Set<Int> = []
            for (key, row) in group {
                if let flag = row["enabled"] as? NSNumber, CFGetTypeID(flag) == CFBooleanGetTypeID() {
                    switches.insert(flag.boolValue)
                } else {
                    repairs.insert(id)
                    switches.insert(true)
                }
                if let raw = row["port"] {
                    if let port = Self.port(raw) {
                        ports.insert(port)
                        if Self.normalized(key) == id { primary.insert(port) }
                    } else {
                        repairs.insert(id)
                    }
                }
            }
            let port = primary.min() ?? ports.min() ?? 7890
            let enabled = switches.contains(true)
            if enabled && group.values.contains(where: { $0["port"] == nil }) { ports.insert(7890) }
            if switches.count != 1 || ports.count > 1 { repairs.insert(id) }
            values[id] = ProviderProxySetting(enabled: enabled, port: port)
        }
    }

    func warning(confirmed: Set<String> = []) -> String? {
        if needsReset { return L10n.tr("代理配置含无效渠道，请恢复默认值") }
        let pending = repairs.subtracting(confirmed)
        return pending.isEmpty ? nil : L10n.fmt("请确认这些渠道的代理设置或恢复默认值：{0}",
                                                pending.sorted().joined(separator: ", "))
    }

    func merged(_ settings: DaemonSettings, baseline: DaemonSettings, registry: [DaemonProviderMeta],
                confirmed: Set<String>, reset: Bool) throws -> [String: Any] {
        let invalid = DaemonConfigError.invalid(L10n.tr("无效的代理渠道"))
        func target(_ raw: String) throws -> String {
            guard let id = Self.providerID(raw, registry: registry) else { throw invalid }
            return id
        }
        let registered = Set(registry.map(\.id))
        var edits: [String: ProviderProxySetting] = [:]
        if !reset || !confirmed.isEmpty {
            let ids = Set(try confirmed.map(target))
            if !reset, let problem = warning(confirmed: ids) { throw DaemonConfigError.invalid(problem) }
            for (raw, value) in settings.proxy {
                let id = try target(raw)
                // A reset discards the old draft, but not explicit edits made after it.
                if reset && !ids.contains(id) { continue }
                guard ProviderProxySetting.portRange.contains(value.port) else {
                    throw DaemonConfigError.invalid(L10n.tr("请检查代理开关和端口（1–65535）"))
                }
                if ids.contains(id) || value != baseline.proxy[id] {
                    if let previous = edits[id], previous != value { throw invalid }
                    edits[id] = value
                }
            }
            guard ids.isSubset(of: edits.keys) else { throw invalid }
        }
        let writing = reset ? registered : registered.union(edits.keys)
        var result: [String: Any] = [:]
        for (id, group) in groups where !writing.contains(id) && !repairs.contains(id) {
            for (raw, row) in group { result[raw] = row }
        }
        for id in writing {
            _ = try target(id)
            let group = groups[id] ?? [:]
            var row = group[id] ?? [:]
            for key in group.keys.sorted(by: >) where key != id {
                row.merge(group[key] ?? [:]) { first, _ in first }
            }
            let value = edits[id] ?? (reset ? nil : values[id]) ?? ProviderProxySetting()
            row["enabled"] = value.enabled
            row["port"] = value.port
            result[id] = row
        }
        return result
    }
}

struct DaemonSettings: Equatable {
    static let schemaVersion = 1
    static let intervalRange: ClosedRange<Double> = 60...7200
    static let initialLanes = [PollingLane(id: "fast", name: "快通道", intervalSec: 300),
                               PollingLane(id: "slow", name: "慢通道", intervalSec: 600)]
    static let timeoutRange: ClosedRange<Double> = 5...180
    static let retryRange: ClosedRange<Int> = 0...3

    static let defaultTimeouts: [String: Double] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultTimeout) }
    )
    static let defaultRetries: [String: Int] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultRetries) }
    )
    static let defaultLanes: [String: String] = Dictionary(
        uniqueKeysWithValues: DaemonProviderMeta.builtInDefaults.map { ($0.id, $0.defaultLane) }
    )

    var pollingLanes = DaemonSettings.initialLanes
    var timeouts: [String: Double] = DaemonSettings.defaultTimeouts
    var retries: [String: Int] = DaemonSettings.defaultRetries
    var providerLanes: [String: String] = DaemonSettings.defaultLanes
    var proxy: [String: ProviderProxySetting] = [:]
    var proxyWarning: String?

    static var defaults: DaemonSettings { defaults() }

    static func defaults(for registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) -> DaemonSettings {
        let base = registry.isEmpty ? DaemonProviderMeta.builtInDefaults : registry
        var timeouts: [String: Double] = [:]
        var retries: [String: Int] = [:]
        var lanes: [String: String] = [:]
        for meta in base {
            timeouts[meta.id] = meta.defaultTimeout
            retries[meta.id] = meta.defaultRetries
            lanes[meta.id] = meta.defaultLane
        }
        return DaemonSettings(
            timeouts: timeouts,
            retries: retries,
            providerLanes: lanes,
            proxy: lanes.mapValues { _ in ProviderProxySetting() }
        )
    }

    func resolve(_ preferred: String) -> String {
        if pollingLanes.contains(where: { $0.id == preferred }) { return preferred }
        return pollingLanes.contains(where: { $0.id == "fast" }) ? "fast" : pollingLanes[0].id
    }

    func validated(for registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        var result = self
        let ids = Set(pollingLanes.map(\.id))
        guard !ids.isEmpty, ids.count == pollingLanes.count, pollingLanes.allSatisfy({
            DaemonProvider.isValidID($0.id) && PollingLane.validName($0.name)
                && Self.intervalRange.contains($0.intervalSec)
        }) else { throw DaemonConfigError.invalid(L10n.tr("请检查通道名称和间隔（1–120 分钟）。")) }

        let active = registry.isEmpty ? DaemonProviderMeta.builtInDefaults : registry
        let names = Dictionary(uniqueKeysWithValues: active.map { ($0.id, $0.displayName) })

        var normalizedTimeouts: [String: Double] = [:]
        for (rawKey, timeout) in result.timeouts {
            guard let key = DaemonProvider.canonical(rawKey, registry: active) else {
                throw DaemonConfigError.invalid(L10n.fmt("无效的渠道 ID：{0}", rawKey))
            }
            let label = names[key] ?? key.capitalized
            guard timeout.isFinite, DaemonSettings.timeoutRange.contains(timeout) else {
                throw DaemonConfigError.invalid(L10n.fmt("{0} 超时须在 5 到 180 秒之间。", label))
            }
            normalizedTimeouts[key] = timeout
        }

        var normalizedRetries: [String: Int] = [:]
        for (rawKey, retry) in result.retries {
            guard let key = DaemonProvider.canonical(rawKey, registry: active) else {
                throw DaemonConfigError.invalid(L10n.fmt("无效的渠道 ID：{0}", rawKey))
            }
            let label = names[key] ?? key.capitalized
            guard DaemonSettings.retryRange.contains(retry) else {
                throw DaemonConfigError.invalid(L10n.fmt("{0} 重试次数须在 0 到 3 次之间。", label))
            }
            normalizedRetries[key] = retry
        }

        var normalizedLanes: [String: String] = [:]
        for (rawKey, rawLane) in result.providerLanes {
            guard let key = DaemonProvider.canonical(rawKey, registry: active) else {
                throw DaemonConfigError.invalid(L10n.fmt("无效的渠道 ID：{0}", rawKey))
            }
            let lane = PollingLane.normalized(rawLane)
            let label = names[key] ?? key.capitalized
            guard ids.contains(lane) else {
                throw DaemonConfigError.invalid(L10n.fmt("{0} 目标通道已不存在，请重新打开设置。", label))
            }
            normalizedLanes[key] = lane
        }

        for meta in active {
            if normalizedTimeouts[meta.id] == nil {
                normalizedTimeouts[meta.id] = meta.defaultTimeout
            }
            if normalizedRetries[meta.id] == nil {
                normalizedRetries[meta.id] = meta.defaultRetries
            }
            if normalizedLanes[meta.id] == nil {
                normalizedLanes[meta.id] = resolve(meta.defaultLane)
            }
        }

        result.timeouts = normalizedTimeouts
        result.retries = normalizedRetries
        result.providerLanes = normalizedLanes
        return result
    }
}

/// Reads and writes ~/.config/ai-quota-hud/daemon-config.json.
///
/// Uses the same daemon-config.json.lock flock and the same mkstemp + rename
/// atomic replace as the Python daemon and the TUI, so the three writers never
/// clobber each other. Unknown keys are preserved and a corrupt file is never
/// overwritten.
final class DaemonConfigStore {
    static let fileName = "daemon-config.json"
    static let lockFileName = "daemon-config.json.lock"
    static let snapshotFileName = "quota-snapshot.json"
    private static let byteLimit = 256 * 1024

    static func parseSystemProxyPort(_ output: String) -> Int? {
        var fields: [String: String] = [:]
        for line in output.split(whereSeparator: \.isNewline) {
            guard let split = line.firstIndex(of: ":") else { continue }
            let key = line[..<split].trimmingCharacters(in: .whitespaces)
            fields[key] = line[line.index(after: split)...].trimmingCharacters(in: .whitespaces)
        }
        for scheme in ["HTTPS", "HTTP"] {
            guard fields[scheme + "Enable"] == "1", let host = fields[scheme + "Proxy"],
                  host == "127.0.0.1" || host == "localhost",
                  let port = ProviderProxySetting.parsePort(fields[scheme + "Port"] ?? "") else { continue }
            return port
        }
        return nil
    }

    static func detectSystemProxyPort() -> Int? {
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/scutil")
        process.arguments = ["--proxy"]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        let finished = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in finished.signal() }
        do { try process.run() } catch { return nil }
        guard finished.wait(timeout: .now() + 2) == .success else {
            if process.isRunning { process.terminate() }
            return nil
        }
        guard process.terminationStatus == 0,
              let data = try? output.fileHandleForReading.readToEnd(),
              let text = String(data: data, encoding: .utf8) else { return nil }
        return parseSystemProxyPort(text)
    }

    static var defaultURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/ai-quota-hud/\(fileName)")
    }

    static var defaultSnapshotURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/ai-quota-hud/\(snapshotFileName)")
    }

    let fileURL: URL

    init(fileURL: URL = DaemonConfigStore.defaultURL) {
        self.fileURL = fileURL
    }

    var lockURL: URL {
        fileURL.deletingLastPathComponent().appendingPathComponent(DaemonConfigStore.lockFileName)
    }

    static func readRegistry(from snapshotURL: URL?) -> [DaemonProviderMeta]? {
        guard let snapshotURL,
              let data = try? Data(contentsOf: snapshotURL),
              let object = try? JSONSerialization.jsonObject(with: data),
              let root = object as? [String: Any] else {
            return nil
        }
        let parsed = DaemonProviderMeta.parseList(from: root)
        return parsed.isEmpty ? nil : parsed
    }

    static func loadRegistry(from snapshotURL: URL?) -> [DaemonProviderMeta] {
        readRegistry(from: snapshotURL) ?? DaemonProviderMeta.builtInDefaults
    }

    func load(registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        let document = try readDocument()
        return Self.settings(from: document, registry: registry)
    }

    @discardableResult
    func save(
        _ settings: DaemonSettings,
        registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults,
        baseline: DaemonSettings? = nil,
        reassignments: [String: String] = [:],
        reset: Bool = false,
        confirmedProxyProviders: Set<String> = []
    ) throws -> DaemonSettings {
        try withLock {
            var document = try readDocument()
            let proxy = ProxyDocument(document, registry: registry)
            let latest = Self.settings(from: document, registry: registry, proxy: proxy)
            let base = baseline ?? .defaults(for: registry)
            document["proxy"] = try proxy.merged(settings, baseline: base, registry: registry,
                                                  confirmed: confirmedProxyProviders, reset: reset)
            let conflict = DaemonConfigError.invalid(L10n.tr("采集通道已变化，请重新打开设置后确认。"))
            var result = reset ? settings : latest
            if !reset {
                if settings.pollingLanes != base.pollingLanes {
                    guard latest.pollingLanes == base.pollingLanes else { throw conflict }
                    result.pollingLanes = settings.pollingLanes
                }
                func changes<T: Equatable>(_ draft: [String:T], _ original: [String:T]) -> [String:T] {
                    draft.filter { original[$0.key] != $0.value }
                }
                result.timeouts.merge(changes(settings.timeouts, base.timeouts)) { _, new in new }
                result.retries.merge(changes(settings.retries, base.retries)) { _, new in new }
                result.providerLanes = result.providerLanes.mapValues { reassignments[$0] ?? $0 }
                // Automatic moves follow the latest membership. Only a separate, explicit
                // selection overrides a concurrent move out of the deleted lane.
                let movedBase = base.providerLanes.mapValues { reassignments[$0] ?? $0 }
                result.providerLanes.merge(changes(settings.providerLanes, movedBase)) { _, new in new }
            }
            result = try result.validated(for: registry)
            let known = Set(registry.map(\.id))
            let ids = Set(result.pollingLanes.map(\.id))
            let oldRows = Dictionary(uniqueKeysWithValues: Self.readRows(document).map { ($0.0.id, $0.1) })
            document["version"] = DaemonSettings.schemaVersion
            document["polling_lanes"] = result.pollingLanes.map { lane in
                var row = oldRows[lane.id] ?? [:]
                row["id"] = lane.id
                row["name"] = lane.name
                row["interval_sec"] = lane.intervalSec
                return row
            }
            for key in ["fast", "slow"] {
                document[key + "_interval_sec"] = result.pollingLanes.first { $0.id == key }?.intervalSec
            }

            // Keep the exact original spelling and payload for unregistered providers.
            func merge<T>(_ field: String, _ values: [String:T]) throws {
                let raw = document[field] as? [String:Any] ?? [:]
                var merged = raw.filter {
                    !known.contains(DaemonProvider.canonical($0.key, registry: registry) ?? "")
                }
                if field == "provider_lanes" {
                    for (key, value) in merged {
                        let id = PollingLane.normalized(value as? String ?? "")
                        if reset {
                            merged[key] = ids.contains(id) ? id : result.resolve("fast")
                        } else if let target = reassignments[id] {
                            guard ids.contains(target) else { throw conflict }
                            merged[key] = target
                        } else if !ids.contains(id), latest.pollingLanes.contains(where: { $0.id == id }) {
                            throw conflict
                        }
                    }
                }
                for (key, value) in values where known.contains(key) { merged[key] = value }
                document[field] = merged
            }
            try merge("provider_timeouts", result.timeouts)
            try merge("provider_retries", result.retries)
            try merge("provider_lanes", result.providerLanes)
            let data = try JSONSerialization.data(withJSONObject: document, options: [.prettyPrinted, .sortedKeys])
            guard data.count <= Self.byteLimit else {
                throw DaemonConfigError.invalid(L10n.tr("采集配置须为不超过 256 KiB 的普通文件"))
            }
            try writeAtomically(data)
            return Self.settings(from: document, registry: registry)
        }
    }

    @discardableResult
    func reset(registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) throws -> DaemonSettings {
        try save(DaemonSettings.defaults(for: registry), registry: registry, reset: true)
    }

    // MARK: - Internals

    private func readDocument() throws -> [String: Any] {
        let corrupt = DaemonConfigError.corrupt(path: fileURL.path)
        let fd = open(fileURL.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        if fd < 0 && errno == ENOENT { return [:] }
        guard fd >= 0 else { throw corrupt }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? handle.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              info.st_size > 0, info.st_size <= Self.byteLimit,
              let data = try? handle.read(upToCount: Self.byteLimit + 1), data.count == info.st_size,
              let object = try? JSONSerialization.jsonObject(with: data),
              let document = object as? [String: Any],
              (document["proxy"] ?? [:]) is [String: Any] else { throw corrupt }
        return document
    }

    private static func readRows(_ document: [String:Any]) -> [(PollingLane, [String:Any])] {
        var seen = Set<String>()
        return (document["polling_lanes"] as? [Any] ?? []).compactMap { value in
            guard let row = value as? [String:Any], let rawID = row["id"] as? String,
                  let name = (row["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  PollingLane.validName(name), let interval = number(row["interval_sec"]),
                  DaemonSettings.intervalRange.contains(interval) else { return nil }
            let id = PollingLane.normalized(rawID)
            guard DaemonProvider.isValidID(id), seen.insert(id).inserted else { return nil }
            return (PollingLane(id: id, name: name, intervalSec: interval), row)
        }
    }

    private static func settings(
        from document: [String: Any],
        registry: [DaemonProviderMeta],
        proxy: ProxyDocument? = nil
    ) -> DaemonSettings {
        var settings = DaemonSettings.defaults(for: registry)
        let policy = proxy ?? ProxyDocument(document, registry: registry)
        settings.proxy.merge(policy.values) { _, value in value }
        settings.proxyWarning = policy.warning()
        let rows = readRows(document)
        if rows.isEmpty {
            for (index, lane) in settings.pollingLanes.enumerated() {
                if let sec = number(document[lane.id + "_interval_sec"]), DaemonSettings.intervalRange.contains(sec) {
                    settings.pollingLanes[index].intervalSec = sec
                }
            }
        } else {
            settings.pollingLanes = rows.map(\.0)
        }
        let ids = Set(settings.pollingLanes.map(\.id))
        settings.providerLanes = settings.providerLanes.mapValues { settings.resolve($0) }
        let known = Set(registry.map(\.id))
        func aliasesFirst(_ raw: [String:Any]) -> [(key: String, value: Any)] {
            raw.sorted { !known.contains($0.key) && known.contains($1.key) }
        }
        if let raw = document["provider_timeouts"] as? [String: Any] {
            for (key, value) in aliasesFirst(raw) {
                guard let provider = DaemonProvider.canonical(key, registry: registry),
                      let seconds = number(value),
                      DaemonSettings.timeoutRange.contains(seconds) else { continue }
                settings.timeouts[provider] = seconds
            }
        }
        if let raw = document["provider_retries"] as? [String: Any] {
            for (key, value) in aliasesFirst(raw) {
                guard let provider = DaemonProvider.canonical(key, registry: registry),
                      let count = number(value), count == count.rounded(),
                      (0...3).contains(count) else { continue }
                settings.retries[provider] = Int(count)
            }
        }
        if let raw = document["provider_lanes"] as? [String: Any] {
            for (key, value) in aliasesFirst(raw) {
                guard let provider = DaemonProvider.canonical(key, registry: registry),
                      let rawLane = value as? String else { continue }
                let lane = PollingLane.normalized(rawLane)
                guard ids.contains(lane) else { continue }
                settings.providerLanes[provider] = lane
            }
        }
        return settings
    }

    private static func number(_ raw: Any?) -> Double? {
        guard let value = raw as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID() else { return nil }
        let number = value.doubleValue
        return number.isFinite ? number : nil
    }

    private func withLock<T>(_ body: () throws -> T) throws -> T {
        let directory = fileURL.deletingLastPathComponent()
        try FileManager.default.createDirectory(
            at: directory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        let fd = open(lockURL.path, O_CREAT | O_RDWR, S_IRUSR | S_IWUSR)
        guard fd >= 0 else { throw posixError() }
        defer { close(fd) }
        _ = fchmod(fd, 0o600)
        guard flock(fd, LOCK_EX) == 0 else { throw posixError() }
        defer { _ = flock(fd, LOCK_UN) }
        return try body()
    }

    private func writeAtomically(_ data: Data) throws {
        let directory = fileURL.deletingLastPathComponent()
        var template = directory.appendingPathComponent(".daemon-config.XXXXXX").path.utf8CString
        let fd = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard fd >= 0 else { throw posixError() }
        let tempPath = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        var closed = false
        do {
            guard fchmod(fd, 0o600) == 0 else { throw posixError() }
            let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
            try handle.write(contentsOf: data)
            try handle.synchronize()
            try handle.close()
            closed = true
            guard rename(tempPath, fileURL.path) == 0 else { throw posixError() }
        } catch {
            if !closed { close(fd) }
            _ = unlink(tempPath)
            throw error
        }
    }

    private func posixError() -> POSIXError {
        POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }
}
