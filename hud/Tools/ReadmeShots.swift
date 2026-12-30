import AppKit
import SwiftUI

// Both URL sessions go through this protocol. No request reaches a socket.
private final class FixtureBridge: URLProtocol {
    static var snapshot = Data()
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let url = request.url!
        let body: Data
        switch url.path {
        case "/health": body = Data("{}".utf8)
        case "/v1/snapshot": body = Self.snapshot
        case "/v1/pools": body = Data(#"{"ok":true,"revision":"demo","roles":{},"channels":[],"model_capabilities":{}}"#.utf8)
        default: client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL)); return
        }
        let response = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: body)
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

@main @MainActor
struct ReadmeShots {
    typealias Row = [String: Any]
    static let files = FileManager.default

    static func main() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let home = env["HOME"], let profile = env["AI_QUOTA_HOME"],
              let user = getpwuid(getuid()) else { exit(3) }
        let root = URL(fileURLWithPath: home).resolvingSymlinksInPath()
        let real = URL(fileURLWithPath: String(cString: user.pointee.pw_dir)).resolvingSymlinksInPath()
        let temporary = URL(fileURLWithPath: "/tmp").resolvingSymlinksInPath()
        guard root.path != real.path, root.deletingLastPathComponent().path == temporary.path,
              root.lastPathComponent.hasPrefix("aiquota-shots."), env["CFFIXED_USER_HOME"] == home,
              URL(fileURLWithPath: profile).resolvingSymlinksInPath().path == root.path + "/profile"
        else { exit(3) }

        guard let lang = env["AI_QUOTA_LANG"], ["en", "zh-Hans"].contains(lang) else { exit(3) }
        let destination = "../docs/assets/" + lang
        try files.createDirectory(atPath: destination, withIntermediateDirectories: true)
        _ = NSApplication.shared
        let loader = try await makeLoader(in: root.path)
        let state = HUDState(defaults: UserDefaults(suiteName: UUID().uuidString)!)
        state.observeOverview(loader)
        let icons = ChannelIconStore()
        let rings = CapsuleRing.project(widget: loader.widget, layout: state.overview.layout,
                                        ao: loader.ao, aoOnline: true, directories: loader.cachedAccountDirectories)
        let codex = rings.first { $0.id == "codex" }!
        precondition(codex.channels.first?.accountCount == 2)
        let accountLoader = try await makeLoader(in: root.path, accountsOnly: true)
        let capsule = VStack(alignment: .leading, spacing: 10) {
            CollapsedCapsule(loader: loader, state: state, icons: icons)
            CapsuleCard(ring: codex, icons: icons, onCycleAccount: { _, _ in })
        }
        for dark in [false, true] {
            let shots = ReadmeShots(dark: dark, directory: destination)
            try await shots.save("capsule", capsule)
            try await shots.save("overview", ExpandedCard(loader: loader, state: state).environment(\.channelIcons, icons))
            let accounts = AccountManagerView(loader: accountLoader, onBack: {})
                .environment(\.channelIcons, icons).padding(14).frame(width: 428)
            try await shots.save("accounts", accounts, openLogin: true)
            let model = DaemonSettingsModel(snapshotURL: nil)
            try await shots.save("settings", DaemonSettingsView(model: model, icons: icons,
                onBack: {}, onLayoutChange: {}).padding(14).frame(width: 420))
            try await shots.save("routing", AORoutingPacingView(loader: loader, state: state).environment(\.channelIcons, icons))
            if lang == "zh-Hans" {
                try await shots.compare()
            }
        }
        if lang == "en" {
            let defaults = UserDefaults(suiteName: UUID().uuidString)!
            let layout = OverviewLayout(preferredColumns: 2, order: [.channel("codex"), .channel("kimi")])
            guard OverviewStore(defaults: defaults).write(layout) else { throw CocoaError(.fileWriteUnknown) }
            let preview = HUDState(defaults: defaults)
            preview.observeOverview(loader)
            let overview = ExpandedCard(loader: loader, state: preview)
                .environment(\.channelIcons, icons)
                .background(Color(nsColor: .windowBackgroundColor), in: RoundedRectangle(cornerRadius: 22))
            try await socialPreview(capsule: capsule, overview: overview)
        }
    }

    static func fixture(_ name: String) throws -> Data {
        try Data(contentsOf: URL(fileURLWithPath: "Tools/fixtures/\(name).json"))
    }

    // The account tool accepts only reads against the fixture directory.
    static func makeLoader(in root: String, accountsOnly: Bool = false) async throws -> DataLoader {
        let base = root + (accountsOnly ? "/accounts" : "/overview")
        try files.createDirectory(atPath: base, withIntermediateDirectories: true)
        let tool = base + "/read"
        let script = #"""
        #!/bin/sh
        cd "$(dirname "$0")" || exit 1
        case "$1 $2" in
          "refresh-now --provider") exec cat quota.json ;;
          "accounts list") exec cat "$4.json" ;;
          *) exit 1 ;;
        esac
        """#
        try Data(script.utf8).write(to: URL(fileURLWithPath: tool))
        try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tool)
        let directories = try JSONSerialization.jsonObject(with: fixture("accounts")) as! [Row]
        for provider in DaemonProviderMeta.builtInDefaults {
            let row = directories.first { $0["provider_id"] as? String == provider.id }
                ?? ["provider_id": provider.id, "quota_scope": "single_only", "accounts": []]
            try JSONSerialization.data(withJSONObject: row).write(to: URL(fileURLWithPath: base + "/\(provider.id).json"))
        }

        let stamp = Date().addingTimeInterval(-30)
        let iso = ISO8601DateFormatter()
        let hours = ["月": 29 * 24, "周": 72, "5h": 3]
        func fresh(_ row: Row) -> Row {
            var result = row
            result["updated_at"] = iso.string(from: stamp)
            if let accounts = row["accounts"] as? [Row] { result["accounts"] = accounts.map(fresh) }
            if let gauges = row["gauges"] as? [Row] {
                result["gauges"] = gauges.map { gauge in
                    var reading = gauge
                    let delay = hours[gauge["period"] as! String]!
                    reading["resets_at"] = iso.string(from: stamp.addingTimeInterval(Double(delay * 3600)))
                    return reading
                }
            }
            return result
        }
        var quota = try JSONSerialization.jsonObject(with: fixture("quota")) as! Row
        let registry = try Data(contentsOf: URL(fileURLWithPath: root + "/provider-registry.json"))
        quota["provider_registry"] = (try JSONSerialization.jsonObject(with: registry) as! Row)["provider_registry"]
        quota["generated_at"] = iso.string(from: stamp)
        let rows = quota["channels"] as! [Row]
        quota["channels"] = rows.filter { !accountsOnly || $0["id"] as? String == "codex" }.map(fresh)
        let snapshot = URL(fileURLWithPath: base + "/quota.json")
        try JSONSerialization.data(withJSONObject: quota).write(to: snapshot)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [FixtureBridge.self]
        let loader = DataLoader(quotaURL: snapshot, aoURL: URL(string: "https://bridge.test/v1/snapshot")!,
                                injectedSession: URLSession(configuration: config), accountTool: tool)
        // This one-shot path publishes a v2 snapshot without starting the file watcher or poll timer.
        await loader.refreshAccount("acc_demo1", channel: "codex")
        precondition(loader.widget != nil)
        _ = await loader.accountDirectories(for: loader.activeAccountProviders)
        if !accountsOnly {
            FixtureBridge.snapshot = try fixture("routing")
            loader.loadAOSnapshot()
            for _ in 0..<100 where loader.ao == nil { try await Task.sleep(for: .milliseconds(20)) }
            precondition(loader.ao?.rotationRoles.count == 4 && loader.ao?.candidates.last?.skipReason == "exhausted")
        }
        return loader
    }

    let dark: Bool
    let directory: String
    var suffix: String { dark ? "-dark.png" : "-light.png" }

    func save(_ name: String, _ view: some View, openLogin: Bool = false) async throws {
        let page = view.fixedSize()
            .background {
                if name != "capsule" && name != "languages" {
                    RoundedRectangle(cornerRadius: 18).fill(Color(nsColor: .windowBackgroundColor))
                }
            }
            .shadow(color: .black.opacity(dark ? 0.28 : 0.13), radius: 9, y: 4)
            .padding(22)
            .background(LinearGradient(colors: dark ? [Color(red: 0.14, green: 0.20, blue: 0.28), .black]
                                         : [Color(red: 0.84, green: 0.91, blue: 0.98), .white],
                                       startPoint: .topLeading, endPoint: .bottomTrailing))
        let bitmap = try await Self.capture(page, dark: dark, openLogin: openLogin)
        let path = directory + "/" + name + suffix
        try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: path))
        print(path, bitmap.size, bitmap.pixelsWide, bitmap.pixelsHigh)
    }

    static func capture(_ page: some View, dark: Bool, openLogin: Bool = false) async throws -> NSBitmapImageRep {
        let host = NSHostingView(rootView: page.fixedSize()
            .environment(\.accessibilityEnabled, true)
            .environment(\.colorScheme, dark ? .dark : .light))
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        panel.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        panel.contentView = host
        defer { panel.contentView = nil }
        func settle() async throws {
            panel.setContentSize(host.fittingSize)
            host.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(180))
            panel.setContentSize(host.fittingSize)
            host.layoutSubtreeIfNeeded()
            host.displayIfNeeded()
        }
        try await settle()
        if openLogin {
            try await expandForm(host, panel)
            try await settle()
        }
        let bounds = host.bounds
        var bitmap = host.bitmapImageRepForCachingDisplay(in: bounds)!
        if bitmap.pixelsWide != Int(bounds.width * 2) || bitmap.pixelsHigh != Int(bounds.height * 2) {
            bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(bounds.width * 2),
                pixelsHigh: Int(bounds.height * 2), bitsPerSample: 8, samplesPerPixel: 4,
                hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
            bitmap.size = bounds.size
        }
        host.cacheDisplay(in: bounds, to: bitmap)
        return bitmap
    }

    static func socialPreview(capsule: some View, overview: some View) async throws {
        func artwork(_ bitmap: NSBitmapImageRep) -> some View {
            let image = NSImage(size: bitmap.size)
            image.addRepresentation(bitmap)
            return Image(nsImage: image).resizable().interpolation(.high).scaledToFit()
                .shadow(color: .black.opacity(0.32), radius: 20, y: 12)
        }
        let rings = try await capture(capsule, dark: true)
        let dashboard = try await capture(overview, dark: false)
        let cover = HStack(spacing: 72) {
            VStack(alignment: .leading, spacing: 44) {
                VStack(alignment: .leading, spacing: 8) {
                    Text("AIQuotaHUD")
                        .font(.system(size: 78, weight: .bold, design: .rounded))
                        .foregroundStyle(.white)
                    Text("Native macOS AI Quota Widget & TUI")
                        .font(.system(size: 32, weight: .medium))
                        .foregroundStyle(Color(red: 0.76, green: 0.86, blue: 1))
                }
                artwork(rings).frame(width: 646)
            }
            artwork(dashboard).frame(width: 432)
        }
        .frame(width: 1280, height: 640)
        .background(LinearGradient(colors: [Color(red: 0.04, green: 0.07, blue: 0.14),
                                            Color(red: 0.11, green: 0.20, blue: 0.34),
                                            Color(red: 0.22, green: 0.32, blue: 0.51)],
                                   startPoint: .bottomLeading, endPoint: .topTrailing))
        let renderer = ImageRenderer(content: cover)
        guard let image = renderer.cgImage else { throw CocoaError(.fileWriteUnknown) }
        let path = "../docs/assets/social-preview.png"
        try NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])!
            .write(to: URL(fileURLWithPath: path))
        print(path, image.width, image.height)
    }

    // Ask the mounted account view to reveal the two login options. Never submit a login.
    static func expandForm(_ host: NSView, _ panel: NSPanel) async throws {
        for _ in 0..<15 {
            for y in stride(from: Int(host.bounds.height) - 4, through: 0, by: -6) {
                for x in stride(from: Int(host.bounds.width) - 10, through: 0, by: -15) {
                    let point = panel.convertPoint(toScreen: host.convert(NSPoint(x: x, y: y), to: nil))
                    if let node = host.accessibilityHitTest(point) as AnyObject?,
                       node.accessibilityRole?() == .button, node.accessibilityLabel?() == L10n.tr("+ 登录账号"),
                       node.isAccessibilityEnabled?() == true, node.accessibilityPerformPress?() == true { return }
                }
            }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw CocoaError(.validationMissingMandatoryProperty)
    }

    func compare() async throws {
        func overview(_ language: String) -> Image {
            let file = "../docs/assets/" + language + "/overview" + suffix
            let image = NSImage(contentsOfFile: file)!
            let rep = image.representations[0]
            image.size = NSSize(width: rep.pixelsWide / 2, height: rep.pixelsHigh / 2)
            return Image(nsImage: image)
        }
        try await save("languages", HStack(spacing: 0) { overview("en"); overview("zh-Hans") })
        let file = "/languages" + suffix
        try Data(contentsOf: URL(fileURLWithPath: directory + file))
            .write(to: URL(fileURLWithPath: "../docs/assets/en" + file))
    }
}
