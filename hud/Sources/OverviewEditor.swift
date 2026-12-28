import SwiftUI

/// Keep the short toolbar scrollable without an overlay scroller covering its buttons.
struct OverviewToolbarScroll<Content: View>: NSViewRepresentable {
    let viewport: OverviewViewport
    let size: CGSize
    let content: Content

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.drawsBackground = false
        scroll.horizontalScrollElasticity = .allowed
        scroll.verticalScrollElasticity = .none
        let toolbar = NSHostingView(rootView: content)
        toolbar.sizingOptions = []
        scroll.documentView = toolbar
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let toolbar = scroll.documentView as? NSHostingView<Content> else { return }
        viewport.toolbarHost = toolbar
        toolbar.rootView = content
        if toolbar.frame.size != size { toolbar.setFrameSize(size) }
    }
}

struct OverviewToolbar: View {
    @ObservedObject var session: OverviewSession
    let token: UUID
    @FocusState private var focused: Bool

    var body: some View {
        let compact = session.plan.columns == 2
        HStack(spacing: compact ? 4 : 7) {
            if let name = session.naming {
                TextField(L10n.tr("组名（1–20 字）"), text: Binding(
                    get: { session.naming?.id == name.id ? session.naming?.text ?? "" : "" },
                    set: { session.updateName($0, token: name.id) }
                ))
                .focused($focused)
                .onAppear { focused = true }
                .onSubmit { session.submitName(name.id) }
                Button(L10n.tr("取消命名")) { if name.id == session.naming?.id { session.escape() } }
                Button(L10n.tr("确认名称")) { session.submitName(name.id) }.buttonStyle(.borderedProminent)
            } else if let prompt = session.confirmation {
                Text(prompt == .reset ? L10n.tr("恢复默认布局？") : L10n.tr("卡片将回到未分组"))
                Spacer(minLength: 0)
                Button(L10n.tr("取消")) { session.perform(token) { session.escape() } }
                Button(prompt == .reset ? L10n.tr("确认恢复") : L10n.tr("删除组"), role: .destructive) {
                    session.perform(token) { session.confirm(prompt) }
                }
            } else {
                Picker(L10n.tr("列数"), selection: Binding(
                    get: { session.layout.preferredColumns },
                    set: { count in session.perform(token) { session.change(.columns(count)) } }
                )) {
                    Text(L10n.tr("二列")).tag(2)
                    Text(L10n.tr("三列")).tag(3)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(width: compact ? 72 : 92)
                .help(session.plan.columns != session.layout.preferredColumns
                      ? L10n.tr("当前屏幕宽度不足，暂用二列，宽屏恢复三列") : L10n.tr("选择首页列数"))
                Picker(L10n.tr("同源卡片"), selection: Binding(
                    get: { session.layout.mergeProviderCards },
                    set: { merge in session.perform(token) { session.change(.mergeProviderCards(merge)) } }
                )) {
                    Text(L10n.tr("合卡")).tag(true)
                    Text(L10n.tr("单卡")).tag(false)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .frame(width: compact ? 72 : 92)
                .help(L10n.tr("合并或拆分同组的 Antigravity 卡片"))
                Button(L10n.tr("新建组")) { session.perform(token) { session.startNaming(nil) } }
                Button(L10n.tr("撤销")) { session.perform(token) { session.undo() } }
                    .disabled(!session.canUndo)
                Spacer(minLength: 0)
                Button(L10n.tr("取消")) { session.perform(token) { session.cancel() } }
                Button(L10n.tr("完成")) { session.perform(token) { session.finish() } }
                    .buttonStyle(.borderedProminent)
            }
        }
        .controlSize(compact ? .mini : .small)
        .font(.system(size: 11))
        .lineLimit(1)
    }
}

struct OverviewHeading: View {
    @ObservedObject var session: OverviewSession
    let heading: OverviewPlan.Heading

    var body: some View {
        HStack(spacing: 4) {
            Text(heading.name).font(.system(size: 11, weight: .semibold)).lineLimit(1)
            Spacer(minLength: 0)
            if let id = heading.id, let token = session.editID {
                Menu {
                    Button(L10n.tr("改名")) { session.perform(token) { session.startNaming(id) } }
                    Button(L10n.tr("删除组…"), role: .destructive) { session.perform(token) { session.ask(.delete(id)) } }
                } label: {
                    Image(systemName: "ellipsis.circle").frame(width: 28, height: 20)
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .disabled(!session.canDrag)
                .accessibilityLabel(L10n.tr("组操作"))
            }
        }
        .foregroundStyle(.secondary)
    }
}

struct OverviewContextMenu: View {
    @ObservedObject var session: OverviewSession
    var body: some View {
        if let token = session.editID {
            Button(L10n.tr("恢复默认布局…")) { session.perform(token) { session.ask(.reset) } }
                .disabled(!session.canDrag)
        } else {
            Button(L10n.tr("编辑布局")) { session.begin() }
            Button(session.layout.mergeProviderCards ? L10n.tr("拆分为独立单卡") : L10n.tr("合并 Antigravity 双卡")) {
                session.toggleMergeProviderCards()
            }
        }
    }
}

/// A native button accepts the first click even when the panel is not key.
struct OverviewButton: NSViewRepresentable {
    let label: String
    var title = ""
    var help: String?
    var fontSize: CGFloat = 10
    let action: () -> Void

    final class Button: NSButton {
        var activate: (() -> Void)?
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override var mouseDownCanMoveWindow: Bool { false }

        override func mouseDown(with event: NSEvent) {
            // Route context clicks up the responder chain before NSButton starts tracking.
            if event.modifierFlags.contains(.control) {
                nextResponder?.rightMouseDown(with: event)
            } else {
                super.mouseDown(with: event)
            }
        }

        @objc func invoke() { activate?() }
    }

    func makeNSView(context: Context) -> Button {
        let button = Button()
        button.isBordered = false
        button.cell?.usesSingleLineMode = true
        button.contentTintColor = .controlAccentColor
        button.target = button
        button.action = #selector(Button.invoke)
        return button
    }

    func updateNSView(_ button: Button, context: Context) {
        button.setAccessibilityLabel(label)
        button.font = .systemFont(ofSize: fontSize, weight: .medium)
        button.title = title
        button.toolTip = help
        button.activate = action
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: Button, context: Context) -> CGSize? {
        proposal.replacingUnspecifiedDimensions(by: nsView.intrinsicContentSize)
    }
}

struct AccountSwitcher: View {
    let account: OverviewAccount
    let cycle: (Int) -> Void

    var body: some View {
        HStack(spacing: 0) {
            OverviewButton(label: L10n.tr("上一个账号"), title: "‹", help: L10n.tr("上一个账号"), fontSize: 15) { cycle(-1) }
                .frame(width: 14, height: 16)
            Text("\((account.index ?? 0) + 1)/\(account.count)")
                .font(.system(size: 8.5).monospacedDigit()).foregroundStyle(.secondary)
            OverviewButton(label: L10n.tr("下一个账号"), title: "›", help: L10n.tr("下一个账号"), fontSize: 15) { cycle(1) }
                .frame(width: 14, height: 16)
        }
        .fixedSize()
    }
}

extension OverviewSession {
    var draggableFrames: [CGRect] {
        canDrag ? plan.slots.filter { visible.contains($0.id) }.map(\.frame) : []
    }
}

/// This is a coordinate reference only, never a mouse target.
struct OverviewDocument: NSViewRepresentable {
    let viewport: OverviewViewport
    let cursors: [CGRect]

    final class Reference: NSView {
        var slots: [CGRect] = []
        override var isFlipped: Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func resetCursorRects() {
            for slot in slots {
                let clipped = slot.intersection(visibleRect)
                if !clipped.isEmpty { addCursorRect(clipped, cursor: .openHand) }
            }
        }
    }

    func makeNSView(context: Context) -> Reference { Reference() }

    func updateNSView(_ view: Reference, context: Context) {
        viewport.flat = view
        if view.slots != cursors {
            view.slots = cursors
            view.window?.invalidateCursorRects(for: view)
        }
    }
}
