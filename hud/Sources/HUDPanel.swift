import AppKit
import SwiftUI
import WebKit

final class HUDPanel: NSPanel {
    var intercept: ((NSEvent) -> Bool)?
    var onResign: (() -> Void)?

    weak var capsuleHover: CapsuleHoverView?
    fileprivate var notice: RadarNoticePanel?
    var openAnnouncement: (URL) -> Bool = { NSWorkspace.shared.open($0) }

    override var contentView: NSView? {
        willSet { if newValue !== contentView { notice?.dismissNotice() } }
    }

    override func orderOut(_ sender: Any?) {
        notice?.dismissNotice()
        capsuleHover?.dismiss()
        super.orderOut(sender)
    }

    override func sendEvent(_ event: NSEvent) {
        if let capsuleHover {
            switch event.type {
            case .mouseMoved:
                capsuleHover.mouseMoved(with: event)
            case .leftMouseDown, .rightMouseDown, .otherMouseDown, .leftMouseDragged:
                capsuleHover.dismiss()
            default: break
            }
        }
        if intercept?(event) != true { super.sendEvent(event) }
    }

    override func resignKey() {
        onResign?()
        super.resignKey()
    }

    override var canBecomeKey: Bool { true }

    // A nonactivating panel can have a field editor or WKWebView while another app owns the menu bar.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.contains(.command),
           isTextInputResponder(firstResponder),
           NSApp.mainMenu?.performKeyEquivalent(with: event) == true {
            return true
        }
        return super.performKeyEquivalent(with: event)
    }

    private func isTextInputResponder(_ responder: NSResponder?) -> Bool {
        if responder is NSTextView { return true }
        guard let view = responder as? NSView else { return false }
        return sequence(first: view, next: \.superview).contains { $0 is WKWebView }
    }
}

/// The native hit area follows only the visible label. No global monitor or hover tracking.
struct RadarNoticeButton: NSViewRepresentable {
    let sign: RadarSign
    let current: (Date) -> RadarSign?

    final class Coordinator {
        fileprivate weak var notice: RadarNoticePanel?
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> OverviewButton.Button {
        let button = OverviewButton.Button()
        button.isBordered = false
        button.title = ""
        button.target = button
        button.action = #selector(OverviewButton.Button.invoke)
        return button
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: OverviewButton.Button, context: Context) -> CGSize? {
        proposal.replacingUnspecifiedDimensions(by: nsView.intrinsicContentSize)
    }

    func updateNSView(_ button: OverviewButton.Button, context: Context) {
        let coordinator = context.coordinator
        button.setAccessibilityLabel(sign.detail)
        button.activate = { [weak button, weak coordinator] in
            guard let button, let owner = button.window as? HUDPanel, let coordinator else { return }
            let toggleOff = owner.notice != nil && owner.notice === coordinator.notice
            owner.notice?.dismissNotice()
            guard !toggleOff else { return }
            let child = RadarNoticePanel(anchor: button, owner: owner, selection: self)
            coordinator.notice = child
            owner.notice = child
            child.present()
        }
        coordinator.notice?.update(self)
    }

    static func dismantleNSView(_ button: OverviewButton.Button, coordinator: Coordinator) {
        button.activate = nil
        coordinator.notice?.dismissNotice()
    }
}

private final class RadarNoticePanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    private weak var owner: HUDPanel?
    private weak var anchor: NSView?
    private var selection: RadarNoticeButton
    private var failed = false

    init(anchor: NSView, owner: HUDPanel, selection: RadarNoticeButton) {
        self.owner = owner
        self.anchor = anchor
        self.selection = selection
        super.init(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        animationBehavior = .none
        isReleasedWhenClosed = false
        level = owner.level
        collectionBehavior = owner.collectionBehavior
        alphaValue = owner.alphaValue
        appearance = owner.appearance
    }

    func present() {
        guard let owner, let anchor, render() else { return }
        owner.addChildWindow(self, ordered: .above)
        orderFront(nil)
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(moved), name: NSWindow.didMoveNotification, object: owner)
        if let clip = anchor.enclosingScrollView?.contentView {
            clip.postsBoundsChangedNotifications = true
            center.addObserver(self, selector: #selector(scrolled), name: NSView.boundsDidChangeNotification, object: clip)
        }
    }

    @objc private func moved(_ note: Notification) { dismissNotice() }
    @objc private func scrolled(_ note: Notification) { _ = render() }

    func dismissNotice() {
        NotificationCenter.default.removeObserver(self, name: NSWindow.didMoveNotification, object: owner)
        NotificationCenter.default.removeObserver(self, name: NSView.boundsDidChangeNotification, object: anchor?.enclosingScrollView?.contentView)
        parent?.removeChildWindow(self)
        orderOut(nil)
        if owner?.notice === self { owner?.notice = nil }
    }

    func update(_ next: RadarNoticeButton) {
        guard selection.sign.matches(next.sign) else { dismissNotice(); return }
        selection = next
        _ = render()
    }

    private func liveSign() -> RadarSign? {
        guard let owner, owner.notice === self, owner.isVisible, let anchor, anchor.window === owner,
              !anchor.isHiddenOrHasHiddenAncestor, !anchor.visibleRect.isEmpty,
              let sign = selection.current(Date()), sign.matches(selection.sign) else { return nil }
        return sign
    }

    private func openSource() {
        guard let owner, let url = liveSign()?.event?.url,
              let source = RadarOfficialEvent.sourceURL(url.absoluteString) else { dismissNotice(); return }
        failed = !owner.openAnnouncement(source)
        _ = render()
    }

    private func render() -> Bool {
        guard let sign = liveSign(), let event = sign.event, let owner, let anchor,
              let screen = owner.screen ?? NSScreen.main else { dismissNotice(); return false }
        let detail = RadarNoticeDetail(detail: sign.detail, event: event, failed: failed,
                                      close: { [weak self] in self?.dismissNotice() },
                                      open: { [weak self] in self?.openSource() })
        let host: NSHostingView<RadarNoticeDetail>
        if let existing = contentView as? NSHostingView<RadarNoticeDetail> {
            host = existing
            host.rootView = detail
        } else {
            host = NSHostingView(rootView: detail)
            host.sizingOptions = [.intrinsicContentSize]
            contentView = host
        }
        let rect = owner.convertToScreen(anchor.convert(anchor.bounds, to: nil))
        let target = CapsuleCardPanel.placement(size: host.fittingSize, anchor: rect.midX,
                                                owner: owner.frame, safe: screen.visibleFrame)
        if target != frame { setFrame(target, display: false) }
        host.layoutSubtreeIfNeeded()
        return true
    }
}

struct RadarNoticeDetail: View {
    let detail: String
    let event: RadarOfficialEvent
    let failed: Bool
    let close: () -> Void
    let open: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(verbatim: detail).font(.callout.weight(.semibold))
            if let date = event.publishedAt {
                Text(verbatim: L10n.fmt("发布于 {0}", L10n.publicationDate(date)))
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let summary = event.summary {
                Text(verbatim: summary).font(.callout).fixedSize(horizontal: false, vertical: true)
            }
            if failed { Text(L10n.tr("无法打开公告")).foregroundStyle(.red) }
            HStack(spacing: 12) {
                Spacer()
                OverviewButton(label: L10n.tr("关闭"), title: L10n.tr("关闭"), fontSize: 12, action: close)
                    .fixedSize()
                if event.url != nil {
                    OverviewButton(label: L10n.tr("打开公告"), title: L10n.tr("打开公告"), fontSize: 12, action: open)
                        .fixedSize()
                }
            }
        }
        .padding(12)
        .frame(width: 270, alignment: .leading)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
    }
}

/// NSHostingView that turns every non-interactive area into a drag handle.
/// Buttons handle their own mouseDown deeper in the view tree, so only
/// background / label regions ever reach this override.
final class DraggableHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        guard let window, window.isMovableByWindowBackground, !event.modifierFlags.contains(.control) else {
            super.mouseDown(with: event)
            return
        }
        window.performDrag(with: event)
    }
}

/// V2 is a bottom-left origin. Only a matching height can recover the top edge.
struct HUDWindowPosition {
    var top: CGPoint?
    private(set) var legacy: CGPoint?

    init(defaults: UserDefaults? = nil) {
        guard let defaults,
              let x = defaults.object(forKey: "aiqh.hudOriginV2.x") as? Double, x.isFinite,
              let y = defaults.object(forKey: "aiqh.hudOriginV2.y") as? Double, y.isFinite else { return }
        if let v3 = defaults.object(forKey: "aiqh.hudAnchorV3") as? [String: Double],
           v3["x"] == x, v3["y"] == y, let h = v3["height"], h > 0, (y + h).isFinite {
            top = CGPoint(x: x, y: y + h)
        } else {
            legacy = CGPoint(x: x, y: y)
        }
    }

    func persist(_ frame: CGRect, defaults: UserDefaults) {
        defaults.set(Double(frame.minX), forKey: "aiqh.hudOriginV2.x")
        defaults.set(Double(frame.minY), forKey: "aiqh.hudOriginV2.y")
        defaults.set(["x": Double(frame.minX), "y": Double(frame.minY), "height": Double(frame.height)],
                     forKey: "aiqh.hudAnchorV3")
    }

    func frame(size: CGSize, safe: CGRect) -> CGRect {
        let x = top?.x ?? legacy?.x ?? safe.minX + 8
        let y = top?.y ?? legacy.map { $0.y + size.height } ?? safe.maxY - 196
        let anchor = CGRect(x: x, y: y, width: 0, height: 0)
        if size.width >= 120 && size.height >= 120 {
            return HUDWindowLayout.resizedFrame(currentFrame: anchor, targetSize: size, visibleFrame: safe)
        }
        // Capsules and extremely small screens must bypass the web tool's 120pt minimum.
        let dx = min(8, max(0, (safe.width - size.width) / 2))
        let dy = min(4, max(0, (safe.height - size.height) / 2))
        let left = max(safe.minX + dx, min(x, safe.maxX - size.width - dx))
        let bottom = max(safe.minY + dy, min(y - size.height, safe.maxY - dy - size.height))
        return CGRect(x: left.rounded(), y: bottom.rounded(), width: size.width, height: size.height)
    }
}
