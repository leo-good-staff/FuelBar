import SwiftUI

// SwiftUI can still read a form's bindings while removing it. Each opening
// owns its draft, even when the next form edits the very same index.
@Observable private final class AOPoolEditSession {
    let role: String
    var draft: AOPoolDraft
    var saving = false
    var error: String?

    init(_ draft: AOPoolDraft, role: String) { self.draft = draft; self.role = role }
}

struct AOPoolEditorView: View {
    @ObservedObject var loader: DataLoader
    let pools: AOPoolsPayload
    let onLayoutChange: () -> Void

    @State private var role = "worker"
    @State private var showDisabled = true
    @State private var session: AOPoolEditSession?
    @State private var refreshing = false
    @State private var feedback: PoolCatalogRefresh?
    private var draft: AOPoolDraft? { session?.draft }

    private var rows: [AOPoolRoleEntry] {
        (pools.roles[role] ?? []).filter { showDisabled || $0.enabled }
    }

    var body: some View {
        VStack(spacing: 7) {
            let present = RolePoolFormatter.primaryRoles.filter { pools.roles[$0] != nil }
            let roleKeys = present.isEmpty ? RolePoolFormatter.primaryRoles : present
            Picker(L10n.tr("角色"), selection: $role) {
                ForEach(roleKeys, id: \.self) { key in
                    Text(RolePoolFormatter.displayName(for: key)).tag(key)
                }
            }
            .labelsHidden().pickerStyle(.segmented)
            AOPoolToolbar(showDisabled: $showDisabled, refreshing: refreshing, feedback: feedback,
                          refresh: refreshCatalog, add: { edit(nil) })
                .task(id: feedback) {
                    guard feedback != nil else { return }
                    do { try await Task.sleep(for: .seconds(3)) } catch { return }
                    feedback = nil
                }
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(spacing: 5) {
                        if draft != nil && draft?.index == nil { form.id(-1) }
                        ForEach(rows) { row in
                            if row.index == draft?.index {
                                form.id(row.index)
                            } else {
                                summary(row).id(row.index)
                            }
                        }
                        if rows.isEmpty && draft == nil {
                            Text(L10n.tr("暂无候选")).foregroundStyle(.secondary).padding()
                        }
                    }
                    .padding(.trailing, 4)
                }
                .frame(height: min(380, CGFloat(rows.count) * 44 + (draft == nil ? 58 : 275)))
                .onChange(of: draft.map { $0.index ?? -1 }) { _, id in
                    if let id { withAnimation { proxy.scrollTo(id, anchor: .center) } }
                    onLayoutChange()
                }
            }
        }
        .controlSize(.small)
        .font(.system(size: 11))
        .disabled(session?.saving == true)
        .onChange(of: role) { _, _ in cancel() }
        .onChange(of: showDisabled) { _, _ in cancel() }
        .onChange(of: rows.count) { _, _ in onLayoutChange() }
    }

    private func refreshCatalog() {
        guard !refreshing, session?.saving != true else { return }
        refreshing = true
        feedback = nil
        Task { @MainActor in
            feedback = await loader.refreshPoolCatalog()
            refreshing = false
        }
    }

    private func edit(_ row: AOPoolRoleEntry?) {
        withAnimation(.easeInOut(duration: 0.15)) {
            session = AOPoolEditSession(AOPoolDraft(row: row, pools: pools), role: role)
        }
    }

    private func cancel() {
        session = nil
        onLayoutChange()
    }

    private func summary(_ row: AOPoolRoleEntry) -> some View {
        Button { edit(row) } label: {
            HStack(spacing: 5) {
                Image(systemName: row.enabled ? "checkmark.circle.fill" : "pause.circle")
                    .foregroundStyle(row.enabled ? Color.accentColor : Color.secondary)
                VStack(alignment: .leading, spacing: 2) {
                    let binding = pools.bindingLabel(row)
                    Text(row.model).fontWeight(.medium).lineLimit(1).truncationMode(.middle)
                    Text([row.channel, binding, row.effort, row.fast ? "Fast" : nil].compactMap { $0 }
                        .joined(separator: " · ")).foregroundStyle(.secondary).lineLimit(1)
                        .truncationMode(.middle).help(binding ?? row.channel)
                }
                Spacer(minLength: 2)
                Text("×\(row.weight.formatted())").monospacedDigit()
                Image(systemName: "chevron.down").foregroundStyle(.secondary)
            }
            .padding(6)
            .background(.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 7))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .opacity(row.enabled ? 1 : 0.55)
        .help(row.note ?? row.model)
    }

    @ViewBuilder private var form: some View {
        if let current = session {
            @Bindable var edit = current
            AOPoolEntryForm(loader: loader, pools: pools, draft: $edit.draft, error: current.error,
                            save: { submit(current, delete: $0) },
                            cancel: { if session === current { cancel() } })
                .id(ObjectIdentifier(current))
        }
    }

    private func submit(_ current: AOPoolEditSession, delete: Bool) {
        guard session === current, !current.saving else { return }
        guard current.role == role, current.draft.revision == pools.revision else {
            current.error = L10n.tr("模型池已更改，请取消并重新编辑")
            return
        }
        if !delete, let reason = current.draft.pinError(in: pools) { current.error = reason; return }
        let request = current.draft.request(role: current.role, delete: delete)
        current.saving = true
        Task { @MainActor in
            let message = await loader.updatePoolEntry(request)
            guard session === current else { return }
            current.saving = false
            if let message {
                current.error = message
                onLayoutChange()
            } else {
                cancel()
            }
        }
    }
}

struct AOPoolToolbar: View {
    @Binding var showDisabled: Bool
    let refreshing: Bool
    let feedback: PoolCatalogRefresh?
    let refresh: () -> Void
    let add: () -> Void

    private var message: (title: String, detail: String) {
        if refreshing {
            return (L10n.tr("正在刷新目录"), L10n.tr("正在刷新已启用渠道的模型目录"))
        }
        switch feedback {
        case nil:
            return (L10n.tr("刷新目录"), L10n.tr("刷新已启用渠道的模型目录，不保存模型池"))
        case .refreshed(let count):
            return (L10n.tr("目录已刷新"), L10n.fmt("已刷新 {0} 个渠道的模型目录", String(count)))
        case .partial(let count, let failed):
            return (L10n.tr("部分失败"), L10n.fmt("已刷新 {0} 个渠道，{1} 个渠道刷新失败", String(count), String(failed)))
        case .failed(let reason):
            return (L10n.tr("刷新失败"), reason)
        case .disabled:
            return (L10n.tr("无启用渠道"), L10n.tr("没有启用模型目录刷新的渠道"))
        }
    }

    var body: some View {
        let text = message
        HStack {
            Toggle(L10n.tr("显示已禁用"), isOn: $showDisabled).toggleStyle(.checkbox)
            Spacer()
            Button(action: refresh) {
                HStack(spacing: 4) {
                    if refreshing { ProgressView().controlSize(.mini) }
                    Text(text.title).lineLimit(1)
                }
            }
            .buttonStyle(CatalogButtonStyle())
            .disabled(refreshing)
            .help(text.detail)
            .accessibilityLabel(text.detail)
            .accessibilityIdentifier("pool-catalog-refresh")
            Button(action: add) { Label(L10n.tr("新增"), systemImage: "plus") }
        }
    }

    private struct CatalogButtonStyle: ButtonStyle {
        func makeBody(configuration: Configuration) -> some View {
            configuration.label
                .padding(.horizontal, 6)
                .frame(height: 18)
                .background(.primary.opacity(configuration.isPressed ? 0.16 : 0.07), in: RoundedRectangle(cornerRadius: 5))
                .contentShape(Rectangle())
        }
    }
}

struct AOPoolEntryForm: View {
    let loader: DataLoader
    let pools: AOPoolsPayload
    @Binding var draft: AOPoolDraft
    let error: String?
    let save: (Bool) -> Void
    let cancel: () -> Void
    @State private var custom: (channel: String, model: String, capability: AOModelCapability)?
    @State private var querying = false
    @State private var confirming = false

    private var capability: AOModelCapability? {
        if let cap = pools.capability(draft.channel, draft.model) { return cap }
        guard let custom, custom.channel == draft.channel, custom.model == draft.model else { return nil }
        return custom.capability
    }

    private var modelSelection: Binding<String> {
        Binding(get: { draft.model }, set: { draft.selectModel($0, in: pools) })
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Text(L10n.tr("来源")).fixedSize()
                Picker(L10n.tr("来源"), selection: Binding(get: { draft.channel }, set: { draft.selectChannel($0, in: pools) })) {
                    ForEach(pools.channels, id: \.channel) { Text($0.channel).tag($0.channel) }
                }
                .labelsHidden().pickerStyle(.menu)
            }
            HStack(spacing: 6) {
                Text(L10n.tr("模型")).fixedSize()
                if draft.isCustomModel {
                    TextField(L10n.tr("输入模型名"), text: modelSelection)
                    Button(L10n.tr("返回列表")) { draft.setCustomModel(false, in: pools) }
                        .fixedSize()
                } else {
                    Menu {
                        ForEach(draft.modelChoices(in: pools), id: \.self) { name in
                            Button { draft.selectModel(name, in: pools) } label: {
                                if name == draft.model { Label(name, systemImage: "checkmark") }
                                else { Text(name) }
                            }
                        }
                        Divider()
                        Button(L10n.tr("自定义模型…")) { draft.setCustomModel(true, in: pools) }
                    } label: {
                        Text(draft.model.isEmpty ? L10n.tr("选择模型") : draft.model)
                            .lineLimit(1).truncationMode(.middle)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .help(draft.model)
                }
            }
            accountPicker
            if let cap = capability {
                effortControls(cap)
            } else {
                Text(querying ? L10n.tr("正在查询思考选项…") : L10n.tr("请选择模型或输入有效的自定义模型名"))
                    .foregroundStyle(.secondary)
            }
            HStack(spacing: 6) {
                Text(L10n.tr("权重"))
                Button("−") { draft.weight = max(0.5, draft.weight - 0.5) }.disabled(draft.weight <= 0.5)
                Text(draft.weight.formatted()).monospacedDigit().frame(minWidth: 26)
                Button("+") { draft.weight = min(10, draft.weight + 0.5) }.disabled(draft.weight >= 10)
                Spacer()
                if capability?.supportsFast == true {
                    HUDSwitch(title: "Fast", isOn: $draft.fast)
                }
            }
            if let error {
                Text(error).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                HUDSwitch(title: L10n.tr("启用"), isOn: $draft.enabled).fixedSize()
                if draft.index != nil {
                    Button(confirming ? L10n.tr("确认删除") : L10n.tr("删除"), role: .destructive) {
                        if confirming { save(true) } else { confirming = true }
                    }
                }
                Spacer()
                Button(L10n.tr("取消"), action: cancel)
                Button(L10n.tr("保存")) { save(false) }
                    .buttonStyle(.borderedProminent)
                    .disabled(capability == nil || querying || draft.pinError(in: pools) != nil)
            }
        }
        .padding(8)
        .background(Color.accentColor.opacity(0.08), in: RoundedRectangle(cornerRadius: 9))
        .task(id: [draft.channel, draft.model]) {
            let channel = draft.channel, model = draft.model
            custom = nil
            querying = false
            guard !model.isEmpty, pools.capability(channel, model) == nil else { return }
            querying = true
            do { try await Task.sleep(for: .milliseconds(250)) } catch { return }
            let cap = await loader.customCapability(channel: channel, model: model)
            guard !Task.isCancelled, draft.channel == channel, draft.model == model else { return }
            if let cap { custom = (channel, model, cap) }
            draft.adapt(to: cap)
            querying = false
        }
    }

    @ViewBuilder private var accountPicker: some View {
        let rows = pools.channelAccounts?[draft.channel] ?? []
        let key = draft.account ?? "default"
        let provider = capability?.quotaProvider
        let selected = rows.first { key == "default" ? $0.isDefault : $0.id == key }
        let reason = draft.pinError(in: pools)
        if rows.count > 1 || key != "default" {
            HStack(spacing: 6) {
                Text(L10n.tr("账号")).fixedSize()
                Menu {
                    Button(L10n.tr("自动")) { draft.selectAccount("default") }
                    Divider()
                    ForEach(rows) { row in
                        let label = row.title(provider: provider, among: rows) + (row.blockedReason.map { " · " + $0 } ?? "")
                        Button(label) { draft.selectAccount(row.id) }.disabled(row.blockedReason != nil)
                    }
                } label: {
                    let prefix = key == "default" ? L10n.tr("自动") : L10n.tr("固定")
                    let title = selected.map { prefix + " · " + $0.title(provider: provider, among: rows) }
                    Text(title ?? (key == "default" ? L10n.tr("自动") : L10n.tr("固定 · 不可用")))
                        .lineLimit(1).truncationMode(.middle)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            if let message = reason ?? (rows.allSatisfy({ $0.blockedReason != nil }) ? rows.first?.blockedReason : nil) {
                Text(message).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder private func effortControls(_ cap: AOModelCapability) -> some View {
        if cap.effortMode == "none" {
            Text(cap.effortHint).foregroundStyle(.secondary)
        } else {
            Text(L10n.tr("思考强度")).foregroundStyle(.secondary)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 3) {
                    ForEach(cap.allowedEfforts, id: \.self) { level in
                        Button { draft.effort = level } label: {
                            Text(level).font(.system(size: 10)).padding(.horizontal, 6).padding(.vertical, 4)
                                .background(draft.effort == level ? Color.accentColor.opacity(0.25)
                                            : Color.primary.opacity(0.06), in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(draft.effort == level ? .isSelected : [])
                    }
                }
            }
        }
    }
}
