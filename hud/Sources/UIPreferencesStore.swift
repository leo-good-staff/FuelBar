import Foundation
import Combine
import Darwin

@MainActor
final class UIPreferencesStore: ObservableObject {
    @Published private(set) var selection = "system"
    @Published private(set) var revision: UInt64 = 0
    let catalog: LocaleCatalog
    private let home: URL
    private let preferred: [String]?
    private var signature = LocaleSignature()
    private var watchers: [DispatchSourceFileSystemObject] = []
    private static let filename = "ui-preferences.json"
    private static let limit = 64 * 1024

    private enum PreferenceError: LocalizedError {
        case damaged, tooLarge, invalidLanguage

        var errorDescription: String? {
            switch self {
            case .damaged: return "ui-preferences.json 无法解析，请修复或删除后重试"
            case .tooLarge: return "ui-preferences.json 超过 64 KiB，无法保存"
            case .invalidLanguage: return "无效的语言代码"
            }
        }
    }

    init(home: URL = LocaleCatalog.home, builtinRoot: URL = LocaleCatalog.defaultBuiltin,
         preferred: [String]? = nil) {
        self.home = home
        self.preferred = preferred
        catalog = LocaleCatalog(builtinRoot: builtinRoot, userRoot: home.appendingPathComponent("locales", isDirectory: true))
        reload()
    }

    deinit {
        for source in watchers { source.cancel() }
    }

    private func watch(_ dir: Int32, _ name: String, _ directory: Bool) {
        if !directory {
            var info = stat()
            guard fstatat(dir, name, &info, AT_SYMLINK_NOFOLLOW) == 0, info.st_mode & S_IFMT == S_IFREG else { return }
        }
        let flags = O_EVTONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK
        let fd = openat(dir, name, directory ? flags | O_DIRECTORY : flags)
        guard fd >= 0 else { return }
        let source = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: fd, eventMask: [.write, .rename, .delete, .extend, .attrib, .revoke], queue: .main)
        source.setEventHandler { [weak self] in self?.checkForChanges() }
        source.setCancelHandler { close(fd) }
        watchers.append(source)
        source.resume()
    }

    func checkForChanges() {
        if catalog.signature != signature { reload() }
    }

    private func reload() {
        let previous = watchers
        watchers = []
        signature = catalog.rescan(watch: watch)
        for source in previous { source.cancel() }
        selection = (try? readDocument()["language"] as? String) ?? "system"
        let code = catalog.resolve(env: ProcessInfo.processInfo.environment["AI_QUOTA_LANG"],
                                   preference: selection, preferred: preferred ?? Locale.preferredLanguages)
        L10n.install(catalog.snapshot(for: code))
        revision &+= 1
    }

    private func readDocument() throws -> [String: Any] {
        let dir = Darwin.open(home.path, LocaleFiles.directoryFlags)
        if dir < 0 && errno == ENOENT { return [:] }
        guard dir >= 0 else { throw PreferenceError.damaged }
        defer { close(dir) }
        let fd = openat(dir, Self.filename, LocaleFiles.fileFlags)
        if fd < 0 && errno == ENOENT { return [:] }
        guard fd >= 0 else { throw PreferenceError.damaged }
        defer { close(fd) }
        guard let document = try? LocaleFiles.read(fd, limit: Self.limit),
              let language = document["language"] as? String,
              language == "system" || LocaleCode.isValid(language) else { throw PreferenceError.damaged }
        return document
    }

    func select(_ language: String) throws {
        guard language == "system" || LocaleCode.isValid(language) else { throw PreferenceError.invalidLanguage }
        var document = try readDocument()
        document["version"] = 1
        document["language"] = language
        document["updated_at"] = ISO8601DateFormatter().string(from: Date())
        let data = try JSONSerialization.data(withJSONObject: document)
        guard data.count <= Self.limit else { throw PreferenceError.tooLarge }
        try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        try replace(with: data)
        reload()
    }

    private func replace(with data: Data) throws {
        func failure() -> POSIXError { POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
        var template = home.appendingPathComponent(".ui-preferences.XXXXXX").path.utf8CString
        let fd = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard fd >= 0 else { throw failure() }
        let path = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        defer { close(fd); unlink(path) }
        guard fchmod(fd, 0o600) == 0 else { throw failure() }
        try FileHandle(fileDescriptor: fd, closeOnDealloc: false).write(contentsOf: data)
        guard fsync(fd) == 0, rename(path, home.appendingPathComponent(Self.filename).path) == 0 else {
            throw failure()
        }
    }
}
