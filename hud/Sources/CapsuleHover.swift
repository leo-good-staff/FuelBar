import SwiftUI

struct CapsuleHover: NSViewRepresentable {
    let rings: [CapsuleRing]
    var icons: ChannelIconStore? = nil
    var onCycleAccount: ((String, Int) -> Void)?

    func makeNSView(context: Context) -> CapsuleHoverView { CapsuleHoverView() }
    func updateNSView(_ view: CapsuleHoverView, context: Context) {
        view.icons = icons
        view.onCycleAccount = onCycleAccount
        view.update(rings)
    }
    static func dismantleNSView(_ view: CapsuleHoverView, coordinator: ()) { view.dismiss() }
}

// One continuous tracking area. A stationary pointer belongs to a window position,
// even when a snapshot removes or reorders channels underneath it.
final class CapsuleHoverView: NSView {
    weak var icons: ChannelIconStore?
    var onCycleAccount: ((String, Int) -> Void)?
    private var rings: [CapsuleRing] = []
    private var priorMouseMoved = false
    private var pointer: (screen: CGPoint, topLeft: CGPoint)?
    private var slot: Int?
    private var pending: Task<Void, Never>?
    private var card: CapsuleCardPanel?

    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if trackingAreas.isEmpty {
            addTrackingArea(NSTrackingArea(rect: .zero,
                options: [.activeAlways, .inVisibleRect, .mouseEnteredAndExited, .mouseMoved],
                owner: self, userInfo: nil))
        }
    }

    override func viewWillMove(toWindow next: NSWindow?) {
        dismiss()
        if let panel = window as? HUDPanel {
            if panel.capsuleHover === self {
                panel.capsuleHover = nil
                panel.acceptsMouseMovedEvents = priorMouseMoved
            }
            NotificationCenter.default.removeObserver(self, name: nil, object: panel)
        }
        super.viewWillMove(toWindow: next)
        if let panel = next as? HUDPanel {
            priorMouseMoved = panel.capsuleHover?.priorMouseMoved ?? panel.acceptsMouseMovedEvents
            panel.capsuleHover = self
            panel.acceptsMouseMovedEvents = true
            for name in [NSWindow.willMoveNotification, NSWindow.didMoveNotification, NSWindow.willCloseNotification] {
                NotificationCenter.default.addObserver(self, selector: #selector(windowChanged(_:)), name: name, object: panel)
            }
        }
    }

    override func viewDidHide() {
        super.viewDidHide()
        dismiss()
    }

    override func mouseEntered(with event: NSEvent) {
        if event.window === card {
            pending?.cancel()
            pending = nil
        } else {
            mouseMoved(with: event)
        }
    }

    override func mouseExited(with event: NSEvent) {
        guard let card, card.isVisible, !card.ignoresMouseEvents, let window else { dismiss(); return }
        if event.window === card {
            let screen = card.convertPoint(toScreen: event.locationInWindow)
            if !window.convertToScreen(convert(bounds, to: nil)).contains(screen) { dismiss() }
            return
        }
        guard pending == nil else { return }
        // Keep the last slot as the anchor while the pointer crosses the window gap.
        pending = Task { [weak self] in
            while !Task.isCancelled {
                do { try await Task.sleep(for: .milliseconds(160)) } catch { return }
                guard let self else { return }
                let point = NSEvent.mouseLocation
                if card.frame.contains(point) || window.convertToScreen(self.convert(self.bounds, to: nil)).contains(point) {
                    self.pending = nil
                    return
                }
                // No tracking events arrive if the pointer pauses in the gap and then moves away.
                if !card.frame.insetBy(dx: -6, dy: -10).contains(point) {
                    self.dismiss()
                    return
                }
            }
        }
    }

    override func mouseMoved(with event: NSEvent) {
        guard let window, event.window === window else { return }
        // HUDPanel also forwards moves in the padding outside the tracking area.
        guard bounds.contains(convert(event.locationInWindow, from: nil)) else { mouseExited(with: event); return }
        if card?.isVisible == true {
            pending?.cancel()
            pending = nil
        }
        pointer = (window.convertPoint(toScreen: event.locationInWindow),
                   CGPoint(x: window.frame.minX, y: window.frame.maxY))
        reconcile(moved: true)
    }

    func update(_ rings: [CapsuleRing]) {
        guard self.rings != rings else { return }
        self.rings = rings
        reconcile()
    }

    override func layout() {
        super.layout()
        // SwiftUI may still be centering the strip in a newly resized window.
        // Hit-test the final origin, not the intermediate one from this layout pass.
        if pointer != nil { DispatchQueue.main.async { [weak self] in self?.reconcile() } }
    }

    @objc private func windowChanged(_ notification: Notification) {
        // Adding/removing the clock row moves the bottom edge, not the pointer.
        if notification.name == NSWindow.didMoveNotification, let window,
           pointer?.topLeft == CGPoint(x: window.frame.minX, y: window.frame.maxY) {
            reconcile()
        } else {
            dismiss()
        }
    }

    func dismiss() {
        pointer = nil
        slot = nil
        pending?.cancel()
        pending = nil
        if card?.isVisible == true { card?.orderOut(nil) }
    }

    private func reconcile(moved: Bool = false, afterDelay: Bool = false) {
        guard let pointer else { return }
        guard let window, window.isVisible, !isHiddenOrHasHiddenAncestor else { dismiss(); return }
        let point = convert(window.convertPoint(fromScreen: pointer.screen), from: nil)
        var x = bounds.minX
        for (index, ring) in rings.enumerated() {
            let rect = CGRect(x: x, y: bounds.minY, width: ring.width, height: bounds.height)
            defer { x += ring.width }
            guard rect.contains(point) else { continue }
            let changed = slot != index
            if moved && !changed { return }
            slot = index
            let anchor = convert(CGPoint(x: rect.midX, y: rect.midY), to: nil)
            let screenX = window.convertPoint(toScreen: anchor).x
            if card?.isVisible == true || (afterDelay && !changed) {
                card?.present(ring, at: screenX, owner: window)
            } else if changed {
                pending?.cancel()
                // Include cold SwiftUI layout in the dwell time, without ordering the panel.
                let deadline = ContinuousClock.now + .milliseconds(100)
                if card == nil {
                    card = CapsuleCardPanel()
                    card?.icons = icons
                    card?.onCycleAccount = onCycleAccount
                    card?.contentView?.addTrackingArea(NSTrackingArea(rect: .zero,
                        options: [.activeAlways, .inVisibleRect, .mouseEnteredAndExited], owner: self, userInfo: nil))
                    card?.prepare(ring, at: screenX, owner: window)
                }
                pending = Task { [weak self] in
                    do { try await Task.sleep(until: deadline, clock: .continuous) } catch { return }
                    guard !Task.isCancelled else { return }
                    self?.pending = nil
                    self?.reconcile(afterDelay: true)
                }
            }
            return
        }
        dismiss()
    }
}

final class CapsuleCardPanel: NSPanel {
    override var canBecomeMain: Bool { false }
    override var canBecomeKey: Bool { false }
    weak var icons: ChannelIconStore?
    var onCycleAccount: ((String, Int) -> Void)?
    private let host = DraggableHostingView(rootView: CapsuleCard(ring: nil))

    init() {
        super.init(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        ignoresMouseEvents = true
        animationBehavior = .none
        isReleasedWhenClosed = false
        host.sizingOptions = [.intrinsicContentSize]
        contentView = host
    }

    func prepare(_ ring: CapsuleRing, at x: CGFloat, owner: NSWindow) {
        guard let screen = owner.screen ?? NSScreen.main else { return }
        let changed = host.rootView.ring != ring
        if changed {
            ignoresMouseEvents = !ring.channels.contains { $0.accountCount > 1 }
            host.rootView = CapsuleCard(ring: ring, icons: icons, onCycleAccount: onCycleAccount)
        }
        let size = changed ? host.fittingSize : frame.size
        let target = Self.placement(size: size, anchor: x, owner: owner.frame, safe: screen.visibleFrame)
        if target != frame { setFrame(target, display: false) }
        if changed { host.layoutSubtreeIfNeeded(); host.displayIfNeeded() }
    }

    func present(_ ring: CapsuleRing, at x: CGFloat, owner: NSWindow) {
        prepare(ring, at: x, owner: owner)
        guard !frame.isEmpty else { return }
        if level != owner.level { level = owner.level }
        if !isVisible {
            collectionBehavior = owner.collectionBehavior
            alphaValue = owner.alphaValue
            order(.above, relativeTo: owner.windowNumber)
        }
    }

    static func placement(size: CGSize, anchor: CGFloat, owner: CGRect, safe: CGRect) -> CGRect {
        let area = safe.insetBy(dx: 5, dy: 5)
        let w = min(area.width, size.width), h = min(area.height, size.height)
        let x = max(area.minX, min(round(anchor - w / 2), area.maxX - w))
        let below = owner.minY - 6 - h
        let y = below >= area.minY ? below : owner.maxY + 6
        return CGRect(x: x, y: max(area.minY, min(y, area.maxY - h)), width: w, height: h)
    }
}

struct CapsuleCard: View {
    let ring: CapsuleRing?
    var icons: ChannelIconStore? = nil
    var onCycleAccount: ((String, Int) -> Void)?

    var body: some View {
        if let ring {
            let interactive = ring.overflow == 0 && (ring.channels.first?.accountCount ?? 0) > 1 && onCycleAccount != nil
            VStack(alignment: .leading, spacing: 6) {
                if ring.overflow > 0 {
                    Text(L10n.fmt("其他渠道 · {0}", String(ring.overflow))).font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                    Divider()
                }
                ForEach(ring.channels) { item in
                    HStack(spacing: interactive ? 3 : 5) {
                        if let icons, let icon = item.icon {
                            ChannelIcon(channelID: item.id, icons: icons, defaultIcon: icon, size: 12)
                        }
                        marker(item.remaining)
                        Text(verbatim: item.name).fontWeight(.semibold).lineLimit(1).minimumScaleFactor(0.8)
                        Spacer(minLength: 2)
                        if interactive, let onCycleAccount {
                            HStack(spacing: 0) {
                                Button { onCycleAccount(item.id, -1) } label: {
                                    Image(systemName: "chevron.left").frame(width: 17, height: 18).contentShape(Rectangle())
                                }
                                .accessibilityLabel(L10n.tr("上一个账号"))
                                Text("\((item.accountIndex ?? 0) + 1)/\(item.accountCount)").foregroundStyle(.secondary)
                                Button { onCycleAccount(item.id, 1) } label: {
                                    Image(systemName: "chevron.right").frame(width: 17, height: 18).contentShape(Rectangle())
                                }
                                .accessibilityLabel(L10n.tr("下一个账号"))
                            }
                            .font(.system(size: 10, weight: .medium).monospacedDigit()).buttonStyle(.plain).fixedSize()
                        }
                        if item.isStale { badge(L10n.tr("数据已过期"), .secondary) }
                        if ring.overflow > 0, let alert = item.alert {
                            badge(alert.displayBadge, alert.isError ? HUDPalette.pacingProtection : HUDPalette.credits)
                        }
                        VStack(alignment: .trailing, spacing: 1) {
                            Text(item.value).font(.system(size: ring.overflow > 0 ? 12 : 15, weight: .semibold,
                                                         design: .rounded)).fixedSize()
                            if ring.overflow > 0, let reset = item.limitingPeriod?.resetLabel {
                                Text(verbatim: reset).font(.system(size: 11)).foregroundStyle(.secondary).fixedSize()
                            }
                        }
                    }
                    if ring.overflow == 0 { details(item) }
                }
            }
            .font(.system(size: 12))
            .monospacedDigit()
            .padding(.horizontal, 11).padding(.vertical, 9)
            .frame(width: ring.overflow > 0 ? 288 : (interactive ? 252 : 228))
            .fixedSize(horizontal: false, vertical: true)
            .background { ZStack { VisualEffectBackground(); HUDPalette.backingTint } }
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.13), lineWidth: 0.7))
            .accessibilityHidden(!interactive)
        }
    }

    private func marker(_ remaining: Double?) -> some View {
        let reading = QuotaDisplay(remaining)
        return Group {
            if reading.fraction > 0 {
                Circle().fill(reading.color)
            } else {
                Circle().strokeBorder(reading.color, style: StrokeStyle(lineWidth: 1.5,
                    dash: reading.isUnknown ? [2, 2] : []))
            }
        }
        .frame(width: 7, height: 7)
    }

    @ViewBuilder private func details(_ item: CapsuleRing.Channel) -> some View {
        if !item.periods.isEmpty || item.credits != nil { Divider() }
        ForEach(item.periods.indices, id: \.self) { index in
            let period = item.periods[index]
            HStack(spacing: 6) {
                Text(verbatim: period.displayTitle)
                    .foregroundStyle(period.customColor.map { AnyShapeStyle($0.color) } ?? AnyShapeStyle(.secondary))
                    .frame(minWidth: 20, alignment: .leading)
                marker(period.remaining)
                Text(period.value).fontWeight(.medium)
                Spacer(minLength: 2)
                if let reset = period.resetLabel {
                    Text(verbatim: reset).font(.system(size: 11)).fixedSize()
                        .foregroundStyle(period.hourly ? HUDPalette.hourlyReset : Color.secondary)
                }
            }
        }
        if let credits = item.credits {
            HStack {
                Text(L10n.tr("积分")).foregroundStyle(.secondary)
                Spacer(minLength: 2)
                Text(verbatim: credits).fontWeight(.medium).foregroundStyle(HUDPalette.credits)
            }
            .font(.system(size: 11))
        }
        if let alert = item.alert {
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                badge(alert.displayBadge, alert.isError ? HUDPalette.pacingProtection : HUDPalette.credits)
                Text(verbatim: alert.displayDetail).font(.system(size: 11)).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func badge(_ label: String, _ color: Color) -> some View {
        Text(verbatim: label).font(.system(size: 10, weight: .medium))
            .foregroundStyle(color).padding(.horizontal, 5).padding(.vertical, 2)
            .background(color.opacity(0.12), in: Capsule()).fixedSize()
    }
}
