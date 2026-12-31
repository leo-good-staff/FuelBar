import AppKit
import SwiftUI

private final class AccountFixture: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    static var payload: String?
    static var catalog = ""
    static var catalogStatus = 200
    static var catalogRequests = 0
    static var holdPath: String?
    @MainActor static var release: (() -> Void)?
    static var writes = 0
    static var refreshTimeouts: [TimeInterval] = []
    static var previewStatus = 200
    static var updateTimeout = false
    static var updateFailure: String?
    static var preview = #"{"pools_path":"/fixture/one","pools_revision":"rev1","rotation":{}}"#
    static var body: [String:Any] = [:]
    override func startLoading() {
        guard let payload = Self.payload, let url = request.url else {
            client?.urlProtocol(self, didFailWithError: URLError(.notConnectedToInternet))
            return
        }
        let response: String
        var status = 200
        switch (url.path, request.httpMethod) {
        case ("/v1/pools", "GET"): response = payload
        case ("/v1/pools/refresh-catalog", "POST"):
            Self.catalogRequests += 1
            precondition(request.value(forHTTPHeaderField: "Content-Type") == "application/json")
            precondition(request.timeoutInterval >= 25 && url.query == nil)
            let data: Data?
            if let stream = request.httpBodyStream {
                stream.open()
                defer { stream.close() }
                data = try? JSONSerialization.data(withJSONObject: JSONSerialization.jsonObject(with: stream))
            } else {
                data = request.httpBody
            }
            precondition(data == Data("{}".utf8))
            if Self.catalogStatus == 0 {
                client?.urlProtocol(self, didFailWithError: URLError(.timedOut))
                return
            }
            response = Self.catalog
            status = Self.catalogStatus
        case ("/v1/pools/update", "POST"):
            Self.writes += 1
            if Self.updateTimeout {
                client?.urlProtocol(self, didFailWithError: URLError(.timedOut))
                return
            }
            if let failure = Self.updateFailure {
                status = 503
                response = failure
                break
            }
            var data = request.httpBody
            if let stream = request.httpBodyStream {
                stream.open()
                defer { stream.close() }
                data = try? JSONSerialization.data(withJSONObject: JSONSerialization.jsonObject(with: stream))
            }
            Self.body = (try? JSONSerialization.jsonObject(with: data ?? Data()) as? [String:Any]) ?? [:]
            response = #"{"ok":true,"pools":"# + payload + "}"
        case ("/v1/snapshot", "GET"):
            status = Self.previewStatus
            response = Self.preview
        case ("/v1/snapshot/refresh", "POST"):
            Self.refreshTimeouts.append(request.timeoutInterval)
            response = "{}"
        case ("/health", "GET"): response = "{}"
        default: fatalError("unexpected bridge endpoint")
        }
        let http = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!
        let finish = {
            self.client?.urlProtocol(self, didReceive: http, cacheStoragePolicy: .notAllowed)
            self.client?.urlProtocol(self, didLoad: Data(response.utf8))
            self.client?.urlProtocolDidFinishLoading(self)
        }
        if url.path == Self.holdPath {
            DispatchQueue.main.async { Self.release = finish }
        } else { finish() }
    }
    override func stopLoading() {}
}

@main @MainActor
struct AccountTests {
    static let sample = #"""
    {"schema_version":2,"channels":[
      {"id":"codex","name":"Codex","provider":"codex","detected":true,"account_key":"acc_a",
       "gauges":[{"period":"周","remaining_pct":0}],"accounts":[
         {"account_key":"acc_a","alias":"团队","is_default":true,"gauges":[{"period":"周","remaining_pct":0}]},
         {"account_key":"acc_b","alias":"研究","is_default":false,"gauges":[{"period":"周","remaining_pct":80}],
          "credits":{"remaining":42,"total":100}}]},
     {"id":"agy-gemini","name":"Gemini","provider":"antigravity","detected":true,
      "gauges":[{"period":"周","remaining_pct":0}],"accounts":[
        {"account_key":"acc_a","alias":"团队","is_default":true,"gauges":[{"period":"周","remaining_pct":0}]},
        {"account_key":"acc_b","alias":"研究","error_code":"auth_blocked","gauges":[]}]},
     {"id":"agy-claude","name":"Claude","provider":"antigravity","detected":true,
      "gauges":[{"period":"周","remaining_pct":70}],"accounts":[
        {"account_key":"acc_a","alias":"团队","is_default":true,"gauges":[{"period":"周","remaining_pct":70}]},
        {"account_key":"acc_b","alias":"研究","gauges":[{"period":"周","remaining_pct":35}]}]}
    ]}
    """#

    static let poolsJSON = #"""
    {"ok":true,"revision":"rev1","pools_path":"/fixture/one","channels":[{"channel":"ao-agy","models":["Gemini","Claude"]}],
     "roles":{"worker":[
        {"index":0,"channel":"ao-agy","model":"Gemini","account":"default","resolved_account":"acc_a",
         "weight":1,"enabled":true,"fast":false,"effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":""},
        {"index":1,"channel":"ao-agy","model":"Gemini","account":"acc_a","account_alias":"团队","weight":1,"enabled":true,"fast":false,
         "effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":""}]},
     "model_capabilities":{"ao-agy":{
        "Gemini":{"quota_provider":"agy-gemini","effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":"由模型决定"},
        "Claude":{"quota_provider":"agy-claude","effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":"由模型决定"}}},
     "channel_accounts":{"ao-agy":[
        {"account_key":"acc_a","alias":"团队","is_default":true,"exec_scope":"native_selectable",
         "runtime_lock_basis":"platform_native_lock","runtime_lock_verified":true,"exec_verified":true,
         "buckets":{"agy-gemini":{"remaining_pct":0,"status":"exhausted"},"agy-claude":{"remaining_pct":70,"status":"measured"}}},
        {"account_key":"acc_b","alias":"研究","exec_scope":"inspect_only","exec_verified":false,
         "runtime_lock_basis":"observable_only","runtime_lock_verified":false,"buckets":{}}]}}
    """#

    static func testPoolCatalog() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AccountFixture.self]
        config.timeoutIntervalForRequest = 25
        config.timeoutIntervalForResource = 35
        let loader = DataLoader(injectedSession: URLSession(configuration: config))
        AccountFixture.payload = poolsJSON
        defer {
            AccountFixture.payload = nil
            AccountFixture.holdPath = nil
            AccountFixture.release = nil
        }
        await loader.loadPools()
        let original = loader.pools!
        let expanded = poolsJSON.replacingOccurrences(of: #"["Gemini","Claude"]"#, with: #"["Gemini","Claude","new"]"#)
        func reply(_ pools: String, refreshed: String = #"["ao-agy"]"#, failed: String = "{}") -> String {
            #"{"ok":true,"pools":\#(pools),"catalog_summary":{"refreshed":\#(refreshed),"failed":\#(failed),"skipped":["minimax"]}}"#
        }
        let valid = reply(expanded)
        for (status, body, hint) in [
            (404, valid, "不支持"), (405, valid, "不支持"), (0, valid, "超时"), (503, valid, "失败"),
            (200, "{}", "失败"), (200, valid.replacingOccurrences(of: "true", with: "false"), "失败"),
            (200, reply(expanded.replacingOccurrences(of: "rev1", with: "rev2")), "已更改"),
            (200, reply(expanded.replacingOccurrences(of: "/fixture/one", with: "/fixture/two")), "已更改"),
            (200, reply(expanded, refreshed: "[]", failed: #"{"ao-agy":"timeout"}"#), "失败")
        ] {
            AccountFixture.catalogStatus = status
            AccountFixture.catalog = body
            guard case .failed(let message) = await loader.refreshPoolCatalog() else { fatalError("expected error \(status)") }
            precondition(message.contains(hint) && !message.contains("写入") && loader.pools == original, message)
        }
        var draft = AOPoolDraft(row: original.roles["worker"]![0], pools: original)
        draft.selectModel("Claude", in: original)
        draft.selectAccount("acc_a")
        let filtered = poolsJSON.replacingOccurrences(of: #"["Gemini","Claude"]"#, with: #"["Gemini"]"#)
        AccountFixture.catalog = reply(filtered, refreshed: "[]").replacingOccurrences(of: "minimax", with: "ao-agy")
        let skipped = await loader.refreshPoolCatalog()
        guard skipped == .disabled, let disabled = loader.pools,
              disabled.channels.first?.models == ["Gemini"] else {
            print("FAIL disabled channels must stop contributing catalog candidates")
            exit(1)
        }
        precondition(draft.modelChoices(in: disabled) == ["Claude", "Gemini"] &&
                     draft.request(role: "worker").account == "acc_a" && draft.pinError(in: disabled) == nil)
        AccountFixture.catalog = reply(expanded, failed: #"{"bailian":"timeout"}"#)
        let partial = await loader.refreshPoolCatalog()
        precondition(partial == .partial(1, 1) && loader.pools?.channels.first?.models.last == "new")

        func releaseRequest() async throws -> () -> Void {
            for _ in 0..<200 where AccountFixture.release == nil { try await Task.sleep(for: .milliseconds(10)) }
            let release = AccountFixture.release!
            AccountFixture.release = nil
            AccountFixture.holdPath = nil
            return release
        }
        await loader.loadPools()
        AccountFixture.holdPath = "/v1/pools"
        let oldGet = Task { await loader.loadPools() }
        let releaseGet = try await releaseRequest()
        AccountFixture.catalog = valid
        let success = await loader.refreshPoolCatalog()
        releaseGet()
        await oldGet.value
        precondition(success == .refreshed(1) && loader.pools?.channels.first?.models.last == "new")

        for changed in ["rev1", "/fixture/one"] {
            AccountFixture.payload = poolsJSON
            await loader.loadPools()
            AccountFixture.holdPath = "/v1/pools/refresh-catalog"
            let pending = Task { await loader.refreshPoolCatalog() }
            let finish = try await releaseRequest()
            let count = AccountFixture.catalogRequests
            _ = await loader.refreshPoolCatalog()
            precondition(AccountFixture.catalogRequests == count)
            AccountFixture.payload = poolsJSON.replacingOccurrences(of: changed, with: changed + "-other")
            await loader.loadPools()
            let current = loader.pools
            finish()
            let result = await pending.value
            guard case .failed = result else { fatalError("stale catalog") }
            precondition(loader.pools == current && current != original)
        }
        precondition(AccountFixture.writes == 0)
        print("Catalog POST, summary, failures, concurrent refresh and GET races passed")
    }

    static func coreTranslations() throws {
        let catalog = LocaleCatalog()
        let cancelled = AccountOperationError.from(code: "login_cancelled", isAdd: true)
        let layout = OverviewSession(defaults: UserDefaults(suiteName: UUID().uuidString)!)
        layout.begin()
        layout.startNaming(nil)
        let token = layout.naming!.id
        layout.updateName("未分组", token: token)
        layout.submitName(token)
        precondition(cancelled.localizedDescription == "已取消登录" && layout.notice == "「未分组」是保留名称")
        L10n.install(catalog.snapshot(for: "en"))
        defer { L10n.install(catalog.snapshot(for: "zh-Hans")) }
        precondition(cancelled.localizedDescription == L10n.tr("已取消登录") &&
                     layout.notice == "“Ungrouped” is reserved", "active errors should change language too")
        let help = "仅切换小窗与首页展示哪个账号的余量，不改变 CLI 默认登录账号"
        let source = try String(contentsOfFile: "Sources/AccountManagerView.swift", encoding: .utf8)
        precondition(source.contains(#"selected ? L10n.tr("当前显示") : L10n.tr("设为显示")"#))
        precondition(source.contains(".help(L10n.tr(\"\(help)\"))"))
        precondition(L10n.tr("当前显示") == "Showing" && L10n.tr("设为显示") == "Show in HUD")
        precondition(HUDContextMenu.githubURL.absoluteString == "https://github.com/leo-good-staff/FuelBar")
        precondition(L10n.tr("★ 在 GitHub 点 Star…") == "★ Star on GitHub…")
        precondition(L10n.tr("觉得好用？去 GitHub 点颗 Star 支持开源") == "Enjoying AIQuotaHUD? Star on GitHub")
        precondition(L10n.tr(help) == "Only changes which account's quota the HUD shows. The CLI default login is unchanged.")

        let files = ["AppMain", "DataLoader", "HUDView", "Models", "CapsuleRings", "CapsuleHover",
                     "OverviewCards", "OverviewLayout", "OverviewStore", "OverviewSession", "OverviewEditor",
                     "AccountManagerView", "AccountViewStore"]
        let data = try Data(contentsOf: LocaleCatalog.defaultBuiltin.appendingPathComponent("en.d/core.json"))
        let core = try JSONSerialization.jsonObject(with: data) as! [String: Any]
        let messages = core["messages"] as! [String: String]
        let regex = try NSRegularExpression(pattern: #"\bL10n\.(?:tr|fmt)\s*\(\s*("(?:[^"\\]|\\.)*")"#)
        // Stored alert and error keys are translated at display time. Include them as well.
        let chinese = try NSRegularExpression(pattern: #""([^"\\\n]*[一-龥][^"\\\n]*)""#)
        let wireLabels = ["月", "周", "日", "余", "免保护"]
        var keys = Set<String>()
        for file in files {
            let text = try String(contentsOfFile: "Sources/\(file).swift", encoding: .utf8)
            let code = text.components(separatedBy: "\n").map { $0.components(separatedBy: "//")[0] }.joined(separator: "\n")
            for match in chinese.matches(in: code, range: NSRange(code.startIndex..., in: code)) {
                let key = String(code[Range(match.range(at: 1), in: code)!])
                if !wireLabels.contains(key) { keys.insert(key) }
            }
            for match in regex.matches(in: text, range: NSRange(text.startIndex..., in: text)) {
                let literal = Range(match.range(at: 1), in: text)!
                let key = try JSONDecoder().decode(String.self, from: Data(text[literal].utf8))
                keys.insert(key)
            }
        }
        for key in keys { precondition(messages[key]?.isEmpty == false, "core.json missing \(key)") }
        print("Core localization: \(keys.count) keys covered across \(files.count) files")
    }

    static func main() async throws {
        NSApplication.shared.setActivationPolicy(.prohibited)
        try coreTranslations()
        try await testPoolCatalog()
        candidateAccountLabelRegressions()
        try routingReadableAccountLabelRegressions()
        try overviewLabels()
        let identityFailures = existingAccountRows()
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let views = dir.appendingPathComponent("view-selection/local")
        try FileManager.default.createDirectory(at: views, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let independentFailures = try independentAccounts(root: dir.appendingPathComponent("upgrade"))
        let url = dir.appendingPathComponent("quota-snapshot.json")
        try Data(sample.utf8).write(to: url)
        let file = views.appendingPathComponent("codex.json")
        try Data(#"{"version":1,"account_key":"acc_b","updated_at":"2026-12-20T11:00:00Z"}"#.utf8).write(to: file)
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AccountFixture.self]
        try await languageDuringLogin(in: dir.appendingPathComponent("language"), session: URLSession(configuration: config))
        try await directoryUpdates(in: dir.appendingPathComponent("updates"), session: URLSession(configuration: config))
        try await routingPrewarmRegressions(in: dir.appendingPathComponent("routing-prewarm"),
                                            session: URLSession(configuration: config))
        try await accountPresentation(in: dir.appendingPathComponent("presentation"),
                                      session: URLSession(configuration: config))
        let revokedFailures = try await revokedSnapshots(in: dir, session: URLSession(configuration: config))
        let executable = dir.appendingPathComponent("daemon")
        let script = #"""
        #!/bin/sh
        provider=codex
        case "$*" in
          "accounts list --provider antigravity --json") provider=antigravity; name=研究 ;;
          "accounts list --provider codex --json") name=研究 ;;
          "accounts alias --provider codex --account acc_b --alias 本地 --json") name=本地 ;;
          "accounts alias --provider codex --account acc_b --alias  --json") name="" ;;
          "refresh-now --provider codex --account acc_b --json") sed 's/remaining_pct":80/remaining_pct":64/' "$(dirname "$0")/quota-snapshot.json"; exit ;;
          *) exit 2 ;;
        esac
        echo '{"provider_id":"'"$provider"'","manage_mode":"ao_desktop_managed","quota_scope":"multi_native","exec_scope":"native_selectable","runtime_lock_basis":"observable_only","exec_verified":false,"runtime_lock_verified":false,"accounts":[{"account_key":"acc_a","alias":"团队","org_name":"工作室","source_kind":"ao_managed","is_default":true},{"account_key":"acc_b","alias":"'"$name"'","source_kind":"ao_managed","org_name":"研发组"}]}'
        """#
        try Data(script.utf8).write(to: executable)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
        let pacing = dir.appendingPathComponent("pacing.json")
        try Data(#"{"enabled":false}"#.utf8).write(to: pacing)
        let loader = DataLoader(quotaURL: url, manualSnapshotURL: dir.appendingPathComponent("empty"),
                                pacingConfigURL: pacing,
                                injectedSession: URLSession(configuration: config), accountTool: executable.path)
        defer { loader.stop() }
        loader.refresh()
        for _ in 0..<100 where loader.widget == nil { try await Task.sleep(for: .milliseconds(20)) }
        precondition(loader.pacingSettings.enabled, "offline HUD must ignore routing settings")
        let rotation = AOSnapshotParser.parse(["rotation": [
            "candidates": [["model":"sol","candidate_key":"ao-codex|sol|acc_a"],
                           ["model":"sol","candidate_key":"ao-codex|sol|acc_b"]],
            "preview": [["model":"sol","candidate_key":"ao-codex|sol|acc_b"]]
        ]])
        let ranks = rotation.pool(for: "worker")?.priorityRanks
        guard loader.widget?.channels.first?.minRemaining == 80,
              ranks == ["ao-codex|sol|acc_b":1, "ao-codex|sol|acc_a":2] else {
            print("FAIL expected selected 80 and two account ranks, got", loader.widget?.channels.first?.minRemaining as Any, ranks as Any)
            exit(1)
        }
        precondition(loader.widget?.channels.first?.detailTooltip?.contains("42") == true)
        let store = AccountViewStore(root: dir)
        let root = try JSONSerialization.jsonObject(with: Data(sample.utf8)) as! [String: Any]
        let raw = QuotaSnapshotV2Parser.parse(root)
        try store.select("acc_a", channel: "codex")
        loader.refresh()
        for _ in 0..<100 where loader.widget?.channels.first?.selectedKey != "acc_a" {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(loader.widget?.channels.first?.minRemaining == 0)
        let saved = try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as! [String: Any]
        precondition(Set(saved.keys) == ["version","account_key","updated_at"] && ParserUtil.parseISO(saved["updated_at"]) != nil)
        for (item, mode) in [(file, 0o600), (views, 0o700)] {
            let attrs = try FileManager.default.attributesOfItem(atPath: item.path)
            precondition(attrs[.posixPermissions] as? Int == mode)
        }
        try Data("{".utf8).write(to: file)
        precondition(store.project(raw).channels[0].minRemaining == nil)
        try store.select("removed", channel: "codex")
        precondition(store.project(raw).channels[0].accountIssue == "所选账号已移除")
        var single = raw.channels[0]
        single.accounts.removeFirst()
        let remaining = store.project(WidgetSnapshot(generatedAt: nil, channels: [single])).channels[0]
        precondition(remaining.minRemaining == 80 && !remaining.hasAccountMenu)
        try FileManager.default.removeItem(at: file)
        let legacy = QuotaSnapshotV2Parser.parse(["channels":[["detected":true,"id":"codex","gauges":[["period":"周","remaining_pct":12]]]]])
        precondition(store.project(legacy) == legacy && !FileManager.default.fileExists(atPath: file.path))
        print("Account selection and candidate ranks passed")
        let pools = try JSONDecoder().decode(AOPoolsPayload.self, from: Data(poolsJSON.utf8))
        let rows = pools.roles["worker"]!
        let draft = AOPoolDraft(row: rows[1], pools: pools)
        let change = draft.request(role: "worker")
        let encoded = try JSONSerialization.jsonObject(with: JSONEncoder().encode(change)) as! [String: Any]
        guard encoded["account"] as? String == "acc_a" else {
            print("FAIL fixed account missing in pool request")
            exit(1)
        }
        let options = pools.channelAccounts!["ao-agy"]!
        precondition(options[0].title(provider: pools.capability("ao-agy","Gemini")?.quotaProvider) == "团队 · 0%")
        precondition(options[0].title(provider: pools.capability("ao-agy","Claude")?.quotaProvider) == "团队 · 70%")
        precondition(options[0].title(provider: nil) == "团队 · 未知")
        precondition(draft.pinError(in: pools) == nil)
        var restricted = draft
        restricted.selectAccount("acc_b")
        precondition(restricted.pinError(in: pools) != nil)
        let deletion = restricted.request(role: "worker", delete: true)
        precondition(deletion.index == 1 && deletion.revision == "rev1" && deletion.account == nil)
        restricted.selectAccount("default")
        precondition(restricted.pinError(in: pools) == nil && restricted.request(role: "worker").account == "default")
        precondition(AOPoolDraft(row: rows[0], pools: pools).request(role: "worker").index == 0)
        precondition(AccountText.safe("test" + "@" + "example.invalid") == nil && AccountText.key(String(repeating: "a", count: 16)) == nil)
        let listing = try await loader.accounts(provider: "codex")
        precondition(!listing.capability.canPin && listing.members.count == 2)
        precondition(listing.quota.manage_mode == "ao_desktop_managed" && listing.quota.quota_scope == "multi_native")
        precondition(listing.quota.isolation_verified == nil && listing.members[0].claim_digest == nil)
        let renamed = try await loader.accounts(provider: "codex", alias: ("acc_b", "本地"))
        precondition(renamed.members.last?.alias == "本地" && !FileManager.default.fileExists(atPath: file.path))
        loader.selectAccount("acc_b", channel: "codex")
        for _ in 0..<100 where loader.widget?.channels.first?.selectedKey != "acc_b" { try await Task.sleep(for: .milliseconds(20)) }
        let before = try Data(contentsOf: file)
        await loader.refreshAccount("acc_b", channel: "codex")
        let after = try Data(contentsOf: file)
        precondition(before == after && loader.widget?.channels.first?.minRemaining == 64 && loader.pools == nil)
        try store.select("acc_b", channel: "agy-claude")
        try store.select("acc_b", channel: "agy-gemini")
        let failed = store.project(raw)
        precondition(failed.channels[1].minRemaining == nil && failed.channels[1].alert?.badge == "需重登")
        precondition(failed.channels[2].minRemaining == 35 && failed.channels[0].minRemaining == 80)
        try store.select("acc_a", channel: "agy-gemini")
        let rings = CapsuleRing.project(widget: store.project(raw), layout: OverviewLayout(), ao: nil, aoOnline: false)
        precondition(rings.map(\.remaining) == [80,0,35] && rings[1].help.contains("团队"))
        loader.refresh()
        for _ in 0..<100 where loader.widget?.channels.last?.selectedKey != "acc_b" {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(loader.widget?.channels.map(\.minRemaining) == [80,0,35])
        if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] {
            try await preview(loader, pools: pools, prefix: path)
        }
        AccountFixture.payload = poolsJSON
        await loader.loadPools()
        let fixed = await loader.updatePoolEntry(change)
        precondition(fixed == nil && AccountFixture.writes == 1)
        for _ in 0..<100 where loader.ao == nil { try await Task.sleep(for: .milliseconds(20)) }
        precondition(loader.ao != nil)
        restricted.selectAccount("acc_b")
        let error = await loader.updatePoolEntry(restricted.request(role: "worker"))
        precondition(error?.contains("不能固定") == true && AccountFixture.writes == 1)
        AccountFixture.payload = poolsJSON.replacingOccurrences(of: "/fixture/one", with: "/fixture/two")
        await loader.loadPools()
        let mismatch = await loader.updatePoolEntry(change)
        precondition(mismatch?.contains("不一致") == true && AccountFixture.writes == 1)
        AccountFixture.payload = poolsJSON.replacingOccurrences(of: "rev1", with: "rev2")
        await loader.loadPools()
        let stale = await loader.updatePoolEntry(deletion)
        precondition(stale?.contains("已更改") == true && AccountFixture.writes == 1)
        try await regressions(dir: dir, loader: loader)
        try await refreshTimeoutRegressions(dir: dir, loader: loader)
        try await addRemoveAccountRegressions(dir: dir, session: URLSession(configuration: config))
        try await loginFlowRegressions(dir: dir, session: URLSession(configuration: config))
        try FileManager.default.removeItem(at: url)
        loader.refresh()
        for _ in 0..<100 where loader.widget != nil { try await Task.sleep(for: .milliseconds(20)) }
        if loader.widget != nil { print("FAIL independent-accounts revoked snapshot retained") }
        if independentFailures + revokedFailures + identityFailures > 0 || loader.widget != nil { exit(1) }
        print("independent-accounts passed")
        print("Account directory, targeted refresh, isolated model buckets and pin controls passed")
    }

    static func overviewLabels() throws {
        typealias Row = [String: Any]
        let email = "usr10042991234" + "@" + "example.com"
        let first: Row = ["account_key": "acc_a"]
        let second: Row = ["account_key": "acc_b"]
        let named: Row = ["account_key": "acc_b", "email": email, "org_name": "组织"]
        func account(_ rows: [Row], _ members: [Row] = [], key: String = "acc_b") throws -> OverviewAccount {
            var row: Row = ["id": "codex", "detected": true]
            if !rows.isEmpty { row["accounts"] = rows; row["account_key"] = key }
            let card = QuotaSnapshotV2Parser.parse(["channels": [row]]).channels[0]
            let data = try JSONSerialization.data(withJSONObject: ["provider_id": "codex", "accounts": members])
            return OverviewAccount(channel: card, directory: try JSONDecoder().decode(AccountDirectory.self, from: data))
        }
        let multi = try account([first, second], [first, named])
        precondition(multi.compactAccountLabel(maxPrefix: 8) == "usr10042..." && multi.email == email)
        precondition(multi.compactAccountLabel(maxPrefix: 12) == "usr100429912...")
        let single = try account([], [["account_key": "default", "email": email, "readonly": true],
                                      ["account_key": "acc_old", "state": "account_missing"]])
        precondition(single.compactAccountLabel(maxPrefix: 8) == "usr10042...")
        let snapshotAlias: Row = ["account_key": "acc_b", "alias": "别名"]
        let cases: [(OverviewAccount, String?)] = try [
            (account([second], [named]), "usr10042..."),
            (account([snapshotAlias], [named]), "别名"),
            (account([second], [["account_key": "acc_b", "alias": "abcdefghij", "email": email]]), "abcdefgh..."),
            (account([first, second], [["account_key": "acc_b", "org_name": "组织"]]), "组织"),
            (account([first, second], key: "acc_a"), "账号1"),
            (account([first, second]), "账号2"),
            (account([first, second], [["account_key": "acc_b", "alias": "acc_b"]]), "账号2"),
            (account([first, second], [["account_key": "acc_b", "alias": "aoa_alpha1", "org_name": "AOA_org99"]]), "账号2"),
            (account([second], [first]), nil), (account([], [first, named]), nil), (account([]), nil)
        ]
        for (item, expected) in cases {
            let label = item.compactAccountLabel(maxPrefix: 8)
            precondition(label == expected && label?.hasPrefix("acc_") != true)
        }

        precondition(multi.headerAccountText(wide: true) == email)
        precondition(multi.headerAccountText(wide: false) == "usr10042991234")
        let lab: Row = ["account_key": "acc_b", "email": "lab@acme.test", "plan": "Pro", "is_default": true]
        let merged = try account([first, second], [first, lab])
        precondition(merged.headerAccountText(wide: true) == "lab@acme.test")
        precondition(merged.headerAccountText(wide: false) == "lab")
        precondition(merged.plan == "Pro" && merged.isDefault)
        let alias = "Research Studio"
        let studio = try account([second], [lab.merging(["alias": alias]) { _, new in new }])
        precondition(studio.headerAccountText(wide: true) == "\(alias) (lab@acme.test)")
        precondition(studio.headerAccountText(wide: false) == alias)
        let readonly = try account([], [lab.merging(["readonly": true]) { _, new in new }])
        precondition(!readonly.isDefault && readonly.plan == "Pro")
        let org = try account([second], [["account_key": "acc_b", "org_name": "Research Studio", "plan": "aoa_hidden"]])
        let anonymous = try account([first, second], [["account_key": "acc_b", "plan": "0123456789abcdef"]])
        let missing = try account([second], [first])
        precondition(org.plan == nil && anonymous.plan == nil && !missing.isDefault)
        for wide in [false, true] {
            precondition(org.headerAccountText(wide: wide) == "Research Studio")
            precondition(anonymous.headerAccountText(wide: wide) == "账号2")
            precondition(missing.headerAccountText(wide: wide) == nil)
        }
    }

    static func directoryUpdates(in dir: URL, session: URLSession) async throws {
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let tool = dir.appendingPathComponent("list")
        let snapshot = dir.appendingPathComponent("quota.json")
        let listing = dir.appendingPathComponent("directory.json")
        try Data("""
        #!/bin/sh
        [ "$1 $2 $3 $4" = "accounts list --provider codex" ] || exit 2
        dir="$(dirname "$0")"
        cat "$dir/directory.json"
        if [ -f "$dir/delay" ]; then
          mv "$dir/delay" "$dir/reading"
          sleep 0.5
        fi
        """.utf8).write(to: tool)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tool.path)
        let loader = DataLoader(quotaURL: snapshot, injectedSession: session, accountTool: tool.path)
        defer { loader.stop() }
        func update(_ key: String, _ alias: String, listed: String) async throws {
            let row = ["account_key": key, "alias": alias]
            try JSONSerialization.data(withJSONObject: ["provider_id": "codex", "accounts": [
                ["account_key": listed, "alias": alias]
            ]]).write(to: listing, options: .atomic)
            try JSONSerialization.data(withJSONObject: ["schema_version": 2, "provider_registry": [["id": "codex"]],
                "channels": [["id": "codex", "detected": true, "account_key": key, "accounts": [row]]]
            ]).write(to: snapshot, options: .atomic)
            loader.refresh()
            for _ in 0..<100 {
                let member = loader.cachedAccountDirectories["codex"]?.members.first
                if member?.id == listed && member?.alias == alias { return }
                try await Task.sleep(for: .milliseconds(20))
            }
            print("FAIL directory did not follow snapshot", alias)
            exit(1)
        }
        try await update("acc_a", "原名", listed: "acc_a")
        try await update("acc_a", "新名", listed: "acc_a")
        try await update("acc_b", "待补齐", listed: "acc_a")
        try await update("acc_b", "待补齐", listed: "acc_b")
        try Data().write(to: dir.appendingPathComponent("delay"))
        let stale = Task { try? await loader.accounts(provider: "codex") }
        let reading = dir.appendingPathComponent("reading")
        for _ in 0..<100 where !FileManager.default.fileExists(atPath: reading.path) {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(FileManager.default.fileExists(atPath: reading.path))
        try await update("acc_b", "最终名", listed: "acc_b")
        _ = await stale.value
        precondition(loader.cachedAccountDirectories["codex"]?.members.first?.alias == "最终名")

        let members = [["account_key": "acc_a", "alias": "acc_a", "email": "usr10042@example.com"],
                       ["account_key": "acc_b", "alias": "团队", "email": "usr10043@example.com"],
                       ["account_key": "acc_c", "org_name": "工作室"],
                       ["account_key": "acc_d", "org_name": "acc_d", "email": "acc_d@example.com"]]
        try JSONSerialization.data(withJSONObject: ["provider_id": "codex", "accounts": members])
            .write(to: listing, options: .atomic)
        _ = try await loader.accounts(provider: "codex")
        let row: [String: Any] = ["id": "codex", "detected": true, "account_key": "acc_a",
                                  "accounts": members.map { ["account_key": $0["account_key"]!,
                                                             "gauges": [["period": "周", "remaining_pct": 28]]] }]
        let card = QuotaSnapshotV2Parser.parse(["channels": [row]]).channels[0]
        let menu = NSHostingView(rootView: VStack { AccountMenuItems(loader: loader, channel: card) }
            .environment(\.accessibilityEnabled, true))
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        panel.contentView = menu
        defer { panel.contentView = nil }
        panel.setContentSize(menu.fittingSize)
        menu.layoutSubtreeIfNeeded()
        let labels = (menu.accessibilityChildren() ?? []).compactMap { ($0 as AnyObject).accessibilityLabel?() }
        let text = labels.joined(separator: "\n")
        guard !text.lowercased().contains("acc_"),
              ["usr10042@example.com", "团队", "工作室", "账号4"].allSatisfy({ text.contains("\($0) · 28%") }) else {
            print("FAIL account menu labels", labels)
            exit(1)
        }
    }

    static func languageDuringLogin(in dir: URL, session: URLSession) async throws {
        let files = FileManager.default
        try files.createDirectory(at: dir, withIntermediateDirectories: true)
        let tool = dir.appendingPathComponent("accounts")
        let snapshot = dir.appendingPathComponent("quota-snapshot.json")
        let started = dir.appendingPathComponent("started")
        let cancelled = dir.appendingPathComponent("cancelled")
        let script = #"""
        #!/bin/sh
        cd "$(dirname "$0")"
        case "$1 $2" in
          "accounts list")
            echo '{"provider_id":"codex","quota_scope":"multi_isolated","manage_mode":"local_registry","isolation_verified":true,"supports_add_remove":true,"accounts":[{"account_key":"acc_a","is_default":true},{"account_key":"acc_b"}]}' ;;
          "accounts login")
            trap 'touch cancelled; exit 2' TERM
            touch started
            for i in $(seq 1 200); do sleep 0.05; done
            exit 2 ;;
          *) exit 2 ;;
        esac
        """#
        try Data(script.utf8).write(to: tool)
        try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tool.path)
        try Data(#"""
        {"schema_version":2,"provider_registry":[{"id":"codex"}],"channels":[
          {"id":"codex","detected":true,"account_key":"acc_a","accounts":[
          {"account_key":"acc_a","is_default":true,"gauges":[{"period":"周","remaining_pct":74}]},
          {"account_key":"acc_b","gauges":[{"period":"周","remaining_pct":26}]}]}]}
        """#.utf8).write(to: snapshot)
        let loader = DataLoader(quotaURL: snapshot, injectedSession: session, accountTool: tool.path)
        let state = HUDState(defaults: UserDefaults(suiteName: UUID().uuidString)!)
        state.collapsed = false
        state.activePage = .toolbox
        state.observeOverview(loader)
        unsetenv("AI_QUOTA_LANG")
        defer {
            setenv("AI_QUOTA_LANG", "zh-Hans", 1)
            L10n.install(LocaleCatalog().snapshot(for: "zh-Hans"))
            loader.stop()
        }
        let prefs = UIPreferencesStore(home: dir, preferred: ["zh-Hans"])
        loader.observePreferences(prefs)
        let root = HUDRootView(loader: loader, state: state,
            toolboxModel: ToolboxModel(store: ToolboxStore(fileURL: dir.appendingPathComponent("tools.json"))),
            totpModel: TOTPModel(store: AccountStore()),
            daemonSettingsModel: DaemonSettingsModel(
                store: DaemonConfigStore(fileURL: dir.appendingPathComponent("daemon.json")), snapshotURL: nil),
            prefs: prefs)
        let host = NSHostingView(rootView: root.environment(\.accessibilityEnabled, true))
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        panel.alphaValue = 0
        panel.ignoresMouseEvents = true
        panel.contentView = host
        panel.setContentSize(host.fittingSize)
        panel.orderFrontRegardless()
        defer { loader.cancelBrowserLogin(); panel.orderOut(nil); panel.contentView = nil }
        func settle() async throws {
            try await Task.sleep(for: .milliseconds(120))
            panel.setContentSize(host.fittingSize)
            host.layoutSubtreeIfNeeded()
            host.displayIfNeeded()
        }
        // SwiftUI scroll areas may omit lazy rows from accessibilityChildren.
        // Hit-test the mounted controls by label, independent of row order and positioning.
        func button(_ title: String) -> AnyObject? {
            for y in stride(from: 4, to: Int(host.bounds.height), by: 6) {
                for x in stride(from: 12, to: Int(host.bounds.width), by: 18) {
                    let point = panel.convertPoint(toScreen: host.convert(NSPoint(x: x, y: y), to: nil))
                    guard let node = host.accessibilityHitTest(point) as AnyObject?,
                          node.accessibilityRole?() == .button,
                          node.accessibilityLabel?()?.hasPrefix(title) == true else { continue }
                    return node
                }
            }
            return nil
        }
        func aliasField(_ view: NSView) -> NSTextField? {
            if let field = view as? NSTextField, field.isEditable { return field }
            return view.subviews.lazy.compactMap(aliasField).first
        }
        func press(_ title: String) async throws {
            // Directory prewarming can finish before the lazy row appears or reload enables it.
            for _ in 0..<20 {
                if let control = button(title), control.isAccessibilityEnabled?() == true {
                    precondition(control.accessibilityPerformPress?() == true, "could not press: \(title)")
                    try await settle()
                    return
                }
                try await settle()
            }
            preconditionFailure("button did not become available: \(title)")
        }
        loader.refresh()
        try await settle()
        try await press("账号管理")
        try await press("+ 登录账号")
        guard let input = aliasField(host) else { fatalError("missing alias field") }
        input.stringValue = "Draft"
        NotificationCenter.default.post(name: NSControl.textDidChangeNotification, object: input)
        try await settle()
        let revision = prefs.revision
        state.selectLanguage("en", prefs: prefs)
        try await settle()
        precondition(prefs.revision > revision && loader.localeRevision == prefs.revision && state.activePage == .toolbox)
        precondition(aliasField(host)?.stringValue == "Draft", "locale change discarded the draft")
        precondition(button("Showing") != nil && button("Show in HUD") != nil)
        precondition(button("Show in HUD")?.accessibilityHelp?() ==
                     "Only changes which account's quota the HUD shows. The CLI default login is unchanged.")
        try await press("Sign In via Browser")
        for _ in 0..<20 where !files.fileExists(atPath: started.path) { try await settle() }
        precondition(files.fileExists(atPath: started.path) && button("Cancel Sign-In") != nil)
        try prefs.select("zh-Hans")
        try await settle()
        precondition(button("取消登录") != nil && !files.fileExists(atPath: cancelled.path))
        try await press("取消登录")
        for _ in 0..<20 where !files.fileExists(atPath: cancelled.path) { try await settle() }
        precondition(files.fileExists(atPath: cancelled.path), "explicit cancel still terminates the login")
        let failed = HUDState(defaults: UserDefaults(suiteName: UUID().uuidString)!)
        try prefs.select("en")
        let beforeFailure = prefs.revision
        try Data("{".utf8).write(to: dir.appendingPathComponent("ui-preferences.json"))
        failed.selectLanguage("zh-Hans", prefs: prefs)
        precondition(failed.languageError == "Cannot parse ui-preferences.json. Fix or remove it and try again.")
        precondition(prefs.selection == "en" && prefs.revision == beforeFailure)
        print("Mounted toolbox preserved the draft and browser login during language changes")
    }

    static func accountPresentation(in dir: URL, session: URLSession) async throws {
        let files = FileManager.default
        try files.createDirectory(at: dir, withIntermediateDirectories: true)
        let tool = dir.appendingPathComponent("accounts")
        let snapshot = dir.appendingPathComponent("quota-snapshot.json")
        let email = "longaccount987654321@privaterelay.example.test"
        let script = """
        #!/bin/sh
        dir="$(dirname "$0")"
        [ "$1 $2 $3" = "accounts list --provider" ] || exit 2
        touch "$dir/$4.started"
        for i in $(seq 1 100); do
          [ -e "$dir/ready" ] && break
          sleep 0.05
        done
        echo '{"provider_id":"'"$4"'","accounts":[{"account_key":"default","readonly":true,"email":"\(email)","plan":"Pro","source_label":"~/.codex"}]}'
        """
        try Data(script.utf8).write(to: tool)
        try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tool.path)
        try Data(#"""
        {"schema_version":2,"provider_registry":[
          {"id":"kimi"},{"id":"codex"},{"id":"antigravity"},{"id":"workbuddy"},{"id":"minimax"}],
         "channels":[{"id":"codex","detected":true,"gauges":[{"period":"周","remaining_pct":87}]},
          {"id":"agy-gemini","detected":true,"name":"Gemini","gauges":[{"period":"周","remaining_pct":27}]},
          {"id":"agy-claude","detected":true,"name":"Claude","gauges":[{"period":"周","remaining_pct":53}]},
          {"id":"workbuddy","detected":true},{"id":"kimi","detected":true}]}
        """#.utf8).write(to: snapshot)
        let loader = DataLoader(quotaURL: snapshot, injectedSession: session, accountTool: tool.path)
        defer { loader.stop() }
        let layout = OverviewLayout(order: [.plugin("kimi"), .channel("agy-claude"), .channel("codex"),
                                            .channel("agy-claude"), .channel("agy-gemini")])
        let manager = AccountManagerView(loader: loader, overviewLayout: layout, onBack: {})
        precondition(!manager.displayedProviders.isEmpty, "no blank panel before the first snapshot")
        precondition(manager.displayedProviders.prefix(2).map(\.providerID) == ["antigravity", "codex"],
                     "use the overview order even before a snapshot arrives")
        loader.refresh()
        let ids = ["antigravity", "codex", "workbuddy", "kimi"]
        func started(_ id: String) -> Bool { files.fileExists(atPath: dir.appendingPathComponent(id + ".started").path) }
        for _ in 0..<100 where !ids.allSatisfy(started) { try await Task.sleep(for: .milliseconds(20)) }
        guard ids.allSatisfy(started), !started("minimax") else {
            print("FAIL expected concurrent prewarm of active account directories")
            exit(1)
        }
        precondition(loader.cachedAccountDirectories.isEmpty)
        precondition(manager.displayedProviders.map(\.providerID) == ids, "stable order before any list returns")
        let agy = loader.activeAccountProviders.first { $0.id == "antigravity" }!
        precondition(manager.channels(for: agy).map(\.id) == ["agy-claude", "agy-gemini"])
        precondition(manager.channels(for: agy).map(\.periodSummary) == ["周 53%", "周 27%"])
        let icons = ChannelIconStore(directory: dir.appendingPathComponent("icons"))
        let sample = manager.environment(\.channelIcons, icons)
            .padding(12).frame(width: 356).background(Color(nsColor: .windowBackgroundColor))
            .environment(\.accessibilityEnabled, true)
        let host = NSHostingView(rootView: sample)
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
        panel.contentView = host
        defer { panel.contentView = nil }
        panel.setContentSize(host.fittingSize)
        func render(_ name: String) throws -> NSBitmapImageRep {
            host.layoutSubtreeIfNeeded()
            let bitmap = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
            host.cacheDisplay(in: host.bounds, to: bitmap)
            if let path = ProcessInfo.processInfo.environment["HUD_TEST_PREVIEW"] {
                try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: path + name + ".png"))
            }
            // Normalize the display profile before colorAt reads the channels as calibrated RGB.
            return bitmap.converting(to: .sRGB, renderingIntent: .default)!
        }
        func containsIcon(_ bitmap: NSBitmapImageRep, matching match: (NSColor) -> Bool) -> Bool {
            for y in stride(from: 0, to: bitmap.pixelsHigh, by: 2) {
                for x in stride(from: 0, to: bitmap.pixelsWide / 8, by: 2) {
                    if let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.sRGB), match(color) { return true }
                }
            }
            return false
        }
        let cold = try render("directories-cold")
        precondition(containsIcon(cold) { $0.redComponent > 0.75 && $0.blueComponent < 0.45 },
                     "Claude vector visible before the directory responds")
        try Data().write(to: dir.appendingPathComponent("ready"))
        for _ in 0..<100 where loader.cachedAccountDirectories.count < ids.count {
            try await Task.sleep(for: .milliseconds(20))
        }
        let warm = AccountManagerView(loader: loader, overviewLayout: layout, onBack: {})
        precondition(warm.displayedProviders.map(\.providerID) == ids)
        precondition(warm.displayedProviders.allSatisfy { $0.members.first?.email == email })
        precondition(manager.channels(for: agy).allSatisfy { loader.overviewAccount(for: $0).email == email })
        func titlePixels(_ text: some View) -> Data {
            let rendered = ImageRenderer(content: text.frame(width: 314, alignment: .leading))
            rendered.scale = 2
            return NSBitmapImageRep(cgImage: rendered.cgImage!).representation(using: .png, properties: [:])!
        }
        let full = Text(verbatim: email).font(.system(size: 10.5, weight: .medium)).fixedSize()
        precondition(titlePixels(AccountMemberTitle(title: email)) == titlePixels(full),
                     "full mailbox at 356pt with panel, scroll and card insets")
        try await Task.sleep(for: .milliseconds(150))
        let builtIn = try render("directories-warm")
        let replacement = dir.appendingPathComponent("custom.png")
        let image = ImageRenderer(content: Color(red: 0, green: 1, blue: 0).frame(width: 20, height: 20)).cgImage!
        try NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])!.write(to: replacement)
        try icons.replace("agy-claude", with: replacement)
        try await Task.sleep(for: .milliseconds(100))
        let custom = try render("directories-custom")
        func brightGreen(_ color: NSColor) -> Bool {
            color.greenComponent > 0.9 && color.redComponent < 0.1 && color.blueComponent < 0.1
        }
        precondition(!containsIcon(builtIn, matching: brightGreen) && containsIcon(custom, matching: brightGreen),
                     "open account panel follows icon changes")
        print("Account prewarm, first frame, layout order, mailbox and live icon checks passed")
    }

    static func revokedSnapshots(in dir: URL, session: URLSession) async throws -> Int {
        let single = #"""
        {"schema_version":2,"channels":[{"id":"codex","detected":true,"gauges":[{"period":"周","remaining_pct":80}]}]}
        """#
        let issue = #"{"schema_version":2,"channels":[{"id":"codex","detected":true,"accounts":[]}]}"#
        let legacy = #"{"entries":[{"provider":"codex","secondary":{"usedPercent":7,"windowMinutes":10080}}]}"#
        let fm = FileManager.default
        var failures = 0
        for (scenario, initial) in [("multi-quarantine", sample), ("single-quarantine", single),
                                    ("single-registry", single), ("multi-memory", sample), ("issue-invalid", issue)] {
            let root = dir.appendingPathComponent(scenario)
            try fm.createDirectory(at: root, withIntermediateDirectories: true)
            let url = root.appendingPathComponent("quota-snapshot.json")
            let manual = root.appendingPathComponent("manual-widget-snapshot.json")
            try Data(initial.utf8).write(to: url)
            if scenario != "single-quarantine" { try Data(legacy.utf8).write(to: manual) }
            let loader = DataLoader(quotaURL: url, manualSnapshotURL: manual, injectedSession: session)
            defer { loader.stop() }
            loader.refresh()
            for _ in 0..<100 where loader.widget == nil { try await Task.sleep(for: .milliseconds(20)) }
            let first = loader.widget?.channels.first
            if initial == single { precondition(first?.accounts.isEmpty == true && first?.minRemaining == 80) }
            else if initial == issue { precondition(first?.accountIssue != nil) }
            else { precondition(first?.accounts.count == 2) }
            if scenario.hasSuffix("-quarantine") {
                try fm.moveItem(at: url, to: root.appendingPathComponent("quota-snapshot.corrupt-1734950000.json"))
            } else if scenario == "issue-invalid" {
                try Data(#"{"schema_version":2,"channels":false}"#.utf8).write(to: url)
            } else {
                if scenario == "single-registry" {
                    let provider = root.appendingPathComponent("accounts/codex")
                    try fm.createDirectory(at: provider, withIntermediateDirectories: true)
                    try Data("{}".utf8).write(to: provider.appendingPathComponent("local-registry.json"))
                }
                try fm.removeItem(at: url)
            }
            loader.refresh()
            for _ in 0..<100 where loader.widget != nil { try await Task.sleep(for: .milliseconds(20)) }
            if let stale = loader.widget {
                print("FAIL independent-accounts", scenario, "retained", stale.channels.first?.minRemaining as Any)
                failures += 1
            }
        }
        return failures
    }

    static func existingAccountRows() -> Int {
        var failures = 0
        func check(_ ok: Bool, _ name: String) {
            if !ok { failures += 1; print("FAIL", name) }
        }
        let mailbox = "dev" + "@example.test"
        let desk = "desk-support" + "@example.test"
        let taskForce = "user" + "@task-force.example.test"
        check(AccountText.email(mailbox) == mailbox, "plain mailbox survives")
        check(AccountText.email(desk) == desk, "hyphenated local part survives")
        check(AccountText.email(taskForce) == taskForce, "hyphenated domain label survives")
        check(AccountText.email("first.last+tag" + "@sub.example.test") != nil, "dotted mailbox survives")
        check(AccountText.email("user" + "@research.institute.test") != nil, "multi-level domain survives")
        check(AccountText.email("user" + "@research.example.test") != nil, "short multi-level domain survives")
        check(AccountText.email("person+0123456789abcdef" + "@example.test") == nil, "long hex run rejected")
        for (bad, why) in [
            ("bad space" + "@example.test", "whitespace rejected"),
            ("line\nbreak" + "@example.test", "newline rejected"),
            ("a" + "@localhost", "single label domain rejected"),
            ("two" + "@a" + "@example.test", "double separator rejected"),
            ("user" + "@-bad.example.test", "leading hyphen label rejected"),
            ("user" + "@bad-.example.test", "trailing hyphen label rejected"),
            (".lead" + "@example.test", "leading dot rejected"),
            ("trail." + "@example.test", "trailing dot rejected"),
            ("double..dot" + "@example.test", "consecutive dots rejected"),
            ("colon:part" + "@example.test", "illegal local character rejected"),
            ("sk-" + "abcdefghijklmnopqrstuvwx", "token prefix rejected"),
            ("Bearer " + "abcdefghijklmnopqrst", "authorization header rejected"),
            ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefgh" + "@example.test",
             "jwt shaped local part rejected"),
            ("0123456789abcdef01" + "@example.test", "long hex run rejected"),
            (String(repeating: "x", count: 65) + "@example.test", "over-long local part rejected"),
        ] {
            check(AccountText.email(bad) == nil, why)
        }
        check(AccountText.email(nil) == nil && AccountText.email("") == nil, "empty rejected")
        check(AccountText.source("~/.codex") == "~/.codex", "home directory source")
        check(AccountText.source("隔离槽位 (slot-0123456789ab)") != nil, "managed slot source")
        check(AccountText.source("本机 WorkBuddy 会话") != nil, "session source")
        check(AccountText.source("sk-" + "abcdefghijklmnopqrst") == nil, "token-like source rejected")
        check(AccountText.source("SK-" + "ABCDEFGHIJKLMNOP") == nil, "upper-case token source rejected")

        let synthetic = #"""
        {"provider_id":"codex","quota_scope":"multi_isolated","manage_mode":"local_registry","accounts_error":null,
         "accounts":[{"account_key":"default","alias":"","source_kind":"codex_default","is_default":true,
                      "state":"active","identity_verified":false,"readonly":true,"email":"dev@example.test",
                      "plan":"Pro","org_name":"Studio","source_label":"~/.codex"}]}
        """#
        let writeResponse = #"""
        {"provider_id":"codex","quota_scope":"multi_isolated","manage_mode":"local_registry","accounts_error":null,
         "accounts":[{"account_key":"acc_a","alias":"研发","org_name":"东区","is_default":true,"state":"active"}]}
        """#
        let listed = #"""
        {"provider_id":"codex","quota_scope":"multi_isolated","manage_mode":"local_registry","accounts_error":null,
         "accounts":[{"account_key":"acc_a","alias":"研发","org_name":"东区","is_default":true,"state":"active",
                      "email":"dev@example.test","plan":"Pro","source_label":"~/.codex","readonly":false}]}
        """#
        guard let defaultDirectory = try? JSONDecoder().decode(AccountDirectory.self, from: Data(synthetic.utf8)),
              let defaultMember = defaultDirectory.members.first,
              let written = try? JSONDecoder().decode(AccountDirectory.self, from: Data(writeResponse.utf8)),
              let fresh = try? JSONDecoder().decode(AccountDirectory.self, from: Data(listed.utf8)),
              let writtenMember = written.members.first,
              let freshMember = fresh.members.first else {
            print("FAIL directory decode")
            return failures + 1
        }
        check(defaultDirectory.members.count == 1 && defaultMember.id == "default" && defaultMember.readonly,
              "synthetic default is read-only")
        check(!defaultMember.showsWriteActions && writtenMember.showsWriteActions && !freshMember.readonly,
              "only registered members expose write actions")
        check(defaultMember.email == mailbox && defaultMember.plan == "Pro" && defaultMember.sourceLabel == "~/.codex",
              "synthetic default carries identity")
        check(defaultMember.is_default == true && defaultMember.state == "active" && defaultMember.name.alias == nil,
              "synthetic defaults")
        check(writtenMember.email == nil && writtenMember.plan == nil && writtenMember.sourceLabel == nil,
              "write response stays free of identity fields")
        check(freshMember.email == mailbox && freshMember.plan == "Pro" && freshMember.sourceLabel == "~/.codex",
              "read-only listing restores identity fields")
        check(writtenMember.signature != freshMember.signature, "poll signature notices identity changes")
        let merged = AccountDirectoryRefresh.merged([written], fresh: fresh, providerID: "codex")
        check(merged.count == 1 && merged[0].members.first?.email == mailbox,
              "fresh listing replaces the write response")
        check(AccountDirectoryRefresh.merged([written], fresh: nil, providerID: "codex")[0].members.first?.email == nil,
              "a failed re-read keeps the previous directory")
        check(AccountDirectoryRefresh.merged([written], fresh: fresh, providerID: "kimi")[0].members.first?.email == nil,
              "a listing for another provider never replaces this one")

        let registered = #"""
        {"provider_id":"codex","accounts":[{"account_key":"acc_a","alias":"研发","org_name":"东区"}]}
        """#
        if let rows = try? JSONDecoder().decode(AccountDirectory.self, from: Data(registered.utf8)).members.first {
            check(!rows.readonly && rows.email == nil && rows.plan == nil && rows.sourceLabel == nil,
                  "registered member defaults")
        } else {
            print("FAIL registered member decode"); failures += 1
        }
        let hostile = #"""
        {"provider_id":"codex","accounts":[{"account_key":"acc_b","email":"bad space@example.test",
                                            "plan":"sk-abcdefghijklmnopqrst","source_label":"~/.codex"}]}
        """#
        if let row = try? JSONDecoder().decode(AccountDirectory.self, from: Data(hostile.utf8)).members.first {
            check(row.email == nil && row.plan == nil && row.sourceLabel == "~/.codex", "hostile fields filtered")
        } else {
            print("FAIL hostile member decode"); failures += 1
        }

        let single = QuotaSnapshotV2Parser.parse(["channels":[["id":"codex","detected":true,
            "gauges":[["period":"周","remaining_pct":83],["period":"5h","remaining_pct":33]]]]]).channels[0]
        check(single.periodSummary == "周 83% · 5h 33%", "live per-period summary")
        check(single.showsLiveFallback(for: "default", removed: false), "default row reads the channel itself")
        check(!single.showsLiveFallback(for: "acc_a", removed: false), "registered row keeps its own reading")
        check(!single.showsLiveFallback(for: "default", removed: true), "removed row never falls back")
        let unmeasured = QuotaSnapshotV2Parser.parse(["channels":[["id":"kimi","detected":true,
            "gauges":[["period":"月"]]]]]).channels[0]
        check(unmeasured.periodSummary == "未知", "unmeasured channel stays unknown")
        return failures
    }

    static func independentAccounts(root: URL) throws -> Int {
        var failures = 0
        func check(_ ok: Bool, _ name: String) {
            if !ok { failures += 1; print("FAIL independent-accounts", name) }
        }
        let views = root.appendingPathComponent("view-selection")
        try FileManager.default.createDirectory(at: views, withIntermediateDirectories: true)
        let old = Data(#"{"version":1,"account_key":"acc_old","updated_at":"2026-12-20T11:00:00Z"}"#.utf8)
        let ids = ["codex", "agy-gemini", "agy-claude"]
        for id in ids { try old.write(to: views.appendingPathComponent(id + ".json")) }
        let store = AccountViewStore(root: root)
        let raw = QuotaSnapshotV2Parser.parse(try JSONSerialization.jsonObject(with: Data(sample.utf8)) as! [String: Any])
        check(store.project(raw).channels[0].selectedKey == "acc_a", "ignore legacy choice")
        try store.select("acc_b", channel: "codex")
        let native = views.appendingPathComponent("local/codex.json")
        check(FileManager.default.fileExists(atPath: native.path), "separate native choice")
        for id in ids {
            let data = try Data(contentsOf: views.appendingPathComponent(id + ".json"))
            let choice = try JSONSerialization.jsonObject(with: data) as! [String: Any]
            check(data == old && choice["account_key"] as? String == "acc_old", "rollback reads original \(id)")
        }
        let upgraded = AccountViewStore(root: root).project(raw).channels[0]
        check(upgraded.selectedKey == "acc_b" && upgraded.minRemaining == 80, "upgrade again")
        try store.select("acc_gone", channel: "codex")
        let missing = store.project(raw).channels[0]
        check(missing.accountIssue == "所选账号已移除" && missing.selectedKey == nil && missing.gauges.isEmpty,
              "do not silently switch to default")
        let single = QuotaSnapshotV2Parser.parse(["channels":zip(ids, [12, 46, 71]).map { id, pct in
            ["id":id, "detected":true, "gauges":[["period":"周","remaining_pct":pct]]] as [String: Any]
        }])
        let current = store.project(single).channels
        check(current.map(\.minRemaining) == [12, 46, 71] && current.allSatisfy {
            $0.gauges.map(\.period) == ["周"] && $0.accounts.isEmpty && !$0.hasAccountMenu && $0.selectedKey == nil
        }, "anonymous Codex and both AGY buckets show only current week")
        for id in ids {
            check(try Data(contentsOf: views.appendingPathComponent(id + ".json")) == old, "preserve \(id)")
        }
        let blocked = QuotaSnapshotV2Parser.parse(["channels":[
            ["id":"codex","detected":true,"accounts":[["account_key":"acc_gone","identity_verified":false,
             "error_code":"isolation_unverified","gauges":[["period":"周","remaining_pct":91]]]]]
        ]])
        let failed = store.project(blocked).channels[0]
        check(failed.alert?.badge == "隔离未证" && failed.minRemaining == nil, "unverified isolation clears stale quota")
        check(current.allSatisfy { $0.accountModeLabel == "本机默认单号" }, "anonymous label")
        check(upgraded.accountModeLabel != "逐号已证" && upgraded.accounts[0].claimDigest == nil, "legacy lacks proof")
        let digest = "v1:01234567-89abcdef-01234567-89abcdef"
        let info: [String: Any] = ["provider_id":"codex","id":"codex","quota_scope":"multi_isolated",
            "manage_mode":"local_registry","isolation_verified":true,"supports_add_remove":true]
        let member: [String: Any] = ["account_key":"acc_gone","identity_verified":true,"claim_digest":digest,
                                      "gauges":[["period":"周","remaining_pct":81]]]
        let data = try JSONSerialization.data(withJSONObject: info.merging(["accounts":[member]]) { _, new in new })
        let listing = try JSONDecoder().decode(AccountDirectory.self, from: data)
        check(listing.quota.quota_scope == "multi_isolated" && listing.quota.manage_mode == "local_registry" &&
              listing.quota.isolation_verified == true && listing.quota.supports_add_remove == true &&
              listing.members.first?.claim_digest == digest, "local account directory")
        let verified = store.project(QuotaSnapshotV2Parser.parse(["provider_registry":[info],"channels":[
            ["id":"codex","detected":true,"accounts":[member]]
        ]]))
        check(verified.providerRegistry.first?.quota == listing.quota &&
              verified.channels[0].accounts.first?.claimDigest == digest &&
              verified.channels[0].accountModeLabel == "逐号已证", "verified account and snapshot capabilities")
        var unverified = info
        unverified["isolation_verified"] = false
        let unsafe = store.project(QuotaSnapshotV2Parser.parse(["provider_registry":[unverified],"channels":[
            ["id":"codex","detected":true,"accounts":[member]]
        ]])).channels[0]
        check(unsafe.alert?.badge == "隔离未证" && unsafe.minRemaining == nil, "unverified provider overrides stale member")
        let numeric = Data(#"""
        {"provider_registry":[{"id":"codex","isolation_verified":0,"supports_add_remove":1}],
         "channels":[{"id":"codex","detected":true,"accounts":[{"account_key":"acc_gone","identity_verified":1}]}]}
        """#.utf8)
        let parsed = store.project(QuotaSnapshotV2Parser.parse(try JSONSerialization.jsonObject(with: numeric) as! [String: Any]))
        check(parsed.providerRegistry[0].quota.isolation_verified == nil &&
              parsed.providerRegistry[0].quota.supports_add_remove == nil &&
              parsed.channels[0].accounts[0].identityVerified == nil &&
              parsed.channels[0].accountModeLabel != "逐号已证", "numeric values are not verification flags")
        let agy = try JSONDecoder().decode(AccountDirectory.self, from: Data(#"""
        {"provider_id":"antigravity","accounts":[],"quota_scope":"single_only","manage_mode":"local_registry",
         "isolation_verified":false,"supports_add_remove":false}
        """#.utf8))
        check(agy.standalone && !agy.failed && agy.quota.supports_add_remove == false, "AGY is single only")
        let empty = store.project(QuotaSnapshotV2Parser.parse(["channels":[
            ["id":"codex","detected":true,"accounts":[],"gauges":[["period":"周","remaining_pct":91]]]
        ]])).channels[0]
        check(empty.minRemaining == nil && empty.accountIssue != nil, "empty membership is not anonymous")
        let source = try String(contentsOfFile: "Sources/AccountManagerView.swift", encoding: .utf8)
        check(!source.contains("Orchestrator") && !source.contains("桌面托管"), "no desktop management requirement")
        for text in ["正在查看", "切看", "切看不改变登录", "支持多账号隔离", "当前仅支持单账号", "本机默认单号", "当前单号",
                     "当前使用中", "来源：", "Button(\"更新\")", "Button(\"重新读取\")", ".truncationMode(.middle)"] {
            check(!source.contains(text), "obsolete account presentation: \(text)")
        }
        for text in ["隔离未证", "重新读取账号列表", "刷新余量", "当前显示", "设为显示",
                     #".accessibilityLabel(L10n.tr("更新"))"#, #".accessibilityLabel(L10n.tr("重新读取"))"#] {
            check(source.contains(text), "missing account presentation: \(text)")
        }
        return failures
    }

    static func regressions(dir: URL, loader: DataLoader) async throws {
        var failures = 0, assertions = 0
        func check(_ ok: Bool, _ name: String) {
            assertions += 1
            if !ok { failures += 1; print("FAIL", name) }
        }
        for (id, error) in [("kimi","unsupported"), ("minimax","unsupported"), ("workbuddy","unsupported"),
                            ("alibabatokenplan","unsupported"), ("codex","source_missing"), ("codex","timeout")] {
            let data = try JSONSerialization.data(withJSONObject: ["provider_id":id,"accounts":[],"accounts_error":error])
            let listing = try JSONDecoder().decode(AccountDirectory.self, from: data)
            check(listing.failed == (error == "timeout"), "\(id) \(error)")
        }

        let directory = #"""
        {"provider_id":"codex","manage_mode":"ao_desktop_managed","accounts_error":"source_missing","accounts":[
          {"account_key":"acc_a","alias":"研发","org_name":"东区","state":"account_missing"},
          {"account_key":"acc_b","alias":"研发","org_name":"东区","state":"auth_blocked"}]}
        """#
        let managed = try JSONDecoder().decode(AccountDirectory.self, from: Data(directory.utf8))
        check(managed.failed && managed.members.map(\.removed) == [true, false], "removed vs blocked")
        let names = managed.members.map(\.name)
        check(names[0].label(among: names) == "研发 · 东区 · acc_a", "directory label")
        let cleared = try await loader.accounts(provider:"codex", alias:("acc_b",""))
        check(cleared.members.last?.alias == "", "clear alias")
        await loader.refreshAccount("acc_a", channel:"codex")
        check(loader.accountError(channel:"codex", key:"acc_a") != nil &&
              loader.accountError(channel:"codex", key:"acc_b") == nil, "isolated refresh error")
        let store = AccountViewStore(root: dir)
        let file = dir.appendingPathComponent("view-selection/local/codex.json")
        try FileManager.default.removeItem(at: file)
        typealias Row = [String: Any]
        let removed: Row = ["account_key":"acc_a","error_code":"account_missing","is_default":true]
        let b: Row = ["account_key":"acc_b","alias":"研发","org_name":"东区","gauges":[["period":"周","remaining_pct":62]]]
        var c = b
        c["account_key"] = "acc_c"
        c["org_name"] = "西区"
        func card(_ members: [Row]?, key: String? = "acc_a", error: String? = nil) -> ChannelQuota {
            var row: Row = ["id":"codex","detected":true,"gauges":[["period":"周","remaining_pct":99]]]
            row["accounts"] = members
            row["account_key"] = key
            row["accounts_error"] = error
            return store.project(QuotaSnapshotV2Parser.parse(["channels":[row]])).channels[0]
        }
        let survivor = card([removed,b])
        check(survivor.minRemaining == 62 && survivor.accounts.map(\.id) == ["acc_b"] && !survivor.hasAccountMenu,
              "only survivor")
        check(card([b,c], key:"acc_b").minRemaining == 62 && !FileManager.default.fileExists(atPath:file.path),
              "no choice follows default without writing")
        check(card([b], key:nil, error:"timeout").minRemaining == nil, "failed list without default")
        check(card([removed]).minRemaining == nil && card([removed]).accounts.isEmpty, "all removed")
        check(card([removed,b,c]).minRemaining == nil, "multiple survivors")
        check(card([b,c], key: nil).minRemaining == nil, "no default")
        check(card([b,c], key:"acc_b", error:"timeout").minRemaining == 62, "explicit default under error")
        check(card([removed,b], error:"timeout").accountIssue == "账号列表不可用", "directory error")
        try store.select("acc_b", channel:"codex")
        check(card([removed,b,c]).accountIssue == nil, "valid saved B")
        check(card(nil, key:nil).minRemaining == 99, "legacy single")
        check(card([b,b]).minRemaining == nil, "duplicate key")
        for (status, badge) in [("timeout","刷新超时"),("auth_blocked","需重登")] {
            let current = card([removed, ["account_key":"acc_b","status":status], c])
            check(current.alert?.badge == badge && current.selectedKey == "acc_b", "\(status)")
        }
        check(card([removed,c], error:"timeout").accountIssue == "账号列表不可用", "saved under error")
        check(card([removed,c]).selectedKey == "acc_c" && card([removed,b,c]).selectedKey == "acc_b",
              "fallback leaves selection intact")
        check(card([b,c]).displayName.contains("东区"), "organization")
        c["org_name"] = "东区"
        check(card([b,c]).displayName.contains("acc_b"), "same name and organization")
        let candidates = ["acc_b","acc_c"].map { ["model":"sol","resolved_account":$0,"account_alias":"研发",
                                                   "org_name":"东区","candidate_key":"ao-codex|sol|" + $0] }
        let routing = AOSnapshotParser.parse(["rotation":["candidates":candidates]])
        let candidateLabels = routing.candidates.compactMap(\.accountLabel)
        check(Set(candidateLabels) == ["研发 · 账号1", "研发 · 账号2"] &&
              candidateLabels.allSatisfy { !$0.lowercased().contains("acc_") && !$0.lowercased().contains("aoa_") },
              "candidate names")
        try FileManager.default.removeItem(at: file)
        try FileManager.default.createDirectory(at: file, withIntermediateDirectories: false)
        check(card([b,c]).minRemaining == nil, "unreadable choice")
        try FileManager.default.removeItem(at: file)

        let unsafe = AccountName("acc_b", alias: "name" + "@mail.invalid", organization: String(repeating:"a", count:16))
        check(unsafe.label(among:[]) == "acc_b", "unsafe identity")
        let twins = poolsJSON.replacingOccurrences(of: #""alias":"团队""#, with: #""alias":"研发","org_name":"东区""#)
            .replacingOccurrences(of: #""alias":"研究""#, with: #""alias":"研发","org_name":"东区""#)
            .replacingOccurrences(of: #""buckets":{}"#, with: #""buckets":{"agy-gemini":{"remaining_pct":0}}"#)
        let duplicateNames = try JSONDecoder().decode(AOPoolsPayload.self, from: Data(twins.utf8))
        let options = duplicateNames.channelAccounts!["ao-agy"]!
        check(options.map { $0.title(provider:"agy-gemini", among: options) } ==
              ["研发 · 账号1 · 0%", "研发 · 账号2 · 0%"], "equal quota menu")
        check(duplicateNames.bindingLabel(duplicateNames.roles["worker"]![1]) == "固定 研发 · 账号1",
              "fixed summary")
        let revision = Array(repeating:"abc01234", count:8).joined(separator:"-")
        let modern = poolsJSON.replacingOccurrences(of: "rev1", with: revision)
        let before = AccountFixture.writes
        let sourceless = modern.replacingOccurrences(of: #""pools_path":"/fixture/one","#, with:"")
        AccountFixture.payload = sourceless
        AccountFixture.preview = #"{"rotation":{}}"#
        await loader.loadPools()
        let missing = loader.pools!
        let noPath = AOPoolDraft(row: missing.roles["worker"]![0], pools: missing).request(role:"worker")
        let missingError = await loader.updatePoolEntry(noPath)
        check(missingError != nil && AccountFixture.writes == before, "modern pools missing path")
        AccountFixture.payload = modern
        await loader.loadPools()
        let pools = loader.pools!
        let request = AOPoolDraft(row: pools.roles["worker"]![1], pools: pools).request(role:"worker")
        for response in [#"{"error":"POOLS_SOURCE_MISMATCH","rotation":{"state":"unavailable"}}"#,
                         #"{"rotation":{}}"#, #"{"pools_path":"/fixture/two"}"#,
                         #"{"pools_path":"/fixture/one","pools_revision":"stale"}"#] {
            AccountFixture.preview = response
            let error = await loader.updatePoolEntry(request)
            check(error != nil && AccountFixture.writes == before, "rejected before POST")
        }
        let unavailable = "路由快照暂不可用或已过期，请稍后重试（未保存）"
        let mismatch = "模型池与路由预览的配置来源不一致，未保存"
        for (status, response, expected) in [
            (200, #"{"rotation":{"error":"timeout"}}"#, "路由预览刷新超时，暂无法核对来源，请稍后重试（未保存）"),
            (200, #"{"rotation":{"error":"exit_1"}}"#, "路由预览暂不可用，请稍后重试（未保存）"),
            (503, #"{"error":"snapshot_stale"}"#, unavailable),
            (503, #"{"error":"snapshot_unavailable"}"#, unavailable),
            (503, #"{"error":"POOLS_SOURCE_MISMATCH"}"#, mismatch),
            (200, #"{"pools_path":"/fixture/two","rotation":{"error":"timeout"}}"#, mismatch),
            (200, #"{"rotation":{"error":"POOLS_SOURCE_MISMATCH"}}"#, mismatch),
            (200, #"{"rotation":{}}"#, mismatch)
        ] {
            AccountFixture.previewStatus = status
            AccountFixture.preview = response
            let error = await loader.updatePoolEntry(request)
            check(error == expected && AccountFixture.writes == before, "preview rejected before POST: " + response)
        }
        AccountFixture.previewStatus = 200
        AccountFixture.preview = #"{"pools_path":"/fixture/one","pools_revision":"\#(revision)"}"#
        let result = await loader.updatePoolEntry(request)
        check(result == nil && AccountFixture.writes == before + 1 && loader.pools?.revision == revision,
              "confirmed save and reload")
        check(AccountFixture.body["pools_path"] as? String == "/fixture/one" &&
              AccountFixture.body["revision"] as? String == revision, "source and revision on wire")
        let inspect = modern.replacingOccurrences(of: "platform_native_lock", with: "observable_only")
        AccountFixture.payload = inspect
        await loader.loadPools()
        let unverified = loader.pools!
        var disable = AOPoolDraft(row: unverified.roles["worker"]![1], pools: unverified)
        disable.enabled = false
        check(disable.pinError(in: unverified) == nil, "allow disable only")
        let off = disable.request(role:"worker")
        var enable = off
        enable.enabled = true
        let denied = await loader.updatePoolEntry(enable)
        check(denied != nil && AccountFixture.writes == before + 1, "no enable via omitted account")
        disable.selectAccount("acc_b")
        check(disable.pinError(in: unverified) != nil, "no rebind while disabling")
        let newRevision = Array(repeating:"def01234", count:8).joined(separator:"-")
        AccountFixture.payload = inspect.replacingOccurrences(of: revision, with: newRevision)
            .replacingOccurrences(of: #""account_alias":"团队","weight":1,"enabled":true"#,
                                  with: #""account_alias":"团队","weight":1,"enabled":false"#)
        let disabled = await loader.updatePoolEntry(off)
        check(loader.pools?.revision == newRevision && loader.pools?.roles["worker"]?[1].enabled == false,
              "read back new revision and disabled row")
        check(disabled == nil && Set(AccountFixture.body.keys) == ["role","action","index","revision","pools_path","enabled"] &&
              AccountFixture.body["enabled"] as? Bool == false, "disable alone omits binding")
        AccountFixture.payload = modern
        await loader.loadPools()
        let writes = AccountFixture.writes
        AccountFixture.updateTimeout = true
        let timeout = await loader.updatePoolEntry(request)
        AccountFixture.updateTimeout = false
        check(timeout == "保存请求超时，配置可能已写入，请刷新后核对" && AccountFixture.writes == writes + 1,
              "POST timeout leaves save unconfirmed")
        AccountFixture.updateFailure = #"{"ok":false,"updated":true,"code":"POOL_REFRESH_TIMEOUT","error":"已写入模型池，但路由快照刷新超时，请稍后刷新核对"}"#
        let refreshError = await loader.updatePoolEntry(request)
        AccountFixture.updateFailure = nil
        check(refreshError == "已写入模型池，但路由快照刷新超时，请稍后刷新核对" && AccountFixture.writes == writes + 2,
              "refresh timeout after write must not retry")
        if failures > 0 { print("Account regression failures:", failures); exit(1) }
        print("Account regressions passed:", assertions)
    }

    static func candidateAccountLabelRegressions() {
        typealias Row = [String: Any]
        func parse(_ rows: [Row]) -> [AOCandidate] {
            AOSnapshotParser.parse(["rotation": ["candidates": rows]]).candidates
        }

        let automatic: Row = [
            "model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
            "account": "default", "resolved_account": "aoa_000000000001", "binding_mode": "auto"
        ]
        let single = parse([automatic])
        precondition(single.count == 1 && single[0].accountLabel == nil,
                     "automatic single account hides raw label")

        var aliased = automatic
        aliased["account_alias"] = "个人"
        precondition(parse([aliased])[0].accountLabel == "个人", "alias remains visible")
        var organized = automatic
        organized["org_name"] = "工作室"
        precondition(parse([organized])[0].accountLabel == "工作室",
                     "organization remains visible without raw key")

        var strict = automatic
        strict["binding_mode"] = "strict"
        precondition(parse([strict])[0].accountLabel == "账号1",
                     "strict binding hides raw key")
        var fixed = automatic
        fixed["account"] = "aoa_000000000001"
        precondition(parse([fixed])[0].accountLabel == "账号1",
                     "fixed account hides raw key")

        var second = automatic
        second["model"] = "gpt-6.3-neon"
        second["resolved_account"] = "aoa_000000000002"
        let multiple = parse([automatic, second])
        precondition(multiple.compactMap(\.accountLabel) == ["账号1", "账号2"],
                     "multiple accounts remain distinguishable without raw keys")
    }

    static func routingReadableAccountLabelRegressions() throws {
        typealias Row = [String: Any]
        let agyDirectoryData = try JSONSerialization.data(withJSONObject: [
            "provider_id": "antigravity",
            "accounts": [
                ["account_key": "acc_alpha1", "email": "alpha.dev99@example.com"],
                ["account_key": "acc_beta2", "email": "beta.work88@example.com"],
            ],
        ])
        let agyDirectory = try JSONDecoder().decode(AccountDirectory.self, from: agyDirectoryData)
        let codexDirectoryData = try JSONSerialization.data(withJSONObject: [
            "provider_id": "codex",
            "accounts": [
                ["account_key": "acc_codex1", "alias": "主工作号abcdefgh", "email": "usr10042@example.com"],
                ["account_key": "acc_codex2", "email": "usr10043@example.com"],
            ],
        ])
        let codexDirectory = try JSONDecoder().decode(AccountDirectory.self, from: codexDirectoryData)
        let singleCodexData = try JSONSerialization.data(withJSONObject: [
            "provider_id": "codex",
            "accounts": [
                ["account_key": "acc_codex1", "email": "usr10042@example.com"],
            ],
        ])
        let singleCodexDirectory = try JSONDecoder().decode(AccountDirectory.self, from: singleCodexData)

        let rawRows: [Row] = [
            ["model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
             "account": "default", "resolved_account": "aoa_alpha1", "quota_account_key": "acc_alpha1",
             "account_alias": "AOA_alpha1", "binding_mode": "auto"],
            ["model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
             "account": "default", "resolved_account": "aoa_beta2", "quota_account_key": "acc_beta2",
             "org_name": "ACC_beta2", "binding_mode": "auto"],
            ["model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
             "account": "default", "resolved_account": "aoa_cx1", "quota_account_key": "acc_codex1",
             "binding_mode": "auto"],
            ["model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
             "account": "default", "resolved_account": "aoa_cx2", "quota_account_key": "acc_codex2",
             "binding_mode": "auto"],
            ["model": "k3.1-pro", "provider": "kimi-code", "channel": "ao-kimi",
             "account": "default", "resolved_account": "aoa_kimi1", "binding_mode": "auto"],
        ]
        let parsed = AOSnapshotParser.parse([
            "rotation": ["candidates": rawRows],
            "rotation_roles": ["worker": ["role": "worker", "state": "ok", "candidates": rawRows]],
        ])
        precondition(parsed.candidates.map(\.accountLabel) == ["账号1", "账号2", "账号1", "账号2", nil],
                     "fallback labels before directory loads must hide internal keys")
        precondition(parsed.candidates[0].resolvedAccount == "aoa_alpha1" &&
                     parsed.candidates[0].quotaAccountKey == "acc_alpha1",
                     "candidate stores resolvedAccount and quotaAccountKey")

        let projected = parsed.applyingAccountDirectories([
            "antigravity": agyDirectory,
            "codex": codexDirectory,
        ])
        let expected = ["alpha.dev99", "beta.work88", "主工作号abcdefgh", "usr10043", nil]
        precondition(projected.candidates.map(\.accountLabel) == expected,
                     "projected rotation candidates got \(projected.candidates.map(\.accountLabel))")
        precondition(projected.pool(for: "worker")?.candidates.map(\.accountLabel) == expected,
                     "projected role pool candidates must match")

        // Unpaired candidates without quota_account_key must never guess an email even when directory exists.
        let unpairedRows: [Row] = [
            ["model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
             "account": "default", "resolved_account": "aoa_alpha1", "binding_mode": "auto"],
            ["model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
             "account": "default", "resolved_account": "aoa_beta2", "binding_mode": "auto"],
        ]
        let unpaired = AOSnapshotParser.parse(["rotation": ["candidates": unpairedRows]])
            .applyingAccountDirectories(["antigravity": agyDirectory])
        precondition(unpaired.candidates.map(\.accountLabel) == ["账号1", "账号2"],
                     "unpaired candidates must not guess directory email")

        // Single automatic candidate hides label even when matched to a single-member directory.
        let singleCodex = AOSnapshotParser.parse(["rotation": ["candidates": [
            ["model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
             "account": "default", "resolved_account": "aoa_cx1", "quota_account_key": "acc_codex1",
             "binding_mode": "auto"],
        ]]]).applyingAccountDirectories(["codex": singleCodexDirectory])
        precondition(singleCodex.candidates[0].accountLabel == nil,
                     "single-member directory must not add redundant account label")

        // Single candidate matched to a multi-member directory stays readable.
        let singleInMultiDir = AOSnapshotParser.parse(["rotation": ["candidates": [
            ["model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
             "account": "default", "resolved_account": "aoa_alpha1", "quota_account_key": "acc_alpha1",
             "binding_mode": "auto"],
        ]]]).applyingAccountDirectories(["antigravity": agyDirectory])
        precondition(singleInMultiDir.candidates[0].accountLabel == "alpha.dev99",
                     "single candidate matching multi-member directory shows compact email prefix")

        let prefix = "abcdefghijklmnopqrstuvwx"
        let domain = "@example.test"
        precondition(AccountText.compactLabel(alias: nil, email: "short" + domain, organization: nil) == "short..." &&
                     AccountText.compactLabel(alias: nil, email: prefix + domain, organization: nil,
                                              maxPrefix: 12) == "abcdefghijkl...", "other cards keep their ellipses")
        func labels(_ first: String, _ second: String, alias: String? = nil) throws -> [String?] {
            let rows = Array(parsed.candidates.prefix(2))
            let members = zip(rows, [first, second]).map { row, local in
                ["account_key": row.quotaAccountKey, "alias": alias, "email": local + domain].compactMapValues { $0 }
            }
            let data = try JSONSerialization.data(withJSONObject: ["provider_id": "antigravity", "accounts": members])
            let directory = try JSONDecoder().decode(AccountDirectory.self, from: data)
            return AOSnapshotParser.resolveCandidateLabels(rows, hints: ["antigravity": directory.identityHints]).map(\.accountLabel)
        }
        let boundary = try labels(prefix, prefix + "y")
        let duplicate = try labels("research.one", "research.two", alias: "Team")
        let masked = try labels(String(repeating: "f", count: 20), rawRows[1]["org_name"] as! String)
        precondition(boundary == [prefix, prefix + "..."], "24 characters vs actual truncation")
        precondition(duplicate == ["Team · research.one", "Team · research.two"],
                     "same alias disambiguates using full prefixes")
        precondition(masked == ["账号1", "账号2"], "sensitive email and internal ID stay hidden")

        // Pools payload: channel_accounts + role entry with optional quota_account_key.
        let poolJSON = #"""
        {"ok":true,"revision":"rev1","pools_path":"/fixture/one",
         "channels":[{"channel":"ao-agy","models":["gemini-helium-xhigh"]}],
         "roles":{"worker":[
           {"index":0,"channel":"ao-agy","model":"gemini-helium-xhigh","account":"aoa_alpha1",
            "quota_account_key":"acc_alpha1","weight":1,"enabled":true,"fast":false,
            "effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":""},
           {"index":1,"channel":"ao-agy","model":"gemini-helium-xhigh","account":"aoa_orphan9",
            "quota_account_key":"acc_beta2","weight":1,"enabled":true,"fast":false,
            "effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":""}
         ]},
         "model_capabilities":{"ao-agy":{"gemini-helium-xhigh":{
           "quota_provider":"agy-gemini","effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":""}}},
         "channel_accounts":{"ao-agy":[
           {"account_key":"aoa_alpha1","quota_account_key":"acc_alpha1","is_default":true,
            "alias":"aoa_alpha1","exec_scope":"native_selectable","runtime_lock_basis":"platform_native_lock",
            "runtime_lock_verified":true,"exec_verified":true,
            "buckets":{"agy-gemini":{"remaining_pct":65,"status":"measured"}}},
           {"account_key":"aoa_beta2","is_default":false,
            "exec_scope":"native_selectable","runtime_lock_basis":"platform_native_lock",
            "runtime_lock_verified":true,"exec_verified":true,
            "buckets":{"agy-gemini":{"remaining_pct":40,"status":"measured"}}}
         ]}}
        """#
        let rawPools = try JSONDecoder().decode(AOPoolsPayload.self, from: Data(poolJSON.utf8))
        let rawOptions = rawPools.channelAccounts!["ao-agy"]!
        precondition(rawOptions.map { $0.title(provider: "agy-gemini", among: rawOptions) } ==
                     ["账号1 · 65%", "账号2 · 40%"],
                     "unprojected pools must use deterministic slot labels")
        precondition(rawPools.bindingLabel(rawPools.roles["worker"]![0]) == "固定 账号1" &&
                     rawPools.bindingLabel(rawPools.roles["worker"]![1]) == "固定 账号3",
                     "unprojected pool bindings must hide raw keys")

        let projectedPools = rawPools.applyingAccountDirectories(["antigravity": agyDirectory])
        let projectedOptions = projectedPools.channelAccounts!["ao-agy"]!
        precondition(projectedOptions.map { $0.title(provider: "agy-gemini", among: projectedOptions) } ==
                     ["alpha.de... · 65%", "账号2 · 40%"],
                     "only quota_account_key-matched pool option gets email prefix")
        precondition(projectedPools.bindingLabel(projectedPools.roles["worker"]![0]) == "固定 alpha.de..." &&
                     projectedPools.bindingLabel(projectedPools.roles["worker"]![1]) == "固定 beta.wor...",
                     "pool role bindings resolve matched directory emails")
        precondition(projectedOptions[0].quotaAccountKey == "acc_alpha1" &&
                     projectedOptions[1].quotaAccountKey == nil,
                     "pool account parses optional quota_account_key")
    }

    static func routingPrewarmRegressions(in dir: URL, session: URLSession) async throws {
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let tool = dir.appendingPathComponent("daemon")
        let script = #"""
        #!/bin/sh
        if [ "$1 $2 $3 $4" = "accounts list --provider antigravity" ]; then
          echo '{"provider_id":"antigravity","accounts":[{"account_key":"acc_alpha1","email":"alpha.dev99@example.com"},{"account_key":"acc_beta2","email":"beta.work88@example.com"}]}'
          exit 0
        fi
        exit 2
        """#
        try Data(script.utf8).write(to: tool)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tool.path)

        let savedPreview = AccountFixture.preview
        let savedPayload = AccountFixture.payload
        defer {
            AccountFixture.preview = savedPreview
            AccountFixture.payload = savedPayload
        }
        AccountFixture.preview = #"""
        {"rotation":{"role":"worker","state":"ok","candidates":[
          {"model":"gemini-helium-xhigh","provider":"agy-gemini","channel":"ao-agy",
           "account":"default","resolved_account":"aoa_alpha1","quota_account_key":"acc_alpha1","binding_mode":"auto"},
          {"model":"gemini-helium-xhigh","provider":"agy-gemini","channel":"ao-agy",
           "account":"default","resolved_account":"aoa_beta2","quota_account_key":"acc_beta2","binding_mode":"auto"}
        ]}}
        """#
        AccountFixture.payload = #"""
        {"ok":true,"revision":"rev-prewarm","pools_path":"/fixture/prewarm",
         "channels":[{"channel":"ao-agy","models":["gemini-helium-xhigh"]}],
         "roles":{"worker":[
           {"index":0,"channel":"ao-agy","model":"gemini-helium-xhigh","account":"aoa_alpha1",
            "quota_account_key":"acc_alpha1","weight":1,"enabled":true,"fast":false,
            "effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":""}
         ]},
         "model_capabilities":{"ao-agy":{"gemini-helium-xhigh":{
           "quota_provider":"agy-gemini","effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":""}}},
         "channel_accounts":{"ao-agy":[
           {"account_key":"aoa_alpha1","quota_account_key":"acc_alpha1","is_default":true,
            "exec_scope":"native_selectable","runtime_lock_basis":"platform_native_lock",
            "runtime_lock_verified":true,"exec_verified":true,
            "buckets":{"agy-gemini":{"remaining_pct":70,"status":"measured"}}},
           {"account_key":"aoa_beta2","quota_account_key":"acc_beta2","is_default":false,
            "exec_scope":"native_selectable","runtime_lock_basis":"platform_native_lock",
            "runtime_lock_verified":true,"exec_verified":true,
            "buckets":{"agy-gemini":{"remaining_pct":35,"status":"measured"}}}
         ]}}
        """#
        let loader = DataLoader(quotaURL: dir.appendingPathComponent("missing-quota.json"),
                                manualSnapshotURL: dir.appendingPathComponent("missing-manual"),
                                pacingConfigURL: dir.appendingPathComponent("missing-pacing.json"),
                                injectedSession: session, accountTool: tool.path)
        defer { loader.stop() }
        loader.loadAOSnapshot()
        for _ in 0..<150 {
            let aoLabels = loader.ao?.candidates.compactMap(\.accountLabel) ?? []
            let poolOptions = loader.pools?.channelAccounts?["ao-agy"] ?? []
            let poolTitles = poolOptions.map { $0.title(provider: "agy-gemini", among: poolOptions) }
            if aoLabels == ["alpha.dev99", "beta.work88"] &&
               poolTitles == ["alpha.de... · 70%", "beta.wor... · 35%"] &&
               loader.pools?.bindingLabel(loader.pools!.roles["worker"]![0]) == "固定 alpha.de..." {
                return
            }
            try await Task.sleep(for: .milliseconds(20))
        }
        fatalError("FAIL expected AO routing prewarm and reprojection, got ao=\(String(describing: loader.ao?.candidates.map(\.accountLabel))) pools=\(String(describing: loader.pools?.channelAccounts?["ao-agy"]?.map { $0.title(provider: "agy-gemini", among: loader.pools!.channelAccounts!["ao-agy"]!) }))")
    }

    static func refreshTimeoutRegressions(dir: URL, loader: DataLoader) async throws {
        let registry = DaemonProviderMeta.builtInDefaults
        precondition(DataLoader.manualRefreshTimeout(settings: .defaults, registry: registry) == 180)

        var antigravity = DaemonSettings.defaults
        antigravity.timeouts["antigravity"] = 70
        antigravity.retries["antigravity"] = 1
        precondition(DataLoader.manualRefreshTimeout(settings: antigravity, registry: registry) == 170)

        let codexRegistry = registry.filter { $0.id == "codex" }
        var codex = DaemonSettings.defaults(for: codexRegistry)
        codex.timeouts["codex"] = 50
        codex.retries["codex"] = 0
        precondition(DataLoader.manualRefreshTimeout(settings: codex, registry: codexRegistry) == 90)

        antigravity.timeouts["antigravity"] = 180
        antigravity.retries["antigravity"] = 3
        precondition(DataLoader.manualRefreshTimeout(settings: antigravity, registry: registry) == 360)

        let store = DaemonConfigStore(fileURL: dir.appendingPathComponent("refresh-timeout/daemon-config.json"))
        antigravity.timeouts["antigravity"] = 70
        antigravity.retries["antigravity"] = 1
        try store.save(antigravity)
        precondition(DataLoader.manualRefreshTimeout(store: store, registry: registry) == 170)

        AccountFixture.refreshTimeouts = []
        loader.setPacingEnabled(false)
        for _ in 0..<100 where AccountFixture.refreshTimeouts.isEmpty {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(AccountFixture.refreshTimeouts.first ?? 0 >= 15)
        print("Dynamic refresh deadlines and bridge refresh timeout passed")
    }

    static func addRemoveAccountRegressions(dir: URL, session: URLSession) async throws {
        let home = NSHomeDirectory()
        let codexArgs = DataLoader.addAccountArguments(provider: "codex", directory: "~/.codex", alias: "  个人  ")
        precondition(codexArgs == ["accounts", "add", "--provider", "codex", "--codex-home", home + "/.codex", "--alias", "个人"])
        precondition(DataLoader.addAccountArguments(provider: "codex", directory: "~/.codex", alias: nil)
                     == ["accounts", "add", "--provider", "codex", "--codex-home", home + "/.codex"])
        precondition(DataLoader.addAccountArguments(provider: "codex", directory: "~/.codex", alias: "  ")
                     == ["accounts", "add", "--provider", "codex", "--codex-home", home + "/.codex"])
        precondition(DataLoader.addAccountArguments(provider: "codex", directory: "~/.codex", alias: "bad@example.invalid")
                     == ["accounts", "add", "--provider", "codex", "--codex-home", home + "/.codex"])
        precondition(DataLoader.addAccountArguments(provider: "codex", directory: "   ", alias: "个人") == nil)

        let agyArgs = DataLoader.addAccountArguments(provider: "antigravity", directory: "~/agy-alt", alias: "备用")
        precondition(agyArgs == ["accounts", "add", "--provider", "antigravity", "--gemini-dir", home + "/agy-alt", "--alias", "备用"])
        for unsupported in ["kimi", "minimax", "workbuddy", "alibabatokenplan"] {
            precondition(DataLoader.addAccountArguments(provider: unsupported, directory: "~/.codex", alias: nil) == nil)
        }

        precondition(DataLoader.removeAccountArguments(provider: "codex", key: "acc_b")
                     == ["accounts", "remove", "--provider", "codex", "--account", "acc_b"])
        precondition(DataLoader.removeAccountArguments(provider: "antigravity", key: "acc_c")
                     == ["accounts", "remove", "--provider", "antigravity", "--account", "acc_c"])

        precondition(DataLoader.accountCommandTimeout(for: ["accounts", "add", "--provider", "codex", "--codex-home", "/tmp/x"]) == 330)
        precondition(DataLoader.accountCommandTimeout(for: ["accounts", "remove", "--provider", "codex", "--account", "acc_b"]) == 60)
        precondition(DataLoader.accountCommandTimeout(for: ["accounts", "list", "--provider", "codex"]) == 60)
        precondition(DataLoader.accountCommandTimeout(for: ["accounts", "alias", "--provider", "codex", "--account", "acc_b", "--alias", "a"]) == 60)

        let root = dir.appendingPathComponent("add-remove")
        let codexDir = root.appendingPathComponent("codex-alt")
        let agyDir = root.appendingPathComponent("agy-alt")
        try FileManager.default.createDirectory(at: codexDir, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: agyDir, withIntermediateDirectories: true)
        let snapshotURL = root.appendingPathComponent("quota-snapshot.json")
        let initialSnapshot = #"""
        {"schema_version":2,"channels":[
          {"id":"codex","name":"Codex","provider":"codex","detected":true,"account_key":"acc_a",
           "gauges":[{"period":"周","remaining_pct":50}],"accounts":[
             {"account_key":"acc_a","alias":"主号","is_default":true,"gauges":[{"period":"周","remaining_pct":50}]}]}
        ]}
        """#
        let addedSnapshot = #"""
        {"schema_version":2,"channels":[
          {"id":"codex","name":"Codex","provider":"codex","detected":true,"account_key":"acc_a",
           "gauges":[{"period":"周","remaining_pct":50}],"accounts":[
             {"account_key":"acc_a","alias":"主号","is_default":true,"gauges":[{"period":"周","remaining_pct":50}]},
             {"account_key":"acc_c","alias":"新号","is_default":false,"gauges":[{"period":"周","remaining_pct":92}]}]}
        ]}
        """#
        try Data(initialSnapshot.utf8).write(to: snapshotURL)
        try Data(addedSnapshot.utf8).write(to: root.appendingPathComponent("added.json"))
        try Data(initialSnapshot.utf8).write(to: root.appendingPathComponent("removed.json"))

        let modeFile = root.appendingPathComponent("mode")
        let stub = root.appendingPathComponent("daemon")
        let stubScript = #"""
        #!/bin/sh
        dir="$(dirname "$0")"
        mode="$(cat "$dir/mode" 2>/dev/null || echo ok)"
        case "$mode" in
          ok)
            case "$*" in
              "accounts add --provider codex --codex-home "*" --alias 新号 --json")
                cp "$dir/added.json" "$dir/quota-snapshot.json"
                echo '{"provider_id":"codex","quota_scope":"multi_isolated","manage_mode":"local_registry","isolation_verified":true,"supports_add_remove":true,"accounts":[{"account_key":"acc_a","alias":"主号","is_default":true},{"account_key":"acc_c","alias":"新号","is_default":false}]}'
                exit 0 ;;
              "accounts add --provider antigravity --gemini-dir "*" --alias 备号 --json")
                echo '{"provider_id":"antigravity","quota_scope":"multi_isolated","manage_mode":"local_registry","isolation_verified":true,"supports_add_remove":true,"accounts":[{"account_key":"acc_agy","alias":"备号","is_default":true}]}'
                exit 0 ;;
              "accounts remove --provider codex --account acc_c --json")
                cp "$dir/removed.json" "$dir/quota-snapshot.json"
                echo '{"provider_id":"codex","quota_scope":"multi_isolated","manage_mode":"local_registry","isolation_verified":true,"supports_add_remove":true,"accounts":[{"account_key":"acc_a","alias":"主号","is_default":true}]}'
                exit 0 ;;
              *)
                echo '{"accounts":[],"accounts_error":"invalid_request"}'
                exit 2 ;;
            esac ;;
          err_stderr:*)
            code="${mode#err_stderr:}"
            echo '{"error":"'"$code"'","message":"leak@example.invalid sk-secret1234567890abcdef"}' >&2
            exit 2 ;;
          err_stdout:*)
            code="${mode#err_stdout:}"
            echo '{"provider_id":"codex","accounts":[],"accounts_error":"'"$code"'","message":"leak@example.invalid sk-secret1234567890abcdef"}'
            echo "leak@example.invalid sk-secret1234567890abcdef" >&2
            exit 2 ;;
          err_json:*)
            code="${mode#err_json:}"
            echo '{"error":"'"$code"'","message":"leak@example.invalid sk-secret1234567890abcdef"}'
            exit 2 ;;
          *)
            echo "leak@example.invalid sk-secret1234567890abcdef"
            exit 2 ;;
        esac
        """#
        try Data(stubScript.utf8).write(to: stub)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: stub.path)

        let loader = DataLoader(quotaURL: snapshotURL, manualSnapshotURL: root.appendingPathComponent("empty"),
                                pacingConfigURL: root.appendingPathComponent("pacing.json"),
                                injectedSession: session, accountTool: stub.path)
        defer { loader.stop() }
        loader.refresh()
        for _ in 0..<100 where loader.widget == nil { try await Task.sleep(for: .milliseconds(20)) }
        precondition(loader.widget?.channels.first?.accounts.map(\.id) == ["acc_a"])

        let added = try await loader.addAccount(provider: "codex", directory: codexDir.path, alias: "新号")
        precondition(added.providerID == "codex" && added.members.map(\.id) == ["acc_a", "acc_c"])
        for _ in 0..<100 where loader.widget?.channels.first?.accounts.contains(where: { $0.id == "acc_c" }) != true {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(loader.widget?.channels.first?.accounts.map(\.id) == ["acc_a", "acc_c"])

        let agyAdded = try await loader.addAccount(provider: "antigravity", directory: agyDir.path, alias: "备号")
        precondition(agyAdded.providerID == "antigravity" && agyAdded.members.map(\.id) == ["acc_agy"])

        let removed = try await loader.removeAccount(provider: "codex", key: "acc_c")
        precondition(removed.providerID == "codex" && removed.members.map(\.id) == ["acc_a"])
        for _ in 0..<100 where loader.widget?.channels.first?.accounts.contains(where: { $0.id == "acc_c" }) == true {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(loader.widget?.channels.first?.accounts.map(\.id) == ["acc_a"])

        let errorCases: [(mode: String, isAdd: Bool, expected: String)] = [
            ("err_stdout:locked", true, "刷新"),
            ("err_stderr:auth_required", true, "登录"),
            ("err_stdout:auth_blocked", true, "登录"),
            ("err_json:duplicate_account", true, "重复"),
            ("err_json:conflict", true, "重复"),
            ("err_stdout:identity_conflict", true, "重复"),
            ("err_stdout:isolation_unverified", true, "隔离"),
            ("err_json:timeout", true, "超时"),
            ("err_json:invalid_path", true, "路径"),
            ("err_stdout:forbidden_path", true, ".ao"),
            ("err_stdout:source_missing", true, "不存在"),
            ("err_stdout:account_missing", false, "未找到"),
            ("err_stdout:unknown_code", true, "失败"),
            ("raw_garbage", true, "失败"),
        ]
        for (mode, isAdd, expected) in errorCases {
            try Data(mode.utf8).write(to: modeFile)
            do {
                if isAdd {
                    _ = try await loader.addAccount(provider: "codex", directory: codexDir.path, alias: "新号")
                } else {
                    _ = try await loader.removeAccount(provider: "codex", key: "acc_c")
                }
                fatalError("expected failure for \(mode)")
            } catch {
                let text = error.localizedDescription
                precondition(text.contains(expected), "mode \(mode) got \(text)")
                precondition(!text.contains("leak@example.invalid") && !text.contains("sk-secret") && !text.contains("secret1234567890"),
                             "sensitive text leaked for \(mode): \(text)")
            }
        }
        do {
            _ = try await loader.addAccount(provider: "kimi", directory: codexDir.path, alias: nil)
            fatalError("expected unsupported provider failure")
        } catch {
            precondition(error.localizedDescription.contains("不支持"))
        }
        print("Account add/remove arguments, 330s timeout policy, refresh and safe error mapping passed")
    }

    static func loginFlowRegressions(dir: URL, session: URLSession) async throws {
        precondition(DataLoader.loginBrowserArguments(provider: "codex", alias: "  工作号  ")
                     == ["accounts", "login", "--provider", "codex", "--method", "browser", "--alias", "工作号"])
        precondition(DataLoader.loginBrowserArguments(provider: "codex", alias: nil)
                     == ["accounts", "login", "--provider", "codex", "--method", "browser"])
        precondition(DataLoader.loginBrowserArguments(provider: "codex", alias: "   ")
                     == ["accounts", "login", "--provider", "codex", "--method", "browser"])
        precondition(DataLoader.loginBrowserArguments(provider: "codex", alias: "bad@example.invalid") == nil)
        precondition(DataLoader.loginTerminalArguments(provider: "antigravity", alias: "备用")
                     == ["accounts", "login", "--provider", "antigravity", "--method", "terminal", "--alias", "备用"])
        precondition(DataLoader.loginTerminalArguments(provider: "kimi", alias: nil) == nil)
        precondition(DataLoader.loginBrowserArguments(provider: "minimax", alias: nil) == nil)

        precondition(DataLoader.accountCommandTimeout(for: ["accounts", "login", "--provider", "codex", "--method", "browser"]) == 330)
        precondition(DataLoader.accountCommandTimeout(for: ["accounts", "login", "--provider", "codex", "--method", "terminal"]) == 15)
        precondition(DataLoader.accountCommandTimeout(for: ["accounts", "login", "--provider", "antigravity"]) == 330)

        let root = dir.appendingPathComponent("login-flow")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let snapshotURL = root.appendingPathComponent("quota-snapshot.json")
        let initialSnapshot = #"""
        {"schema_version":2,"channels":[
          {"id":"codex","name":"Codex","provider":"codex","detected":true,"account_key":"acc_a",
           "gauges":[{"period":"周","remaining_pct":50}],"accounts":[
             {"account_key":"acc_a","alias":"主号","is_default":true,"gauges":[{"period":"周","remaining_pct":50}]}]}
        ]}
        """#
        let loggedInSnapshot = #"""
        {"schema_version":2,"channels":[
          {"id":"codex","name":"Codex","provider":"codex","detected":true,"account_key":"acc_a",
           "gauges":[{"period":"周","remaining_pct":50}],"accounts":[
             {"account_key":"acc_a","alias":"主号","is_default":true,"gauges":[{"period":"周","remaining_pct":50}]},
             {"account_key":"acc_b","alias":"工作号","is_default":false,"gauges":[{"period":"周","remaining_pct":88}]}]}
        ]}
        """#
        try Data(initialSnapshot.utf8).write(to: snapshotURL)
        try Data(loggedInSnapshot.utf8).write(to: root.appendingPathComponent("logged-in.json"))

        let modeFile = root.appendingPathComponent("mode")
        let pidFile = root.appendingPathComponent("login.pid")
        let stub = root.appendingPathComponent("daemon")
        let stubScript = #"""
        #!/bin/sh
        dir="$(dirname "$0")"
        mode="$(cat "$dir/mode" 2>/dev/null || echo ok)"
        case "$mode" in
          ok)
            case "$*" in
              "accounts login --provider codex --method browser --alias 工作号 --json")
                cp "$dir/logged-in.json" "$dir/quota-snapshot.json"
                echo '{"provider_id":"codex","quota_scope":"multi_isolated","manage_mode":"local_registry","isolation_verified":true,"supports_add_remove":true,"used_default":false,"quota_refreshed":true,"accounts":[{"account_key":"acc_a","alias":"主号","is_default":true},{"account_key":"acc_b","alias":"工作号","is_default":false}]}'
                exit 0 ;;
              "accounts login --provider antigravity --method terminal --alias 备用 --json")
                echo '{"provider_id":"antigravity","quota_scope":"multi_isolated","manage_mode":"local_registry","isolation_verified":true,"supports_add_remove":true,"launched":true,"method":"terminal","accounts":[],"accounts_error":null}'
                exit 0 ;;
              *)
                echo '{"accounts":[],"accounts_error":"invalid_request"}'
                exit 2 ;;
            esac ;;
          hang)
            echo "$$" > "$dir/login.pid"
            sleep 30 &
            child=$!
            trap 'kill "$child" 2>/dev/null || true; echo "{\"provider_id\":\"codex\",\"accounts\":[],\"accounts_error\":\"login_cancelled\"}"; exit 2' TERM
            wait "$child"
            exit 143 ;;
          not_launched)
            echo '{"provider_id":"antigravity","launched":false,"accounts":[],"accounts_error":null}'
            exit 0 ;;
          err:*)
            code="${mode#err:}"
            echo '{"provider_id":"codex","accounts":[],"accounts_error":"'"$code"'","message":"leak@example.invalid sk-secret1234567890abcdef"}'
            exit 2 ;;
          *)
            exit 2 ;;
        esac
        """#
        try Data(stubScript.utf8).write(to: stub)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: stub.path)

        let loader = DataLoader(quotaURL: snapshotURL, manualSnapshotURL: root.appendingPathComponent("empty"),
                                pacingConfigURL: root.appendingPathComponent("pacing.json"),
                                injectedSession: session, accountTool: stub.path)
        defer { loader.stop() }
        loader.refresh()
        for _ in 0..<100 where loader.widget == nil { try await Task.sleep(for: .milliseconds(20)) }

        try Data("ok".utf8).write(to: modeFile)
        let loggedIn = try await loader.loginAccountBrowser(provider: "codex", alias: "工作号")
        precondition(loggedIn.providerID == "codex" && loggedIn.members.map(\.id) == ["acc_a", "acc_b"])
        for _ in 0..<100 where loader.widget?.channels.first?.accounts.contains(where: { $0.id == "acc_b" }) != true {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(loader.widget?.channels.first?.accounts.map(\.id) == ["acc_a", "acc_b"])

        let launched = try await loader.loginAccountTerminal(provider: "antigravity", alias: "备用")
        precondition(launched)

        try Data("not_launched".utf8).write(to: modeFile)
        do {
            _ = try await loader.loginAccountTerminal(provider: "antigravity", alias: "备用")
            fatalError("expected launch_failed when launched=false")
        } catch {
            precondition(error.localizedDescription.contains("终端"))
        }

        // Cancel an active browser login and verify SIGTERM terminates the daemon stub cleanly.
        try Data("hang".utf8).write(to: modeFile)
        let loginTask = Task {
            try await loader.loginAccountBrowser(provider: "codex", alias: "取消")
        }
        for _ in 0..<100 where !FileManager.default.fileExists(atPath: pidFile.path) {
            try await Task.sleep(for: .milliseconds(20))
        }
        precondition(FileManager.default.fileExists(atPath: pidFile.path), "browser login stub did not start")
        loader.cancelBrowserLogin()
        do {
            _ = try await loginTask.value
            fatalError("expected login_cancelled after cancelBrowserLogin")
        } catch {
            precondition(error.localizedDescription.contains("取消"), "got \(error.localizedDescription)")
        }

        for (code, expected) in [
            ("login_cancelled", "取消"),
            ("login_failed", "登录"),
            ("launch_failed", "终端"),
            ("identity_conflict", "重复"),
            ("timeout", "超时"),
            ("source_missing", "不存在"),
        ] {
            try Data("err:\(code)".utf8).write(to: modeFile)
            do {
                _ = try await loader.loginAccountBrowser(provider: "codex", alias: "工作号")
                fatalError("expected failure for \(code)")
            } catch {
                let text = error.localizedDescription
                precondition(text.contains(expected), "code \(code) got \(text)")
                precondition(!text.contains("leak@example.invalid") && !text.contains("sk-secret"), "leaked text for \(code)")
            }
        }

        let managerSource = try String(contentsOfFile: "Sources/AccountManagerView.swift", encoding: .utf8)
        for token in ["+ 登录账号", "网页登录", "终端登录", "取消登录", "高级：导入已有配置目录…"] {
            precondition(managerSource.contains(token), "AccountManagerView missing \(token)")
        }
        print("Account browser/terminal login, cancellation, and UI flow checks passed")
    }

    static func preview(_ loader: DataLoader, pools: AOPoolsPayload, prefix: String) async throws {
        let defaults = UserDefaults(suiteName: "hud-accounts-" + UUID().uuidString)!
        let state = HUDState(defaults: defaults)
        state.observeOverview(loader)
        state.overview.begin()
        state.overview.change(.columns(2))
        state.overview.finish()
        precondition(state.overview.plan.size.width == 356)
        let icons = ChannelIconStore()
        let row = pools.roles["worker"]![1]
        let draft = AOPoolDraft(row: row, pools: pools)
        let card = loader.widget!.channels[0]
        let inspectJSON = poolsJSON.replacingOccurrences(of: "platform_native_lock", with: "observable_only")
            .replacingOccurrences(of: "verified\":true", with: "verified\":false")
        let inspect = try JSONDecoder().decode(AOPoolsPayload.self, from: Data(inspectJSON.utf8))
        precondition(draft.pinError(in: inspect) != nil)
        for dark in [false,true] {
            let sample = HStack(alignment: .top, spacing: 16) {
                VStack(spacing: 10) {
                    ExpandedCard(loader: loader, state: state).environment(\.channelIcons, icons)
                    CollapsedCapsule(loader: loader, state: state, icons: icons)
                    VStack(alignment: .leading, spacing: 6) {
                        Text("账号").font(.headline)
                        AccountMenuItems(loader: loader, channel: card)
                    }.buttonStyle(.plain).padding().frame(width: 332)
                        .background(.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 12))
                }
                AccountManagerView(loader: loader, overviewLayout: state.overview.layout, onBack: {})
                    .environment(\.channelIcons, icons).padding(12).frame(width: 356)
                VStack(spacing: 12) {
                    AOPoolEditorView(loader: loader, pools: pools, onLayoutChange: {})
                    Text("仅启动可观测").font(.headline)
                    AOPoolEntryForm(loader: loader, pools: inspect, draft: .constant(draft),
                                    error: nil, save: { _ in }, cancel: {})
                    Text("已验证锁定 · 模拟服务").font(.headline)
                    AOPoolEntryForm(loader: loader, pools: pools, draft: .constant(draft),
                                    error: nil, save: { _ in }, cancel: {})
                }.font(.system(size: 11)).controlSize(.small).padding(12).frame(width: 356)
            }
            .padding(16).background(Color(nsColor: .windowBackgroundColor))
            .environment(\.colorScheme, dark ? .dark : .light)
            let host = NSHostingView(rootView: sample)
            let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                                backing: .buffered, defer: false)
            panel.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            panel.contentView = host
            defer { panel.contentView = nil }
            panel.setContentSize(host.fittingSize)
            try await Task.sleep(for: .milliseconds(450))
            host.layoutSubtreeIfNeeded()
            let image = host.bitmapImageRepForCachingDisplay(in: host.bounds)!
            host.cacheDisplay(in: host.bounds, to: image)
            let file = URL(fileURLWithPath: prefix + (dark ? "accounts-dark.png" : "accounts-light.png"))
            try image.representation(using: .png, properties: [:])!.write(to: file)
        }
    }
}
