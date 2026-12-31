import Foundation

@main @MainActor
struct L10nTests {
    static let fm = FileManager.default
    static let builtin = URL(fileURLWithPath: "../locales")
    static let fixtures = URL(fileURLWithPath: "Tests/fixtures/locales")

    static func check(_ condition: Bool, _ message: String = #function, line: Int = #line) {
        guard condition else {
            print("FAIL L10nTests.swift:\(line) \(message)")
            exit(1)
        }
    }

    static func main() throws {
        if CommandLine.arguments.contains("--english-startup") {
            check(L10n.tr("当前显示") == "Showing")
            return
        }
        try packagedLocales()
        try sharedCases()
        let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: dir) }
        try safetyAndMerge(dir.appendingPathComponent("merge"))
        try safetyLimits(dir.appendingPathComponent("limits"))
        try preferences(dir.appendingPathComponent("preferences"))
        try hotPlug(dir.appendingPathComponent("hot"))
        try startupAndLint()
        print("L10nTests passed")
    }

    static func packagedLocales() throws {
        for (code, name, prefixes) in [("zh-Hans", "简体中文", ["zh-Hans", "zh-CN", "zh-SG"]),
                                       ("en", "English", ["en"])] {
            let file = builtin.appendingPathComponent(code + ".json")
            check(fm.fileExists(atPath: file.path), "missing \(file.lastPathComponent)")
            let json = try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as! [String: Any]
            check(json["code"] as? String == code && json["display_name"] as? String == name)
            check(json["match_prefixes"] as? [String] == prefixes && json["fallback"] is NSNull)
            check((json["messages"] as? [String: String])?.isEmpty == true)
        }
    }

    struct Case: Decodable {
        let env, preference, expected_code: String?
        let preferred, args: [String]
        let key, expected: String
    }

    static func sharedCases() throws {
        let catalog = LocaleCatalog(builtinRoot: fixtures.appendingPathComponent("builtin"),
                                    userRoot: fixtures.appendingPathComponent("user"))
        let cases = try JSONDecoder().decode([Case].self, from: Data(contentsOf: fixtures.appendingPathComponent("cases.json")))
        check(!cases.isEmpty)
        for (index, item) in cases.enumerated() {
            let code = catalog.resolve(env: item.env, preference: item.preference, preferred: item.preferred)
            check(code == item.expected_code, "case \(index) resolved \(code ?? "nil")")
            L10n.install(catalog.snapshot(for: code))
            check(L10n.fmt(item.key, arguments: item.args) == item.expected, "case \(index) output")
        }
        check(!catalog.availableLanguages.contains { ["de", "ru"].contains($0.code) })
        print("Shared locale cases: \(cases.count) passed")
    }

    static func write(_ object: [String: Any], to file: URL, paddedTo bytes: Int? = nil) throws {
        try fm.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        var data = try JSONSerialization.data(withJSONObject: object)
        if let bytes { data.append(Data(repeating: 32, count: bytes - data.count)) }
        try data.write(to: file, options: .atomic)
    }

    static func safetyAndMerge(_ dir: URL) throws {
        let base = dir.appendingPathComponent("builtin")
        let user = dir.appendingPathComponent("locales")
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        try fm.copyItem(at: fixtures.appendingPathComponent("builtin"), to: base)
        try fm.copyItem(at: fixtures.appendingPathComponent("bad"), to: user)
        let catalog = LocaleCatalog(builtinRoot: base, userRoot: user)
        check(catalog.availableLanguages.map(\.code) == ["en", "fr", "zh-Hans"])
        check(catalog.resolve(env: nil, preference: nil, preferred: ["zh-Hans-CN"]) == "zh-Hans")
        let shard: [String: Any] = ["version": 1, "code": "EN", "display_name": "Ignored",
                                    "messages": ["覆盖": "first", "第二": "first"]]
        try write(shard, to: base.appendingPathComponent("en.d/a.json"))
        try write(["version": 1, "code": "en", "messages": ["第二": "last"]], to: base.appendingPathComponent("en.d/z.json"))
        catalog.rescan()
        L10n.install(catalog.snapshot(for: "en"))
        check(L10n.tr("覆盖") == "Core" && L10n.tr("第二") == "last")
        let bad = user.appendingPathComponent("en.json")
        try write(["version": 1, "code": "en", "display_name": "Bad", "fallback": "EN",
                   "messages": ["当前显示": "Bad"]], to: bad)
        try write(shard, to: user.appendingPathComponent("en.d/01.json"))
        try write(["version": 1, "code":"en", "messages": ["覆盖":"user", "第二":""]], to: user.appendingPathComponent("en.d/02.json"))
        try write(["version": 1, "code":"xx", "messages": ["覆盖":"bad"]], to: user.appendingPathComponent("en.d/03.json"))
        catalog.rescan()
        L10n.install(catalog.snapshot(for: "en"))
        check(L10n.tr("覆盖") == "user" && L10n.tr("第二") == "first" && L10n.tr("当前显示") == "Showing")
        check(catalog.packs["en"]?.displayName == "English")
        try write(["version": 1, "code": "en", "display_name": "Custom", "fallback": NSNull(),
                   "messages": ["覆盖": "top", "当前显示": 1],
                   "periods_full": ["month": "Custom month", "week": ""]], to: bad)
        try write(["version": 1, "code":"de", "display_name":"Deutsch", "fallback":NSNull()], to: user.appendingPathComponent("de.json"))
        catalog.rescan()
        L10n.install(catalog.snapshot(for: "de"))
        check(L10n.tr("覆盖") == "覆盖", "builtin orphan must not join a user main")
        L10n.install(catalog.snapshot(for: "en"))
        check(catalog.packs["en"]?.displayName == "Custom")
        check(L10n.tr("覆盖") == "top" && L10n.tr("当前显示") == "Showing")
        check(L10n.period(key: "month", label: "月", compact: false) == "Custom month")
        check(L10n.period(key: "week", label: "周", compact: false) == "Weekly")
        for invalid in ["{", "}", "x{", "x}", "{a}", "{-1}", "{01}", "{0:.1f}", "{0}}", "{0}{", "{٠}", "{}"] {
            try write(["version": 1, "code": "en", "messages": ["参数 {0}": "{0} " + invalid, invalid: "bad"]],
                      to: user.appendingPathComponent("en.d/04.json"))
            catalog.rescan()
            L10n.install(catalog.snapshot(for: "en"))
            check(L10n.fmt("参数 {0}", "a") == "Arg a" && L10n.tr(invalid) == invalid, invalid)
        }
        check(L10n.fmt("{{{0}}} {0}", "v") == "{v} v")
        check(L10n.fmt("{99999999999999999999999999}") == "")
        check(L10n.fmt("原样 {0}", "%@{1}") == "原样 %@{1}")
        L10n.install(nil)
        check(L10n.tr("当前显示") == "当前显示" && L10n.fmt("{{{0}}}", "x") == "{x}")
        check(L10n.period(key: "month", label: "月", compact: false) == "月")
        for code in ["a", "de-", "es_X", "de-a", "de-123456789", "a23", "ja\n", "ja/..", "éé"] {
            check(!LocaleCode.isValid(code), code)
        }
        check(LocaleCode.isValid("abc-12-ABcd1234"))
    }

    static func safetyLimits(_ dir: URL) throws {
        let user = dir.appendingPathComponent("locales")
        let base = dir.appendingPathComponent("builtin")
        let catalog = LocaleCatalog(builtinRoot: base, userRoot: user)
        check(catalog.resolve(env: nil, preference: nil, preferred: ["unmatched"]) == nil)
        let bad = fixtures.appendingPathComponent("bad/boundaries.json")
        let recipe = try JSONSerialization.jsonObject(with: Data(contentsOf: bad)) as! [String: Any]
        let sizes = recipe["file_bytes"] as! [Int]
        let main = user.appendingPathComponent(recipe["main"] as! String)
        let pack: [String: Any] = ["version": 1, "code": "ab", "display_name":"AB"]
        try write(pack, to: main, paddedTo: sizes[0])
        catalog.rescan()
        check(catalog.packs["ab"] != nil)
        try write(pack, to: main, paddedTo: sizes[1])
        catalog.rescan()
        check(catalog.packs.isEmpty)
        try write(pack, to: main)
        let indices = recipe["indices"] as! [Int]
        for i in indices[0]...indices[1] {
            let name = (recipe["fragment_pattern"] as! String).replacingOccurrences(of: "{index}", with: String(i))
            try write(["version": 1, "code":"ab", "messages":["序号":String(i)]], to:user.appendingPathComponent(name))
            if i == indices[1] - 1 {
                catalog.rescan()
                L10n.install(catalog.snapshot(for: "ab"))
                check(L10n.tr("序号") == "72" && catalog.signature.files.count == 64)
            }
        }
        let signature = catalog.rescan()
        check(catalog.packs.isEmpty && signature.files.count == 64)
        check(signature.files["user/ab.d/73.json"] != nil && signature.files["user/ab.json"] == nil)
        try write(pack, to: main, paddedTo: 512)
        check(catalog.signature == signature, "file 65 must not affect signatures")

        try fm.removeItem(at: user)
        let outside = dir.appendingPathComponent("outside")
        let source = outside.appendingPathComponent("ab.json")
        try write(pack, to: source)
        try fm.createSymbolicLink(at: user, withDestinationURL: outside)
        try fm.createSymbolicLink(at: base, withDestinationURL: outside)
        catalog.rescan()
        check(catalog.packs.isEmpty)
        try fm.removeItem(at: user)
        try fm.createDirectory(at: user, withIntermediateDirectories: true)
        try fm.createSymbolicLink(at: main, withDestinationURL: source)
        let fifo = user.appendingPathComponent("bb.json")
        check(mkfifo(fifo.path, 0o600) == 0)
        catalog.rescan()
        check(catalog.packs.isEmpty)
        try fm.removeItem(at: main)
        try write(pack, to: main)
        let fragment = outside.appendingPathComponent("part.json")
        try write(["version": 1, "code":"ab", "messages":["覆盖":"outside"]], to:fragment)
        let shard = user.appendingPathComponent("ab.d")
        try fm.createSymbolicLink(at: shard, withDestinationURL: outside)
        catalog.rescan()
        check(catalog.packs["ab"]?.messages.isEmpty == true)
        try fm.removeItem(at: shard)
        try fm.createDirectory(at: shard, withIntermediateDirectories: true)
        try fm.createSymbolicLink(at: shard.appendingPathComponent("part.json"), withDestinationURL: fragment)
        catalog.rescan()
        check(catalog.packs["ab"]?.messages.isEmpty == true)
        let homeLink = dir.appendingPathComponent("home-link")
        try fm.createSymbolicLink(at: homeLink, withDestinationURL: dir)
        let linked = LocaleCatalog(builtinRoot: base, userRoot: homeLink.appendingPathComponent("locales"))
        check(linked.packs.isEmpty)
        print("Merge, templates, unsafe inputs, 512 KiB and 64-file boundaries passed")
    }

    static func preferences(_ home: URL) throws {
        unsetenv("AI_QUOTA_LANG")
        let file = home.appendingPathComponent("ui-preferences.json")
        let store = UIPreferencesStore(home: home, builtinRoot: builtin, preferred: ["zh-CN"])
        check(!fm.fileExists(atPath: home.path) && store.selection == "system")
        try store.select("en")
        check(store.selection == "en" && L10n.period(key: "month", label: "月", compact: false) == "Monthly")
        let permissions = try fm.attributesOfItem(atPath: file.path)
        check(permissions[.posixPermissions] as? Int == 0o600)
        check(try fm.attributesOfItem(atPath: home.path)[.posixPermissions] as? Int == 0o700)
        let revision = store.revision
        store.checkForChanges()
        check(store.revision == revision)
        let unknown: [String: Any] = ["version":1, "language":"en", "future":["value":42]]
        try write(unknown, to: file)
        let inode = try fm.attributesOfItem(atPath: file.path)[.systemFileNumber] as! NSNumber
        try store.select("system")
        let json = try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as! [String: Any]
        check(json["future"] as? [String: Int] == ["value":42] && json["language"] as? String == "system")
        check(ISO8601DateFormatter().date(from: json["updated_at"] as! String) != nil)
        check(try fm.attributesOfItem(atPath: file.path)[.systemFileNumber] as? NSNumber != inode)
        check(store.selection == "system" && L10n.period(key: "month", label: "月", compact: true) == "月")
        func rejectDamage() throws {
            store.checkForChanges()
            check(store.selection == "system")
            do { try store.select("en"); check(false, "overwrote damaged preferences") }
            catch { check(error.localizedDescription == "ui-preferences.json 无法解析，请修复或删除后重试") }
        }
        for raw in ["", "{", "[]", "{}", #"{"version":true,"language":"en"}"#,
                    #"{"version":2,"language":"en"}"#, #"{"version":1,"language":3}"#,
                    #"{"version":1,"language":"en_US"}"#, #"{"version":1,"language":"not/lang"}"#] {
            let data = Data(raw.utf8)
            try data.write(to: file, options: .atomic)
            try rejectDamage()
            check(try Data(contentsOf: file) == data)
        }
        try write(unknown, to: file, paddedTo: 65537)
        let large = try Data(contentsOf: file)
        try rejectDamage()
        check(try Data(contentsOf: file) == large)
        try write(unknown, to: file, paddedTo: 65536)
        store.checkForChanges()
        check(store.selection == "en")
        try write(["version":1, "language":"en", "future": String(repeating:"x", count:65480)], to: file)
        store.checkForChanges()
        let nearLimit = try Data(contentsOf: file)
        check(nearLimit.count <= 65536 && store.selection == "en")
        do { try store.select("system"); check(false, "encoding exceeded 64 KiB") } catch {}
        check(try Data(contentsOf: file) == nearLimit && store.selection == "en")
        try fm.removeItem(at: file)
        let target = home.appendingPathComponent("valid")
        try write(unknown, to: target)
        try fm.createSymbolicLink(at: file, withDestinationURL: target)
        try rejectDamage()
        check(try fm.destinationOfSymbolicLink(atPath: file.path) == target.path)
        try fm.removeItem(at: file)
        check(mkfifo(file.path, 0o600) == 0)
        try rejectDamage()
        try fm.removeItem(at: file)
        try fm.createDirectory(at: file, withIntermediateDirectories: false)
        try rejectDamage()
        try fm.removeItem(at: file)
        try store.select("en")
        check(store.selection == "en")
        do { try store.select("../ja"); check(false, "invalid code") } catch {}
        check(store.selection == "en")
        check(try fm.contentsOfDirectory(atPath: home.path).sorted() == ["ui-preferences.json", "valid"])
        print("Preferences: modes, atomic rename, preserved fields, damage and size checks passed")
    }

    static func eventually(_ event: String, _ condition: () -> Bool) {
        let deadline = Date().addingTimeInterval(1)
        while !condition() && Date() < deadline {
            RunLoop.main.run(until: Date().addingTimeInterval(0.01))
        }
        check(condition(), "no automatic refresh within 1 second: " + event)
    }

    static func hotPlug(_ home: URL) throws {
        unsetenv("AI_QUOTA_LANG")
        check(ProcessInfo.processInfo.environment["AI_QUOTA_LANG"] == nil)
        let store = UIPreferencesStore(home: home, builtinRoot: fixtures.appendingPathComponent("builtin"),
                                       preferred: ["zh-Hans"])
        let user = home.appendingPathComponent("locales")
        let prefs = home.appendingPathComponent("ui-preferences.json")
        let ja = user.appendingPathComponent("ja.json")
        let sample = fixtures.appendingPathComponent("user/ja.json")
        let shard = user.appendingPathComponent("ja.d")
        func hasJapanese() -> Bool {
            store.catalog.availableLanguages.contains { $0.code == "ja" && $0.displayName == "日本語" }
        }
        check(!hasJapanese() && L10n.tr("当前显示") == "当前显示")
        try fm.createDirectory(at: user, withIntermediateDirectories: true)
        try fm.copyItem(at: sample, to: ja)
        eventually("late home and locales") { hasJapanese() }
        check(!fm.fileExists(atPath: prefs.path))
        try store.select("ja")
        let saved = try Data(contentsOf: prefs)
        check(L10n.tr("当前显示") == "表示中" && L10n.fmt("当前显示  {0}", "acct") == "表示中  acct")
        check(L10n.tr("设为显示") == "Show in HUD" && L10n.tr("未覆盖") == "未覆盖")
        check(L10n.period(key: "month", label: "月", compact: true) == "M")
        check(L10n.period(key: "custom", label: "月", compact: false) == "月")
        check(L10n.period(key: "12h", label: "12h", compact: true) == "12h")
        print("G-h: 日本語 / \(L10n.tr("当前显示")) / \(L10n.fmt("当前显示  {0}", "acct")) / \(L10n.tr("设为显示"))")
        try fm.removeItem(at: ja)
        eventually("remove selected pack") { !hasJapanese() && L10n.tr("当前显示") == "当前显示" }
        check(try Data(contentsOf: prefs) == saved)
        try fm.copyItem(at: sample, to: ja)
        eventually("restore selected pack") { L10n.tr("当前显示") == "表示中" }
        check(try Data(contentsOf: prefs) == saved)
        for invalid in [Data("{".utf8), Data(repeating: 32, count: 524289),
                        Data(#"{"version":1,"code":"ja","display_name":"Bad","fallback":"JA"}"#.utf8),
                        Data(#"{"version":1,"code":"de","display_name":"Mismatch"}"#.utf8)] {
            try invalid.write(to: ja, options: .atomic)
            eventually("bad replacement") { !hasJapanese() && L10n.tr("当前显示") == "当前显示" }
            try Data(contentsOf: sample).write(to: ja, options: .atomic)
            eventually("repaired replacement") { L10n.tr("当前显示") == "表示中" }
        }
        try fm.removeItem(at: ja)
        try fm.createSymbolicLink(at: ja, withDestinationURL: sample)
        eventually("symlink replacement") { !hasJapanese() }
        try fm.removeItem(at: ja)
        try fm.copyItem(at: sample, to: ja)
        eventually("restored regular file") { hasJapanese() }
        check(try Data(contentsOf: prefs) == saved)
        let part = shard.appendingPathComponent("a.json")
        let messages: [String: Any] = ["version":1, "code":"ja", "messages":["测试":"one"]]
        try write(messages, to: part)
        eventually("new shard directory") { L10n.tr("测试") == "one" }
        let changed = Data(#"{"version":1,"code":"ja","messages":{"测试":"two"}}"#.utf8)
        try changed.write(to: part)
        eventually("in-place update") { L10n.tr("测试") == "two" }
        try fm.moveItem(at: shard, to: home.appendingPathComponent("old-shard"))
        try write(messages, to: part)
        eventually("replace shard directory") { L10n.tr("测试") == "one" }
        try fm.removeItem(at: part)
        eventually("rebound shard") { L10n.tr("测试") == "测试" }
        try fm.moveItem(at: user, to: home.appendingPathComponent("old-locales"))
        try fm.createDirectory(at: user, withIntermediateDirectories: true)
        eventually("replace locales directory") { !hasJapanese() }
        try fm.copyItem(at: sample, to: ja)
        eventually("rebound locales") { L10n.tr("当前显示") == "表示中" }
        try write(["version":1, "language":"en"], to: prefs)
        eventually("external preference rename") { store.selection == "en" && L10n.tr("当前显示") == "Showing" }
        try fm.moveItem(at: home, to: home.appendingPathExtension("old"))
        try write(["version":1, "language":"system"], to: prefs)
        eventually("replace home") { store.selection == "system" && !hasJapanese() }
        try write(["version":1, "language":"en"], to: prefs)
        eventually("rebound home") { L10n.tr("当前显示") == "Showing" }
        try fm.removeItem(at: prefs)
        store.checkForChanges()
        check(store.selection == "system" && L10n.tr("当前显示") == "当前显示")
        print("G-h: removal, restore, hot editing, rebinding and signature fallback passed")
    }

    static func startupAndLint() throws {
        let child = Process()
        child.executableURL = URL(fileURLWithPath: CommandLine.arguments[0])
        child.arguments = ["--english-startup"]
        var env = ProcessInfo.processInfo.environment
        env["AI_QUOTA_LANG"] = "en"
        env["AI_QUOTA_BUILTIN_LOCALES"] = fixtures.appendingPathComponent("builtin").path
        child.environment = env
        try child.run()
        child.waitUntilExit()
        check(child.terminationStatus == 0, "standalone startup must honor AI_QUOTA_LANG")

        let catalog = LocaleCatalog(builtinRoot: builtin, userRoot: fixtures.appendingPathComponent("absent"))
        for (code, compact, full) in [
            ("zh-Hans", ["月", "周", "日", "5h"], ["月", "周", "日", "5h", "余"]),
            ("en", ["M", "W", "D", "5h"], ["Monthly", "Weekly", "Daily", "5h", "Left"])
        ] {
            L10n.install(catalog.snapshot(for: code))
            for (i, key) in ["month", "week", "day", "5h", "left"].enumerated() {
                if i < compact.count { check(L10n.period(key: key, label: "?", compact: true) == compact[i]) }
                check(L10n.period(key: key, label: "?", compact: false) == full[i])
            }
        }
        let instant = Date(timeIntervalSince1970: 1_735_728_240)
        var dates: [String] = []
        for code in ["zh-Hans", "en"] {
            L10n.install(catalog.snapshot(for: code))
            let formatted = L10n.publicationDate(instant)
            let reference = DateFormatter()
            reference.locale = Locale(identifier: code)
            reference.timeZone = .current
            reference.dateStyle = .medium
            reference.timeStyle = .long
            check(L10n.languageCode == code && formatted == reference.string(from: instant),
                  "publication uses selected language and system time zone")
            dates.append(formatted)
        }
        L10n.install(nil)
        check(dates[0] != dates[1] && L10n.languageCode == "zh-Hans" && L10n.publicationDate(instant) == dates[0],
              "no snapshot uses built-in Chinese")
        L10n.install(catalog.snapshot(for: "en"))
        let directory = builtin.appendingPathComponent("en.d")
        let files = try fm.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil)
        check(Set(files.map(\.lastPathComponent)).isSuperset(of: ["core.json", "settings.json", "tui.json"]))
        var seen: [String: String] = [:]
        for file in files where file.pathExtension == "json" {
            let shard = try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as! [String: Any]
            check(shard["version"] as? Int == 1 && shard["code"] as? String == "en")
            if file.lastPathComponent == "settings.json" {
                let messages = shard["messages"] as! [String: String]
                check(messages["刷新目录"] == "Refresh Catalog")
                for key in ["正在刷新目录", "目录已刷新", "部分失败", "刷新失败", "无启用渠道"] {
                    check((1...18).contains(messages[key]?.count ?? 0), "compact catalog label " + key)
                }
            }
            if file.lastPathComponent == "core.json" {
                let messages = shard["messages"] as! [String: String]
                check(messages["{0} · 得分 {1} · 余量 {2}"] == "{0} · Score {1} · Quota {2}", "keep legacy pacing key")
                for (key, english) in ["发布于 {0}": "Published {0}", "打开公告": "Open announcement",
                                       "无法打开公告": "Could not open announcement"] {
                    check(messages[key] == english && LocaleTemplate(key)?.slots == LocaleTemplate(english)?.slots,
                          "HUD announcement translation and slots: " + key)
                }
                check(messages["得分 {0}"] == "Score {0}", "pacing score")
                check(messages["{0} · 余量 {1}"] == "{0} · Quota {1}", "pacing quota")
            }
            for field in ["messages", "periods_full", "periods_compact"] {
                let entries = (shard[field] ?? [:]) as! [String: String]
                for (key, value) in entries {
                    let id = field + "/" + key
                    check(seen[id] == nil || seen[id] == value, "conflicting en shards: " + key)
                    check(!value.isEmpty && LocaleTemplate(key) != nil &&
                          LocaleTemplate(key)?.slots == LocaleTemplate(value)?.slots, "invalid entry: " + key)
                    seen[id] = value
                }
            }
        }
        // Reset-radar keys ship in both consumer shards with byte-identical English.
        let radarKeys = ["待激活": "Ready", "已重置": "Reset", "🔥 24h冲刺": "🔥 24h Surge",
                         "🔥 24h冲刺 ↑{0}": "🔥 24h Surge ↑{0}", "🔥24h ↑升档": "🔥24h ↑Max",
                         "🔥24h 满配": "🔥24h Max", "官方重置预告：{0}": "Official reset in {0}",
                         "⚡ 即将重置": "⚡ Soon", "官方已预告重置（时间待定）": "Official reset announced (time TBD)",
                         "重置卡截止：{0}": "Banked reset expires in {0}"]
        for name in ["core.json", "tui.json"] {
            let shard = try JSONSerialization.jsonObject(with: Data(contentsOf: directory.appendingPathComponent(name)))
                as! [String: Any]
            let messages = shard["messages"] as! [String: String]
            for (key, value) in radarKeys {
                check(messages[key] == value, "\(name) carries \(key)")
            }
        }
        let english = catalog.packs["en"]!.messages
        let sources = try fm.contentsOfDirectory(at: URL(fileURLWithPath: "Sources"), includingPropertiesForKeys: nil)
        var count = 0
        for file in sources where file.pathExtension == "swift" {
            let source = try String(contentsOf: file, encoding: .utf8)
            let violations = try lint(source, english: english, count: &count)
            check(violations.isEmpty, "\(file.lastPathComponent) \(violations)")
        }
        print("Built-in shards and HUD source lint passed (\(count) localized literals)")
        var sampled = 0
        let valid = #"L10n.fmt("第 {0} 轮", String(format: "%.1f", n))"#
        check(try lint(valid, english: ["第 {0} 轮":"Round {0}"], count: &sampled).isEmpty && sampled == 1)
        for invalid in [#"L10n.tr("漏词")"#, #"L10n.fmt("坏 {01}", n)"#, #"L10n.fmt("有 {0}")"#,
                        #"L10n.tr("有 {0}")"#, #"String(format: L10n.tr("用户"), n)"#] {
            let words = ["有 {0}":"Has {0}", "用户":"User", "坏 {01}":"Bad {01}"]
            check(try !lint(invalid, english: words, count: &sampled).isEmpty, invalid)
        }
    }

    // Count top-level arguments only; commas in strings and nested calls are data.
    static func lint(_ source: String, english: [String: String], count: inout Int) throws -> [String] {
        var errors: [String] = []
        if source.range(of: #"\bString\s*\(\s*format\s*:\s*L10n\s*\."#, options: .regularExpression) != nil {
            errors.append("translated printf format")
        }
        let regex = try NSRegularExpression(pattern: #"\bL10n\.(tr|fmt)\s*\(\s*("(?:[^"\\]|\\.)*")"#)
        for match in regex.matches(in: source, range: NSRange(source.startIndex..., in: source)) {
            let literal = Range(match.range(at: 2), in: source)!
            let key = try JSONDecoder().decode(String.self, from: Data(source[literal].utf8))
            count += 1
            guard let template = LocaleTemplate(key), let value = english[key],
                  LocaleTemplate(value)?.slots == template.slots else { errors.append(key); continue }
            var depth = 0, args = 0
            var quoted = false, escaped = false
            for c in source[literal.upperBound...] {
                if escaped { escaped = false; continue }
                if quoted && c == "\\" { escaped = true; continue }
                if c == "\"" { quoted.toggle(); continue }
                if quoted { continue }
                if c == ")" && depth == 0 { break }
                if "([{".contains(c) { depth += 1 }
                if ")]}".contains(c) { depth -= 1 }
                if c == "," && depth == 0 { args += 1 }
            }
            if template.slots != Set((0..<args).map(String.init)) { errors.append(key) }
        }
        return errors
    }
}
