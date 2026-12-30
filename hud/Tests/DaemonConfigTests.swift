import Foundation
import SwiftUI
import AppKit

@main
struct DaemonConfigTests {
    @MainActor
    static func providerLayout(_ store: DaemonConfigStore, check: (Bool, String) -> Void) {
        func fields(_ view: NSView) -> [NSTextField] {
            if let field = view as? NSTextField, field.stringValue == "7890" { return [field] }
            return view.subviews.flatMap(fields)
        }
        let channels = (0..<2).map { index in
            let periods = (0..<8).map { DaemonProviderMeta.Period(id: "p\(index * 8 + $0)", label: "P\($0)") }
            return DaemonProviderMeta.Channel(id: "c\(index)", name: "插件", periods: periods, icon: "")
        }
        let plugin = DaemonProviderMeta(id: "fixture", displayName: "样例", channelIDs: channels.map(\.id),
                                        defaultLane: "fast", defaultTimeout: 10, defaultRetries: 0,
                                        detected: true, channels: channels)
        var switchFailures: [String] = []
        for mode in [NSAppearance.Name.aqua, .darkAqua] {
            let model = DaemonSettingsModel(store: store, snapshotURL: nil)
            let view = DaemonSettingsView(model: model, onBack: {}, onLayoutChange: {})
                .padding(.horizontal, 12).padding(.vertical, 10).frame(width: 356)
                .background(Color(nsColor: .windowBackgroundColor))
                .environment(\.accessibilityEnabled, true)
            let host = NSHostingView(rootView: view)
            let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                                backing: .buffered, defer: false)
            panel.appearance = NSAppearance(named: mode)
            panel.contentView = host
            defer { panel.contentView = nil }
            func layout() {
                RunLoop.main.run(until: Date().addingTimeInterval(0.1))
                panel.setContentSize(host.fittingSize)
                host.layoutSubtreeIfNeeded()
                check(host.fittingSize.width <= 356.5 && host.fittingSize.height <= 640, "settings fit \(mode)")
            }
            layout()
            func nodes() -> [AnyObject] { (host.accessibilityChildren() ?? []).map { $0 as AnyObject } }
            func iconFrames() -> [CGRect] {
                let ax = nodes()
                return model.providers.compactMap { provider in
                    ax.first { $0.accessibilityLabel?() == "选择 \(provider.iconChannels[0]) 图标" }?.accessibilityFrame?()
                }
            }
            let icons = iconFrames()
            check(icons.count == 7 && fields(host).isEmpty, "seven collapsed providers")
            let left = icons[0].minX - panel.frame.minX
            var measured = Set<Int>()

            // Count contiguous strips, not individual Retina pixels. Only full-width rules qualify.
            func scan(ports: [NSTextField] = []) -> [CGFloat] {
                let bitmap = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
                host.cacheDisplay(in: host.bounds, to: bitmap)
                let scale = CGFloat(bitmap.pixelsWide) / host.bounds.width
                func intensity(_ x: CGFloat, _ y: Int) -> CGFloat {
                    bitmap.colorAt(x: Int(x * scale), y: y)!.usingColorSpace(.sRGB)!.greenComponent
                }
                for (index, port) in ports.enumerated() where port.visibleRect.contains(port.bounds) {
                    measured.insert(index)
                    let midY = port.convert(port.bounds, to: host).midY
                    let y = Int(midY * scale)
                    let background = intensity(left, y)
                    let start = stride(from: left, to: left + 40, by: 0.5).first { x in
                        (y-3...y+3).contains { abs(intensity(x, $0) - background) > 0.15 }
                    }
                    check(abs((start ?? 0) - left - 28) <= 1, "proxy label starts 28pt after icon: \(String(describing: start))")
                }
                let xs = stride(from: left + 3, through: left + 309, by: 17)
                var lines: [CGFloat] = []
                for y in 2..<bitmap.pixelsHigh-2 where xs.allSatisfy({ x in
                    let value = intensity(x, y)
                    return abs(value - intensity(x, y-2)) > 0.01 && abs(value - intensity(x, y+2)) > 0.01
                }) {
                    let position = panel.frame.maxY - (CGFloat(y) + 0.5) / scale
                    if let last = lines.last, last - position <= 1 { continue }
                    lines.append(position)
                }
                return lines
            }
            let collapsed = scan()
            check(collapsed.count == 7, "one separator per provider: \(collapsed)")
            for (index, icon) in icons.enumerated() {
                let header: CGFloat = model.providers[index].iconChannels.count == 1 ? 0 : 16
                check((1...7).contains(collapsed[index] - icon.maxY - header), "separator above each provider")
            }
            // Two dual-channel providers push the standard spacing past the unscrolled height.
            model.reload(registry: [plugin] + DaemonProviderMeta.builtInDefaults)
            layout()
            let compactIcons = iconFrames()
            check(compactIcons.count == 8 && fields(host).isEmpty, "eight collapsed providers without scrolling")
            let compact = scan()
            check(compact.count == 8, "compact header and seven provider boundaries: \(compact)")
            for (index, icon) in compactIcons.enumerated() {
                let header: CGFloat = model.providers[index].iconChannels.count == 1 ? 0 : 16
                let gap = compact[index] - icon.maxY - header
                check((0...2).contains(gap), "compact divider above provider \(index): \(gap)")
            }
            // The plugin is first. Each unchanged built-in block loses 2 × (3 - 0.5)pt of padding.
            for index in 1..<collapsed.count {
                let standardHeight = collapsed[index - 1] - collapsed[index]
                let compactHeight = compact[index] - compact[index + 1]
                check(abs(standardHeight - compactHeight - 5) <= 0.5, "compact padding for built-in \(index)")
            }

            model.reload(registry: DaemonProviderMeta.builtInDefaults)
            layout()
            let button = nodes().first { $0.accessibilityLabel?() == "本地代理" }
            check(button?.accessibilityPerformPress?() == true, "expand local proxies")
            layout()
            let ports = fields(host)
            check(ports.count == 7, "one editable proxy field per provider")
            // The disclosure button has the same label, but no value or adjacent port.
            guard let index = ports.firstIndex(where: { $0.visibleRect.contains($0.bounds) }) else {
                check(false, "no visible proxy row")
                return
            }
            let port = ports[index], id = model.providers[index].id
            func proxySwitch() -> AnyObject? {
                let row = panel.convertToScreen(port.convert(port.bounds, to: nil))
                for x in stride(from: panel.frame.minX + left + 28, to: row.minX, by: 8) {
                    let point = NSPoint(x: x, y: row.midY)
                    guard let node = host.accessibilityHitTest(point) as AnyObject?,
                          let frame = node.accessibilityFrame?(),
                          abs(frame.midY - row.midY) <= 2, frame.maxX < row.minX else { continue }
                    let value: Any? = node.accessibilityValue?()
                    let role = node.accessibilityRole?()
                    if value != nil && (role == .button || role == .checkBox) { return node }
                }
                return nil
            }
            for on in [false, true] {
                if on {
                    if proxySwitch()?.accessibilityPerformPress?() != true {
                        switchFailures.append("press proxy switch \(mode) returned no success")
                    }
                    RunLoop.main.run(until: Date().addingTimeInterval(0.25))
                    host.layoutSubtreeIfNeeded()
                }
                check(!panel.isKeyWindow && model.proxyEnabled[id] == on, "non-key proxy binding \(mode) \(on)")
                guard let node = proxySwitch(), let frame = node.accessibilityFrame?() else {
                    check(false, "missing proxy switch next to \(id) port")
                    return
                }
                let image = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
                host.cacheDisplay(in: host.bounds, to: image)
                let rect = host.convert(panel.convertFromScreen(frame), from: nil)
                let scale = CGFloat(image.pixelsWide) / host.bounds.width
                // Sample the exposed track, opposite the thumb, in the flipped hosting view.
                let trackWidth = node.accessibilityLabel?() == "本地代理" ? 28 : rect.width
                let color = image.colorAt(x: Int((rect.maxX - (on ? trackWidth - 8 : 8)) * scale),
                                          y: Int(rect.midY * scale))!.usingColorSpace(.sRGB)!
                let value: Any? = node.accessibilityValue?()
                let tinted = color.blueComponent > color.redComponent + 0.25 && color.saturationComponent > 0.55
                if !(on ? tinted : color.saturationComponent < 0.10) || node.accessibilityLabel?() != "本地代理" ||
                    value as? String != (on ? "已开启" : "已关闭") {
                    switchFailures.append("proxy \(mode) on=\(on) sRGB=\(color) AX=\(String(describing: value))")
                }
            }
            model.loadError = "fixture"
            layout()
            check(proxySwitch()?.isAccessibilityEnabled?() == false, "proxy disabled on load error")
            _ = proxySwitch()?.accessibilityPerformPress?()
            layout()
            check(model.proxyEnabled[id] == true, "disabled proxy ignores presses")
            model.loadError = nil
            layout()
            var separated = Set<Int>()
            for end in [false, true] {
                if end, let last = ports.last {
                    last.scrollToVisible(last.bounds)
                    layout()
                }
                let lines = scan(ports: ports)
                for line in lines {
                    // Dual-channel Antigravity has an extra title and icon row above its port.
                    let index = ports.indices.first { i in
                        let extra: CGFloat = model.providers[i].iconChannels.count == 1 ? 0 : 42
                        let center = panel.frame.minY + ports[i].convert(ports[i].bounds, to: nil).midY
                        return (39...45).contains(line - center - extra)
                    }
                    check(index != nil, "expanded divider belongs above a provider")
                    if let index { separated.insert(index) }
                }
            }
            check(separated.count == 7, "header and channel boundaries through scroll: \(separated)")
            check(measured.count == 7, "proxy alignment measured for all providers through scroll")
        }
        check(switchFailures.isEmpty, switchFailures.joined(separator: "\n"))
    }

    static func main() {
        var passed = 0
        func check(_ ok: Bool, _ name: String) {
            guard ok else {
                print("FAIL  \(name)")
                exit(1)
            }
            passed += 1
        }

        let root = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("daemon-config-tests-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        func store(_ name: String) -> DaemonConfigStore {
            DaemonConfigStore(fileURL: root.appendingPathComponent("\(name)/\(DaemonConfigStore.fileName)"))
        }

        func mode(_ url: URL) -> Int {
            let attrs = try? FileManager.default.attributesOfItem(atPath: url.path)
            return (attrs?[.posixPermissions] as? NSNumber)?.intValue ?? -1
        }

        func document(_ target: DaemonConfigStore) -> [String: Any] {
            guard let data = try? Data(contentsOf: target.fileURL),
                  let object = try? JSONSerialization.jsonObject(with: data),
                  let dict = object as? [String: Any] else { return [:] }
            return dict
        }

        func write(_ text: String, to target: DaemonConfigStore) {
            try? FileManager.default.createDirectory(
                at: target.fileURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? Data(text.utf8).write(to: target.fileURL)
        }

        func number(_ raw: Any?) -> Double? {
            (raw as? NSNumber)?.doubleValue
        }

        // 1. Default constants match the Python daemon
        let defaults = DaemonSettings.defaults
        check(defaults.pollingLanes[0].intervalSec == 300, "default fast interval")
        check(defaults.pollingLanes[1].intervalSec == 600, "default slow interval")
        check(defaults.timeouts["codex"] == 30, "default codex timeout")
        check(defaults.timeouts["antigravity"] == 75, "default antigravity timeout")
        check(defaults.timeouts["alibabatokenplan"] == 30, "default bailian timeout")
        check(defaults.retries["antigravity"] == 1, "default antigravity retries")
        check(defaults.retries["codex"] == 1, "default codex retries")
        check(defaults.providerLanes["antigravity"] == "slow", "default antigravity lane slow")
        check(defaults.providerLanes["codex"] == "fast", "default codex lane fast")
        check(DaemonProviderMeta.builtInDefaults.count == 7, "seven built-in providers")
        check(DaemonProvider.canonical("agy") == "antigravity", "agy alias")
        check(DaemonProvider.canonical("bailian") == "alibabatokenplan", "bailian alias")
        check(DaemonProvider.canonical("codebuddy") == "workbuddy", "codebuddy alias")
        check(DaemonProvider.canonical("kimi-code") == "kimi", "kimi-code alias")
        check(DaemonProvider.canonical("cursor") == "cursor", "valid dynamic plugin id accepted")
        check(DaemonProvider.canonical("bad id!") == nil, "invalid provider id rejected")
        check(DaemonProvider.canonical("") == nil, "empty provider id rejected")

        // 2. Missing file loads defaults without creating anything
        let missing = store("missing")
        check((try? missing.load()) == defaults, "missing file loads defaults")
        check(!FileManager.default.fileExists(atPath: missing.fileURL.path), "missing file not created")

        // 3. Save writes a private file plus the shared lock
        var custom = defaults
        custom.pollingLanes[0].intervalSec = 240
        custom.pollingLanes[1].intervalSec = 900
        custom.timeouts["antigravity"] = 50
        custom.retries["kimi"] = 2
        custom.providerLanes["alibabatokenplan"] = "slow"
        let saved = store("saved")
        check((try? saved.save(custom)) == custom, "save returns validated settings")
        check(FileManager.default.fileExists(atPath: saved.fileURL.path), "config file written")
        check(FileManager.default.fileExists(atPath: saved.lockURL.path), "lock file written")
        check(mode(saved.fileURL) == 0o600, "config file is 0600")
        check(mode(saved.fileURL.deletingLastPathComponent()) == 0o700, "config dir is 0700")
        check((try? saved.load()) == custom, "round trip")

        let savedDoc = document(saved)
        check(number(savedDoc["version"]) == 1, "version written")
        check(number(savedDoc["fast_interval_sec"]) == 240, "fast interval written")
        check((savedDoc["provider_lanes"] as? [String: Any])?["alibabatokenplan"] as? String == "slow",
              "provider lane written")

        // 4. Range & lane constraints are enforced on save
        func rejects(_ mutate: (inout DaemonSettings) -> Void, _ name: String) {
            var invalid = defaults
            mutate(&invalid)
            let target = store("invalid-\(name)")
            var threw = false
            do { _ = try target.save(invalid) } catch { threw = true }
            check(threw, "rejects \(name)")
            check(!FileManager.default.fileExists(atPath: target.fileURL.path), "no file written for \(name)")
        }
        rejects({ $0.pollingLanes[0].intervalSec = 59 }, "fast too small")
        rejects({ $0.pollingLanes[0].intervalSec = 7201 }, "fast too large")
        rejects({ $0.pollingLanes[1].intervalSec = 59 }, "slow too small")
        rejects({ $0.pollingLanes[1].intervalSec = 7201 }, "slow too large")
        rejects({ $0.timeouts["codex"] = 4 }, "timeout too small")
        rejects({ $0.timeouts["codex"] = 181 }, "timeout too large")
        rejects({ $0.retries["codex"] = -1 }, "retry negative")
        rejects({ $0.retries["codex"] = 4 }, "retry too large")
        rejects({ $0.providerLanes["codex"] = "turbo" }, "invalid lane")

        var edge = defaults
        edge.pollingLanes[0].intervalSec = 60
        edge.pollingLanes[1].intervalSec = 7200
        edge.timeouts["codex"] = 5
        edge.timeouts["kimi"] = 180
        edge.retries["codex"] = 3
        edge.providerLanes["codex"] = "slow"
        check((try? edge.validated()) == edge, "boundary values accepted")

        // 5. Stored out-of-range values fall back to defaults on read
        let wild = store("wild")
        write("""
        {"version":1,"fast_interval_sec":5,"slow_interval_sec":"soon",
         "provider_timeouts":{"codex":9999,"agy":60},"provider_retries":{"codex":99,"kimi":2},
         "provider_lanes":{"codex":"invalid","agy":"fast","bailian":"slow"}}
        """, to: wild)
        let wildSettings = try? wild.load()
        check(wildSettings?.pollingLanes[0].intervalSec == 300, "out-of-range fast falls back")
        check(wildSettings?.pollingLanes[1].intervalSec == 600, "non-numeric slow falls back")
        check(wildSettings?.timeouts["codex"] == 30, "out-of-range timeout falls back")
        check(wildSettings?.timeouts["antigravity"] == 60, "alias timeout honoured")
        check(wildSettings?.retries["codex"] == 1, "out-of-range retry falls back")
        check(wildSettings?.retries["kimi"] == 2, "valid retry honoured")
        check(wildSettings?.providerLanes["codex"] == "fast", "invalid lane falls back")
        check(wildSettings?.providerLanes["antigravity"] == "fast", "alias lane honoured")
        check(wildSettings?.providerLanes["alibabatokenplan"] == "slow", "bailian alias lane honoured")

        // 6. Unknown keys and future plugins survive save and reset without truncation
        let unknown = store("unknown")
        write("""
        {"version":1,"future_flag":{"keep":true},
         "provider_timeouts":{"codex":20,"future-provider":12},
         "provider_retries":{"codex":2,"future-provider":1},
         "provider_lanes":{"codex":"slow","future-provider":"slow"}}
        """, to: unknown)
        var updated = try? unknown.load()
        check(updated?.timeouts["future-provider"] == 12, "future plugin timeout loaded")
        check(updated?.providerLanes["future-provider"] == "slow", "future plugin lane loaded")
        updated?.pollingLanes[0].intervalSec = 180
        _ = try? unknown.save(updated ?? defaults)
        var unknownDoc = document(unknown)
        check(unknownDoc["future_flag"] != nil, "unknown top-level key preserved")
        check((unknownDoc["provider_timeouts"] as? [String: Any])?["future-provider"] != nil,
              "unknown provider timeout preserved")
        check((unknownDoc["provider_retries"] as? [String: Any])?["future-provider"] != nil,
              "unknown provider retry preserved")
        check((unknownDoc["provider_lanes"] as? [String: Any])?["future-provider"] as? String == "slow",
              "unknown provider lane preserved")
        check(number(unknownDoc["fast_interval_sec"]) == 180, "known key updated")
        check(number((unknownDoc["provider_timeouts"] as? [String: Any])?["codex"]) == 20,
              "existing canonical timeout kept")

        _ = try? unknown.reset()
        unknownDoc = document(unknown)
        check(unknownDoc["future_flag"] != nil, "reset keeps unknown keys")
        check(number(unknownDoc["fast_interval_sec"]) == 300, "reset restores fast interval")
        check(number((unknownDoc["provider_timeouts"] as? [String: Any])?["codex"]) == 30,
              "reset restores codex timeout")
        check((unknownDoc["provider_lanes"] as? [String: Any])?["codex"] as? String == "fast",
              "reset restores codex lane")
        check((unknownDoc["provider_lanes"] as? [String: Any])?["antigravity"] as? String == "slow",
              "reset restores antigravity lane")
        check((unknownDoc["provider_timeouts"] as? [String: Any])?["future-provider"] != nil,
              "reset preserves future plugin config")

        // 7. Corrupt files are never overwritten
        let corrupt = store("corrupt")
        write("{not json", to: corrupt)
        var loadThrew = false
        do { _ = try corrupt.load() } catch { loadThrew = true }
        check(loadThrew, "corrupt load throws")
        var saveThrew = false
        do { _ = try corrupt.save(defaults) } catch { saveThrew = true }
        check(saveThrew, "corrupt save throws")
        let corruptText = (try? Data(contentsOf: corrupt.fileURL)).flatMap { String(data: $0, encoding: .utf8) }
        check(corruptText == "{not json", "corrupt file untouched")

        let empty = store("empty")
        write("", to: empty)
        var emptyThrew = false
        do { _ = try empty.load() } catch { emptyThrew = true }
        check(emptyThrew, "empty file treated as corrupt")

        let unsafe = store("unsafe")
        for raw in [#"{"proxy":null}"#, #"{"proxy":[]}"#, #"{"proxy":1}"#, "[]",
                    "{}" + String(repeating: " ", count: 262143)] {
            write(raw, to: unsafe)
            check((try? unsafe.load()) == nil && (try? unsafe.save(defaults)) == nil &&
                  (try? unsafe.reset()) == nil, "W1 load/save/reset refused")
            check((try? Data(contentsOf: unsafe.fileURL)) == Data(raw.utf8), "W1 preserves original bytes")
        }
        let fm = FileManager.default
        for kind in ["link", "directory", "fifo"] {
            try! fm.removeItem(at: unsafe.fileURL)
            switch kind {
            case "link": try! fm.createSymbolicLink(at: unsafe.fileURL, withDestinationURL: saved.fileURL)
            case "directory": try! fm.createDirectory(at: unsafe.fileURL, withIntermediateDirectories: false)
            default: check(mkfifo(unsafe.fileURL.path, 0o600) == 0, "FIFO fixture")
            }
            let attributes = try! fm.attributesOfItem(atPath: unsafe.fileURL.path)
            check((try? unsafe.load()) == nil && (try? unsafe.save(defaults)) == nil &&
                  (try? unsafe.reset()) == nil, "W1 refuses \(kind)")
            let after = try! fm.attributesOfItem(atPath: unsafe.fileURL.path)
            check(after[.systemFileNumber] as? NSNumber == attributes[.systemFileNumber] as? NSNumber,
                  "W1 preserves \(kind)")
        }

        let proxyStore = store("proxy")
        func proxies() -> [String: Any] { document(proxyStore)["proxy"] as? [String: Any] ?? [:] }
        let proxyModel = DaemonSettingsModel(store: proxyStore, snapshotURL: nil)
        let good = #""antigravity":{"enabled":true,"port":7892,"future":1," AUTH ":1}"#
        let alias = #"" AGY ":{"enabled":true,"port":7892,"extra":2}"#
        for pair in [good + "," + alias, alias + "," + good] {
            write("""
            {"proxy":{\(pair),"claude-code":{"enabled":true}," HOST ":1,
              "offline":{"enabled":true,"port":65535,"ext":3,"url":1,"SOCKS":1}}}
            """, to: proxyStore)
            proxyModel.reload()
            proxyModel.setMinutes("fast", 6)
            check(proxyModel.save(), "valid aliases save")
            let proxy = proxies()
            let agy = proxy["antigravity"] as? NSDictionary
            check(proxy[" AGY "] == nil && proxy[" HOST "] == nil &&
                  agy?.isEqual(to: ["enabled": true, "port": 7892, "future": 1, "extra": 2]) == true,
                  "canonicalize, purge forbidden fields and retain extensions")
            check((proxy["claude-code"] as? NSDictionary)?.isEqual(to: ["enabled": true, "port": 7890]) == true,
                  "default enabled port")
            check((proxy["offline"] as? NSDictionary)?.isEqual(to: ["enabled": true, "port": 65535, "ext": 3]) == true,
                  "offline extensions preserved")
        }
        for key in [" Enabled ", "port", "providers", "reset_radar", "bad id", "_a", String(repeating: "a", count: 49)] {
            let raw = """
            {"proxy":{"\(key)":{},"codex":{"enabled":true,"port":1},"future":{"enabled":false,"ext":3},"broken":[]}}
            """
            write(raw, to: proxyStore)
            proxyModel.reload()
            check(proxyModel.loadError == nil && !proxyModel.save(), "W2 only reset can repair")
            check((try? Data(contentsOf: proxyStore.fileURL)) == Data(raw.utf8), "W2 preserves original")
            proxyModel.restoreDefaults()
            check(proxyModel.save(), "W2 reset available")
            let proxy = proxies()
            check(proxy.count == 8 && proxy["broken"] == nil && proxy[key] == nil &&
                  (proxy["future"] as? NSDictionary)?.isEqual(to: ["enabled": false, "ext": 3]) == true &&
                  (proxy["codex"] as? NSDictionary)?.isEqual(to: ["enabled": false, "port": 7890]) == true,
                  "reset keeps only healthy offline entries and registered defaults")
        }
        for bad in [#"{"enabled":true,"port":7893}"#, #"{"enabled":false,"port":7892}"#,
                    #"{"enabled":1}"#, "{}", "null", "[]"] {
            let other = #"" AGY-GEMINI ":"# + bad
            for pair in [good + "," + other, other + "," + good] {
                write(#"{"proxy":{\#(pair)}}"#, to: proxyStore)
                check((try? proxyStore.save(defaults)) == nil, "W3 refuses stale unrelated write")
                check((try? proxyStore.reset()) != nil && proxies()[" AGY-GEMINI "] == nil, "W3 reset folds aliases")
            }
        }
        for port in ["true", "7890.0", #""7890""#, "0", "65536", "null"] {
            for enabled in ["true", "false"] {
                write(#"{"proxy":{"codex":{"enabled":\#(enabled),"port":\#(port)}}}"#, to: proxyStore)
                check((try? proxyStore.save(defaults)) == nil, "W3 refuses invalid port \(port)")
            }
        }

        write("""
        {"proxy":{"codex":{"enabled":false,"port":"7890"},"agy":{"enabled":false,"port":1},
          "antigravity":{"enabled":false,"port":7892},"claude-code":{"enabled":true,"port":7893}}}
        """, to: proxyStore)
        var draft = try! proxyStore.load()
        check(draft.proxy["codex"] == ProviderProxySetting() &&
              draft.proxy["antigravity"] == ProviderProxySetting(enabled: false, port: 7892),
              "disabled invalid port fallback and canonical port priority")
        check((try? proxyStore.save(draft, confirmedProxyProviders: ["codex"])) == nil, "all W3 IDs required")
        check((try? proxyStore.save(draft, confirmedProxyProviders: ["codex", "antigravity"])) != nil,
              "explicit same-value confirmation repairs disabled proxies")
        check(proxies()["agy"] == nil && (proxies()["codex"] as? [String: Any])?["port"] as? Int == 7890,
              "same-value repair persisted")
        let before = try! proxyStore.load()
        write(#"{"proxy":{"kimi":{"enabled":true,"port":1}}}"#, to: proxyStore)
        draft = before
        draft.proxy["claude-code"] = ProviderProxySetting(enabled: true, port: 7894)
        let proxyMerged = try! proxyStore.save(draft, baseline: before, confirmedProxyProviders: ["claude-code"])
        check(proxyMerged.proxy["kimi"] == ProviderProxySetting(enabled: true, port: 1) &&
              proxyMerged.proxy["claude-code"] == ProviderProxySetting(enabled: true, port: 7894), "keep latest neighbor")
        for key in ["host", " URL ", "socks", "AUTH", "port", "bad id"] {
            check((try? proxyStore.save(defaults, confirmedProxyProviders: [key])) == nil, "invalid proxy target")
        }
        rejects({ $0.proxy["codex"] = ProviderProxySetting(enabled: false, port: 0) }, "zero proxy port")
        rejects({ $0.proxy["codex"] = ProviderProxySetting(enabled: true, port: 65536) }, "large proxy port")

        let http = "  HTTPEnable : 1\n HTTPProxy : localhost\n HTTPPort : 1\n"
        let https = "HTTPSEnable : 1\nHTTPSProxy : 127.0.0.1\nHTTPSPort : 65535"
        let parsePort = DaemonConfigStore.parseSystemProxyPort
        check(parsePort(http + https) == 65535, "prefer local HTTPS")
        check(parsePort(http + https.replacingOccurrences(of: "65535", with: "65536")) == 1, "HTTP fallback")
        for bad in ["0", "-1", "65536", "7890.0", "true", "７８９０", "+7890", "7890xyz"] {
            check(parsePort(https.replacingOccurrences(of: "65535", with: bad)) == nil, "invalid system port")
        }
        for bad in [http.replacingOccurrences(of: "localhost", with: "proxy.example"),
                    http.replacingOccurrences(of: "localhost", with: "::1"),
                    http.replacingOccurrences(of: "Enable : 1", with: "Enable : 0"),
                    http.replacingOccurrences(of: "HTTP", with: "SOCKS"),
                    "ProxyAutoConfigEnable : 1\nProxyAutoConfigURLString : http://localhost:7892"] {
            check(parsePort(bad) == nil, "reject remote, disabled, SOCKS or PAC")
        }
        write(#"{"proxy":{"codex":{"enabled":false,"port":"7890"}}}"#, to: proxyStore)
        proxyModel.reload()
        check(proxyModel.proxyWarning != nil && proxyModel.loadError == nil, "recoverable warning")
        proxyModel.setProxyPort("codex", to: "7890")
        check(proxyModel.save() && proxyModel.proxyWarning == nil, "same port confirmed in model")
        proxyModel.setProxyEnabled("claude-code", to: true)
        proxyModel.setProxyPort("claude-code", to: "7890.0")
        check(!proxyModel.save(), "no floating point draft")
        proxyModel.setProxyPort("claude-code", to: "7893")
        check(proxyModel.save(), "individual provider enabled")
        let savedProxyBytes = try! Data(contentsOf: proxyStore.fileURL)
        proxyModel.readSystemProxy { nil }
        check(proxyModel.proxyPorts["claude-code"] == "7893", "failed probe leaves draft unchanged")
        proxyModel.readSystemProxy { 7892 }
        check(proxyModel.proxyPorts["codex"] == "7892" && proxyModel.proxyPorts["claude-code"] == "7892" &&
              (try? Data(contentsOf: proxyStore.fileURL)) == savedProxyBytes, "system proxy only fills drafts")
        check(proxyModel.save(), "save detected ports")
        let detected = try! proxyStore.load()
        check(detected.proxy["codex"] == ProviderProxySetting(enabled: false, port: 7892) &&
              detected.proxy["claude-code"] == ProviderProxySetting(enabled: true, port: 7892),
              "fill keeps each independent switch")
        proxyModel.restoreDefaults()
        check((try? proxyStore.load()) == detected && proxyModel.save() &&
              (try? proxyStore.load())?.proxy == defaults.proxy, "reset proxies only on save")

        for needsRepair in [false, true] {
            let invalid = needsRepair ? #""port":1,"broken":[],"# : ""
            write("""
            {"proxy":{\(invalid)"codex":{"enabled":true,"port":7892},"kimi":{"enabled":true,"port":7893},
              "future":{"enabled":false,"ext":3}}}
            """, to: proxyStore)
            proxyModel.reload()
            check((proxyModel.proxyWarning != nil) == needsRepair, "reset fixture warning")
            proxyModel.setProxyPort("kimi", to: "8888")
            proxyModel.restoreDefaults()
            proxyModel.setProxyEnabled("codex", to: true)
            if needsRepair { proxyModel.setProxyPort("codex", to: "7892") }
            proxyModel.setMinutes("fast", 9)
            check(proxyModel.save(), "save explicit proxy edits after reset")
            let saved = proxies()
            let port = needsRepair ? 7892 : 7890
            check((saved["codex"] as? NSDictionary)?.isEqual(to: ["enabled": true, "port": port]) == true &&
                  proxyModel.proxyEnabled["codex"] == true && proxyModel.proxyPorts["codex"] == String(port),
                  "post-reset proxy edits persist on disk and in the HUD")
            check(defaults.proxy.keys.filter { $0 != "codex" }.allSatisfy {
                (saved[$0] as? NSDictionary)?.isEqual(to: ["enabled": false, "port": 7890]) == true
            }, "reset discards older edits and resets all other registered proxies")
            check(saved["port"] == nil && saved["broken"] == nil && proxyModel.proxyWarning == nil &&
                  (saved["future"] as? NSDictionary)?.isEqual(to: ["enabled": false, "ext": 3]) == true &&
                  number(document(proxyStore)["fast_interval_sec"]) == 540,
                  "post-reset edits keep W2/W3 cleanup, healthy offline entries and lane edits")
        }

        var resetDraft = defaults
        resetDraft.proxy["codex"] = ProviderProxySetting(port: 8900)
        resetDraft.proxy["kimi"] = ProviderProxySetting(enabled: true, port: 8888)
        let resetResult = try! proxyStore.save(resetDraft, reset: true, confirmedProxyProviders: ["codex"])
        check(resetResult.proxy["codex"] == ProviderProxySetting(port: 8900) &&
              resetResult.proxy["kimi"] == ProviderProxySetting(),
              "only confirmed edits override reset even with a full proxy draft")

        write("""
        {"proxy":{"antigravity":{"enabled":false},"agy":{"enabled":false,"port":8901},
          "agy-claude":{"enabled":false,"port":8900}}}
        """, to: proxyStore)
        let disabledAliases = try! proxyStore.load()
        check(disabledAliases.proxyWarning != nil &&
              disabledAliases.proxy["antigravity"] == ProviderProxySetting(enabled: false, port: 8900),
              "prefer smallest explicit alias port to implicit default")
        write(#"{"proxy":{" ANTIGRAVITY ":{"enabled":false,"port":8901},"agy":{"enabled":false,"port":1}}}"#,
              to: proxyStore)
        check((try? proxyStore.load())?.proxy["antigravity"] == ProviderProxySetting(enabled: false, port: 8901),
              "normalized canonical key before aliases")
        let fullFile = #"{"future":"\#(String(repeating: "x", count: 262144 - 13))"}"#
        write(fullFile, to: proxyStore)
        check(fullFile.utf8.count == 262144 && (try? proxyStore.load()) != nil, "exactly 256 KiB readable")
        check((try? proxyStore.save(defaults)) == nil &&
              (try? Data(contentsOf: proxyStore.fileURL)) == Data(fullFile.utf8), "never write unreadable file")

        let race = store("race")
        let deleting = DaemonSettingsModel(store: race, snapshotURL: nil)
        deleting.reload()
        deleting.addLane()
        check(deleting.save(), "third lane saved")
        let third = deleting.pollingLanes[2].id
        deleting.deleteLane("fast", reassignTo: "slow")
        let other = DaemonSettingsModel(store: race, snapshotURL: nil)
        other.reload()
        other.setLane("codex", to: third)
        other.setLane("antigravity", to: "fast")
        check(other.save() && deleting.save(), "merge concurrent assignments")
        check(deleting.lane(for: "codex") == third && deleting.lane(for: "antigravity") == "slow",
              "reassign only members still in deleted lane")

        let lanes = store("lanes")
        write("""
        {"polling_lanes":[{"id":"a","name":"甲","interval_sec":61.5},
          {"id":"b","name":"乙","interval_sec":7200},{"id":"c","name":"丙","interval_sec":119.5,"next":42}],
          "provider_lanes":{"offline":"a","codex":"b","agy":"b","antigravity":"a"},
          "provider_timeouts":{"antigravity":78,"agy":22,"offline":77}}
        """, to: lanes)
        let editor = DaemonSettingsModel(store: lanes, snapshotURL: nil)
        editor.reload()
        check(editor.lane(for: "antigravity") == "a" && editor.timeouts["antigravity"] == 78,
              "valid canonical provider wins")
        check(editor.lane(for: "kimi") == "a", "first lane when both defaults deleted")
        let concurrent = DaemonSettingsModel(store: lanes, snapshotURL: nil)
        concurrent.reload()
        editor.deleteLane("a", reassignTo: "b")
        editor.deleteLane("b", reassignTo: "c")
        editor.deleteLane("c", reassignTo: nil)
        check(editor.save(), "chain deletes leave last lane")
        let merged = document(lanes)
        check((merged["provider_lanes"] as? [String:String])?["offline"] == "c", "offline chain")
        check((merged["provider_lanes"] as? [String:String])?["agy"] == nil, "alias removed")
        check(merged["fast_interval_sec"] == nil && merged["slow_interval_sec"] == nil, "no stale mirrors")
        let rows = merged["polling_lanes"] as? [[String:Any]]
        check(rows?.count == 1 && number(rows?.first?["next"]) == 42 &&
              number(rows?.first?["interval_sec"]) == 119.5, "surviving row lossless")
        concurrent.setLane("codex", to: "a")
        let original = try? Data(contentsOf: lanes.fileURL)
        check(!concurrent.save() && concurrent.lane(for: "codex") == "a", "deleted target conflict")
        check(original == (try? Data(contentsOf: lanes.fileURL)), "conflict does not write")
        concurrent.reload()
        concurrent.stepTimeout("codex", by: 5)
        check(concurrent.save(), "timeout edit")
        editor.beginRename("c")
        editor.renameText = "  "
        check(!editor.save() && editor.renameText == "  ", "invalid pending edit retained")
        editor.renameText = " 自定义 "
        check(editor.save() && editor.timeouts["codex"] == 35, "merge latest timeout")
        for _ in 1...19 { editor.addLane() }
        check(editor.save() && (try? lanes.load())?.pollingLanes.count == 20, "20 lanes round trip")
        check(editor.pollingLanes.first?.name == "自定义", "pending rename trimmed")
        concurrent.setMinutes("c", 8)
        check(!concurrent.save(), "lane collection conflict")
        editor.restoreDefaults()
        editor.setMinutes("fast", 120)
        check(editor.save(), "explicit reset then edit")
        let resetDoc = document(lanes)
        check(number(resetDoc["fast_interval_sec"]) == 7200 &&
              (resetDoc["provider_lanes"] as? [String:String])?["offline"] == "fast" &&
              number((resetDoc["provider_timeouts"] as? [String:Any])?["offline"]) == 77, "reset fallback")

        // 8. Parse provider_registry with a 7th dynamic plugin (cursor) & legacy fallback
        let snapWithCursor: [String: Any] = [
            "schema_version": 2,
            "generated_at": "2026-12-17T12:00:00Z",
            "auto_refresh": ["enabled": true, "screen_locked": false],
            "provider_registry": [
                [
                    "id": "codex", "display_name": "Codex", "channel_ids": ["codex"],
                    "default_lane": "fast", "default_timeout": 15, "default_retries": 0, "detected": true
                ],
                [
                    "id": "antigravity", "display_name": "Antigravity", "channel_ids": ["agy-gemini", "agy-claude"],
                    "default_lane": "slow", "default_timeout": 45, "default_retries": 1, "detected": true
                ],
                [
                    "id": "cursor", "display_name": "Cursor", "channel_ids": ["cursor"],
                    "default_lane": "fast", "default_timeout": 22, "default_retries": 2, "detected": true
                ],
            ],
            "channels": [],
        ]
        let parsedSnap = QuotaSnapshotV2Parser.parse(snapWithCursor)
        check(parsedSnap.providerRegistry.count == 3, "parsed 3 registry entries")
        check(parsedSnap.providerRegistry.last?.id == "cursor", "7th dynamic cursor parsed")
        check(parsedSnap.providerRegistry.last?.defaultTimeout == 22, "cursor default timeout parsed")
        check(parsedSnap.providerRegistry.last?.defaultRetries == 2, "cursor default retries parsed")

        let legacySnap = QuotaSnapshotV2Parser.parse([
            "schema_version": 2,
            "generated_at": "2026-12-17T12:00:00Z",
            "channels": [],
        ])
        check(legacySnap.providerRegistry.isEmpty, "legacy snapshot yields empty registry")

        // 9. Model: dynamic registry, minute stepping, lane assignment, counts & 356pt view layout
        let modelDir = root.appendingPathComponent("model")
        try? FileManager.default.createDirectory(at: modelDir, withIntermediateDirectories: true)
        let modelSnapURL = modelDir.appendingPathComponent("quota-snapshot.json")
        if let snapData = try? JSONSerialization.data(withJSONObject: snapWithCursor) {
            try? snapData.write(to: modelSnapURL)
        }
        let modelStore = DaemonConfigStore(fileURL: modelDir.appendingPathComponent(DaemonConfigStore.fileName))
        let model = DaemonSettingsModel(store: modelStore, snapshotURL: modelSnapURL)
        model.reload()
        check(model.loadError == nil, "model loads clean config")
        check(model.providers.map(\.id) == ["codex", "antigravity", "cursor"], "model uses snapshot provider_registry")
        check(model.timeouts["cursor"] == 22, "model adopts dynamic cursor default timeout")
        check(model.retries["cursor"] == 2, "model adopts dynamic cursor default retries")
        check(model.count("slow") == 1, "one slow provider")
        model.setLane("cursor", to: "slow")
        check(model.lane(for: "cursor") == "slow" && model.count("slow") == 2, "cursor assigned")
        model.setMinutes("fast", -10)
        check(model.pollingLanes[0].minutes == 1, "fast minutes clamp at 1")
        model.setMinutes("fast", 500)
        check(model.pollingLanes[0].minutes == 120, "fast minutes clamp at 120")
        model.setMinutes("slow", 500)
        check(model.pollingLanes[1].minutes == 120, "slow minutes clamp at 120")
        model.stepTimeout("antigravity", by: -500)
        check(model.timeouts["antigravity"] == 5, "timeout clamps at 5s")
        model.stepTimeout("antigravity", by: 500)
        check(model.timeouts["antigravity"] == 180, "timeout clamps at 180s")
        model.stepRetries("cursor", by: 5)
        check(model.retries["cursor"] == 3, "retries clamp at 3")
        model.setMinutes("fast", 4)
        model.setMinutes("slow", 20)
        check(model.save(), "model save succeeds")
        check(model.message == DaemonSettingsModel.savedHint, "save hint shown")
        let modelSettings = try? modelStore.load(registry: model.providers)
        check(modelSettings?.pollingLanes[0].intervalSec == 240, "model saved fast interval")
        check(modelSettings?.pollingLanes[1].intervalSec == 1200, "model saved slow interval")
        check(modelSettings?.retries["cursor"] == 3, "model saved cursor retries")
        check(modelSettings?.providerLanes["cursor"] == "slow", "model saved cursor lane")

        // Verify 356pt SwiftUI layout fits cleanly without horizontal overflow
        let view = DaemonSettingsView(model: model, onBack: {}, onLayoutChange: {})
            .padding(EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
            .frame(width: 356)
        let host = NSHostingView(rootView: view)
        host.frame = NSRect(x: 0, y: 0, width: 356, height: 600)
        host.layoutSubtreeIfNeeded()
        check(host.fittingSize.width <= 356.5, "DaemonSettingsView fits within 356pt width")
        check(host.fittingSize.height > 200, "DaemonSettingsView renders non-zero height")
        providerLayout(store("layout"), check: check)

        model.restoreDefaults()
        check(model.pollingLanes == DaemonSettings.initialLanes, "restore defaults resets form")
        check(model.retries["cursor"] == 2, "restore defaults restores cursor default retries")
        check(model.lane(for: "cursor") == "fast", "restore defaults restores cursor default lane")
        check((try? modelStore.load(registry: model.providers))?.providerLanes["cursor"] == "slow",
              "restore defaults does not write until save")

        let corruptModel = DaemonSettingsModel(store: corrupt, snapshotURL: nil)
        corruptModel.reload()
        check(corruptModel.loadError != nil, "model surfaces corrupt error")
        check(corruptModel.save() == false, "model refuses to save over corrupt file")

        do {
            let catalog = LocaleCatalog()
            defer { L10n.install(catalog.snapshot(for: "zh-Hans")) }
            let reference = store("zh")
            var expected = DaemonSettings.defaults
            expected.pollingLanes[0].intervalSec = 420
            check((try? reference.save(expected)) == expected, "Chinese reference config")
            L10n.install(catalog.snapshot(for: "en"))
            let english = store("en")
            let settings = DaemonSettingsModel(store: english, snapshotURL: nil)
            settings.reload()
            settings.beginRename("fast")
            settings.setMinutes("fast", 7)
            check(settings.save(), "save with untouched default name in English")
            let config = document(english)
            let rows = config["polling_lanes"] as? [[String: Any]]
            check(rows?.compactMap { $0["name"] as? String } == ["快通道", "慢通道"] &&
                  rows?.compactMap { $0["id"] as? String } == ["fast", "slow"] &&
                  (config as NSDictionary).isEqual(to: document(reference)), "same persisted names, IDs and config in both languages")
            check(settings.menuTitle(settings.pollingLanes[0]) == "Fast · 7 min", "only the lane display is translated")
            settings.beginRename("fast")
            settings.renameText = "工具箱"
            check(settings.save() && settings.menuTitle(settings.pollingLanes[0]) == "工具箱 · 7 min",
                  "custom names are not translation keys")
        }

        print("DaemonConfigTests passed: \(passed)")
        exit(0)
    }
}
