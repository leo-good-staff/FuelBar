import SwiftUI
import WebKit

@MainActor
final class WorkBuddyLogin: NSObject, ObservableObject, WKNavigationDelegate, WKUIDelegate {
    static var prompt: String { L10n.tr("请先在下方网页登录 WorkBuddy 账号，登录后点击右上角同步") }
    @Published private var feedback: String?
    var message: String { feedback ?? Self.prompt }
    @Published var connected = false
    @Published var syncing = false
    weak var web: WKWebView?
    var onRefresh: () -> Void = {}
    private var pending = false
    private var rollbackBaseline: [String: String]?
    private var unverifiedCookie: String?
    private let store: WorkBuddySessionStore
    private let daemonPath: String

    init(store: WorkBuddySessionStore = WorkBuddySessionStore(), daemonPath: String = DataLoader.daemonPath) {
        self.store = store
        self.daemonPath = daemonPath
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        sync()
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if navigationAction.targetFrame == nil, navigationAction.request.url?.scheme == "https" {
            webView.load(navigationAction.request)
        }
        return nil
    }

    static func userAgent(_ web: WKWebView) async throws -> String? {
        try await withCheckedThrowingContinuation { continuation in
            web.evaluateJavaScript("navigator.userAgent", in: nil, in: .defaultClient) { result in
                continuation.resume(with: result.map { $0 as? String })
            }
        }
    }

    func sync() {
        guard let web, web.url?.scheme == "https",
              let host = web.url?.host?.lowercased(),
              host == "workbuddy.cn" || host.hasSuffix(".workbuddy.cn") else { return }
        guard !syncing else { pending = true; return }
        syncing = true
        connected = false
        feedback = L10n.tr("正在同步登录态…")
        Task {
            defer {
                syncing = false
                if pending { pending = false; sync() }
            }
            let cookies = await web.configuration.websiteDataStore.httpCookieStore.allCookies()
            let header = WorkBuddySessionStore.header(cookies)
            guard !header.isEmpty else { feedback = nil; return }
            var saved = false
            do {
                guard let agent = try await Self.userAgent(web) else {
                    feedback = L10n.tr("无法读取浏览器信息，请刷新网页")
                    return
                }
                // A busy retry must not promote our own unverified session to the rollback baseline.
                let current = try? store.read()
                if unverifiedCookie == nil || current?["cookie"] != unverifiedCookie {
                    rollbackBaseline = current
                    unverifiedCookie = nil
                }
                try store.save(cookie: header, userAgent: agent)
                saved = true
                let output = try await CommandRunner.run([daemonPath, "refresh-now",
                                                          "--provider", "workbuddy", "--lock-timeout", "15",
                                                          "--json"], timeoutSec: 30)
                let root = try JSONSerialization.jsonObject(with: Data(output.utf8)) as? [String: Any]
                let rows = root?["channels"] as? [[String: Any]]
                let result = rows?.first { $0["id"] as? String == "workbuddy" }
                let status = result?["status"] as? String
                let gauges = result?["gauges"] as? [[String: Any]]
                connected = status == "ok" && gauges?.contains { $0["period"] as? String == "月"
                    && ParserUtil.num($0["remaining_pct"]) != nil } == true
                if connected {
                    rollbackBaseline = ["cookie": header, "user_agent": agent]
                    unverifiedCookie = nil
                }
                feedback = connected ? L10n.tr("已连接并同步额度 ✓") :
                    (status == "auth_required" ? nil : L10n.tr("额度同步异常，请稍后重试"))
                onRefresh()
            } catch {
                if let exit = error as? CommandRunner.ExitError, exit.terminationStatus == 2,
                   let body = try? JSONSerialization.jsonObject(with: Data(exit.stdout.utf8)) as? [String: Any],
                   body["error"] as? String == "locked" {
                    unverifiedCookie = header
                    feedback = L10n.tr("后台正在刷新额度，请稍后再试")
                    return
                }
                feedback = L10n.tr("同步失败，请检查余量守护进程后重试")
            }
            // An anonymous landing page must not replace a previously saved login.
            if saved, !connected, let old = rollbackBaseline?["cookie"], let agent = rollbackBaseline?["user_agent"],
               (try? store.read()["cookie"]) == header {
                try? store.save(cookie: old, userAgent: agent)
            }
        }
    }
}

private struct WorkBuddyBrowser: NSViewRepresentable {
    let login: WorkBuddyLogin

    func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        let web = WKWebView(frame: .zero, configuration: config)
        login.web = web
        web.navigationDelegate = login
        web.uiDelegate = login
        web.load(URLRequest(url: URL(string: "https://www.workbuddy.cn")!))
        return web
    }

    func updateNSView(_ web: WKWebView, context: Context) {}
    static func dismantleNSView(_ web: WKWebView, coordinator: ()) {
        web.stopLoading()
        web.navigationDelegate = nil
        web.uiDelegate = nil
    }
}

struct WorkBuddyAuthView: View {
    @StateObject private var login = WorkBuddyLogin()
    let onBack: () -> Void
    let onRefresh: () -> Void

    var body: some View {
        VStack(spacing: 8) {
            HStack {
                Button(action: onBack) { Label(L10n.tr("返回"), systemImage: "chevron.left") }
                Text(L10n.tr("连接 WorkBuddy")).font(.headline)
                Spacer()
                Button(L10n.tr("同步登录态")) { login.sync() }.disabled(login.syncing)
                Button(action: { login.web?.reload() }) { Image(systemName: "arrow.clockwise") }
                    .help(L10n.tr("刷新网页"))
            }
            Text(login.message).font(.caption)
                .foregroundStyle(login.connected ? Color.green : Color.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
            WorkBuddyBrowser(login: login)
                .clipShape(RoundedRectangle(cornerRadius: 10))
        }
        .onAppear { login.onRefresh = onRefresh }
        .padding(12)
        .frame(width: 520, height: 640)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
    }
}
