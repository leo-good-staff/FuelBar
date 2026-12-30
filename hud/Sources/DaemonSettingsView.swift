import SwiftUI
import AppKit
import UniformTypeIdentifiers

final class DaemonSettingsModel: ObservableObject {
    static var savedHint: String { L10n.tr("已保存 · 守护进程自动热生效（无需重启）") }

    @Published var providers: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults
    @Published var pollingLanes = DaemonSettings.initialLanes
    @Published var renaming: String?
    @Published var renameText = ""
    @Published var deleting: String?
    @Published var destination: String?
    private var baseline = DaemonSettings.defaults
    private var reassignments: [String:String] = [:]
    private var isResetDraft = false
    private var confirmedProxyProviders: Set<String> = []
    @Published private(set) var proxyEnabled: [String: Bool] = [:]
    @Published private(set) var proxyPorts: [String: String] = [:]
    @Published private(set) var proxyWarning: String?
    @Published var timeouts: [String: Double] = DaemonSettings.defaultTimeouts
    @Published var retries: [String: Int] = DaemonSettings.defaultRetries
    @Published var providerLanes: [String: String] = DaemonSettings.defaultLanes
    @Published var message: String?
    @Published var loadError: String?

    let store: DaemonConfigStore
    let snapshotURL: URL?
    private var injectedRegistry: [DaemonProviderMeta]?

    init(
        store: DaemonConfigStore = DaemonConfigStore(),
        snapshotURL: URL? = DaemonConfigStore.defaultSnapshotURL
    ) {
        self.store = store
        self.snapshotURL = snapshotURL
    }

    func reload(registry: [DaemonProviderMeta]? = nil) {
        let baseRegistry: [DaemonProviderMeta]
        if let registry, !registry.isEmpty {
            injectedRegistry = registry
            baseRegistry = registry
        } else if let diskRegistry = DaemonConfigStore.readRegistry(from: snapshotURL) {
            baseRegistry = diskRegistry
        } else if let injectedRegistry, !injectedRegistry.isEmpty {
            baseRegistry = injectedRegistry
        } else {
            baseRegistry = DaemonProviderMeta.builtInDefaults
        }

        do {
            let loaded = try store.load(registry: baseRegistry)
            providers = baseRegistry
            apply(loaded)
            loadError = nil
        } catch {
            providers = baseRegistry
            apply(.defaults(for: baseRegistry))
            loadError = (error as? LocalizedError)?.errorDescription ?? L10n.tr("无法读取采集配置文件。")
        }
    }

    private func apply(_ settings: DaemonSettings, reset: Bool = false) {
        if !reset { baseline = settings }
        isResetDraft = reset
        reassignments.removeAll()
        renaming = nil
        deleting = nil
        destination = nil
        message = nil
        pollingLanes = settings.pollingLanes
        timeouts = settings.timeouts
        retries = settings.retries
        providerLanes = settings.providerLanes
        confirmedProxyProviders.removeAll()
        proxyEnabled = settings.proxy.mapValues(\.enabled)
        proxyPorts = settings.proxy.mapValues { String($0.port) }
        proxyWarning = settings.proxyWarning
    }

    func setProxyPort(_ id: String, to text: String) {
        proxyPorts[id] = text
        confirmedProxyProviders.insert(id)
        message = nil
    }

    func setProxyEnabled(_ id: String, to enabled: Bool) {
        proxyEnabled[id] = enabled
        confirmedProxyProviders.insert(id)
        message = nil
    }

    func readSystemProxy(_ detect: () -> Int?) {
        guard let port = detect() else {
            message = L10n.tr("未找到可用的本地系统代理")
            return
        }
        for provider in providers { setProxyPort(provider.id, to: String(port)) }
        message = L10n.tr("已填入各渠道端口，开关不变，保存后生效")
    }

    func lane(for providerID: String) -> String {
        providerLanes[providerID] ?? pollingLanes[0].id
    }

    func count(_ id: String) -> Int {
        providerLanes.values.filter { $0 == id }.count
    }

    func menuTitle(_ lane: PollingLane) -> String {
        let duplicate = pollingLanes.contains {
            $0.id != lane.id && $0.name == lane.name && $0.minutes == lane.minutes
        }
        return L10n.fmt("{0} · {1}分钟", lane.displayName, String(lane.minutes)) + (duplicate ? " · \(lane.id)" : "")
    }

    func setMinutes(_ id: String, _ minutes: Int) {
        guard let index = pollingLanes.firstIndex(where: { $0.id == id }) else { return }
        pollingLanes[index].intervalSec = Double(min(120, max(1, minutes))) * 60
        message = nil
    }

    func addLane() {
        guard commitRename() else { return }
        var id: String
        repeat { id = "lane-" + UUID().uuidString.prefix(8).lowercased() }
        while pollingLanes.contains(where: { $0.id == id }) || reassignments[id] != nil
        pollingLanes.append(PollingLane(id: id, name: "通道 \(pollingLanes.count + 1)", intervalSec: 300))
        beginRename(id)
    }

    func beginRename(_ id: String) {
        guard commitRename(), let row = pollingLanes.first(where: { $0.id == id }) else { return }
        deleting = nil
        renameText = row.name
        renaming = id
        message = nil
    }

    @discardableResult
    func commitRename() -> Bool {
        guard let id = renaming, let index = pollingLanes.firstIndex(where: { $0.id == id }) else { return true }
        let name = renameText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard PollingLane.validName(name) else {
            message = L10n.tr("通道名须为 1–24 个可打印字符。")
            return false
        }
        pollingLanes[index].name = name
        renaming = nil
        message = nil
        return true
    }

    func requestDeletion(_ id: String) {
        guard pollingLanes.count > 1, commitRename() else { return }
        if count(id) == 0 && !reassignments.values.contains(id) {
            deleteLane(id, reassignTo: nil)
        } else {
            destination = nil
            deleting = id
        }
    }

    func deleteLane(_ id: String, reassignTo target: String?) {
        guard pollingLanes.count > 1, pollingLanes.contains(where: { $0.id == id }) else { return }
        if let target, target != id, pollingLanes.contains(where: { $0.id == target }) {
            reassignments = reassignments.mapValues { $0 == id ? target : $0 }
            reassignments[id] = target
            providerLanes = providerLanes.mapValues { $0 == id ? target : $0 }
        } else if count(id) != 0 || reassignments.values.contains(id) { return }
        pollingLanes.removeAll { $0.id == id }
        deleting = nil
        message = nil
    }

    func stepTimeout(_ providerID: String, by delta: Double) {
        var copy = timeouts
        let fallback = providers.first(where: { $0.id == providerID })?.defaultTimeout
            ?? DaemonSettings.defaultTimeouts[providerID]
            ?? 15
        let current = copy[providerID] ?? fallback
        let next = min(max(current + delta, DaemonSettings.timeoutRange.lowerBound),
                       DaemonSettings.timeoutRange.upperBound)
        copy[providerID] = next
        timeouts = copy
        message = nil
    }

    func stepRetries(_ providerID: String, by delta: Int) {
        var copy = retries
        let fallback = providers.first(where: { $0.id == providerID })?.defaultRetries
            ?? DaemonSettings.defaultRetries[providerID]
            ?? 0
        let current = copy[providerID] ?? fallback
        let next = min(max(current + delta, DaemonSettings.retryRange.lowerBound),
                       DaemonSettings.retryRange.upperBound)
        copy[providerID] = next
        retries = copy
        message = nil
    }

    func setLane(_ providerID: String, to newLane: String) {
        providerLanes[providerID] = newLane
        message = nil
    }

    @discardableResult
    func save() -> Bool {
        if loadError != nil {
            message = L10n.tr("配置文件格式损坏，请先修复后再保存。")
            return false
        }
        do {
            guard commitRename() else { return false }
            var draft = DaemonSettings(pollingLanes: pollingLanes, timeouts: timeouts,
                                       retries: retries, providerLanes: providerLanes)
            for id in confirmedProxyProviders {
                guard let port = ProviderProxySetting.parsePort(proxyPorts[id] ?? ""),
                      let enabled = proxyEnabled[id] else {
                    message = L10n.tr("请检查代理开关和端口（1–65535）")
                    return false
                }
                draft.proxy[id] = ProviderProxySetting(enabled: enabled, port: port)
            }
            apply(try store.save(draft, registry: providers, baseline: baseline,
                                 reassignments: reassignments, reset: isResetDraft,
                                 confirmedProxyProviders: confirmedProxyProviders))
            loadError = nil
            message = Self.savedHint
            return true
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? L10n.tr("保存失败。")
            return false
        }
    }

    func restoreDefaults() {
        guard loadError == nil else { return }
        apply(DaemonSettings.defaults(for: providers), reset: true)
        message = L10n.tr("已恢复默认值，点击「保存采集设置」生效")
    }

    func openConfigFile() {
        do {
            if !FileManager.default.fileExists(atPath: store.fileURL.path) {
                try store.save(DaemonSettings.defaults(for: providers), registry: providers)
            }
            if !NSWorkspace.shared.open(store.fileURL) {
                throw CocoaError(.fileReadUnknown, userInfo: [NSURLErrorKey: store.fileURL])
            }
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? L10n.tr("无法打开配置文件。")
        }
    }
}

struct HUDSwitch: View {
    let title: String
    @Binding var isOn: Bool

    var body: some View {
        Toggle(title, isOn: $isOn)
            .toggleStyle(HUDSwitchToggleStyle())
            // macOS otherwise replaces the style's localized value with a numeric checkbox state.
            .accessibilityRepresentation {
                HUDSwitchToggleStyle.button(isOn: $isOn) { Text(title) }
            }
    }
}

// Native switches lose their tint when the HUD isn't the key window.
struct HUDSwitchToggleStyle: ToggleStyle {
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private static let active = PeriodColorStore.adaptive(light: 0x007AFF, dark: 0x0A84FF)

    fileprivate static func button(isOn: Binding<Bool>, @ViewBuilder label: () -> some View) -> some View {
        Button(action: { isOn.wrappedValue.toggle() }, label: label)
            .buttonStyle(.plain)
            .accessibilityValue(isOn.wrappedValue ? L10n.tr("已开启") : L10n.tr("已关闭"))
    }

    func makeBody(configuration: Configuration) -> some View {
        Self.button(isOn: configuration.$isOn) {
            HStack(spacing: 6) {
                configuration.label
                ZStack(alignment: configuration.isOn ? .trailing : .leading) {
                    if configuration.isOn {
                        Capsule().fill(Self.active)
                    } else {
                        Capsule().fill(Color(nsColor: .windowBackgroundColor))
                            .overlay(Capsule().fill(Color.primary.opacity(0.16)))
                            .overlay(Capsule().strokeBorder(Color.primary.opacity(0.10), lineWidth: 0.5))
                    }
                    Circle().fill(.white)
                        .overlay(Circle().strokeBorder(Color.black.opacity(0.12), lineWidth: 0.5))
                        .frame(width: 12, height: 12)
                        .shadow(color: .black.opacity(0.16), radius: 1, y: 0.5)
                        .padding(2)
                }
                .frame(width: 28, height: 16)
            }
            .contentShape(Rectangle())
        }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.14), value: configuration.isOn)
        .opacity(isEnabled ? 1 : 0.45)
    }
}

private enum SettingsLaneColors {
    static let fastText = PeriodColorStore.adaptive(light: 0x0F766E, dark: 0x2DD4BF)
    static let slowText = PeriodColorStore.adaptive(light: 0xB45309, dark: 0xFBBF24)
}

private extension PollingLane {
    var displayName: String {
        switch (id, name) {
        case ("fast", "快通道"): return L10n.tr("快通道")
        case ("slow", "慢通道"): return L10n.tr("慢通道")
        default:
            if id.hasPrefix("lane-"), name.hasPrefix("通道 "), let number = Int(name.dropFirst(3)),
               name == "通道 \(number)" {
                return L10n.fmt("通道 {0}", String(number))
            }
            return name
        }
    }
}

extension DaemonProviderMeta {
    fileprivate func settingsName(_ name: String) -> String {
        id == "alibabatokenplan" && name == "百炼" ? L10n.tr("百炼") : name
    }

    var iconChannels: [String] {
        var seen = Set<String>()
        return channelIDs.filter { !$0.isEmpty && seen.insert($0).inserted }
    }
}

enum CapsuleScale {
    static let defaultPct = 115
    static let minimum = 80
    static let maximum = 250
    static let step = 5

    static func clamped(_ pct: Int, maximum: Int) -> Int {
        min(max(minimum, pct), maximum)
    }
}

/// Native collection-settings page for the 356pt HUD card.
struct DaemonSettingsView: View {
    @ObservedObject var model: DaemonSettingsModel
    @ObservedObject var icons = ChannelIconStore()
    var periodColors = PeriodColorStore()
    var capsuleScalePct: Binding<Int> = .constant(CapsuleScale.defaultPct)
    var maxScalePct = CapsuleScale.maximum
    @State private var showPeriodChannels = false
    @State private var iconError: String?
    @State private var readingProxy = false
    @State private var showProxies = false
    let onBack: () -> Void
    let onLayoutChange: () -> Void
    var localeRevision: UInt64 = 0

    private var providerHeight: CGFloat {
        if showPeriodChannels { return 86 }
        if model.loadError != nil || model.proxyWarning != nil || model.message != nil { return 180 }
        // Reserve 8pt for the scale row after tightening section spacing.
        let editing = model.renaming != nil || model.deleting != nil
        let rows = model.pollingLanes.count > 3 ? 3 : model.pollingLanes.count + (editing ? 1 : 0)
        return 348 - 28 * CGFloat(max(0, rows - 2))
    }

    var body: some View {
        let _ = localeRevision
        VStack(alignment: .leading, spacing: 6) {
            header
            capsuleSize
            intervalSection
            ViewThatFits(in: .vertical) {
                providerSection().fixedSize(horizontal: false, vertical: true)
                // Keep plugin icon controls directly accessible before falling back to a scroll area.
                if !showProxies {
                    providerSection(collapsedPadding: 0.5).fixedSize(horizontal: false, vertical: true)
                }
                ScrollView { providerSection() }.frame(height: providerHeight)
            }
            .frame(maxHeight: providerHeight)
            PeriodColorSettings(providers: model.providers, icons: icons, colors: periodColors,
                                expanded: $showPeriodChannels, localeRevision: localeRevision)
            footer
        }
        .font(.system(size: 12))
        .controlSize(.small)
        .background {
            GeometryReader { proxy in
                Color.clear.onChange(of: proxy.size.height, initial: true) { _, _ in onLayoutChange() }
            }
        }
        .onAppear { model.reload() }
    }

    private var header: some View {
        HStack(spacing: 10) {
            Button(action: onBack) {
                Label(L10n.tr("返回"), systemImage: "chevron.left")
                    .foregroundStyle(.secondary)
                    .font(.system(size: 11))
            }
            Text(L10n.tr("采集设置")).font(.system(size: 13, weight: .semibold))
            Spacer()
            Button(L10n.tr("读取系统代理")) {
                showProxies = true
                readingProxy = true
                Task {
                    let port = await Task.detached { DaemonConfigStore.detectSystemProxyPort() }.value
                    model.readSystemProxy { port }
                    readingProxy = false
                }
            }
            .font(.system(size: 11))
            .foregroundStyle(Color.accentColor)
            .disabled(readingProxy || model.loadError != nil)
            Button {
                model.openConfigFile()
            } label: {
                Image(systemName: "doc.text")
                    .frame(width: 20, height: 20)
                    .contentShape(Rectangle())
            }
            .help(L10n.tr("打开 daemon-config.json"))
        }
        .buttonStyle(.plain)
    }

    private var capsuleSize: some View {
        let pct = CapsuleScale.clamped(capsuleScalePct.wrappedValue, maximum: maxScalePct)
        let step = CapsuleScale.step
        let slider = Binding<Double>(
            get: { Double(pct) },
            set: { capsuleScalePct.wrappedValue = Int($0.rounded()) }
        )
        return HStack(spacing: 6) {
            sectionTitle(L10n.tr("外部胶囊尺寸"))
            Button(L10n.tr("缩小外部胶囊"), systemImage: "minus") {
                capsuleScalePct.wrappedValue = max(CapsuleScale.minimum, pct - step)
            }
            .disabled(pct <= CapsuleScale.minimum)
            Slider(value: slider, in: Double(CapsuleScale.minimum)...Double(maxScalePct), step: Double(step))
                .accessibilityLabel(L10n.tr("外部胶囊尺寸"))
                .accessibilityValue("\(pct)%")
            Button(L10n.tr("放大外部胶囊"), systemImage: "plus") {
                capsuleScalePct.wrappedValue = min(maxScalePct, pct + step)
            }
            .disabled(pct >= maxScalePct)
            Text(verbatim: "\(pct)%").monospacedDigit().frame(width: 38, alignment: .trailing)
            Button(L10n.tr("重置")) { capsuleScalePct.wrappedValue = CapsuleScale.defaultPct }
                .accessibilityLabel(L10n.tr("重置外部胶囊尺寸"))
                .foregroundStyle(Color.accentColor)
        }
        .labelStyle(.iconOnly)
        .buttonStyle(.plain)
        .frame(height: 18)
    }

    private var intervalSection: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack {
                sectionTitle(L10n.tr("采集通道"))
                Spacer()
                Button(action: model.addLane) { Label(L10n.tr("新增通道"), systemImage: "plus") }
                    .buttonStyle(.plain).foregroundStyle(Color.accentColor)
            }
            Group {
                if model.pollingLanes.count > 3 {
                    ScrollViewReader { reader in
                        ScrollView { laneRows }
                            .frame(height: 84)
                            .onChange(of: model.renaming ?? model.deleting, initial: true) { _, id in
                                if let id { reader.scrollTo(id, anchor: .bottom) }
                            }
                    }
                } else { laneRows }
            }
            .padding(.horizontal, 10).padding(.vertical, 5)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12))
        }
    }

    private var laneRows: some View {
        VStack(spacing: 0) {
            ForEach(model.pollingLanes) { row in
                VStack(spacing: 0) {
                    HStack(spacing: 6) {
                        if model.renaming == row.id {
                            TextField(L10n.tr("通道名"), text: Binding(
                                get: { model.renameText == row.name ? row.displayName : model.renameText },
                                set: { model.renameText = $0 }
                            ))
                                .onSubmit { model.commitRename() }
                        } else {
                            Text(row.displayName).fontWeight(.medium).lineLimit(1).help(row.displayName)
                            Text(L10n.fmt("{0} 个", String(model.count(row.id)))).font(.caption).foregroundStyle(.secondary)
                            Spacer(minLength: 0)
                        }
                        stepper(L10n.fmt("{0} 分钟", String(row.minutes)),
                                minus: { model.setMinutes(row.id, row.minutes - 1) },
                                plus: { model.setMinutes(row.id, row.minutes + 1) })
                        Button {
                            if model.renaming == row.id { model.commitRename() }
                            else { model.beginRename(row.id) }
                        } label: {
                            Image(systemName: model.renaming == row.id ? "checkmark" : "pencil")
                                .frame(width: 20, height: 22).contentShape(Rectangle())
                        }.help(model.renaming == row.id ? L10n.tr("完成改名") : L10n.tr("改名与预设"))
                        Button { model.requestDeletion(row.id) } label: {
                            Image(systemName: "trash").frame(width: 20, height: 22).contentShape(Rectangle())
                        }.disabled(model.pollingLanes.count == 1).help(L10n.fmt("删除 {0}", row.displayName))
                    }.buttonStyle(.plain).frame(height: 28)
                    if model.renaming == row.id {
                        HStack(spacing: 4) {
                            ForEach([1, 5, 10, 20, 60], id: \.self) { n in
                                Button { model.setMinutes(row.id, n) } label: {
                                    Text("\(n)").frame(maxWidth: .infinity, minHeight: 19)
                                        .foregroundStyle(row.minutes == n ? Color.white : .primary)
                                        .background(row.minutes == n ? Color.accentColor : .primary.opacity(0.06),
                                                    in: RoundedRectangle(cornerRadius: 5))
                                }
                            }
                        }.buttonStyle(.plain).padding(.vertical, 3)
                    } else if model.deleting == row.id {
                        HStack(spacing: 5) {
                            Text(L10n.tr("改派至"))
                            Menu {
                                forEachLane(excluding: row.id) { model.destination = $0 }
                            } label: {
                                Text(model.pollingLanes.first { $0.id == model.destination }?.displayName ?? L10n.tr("选择通道"))
                                    .lineLimit(1)
                            }
                            Button(L10n.tr("取消")) { model.deleting = nil }
                            Button(L10n.tr("确认删除"), role: .destructive) {
                                model.deleteLane(row.id, reassignTo: model.destination)
                            }.disabled(model.destination == nil)
                        }.frame(height: 28)
                    }
                }.id(row.id)
            }
        }
    }

    private func forEachLane(excluding: String? = nil, select: @escaping (String) -> Void) -> some View {
        ForEach(model.pollingLanes.filter { $0.id != excluding }) { row in
            Button(model.menuTitle(row)) { select(row.id) }
        }
    }

    private func providerSection(collapsedPadding: CGFloat = 3) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                sectionTitle(L10n.tr("渠道设置"))
                Button {
                    showProxies.toggle()
                } label: {
                    Label(L10n.tr("本地代理"), systemImage: showProxies ? "chevron.up" : "chevron.down")
                        .font(.system(size: 11)).foregroundStyle(Color.accentColor)
                }
                .buttonStyle(.plain)
                Spacer()
                Text(L10n.tr("点图标更换 · 仅本机即时生效"))
                    .font(.system(size: 10)).foregroundStyle(.secondary)
            }
            if let iconError {
                Text(iconError).font(.system(size: 11)).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            VStack(spacing: 0) {
                HStack(spacing: 4) {
                    Text(L10n.tr("渠道"))
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 94, alignment: .leading)
                    Text(L10n.tr("超时"))
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 68)
                    Text(L10n.tr("重试"))
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 62)
                    Text(L10n.tr("通道"))
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .frame(width: 76)
                }
                .padding(.bottom, 4)
                ForEach(model.providers) { provider in
                    Divider().opacity(0.55)
                    VStack(alignment: .leading, spacing: 3) {
                        providerRow(provider)
                        if showProxies {
                            proxyRow(provider).padding(.leading, 28)
                        }
                    }
                    .padding(.vertical, showProxies ? 4 : collapsedPadding)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
    }

    private func proxyRow(_ provider: DaemonProviderMeta) -> some View {
        let id = provider.id
        let port = Binding(get: { model.proxyPorts[id] ?? "7890" },
                           set: { model.setProxyPort(id, to: $0) })
        return HStack(spacing: 6) {
            HUDSwitch(title: L10n.tr("本地代理"), isOn: Binding(
                get: { model.proxyEnabled[id] ?? false },
                set: { model.setProxyEnabled(id, to: $0) }
            ))
            Spacer()
            Text("127.0.0.1 :").foregroundStyle(.secondary)
            TextField("7890", text: port)
                .multilineTextAlignment(.trailing)
                .frame(width: 58)
                .onSubmit { model.setProxyPort(id, to: port.wrappedValue) }
        }
        .font(.system(size: 11).monospacedDigit())
        .disabled(model.loadError != nil)
    }

    private func providerRow(_ provider: DaemonProviderMeta) -> some View {
        let timeout = Int((model.timeouts[provider.id] ?? provider.defaultTimeout).rounded())
        let retry = model.retries[provider.id] ?? provider.defaultRetries
        let isSlow = model.lane(for: provider.id) == "slow"
        let channels = provider.iconChannels
        return HStack(spacing: 4) {
            VStack(alignment: .leading, spacing: 2) {
                if channels.count != 1 {
                    Text(provider.settingsName(provider.displayName)).font(.system(size: 11, weight: .medium)).lineLimit(1)
                }
                ForEach(channels, id: \.self) { id in
                    let info = provider.channels.first { $0.id == id }
                    iconControl(id, title: provider.settingsName(info?.name ?? (channels.count == 1 ? provider.displayName : id)),
                                icon: info?.icon)
                }
            }
            .frame(width: 94, alignment: .leading)
            stepper("\(timeout)s",
                    minus: { model.stepTimeout(provider.id, by: -5) },
                    plus: { model.stepTimeout(provider.id, by: 5) })
                .frame(width: 68)
            stepper(L10n.fmt("{0} 次", String(retry)),
                    minus: { model.stepRetries(provider.id, by: -1) },
                    plus: { model.stepRetries(provider.id, by: 1) })
                .frame(width: 62)
            laneCapsule(provider, isSlow: isSlow)
                .frame(width: 76)
        }
    }

    private func iconControl(_ id: String, title: String, icon: String?) -> some View {
        let customized = icons.image(for: id) != nil || icons.isDamaged(id)
        let action = customized ? L10n.tr("替换") : L10n.tr("选择")
        return HStack(spacing: 2) {
            Button {
                chooseIcon(id)
            } label: {
                HStack(spacing: 4) {
                    ChannelIcon(channelID: id, icons: icons, defaultIcon: icon, size: 16)
                        .frame(width: 24, height: 24)
                        .background(Color.primary.opacity(0.07), in: RoundedRectangle(cornerRadius: 6))
                    Text(title).font(.system(size: 11, weight: .medium)).lineLimit(1)
                        .minimumScaleFactor(0.85).truncationMode(.middle)
                }
                .contentShape(Rectangle())
            }
            .accessibilityLabel(L10n.fmt("{0} {1} 图标", action, id))
            .help(L10n.fmt("{0} {1} 图标…（PNG 或 JPEG）", action, id))
            if customized {
                Button {
                    do {
                        try icons.reset(id)
                        iconError = nil
                    } catch { iconError = L10n.tr("无法恢复默认图标，原图标已保留。") }
                } label: {
                    Image(systemName: "arrow.uturn.backward.circle")
                        .frame(width: 18, height: 22).contentShape(Rectangle())
                }
                .accessibilityLabel(L10n.fmt("恢复 {0} 默认图标", id))
                .help(L10n.fmt("恢复 {0} 默认图标", id))
            }
        }
        .buttonStyle(.plain)
    }

    private func chooseIcon(_ id: String) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg]
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.message = L10n.fmt("更换 {0} 图标 · 仅本机即时生效", id)
        panel.prompt = L10n.tr("使用图标")
        panel.level = .modalPanel
        let previous = NSWorkspace.shared.frontmostApplication
        NSApp.activate(ignoringOtherApps: true)
        defer {
            if previous?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                previous?.activate()
            }
        }
        let selection = panel.runModal() == .OK ? panel.url : nil
        do {
            try icons.replace(id, with: selection)
            iconError = nil
        } catch {
            iconError = L10n.tr("原图标已保留。请检查写入权限，选择本机 PNG 或 JPEG（≤5 MiB，长边 ≤4096 像素）。")
        }
    }

    private func laneCapsule(_ provider: DaemonProviderMeta, isSlow: Bool) -> some View {
        let current = model.pollingLanes.first { $0.id == model.lane(for: provider.id) }
        return Menu {
            forEachLane { model.setLane(provider.id, to: $0) }
        } label: {
            Text(current?.displayName ?? "").lineLimit(1)
        }
        .menuStyle(.borderlessButton)
        .font(.system(size: 10.5, weight: .semibold))
        .foregroundStyle(isSlow ? SettingsLaneColors.slowText : SettingsLaneColors.fastText)
        .padding(.horizontal, 4).frame(width: 76, height: 21)
        .background((isSlow ? Color.orange : Color.teal).opacity(0.15), in: Capsule())
        .overlay(Capsule().strokeBorder((isSlow ? Color.orange : Color.teal).opacity(0.35), lineWidth: 0.6))
        .help(current.map(model.menuTitle) ?? "")
    }

    private var footer: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let warning = model.loadError ?? model.proxyWarning {
                Text(warning)
                    .font(.system(size: 11))
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let message = model.message {
                Text(message)
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Button(L10n.tr("恢复采集默认值")) { model.restoreDefaults() }
                Spacer()
                Button(L10n.tr("保存采集设置")) { _ = model.save() }
                    .buttonStyle(.borderedProminent)
            }
            .disabled(model.loadError != nil)
        }
    }

    private func stepper(_ text: String, minus: @escaping () -> Void, plus: @escaping () -> Void) -> some View {
        HStack(spacing: 2) {
            Button(action: minus) {
                Image(systemName: "minus")
                    .font(.system(size: 9, weight: .semibold))
                    .frame(width: 16, height: 18)
                    .background(Color.primary.opacity(0.08), in: RoundedRectangle(cornerRadius: 5))
                    .contentShape(Rectangle())
            }
            Text(text)
                .font(.system(size: 11, weight: .medium))
                .lineLimit(1)
                .minimumScaleFactor(0.85).frame(minWidth: 24)
            Button(action: plus) {
                Image(systemName: "plus")
                    .font(.system(size: 9, weight: .semibold))
                    .frame(width: 16, height: 18)
                    .background(Color.primary.opacity(0.08), in: RoundedRectangle(cornerRadius: 5))
                    .contentShape(Rectangle())
            }
        }
        .buttonStyle(.plain)
    }

    private func sectionTitle(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(.secondary)
    }
}

struct PeriodColorSettings: View {
    @State private var overflows = false

    static func summary(_ providers: [Meta], _ colors: PeriodColorStore) -> String {
        var declared = Set<String>(), changed = Set<String>()
        for provider in providers {
            for id in provider.iconChannels {
                let periods = PeriodColorStore.declaredPeriods(for: id, in: provider)
                guard !periods.isEmpty else { continue }
                declared.insert(id)
                if periods.contains(where: { colors.overrides(id)[$0.id] != nil }) {
                    changed.insert(id)
                }
            }
        }
        return L10n.fmt("已改 {0}/{1}", String(changed.count), String(declared.count))
    }

    typealias Meta = DaemonProviderMeta
    let providers: [Meta]
    let icons: ChannelIconStore
    @ObservedObject var colors: PeriodColorStore
    @Binding var expanded: Bool
    var localeRevision: UInt64 = 0
    @State private var error: String?

    var body: some View {
        let periods = PeriodColorStore.declaredPeriods(in: providers)
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Text(L10n.tr("周期配色")).fontWeight(.semibold)
                preview(periods)
                Text(L10n.tr("仅本机即时生效")).font(.system(size: 10)).foregroundStyle(.secondary)
                Spacer()
                if colors.hasAnyCustomization || colors.isDamaged {
                    Button(L10n.tr("全部还原")) { save { try colors.resetAll() } }
                }
            }
            if colors.isDamaged {
                Text(L10n.tr("配色文件损坏，全部还原后可重新设置。")).foregroundStyle(.orange)
            }
            if let error { Text(error).foregroundStyle(.orange) }
            if periods.count > 4 {
                ScrollView { grid(periods) }.frame(height: 52)
            } else {
                grid(periods)
            }
            HStack {
                Button { expanded.toggle() } label: {
                    HStack(spacing: 5) {
                        Image(systemName: expanded ? "chevron.down" : "chevron.right").frame(width: 10)
                        Text(L10n.tr("按渠道单独覆盖"))
                        Text("· " + Self.summary(providers, colors)).foregroundStyle(.secondary)
                        Spacer()
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityLabel(L10n.tr("按渠道单独覆盖"))
                if expanded && overflows { Text(L10n.tr("可滚动")).foregroundStyle(.secondary) }
            }
            if expanded {
                ScrollView {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(providers) { provider in
                            ForEach(provider.iconChannels, id: \.self) { id in
                                channel(id, in: provider)
                            }
                        }
                    }
                    .background {
                        GeometryReader { proxy in
                            Color.clear.onChange(of: proxy.size.height, initial: true) { _, height in
                                overflows = height > 126
                            }
                        }
                    }
                }.frame(height: 126).scrollIndicators(overflows ? .visible : .hidden)
            }
        }
        .font(.system(size: 11))
    }

    @ViewBuilder private func channel(_ id: String, in provider: Meta) -> some View {
        let periods = PeriodColorStore.declaredPeriods(for: id, in: provider)
        let info = provider.channels.first { $0.id == id }
        if !periods.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    ChannelIcon(channelID: id, icons: icons, defaultIcon: info?.icon, size: 14)
                    Text(verbatim: provider.settingsName(info?.name ?? id)).fontWeight(.medium).lineLimit(1)
                    if info?.name != id {
                        Text(verbatim: id).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                    }
                    preview(periods, channel: id)
                    Spacer()
                    if !colors.overrides(id).isEmpty {
                        Button(L10n.tr("还原渠道")) { save { try colors.resetChannel(id) } }
                    }
                }
                grid(periods, channel: id)
            }
            .padding(5)
            .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
        }
    }

    private func preview(_ periods: [Meta.Period], channel: String? = nil) -> some View {
        ZStack {
            ForEach(Array(periods.prefix(3).enumerated()), id: \.element.id) { index, period in
                Circle().strokeBorder(colors.color(channelID: channel, periodID: period.id, label: period.label),
                                      lineWidth: 2).padding(CGFloat(index) * 3)
            }
        }.frame(width: 19, height: 19).accessibilityHidden(true)
    }

    private func grid(_ periods: [Meta.Period], channel: String? = nil) -> some View {
        Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 3) {
            ForEach(Array(stride(from: 0, to: periods.count, by: 4)), id: \.self) { start in
                GridRow {
                    ForEach(Array(periods.dropFirst(start).prefix(4)), id: \.id) { period in
                        cell(period, channel: channel)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .disabled(colors.isDamaged)
    }

    private func cell(_ period: Meta.Period, channel: String?) -> some View {
        let key = period.id
        let title = channel.map { "\($0) \(key)" } ?? L10n.fmt("全局 {0}", key)
        let tint = colors.color(channelID: channel, periodID: key, label: period.label)
        let hasOverride = channel.map { colors.overrides($0)[key] != nil }
            ?? (colors.customColor(channelID: nil, key: key) != nil)
        return HStack(spacing: 3) {
            PeriodWell(title: title, tint: tint) { rgb in
                save {
                    if let channel { try colors.setChannelColor(rgb, channelID: channel, periodID: key) }
                    else { try colors.setGlobalColor(rgb, periodID: key) }
                }
            }.frame(width: 21, height: 21)
            Text(verbatim: L10n.period(key: key, label: period.label, compact: false))
                .lineLimit(1).minimumScaleFactor(0.7).foregroundStyle(tint)
            if hasOverride {
                Spacer(minLength: 0)
                Button {
                    save {
                        if let channel { try colors.resetChannelColor(channelID: channel, periodID: key) }
                        else { try colors.resetGlobalColor(periodID: key) }
                    }
                } label: {
                    Image(systemName: "arrow.uturn.backward.circle").frame(width: 15, height: 18)
                }.buttonStyle(.plain).accessibilityLabel(L10n.fmt("还原 {0}", title))
            }
        }
        .frame(width: 70, height: 24, alignment: .leading)
        .help(title)
    }

    private func save(_ update: () throws -> Void) {
        do { try update(); error = nil }
        catch { self.error = L10n.tr("无法保存配色，请检查本机文件权限。") }
    }
}

private struct PeriodWell: NSViewRepresentable {
    let title: String
    let tint: Color
    let change: (PeriodRGB) -> Void
    @Environment(\.isEnabled) private var enabled

    final class Well: NSColorWell {
        private static weak var panelOwner: Well?
        var change: ((PeriodRGB) -> Void)?

        // AppKit normally allows Shift-click to bind multiple wells to one color panel.
        override func activate(_ exclusive: Bool) {
            super.activate(true)
            Self.panelOwner = self
        }

        override var mouseDownCanMoveWindow: Bool { false }
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

        override func mouseDown(with event: NSEvent) {
            if Self.panelOwner !== self { Self.panelOwner?.dismiss() }
            if NSApp.activationPolicy() != .prohibited { NSApp.activate() }
            super.mouseDown(with: event)
        }

        @objc func picked() {
            if let rgb = PeriodRGB(color) { change?(rgb) }
        }

        func dismiss() {
            // The minimal popover is owned by AppKit. Only an active well owns the shared panel.
            guard Self.panelOwner === self, isActive else { return }
            Self.panelOwner = nil
            deactivate()
            if NSColorPanel.sharedColorPanelExists { NSColorPanel.shared.orderOut(nil) }
        }

        override func viewWillMove(toWindow newWindow: NSWindow?) {
            if newWindow == nil { dismiss() }
            super.viewWillMove(toWindow: newWindow)
        }

        override func viewDidHide() {
            super.viewDidHide()
            dismiss()
        }
    }

    func makeNSView(context: Context) -> Well {
        let well = Well(frame: .zero)
        well.colorWellStyle = .minimal
        well.supportsAlpha = false
        well.isContinuous = true
        well.target = well
        well.action = #selector(Well.picked)
        return well
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: Well, context: Context) -> CGSize? {
        CGSize(width: 21, height: 21)
    }

    func updateNSView(_ well: Well, context: Context) {
        well.setAccessibilityLabel(title)
        well.isEnabled = enabled
        well.change = change
        let color = tint == .secondary ? NSColor.secondaryLabelColor : NSColor(tint)
        if PeriodRGB(well.color) != PeriodRGB(color) { well.color = color }
    }

    static func dismantleNSView(_ well: Well, coordinator: ()) {
        well.change = nil
        well.dismiss()
    }
}
