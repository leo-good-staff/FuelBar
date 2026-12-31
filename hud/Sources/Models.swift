import Foundation
import CoreGraphics
import CoreFoundation
import Darwin

// MARK: - Data models

/// Styling of the reset line under a ring.
enum ResetStyle: Equatable {
    case normal   // MM-dd, secondary text
    case hourly   // HH:mm for a reset within 24h, highlighted teal
    case muted    // 满额 / — when there is no meaningful reset time
}

struct GaugeDatum: Equatable {
    let period: String        // 月 / 周 / 日 / 5h / 1h / AO
    let remaining: Double?    // 0...100, nil = unknown
    let resetText: String?    // reset time shown under the ring
    let resetStyle: ResetStyle
    var periodID: String? = nil
    var resetAt: Date? = nil  // Preserve the instant independently of the overview's compact label.
    // Reset-radar overlay. The baseline text stays authoritative once the sidecar is gone.
    var radarTargetAt: Date? = nil
    var radarExpiresAt: Date? = nil
    var radarGeneratedAt: Date? = nil
    var idle5hReady = false

    /// Live reset line: a radar countdown while the sidecar window covers `now`, else the baseline
    /// (`resetText` stays nil when the parser produced no caption).
    func effectiveReset(now: Date) -> (text: String?, style: ResetStyle) {
        if let generated = radarGeneratedAt, let expires = radarExpiresAt, generated <= now, now < expires {
            if idle5hReady { return (L10n.tr("待激活"), .muted) }
            if let target = radarTargetAt, target > now,
               let text = ParserUtil.formatCountdown(target.timeIntervalSince(now)) {
                let hourly = periodID == "5h" || period.hasSuffix("h")
                let long = periodID == "week" || periodID == "month"
                let imminent = target.timeIntervalSince(now) <= 86400
                return (text, hourly || (long && imminent) ? .hourly : .normal)
            }
        }
        return (resetText, resetStyle)
    }
}

/// One external official reset moment published by the reset-radar sidecar.
struct RadarOfficialEvent: Equatable {
    let eventID: String
    let kind: String       // advance_notice / advance_notice_tbd / banked_deadline / recent_reset
    let targetAt: Date?
    let occurredAt: Date?
    var untilAt: Date? = nil
    var publishedAt: Date? = nil
    var summary: String? = nil
    var url: URL? = nil

    var isRedeemDeadline: Bool { kind == "banked_deadline" }

    private static func sensitive(_ text: String) -> Bool {
        let assignment = #"(?<![\w-])(?:api[_-]?key|secret|token|password|passwd|pwd|auth|credential|access[_-]?key|client[_-]?secret)\s*[:=]"#
        // Public summaries also reject short token forms below the account-label thresholds.
        let token = #"(?<![a-z0-9])(?:sk-|sess_|gh[pousr]_|github_pat_)[a-z0-9_-]+|eyj[a-z0-9_-]+\.[a-z0-9_-]+"#
        return AccountText.looksSensitive(text) ||
            text.range(of: assignment + "|" + token, options: [.regularExpression, .caseInsensitive]) != nil
    }

    static func cleanSummary(_ raw: Any?) -> String? {
        guard let raw = raw as? String else { return nil }
        var text = ""
        for scalar in raw.unicodeScalars {
            if scalar == "\n" || scalar == "\r" || scalar == "\t" {
                text.append(" ")
            } else if ![.control, .format].contains(scalar.properties.generalCategory) {
                text.unicodeScalars.append(scalar)
            }
        }
        let address = #"(?i)\S@\S|://|www\.|[\w-]\.[a-z]{2,}\b"#
        guard !sensitive(text), text.range(of: address, options: .regularExpression) == nil else { return nil }
        let clean = text.split(whereSeparator: \.isWhitespace).filter {
            $0.range(of: #"^@\w+$"#, options: .regularExpression) == nil
        }.joined(separator: " ")
        guard !clean.isEmpty, !clean.contains("@") else { return nil }
        return String(clean.unicodeScalars.prefix(160))
    }

    static func sourceURL(_ raw: Any?) -> URL? {
        guard let raw = raw as? String, raw.prefix(8).lowercased() == "https://",
              let decoded = raw.removingPercentEncoding, !decoded.contains("\\"), !decoded.contains("%"),
              decoded.rangeOfCharacter(from: .whitespacesAndNewlines.union(.controlCharacters)) == nil else { return nil }
        // Check the original authority before Foundation can decode or canonicalize it.
        let authority = raw.dropFirst(8).prefix { !"/?#".contains($0) }
        let host = authority.lowercased()
        guard authority.utf8.allSatisfy({ $0 < 128 }),
              ["reset-tracker.com", "x.com", "twitter.com", "theresetwars.com"].contains(host),
              var parts = URLComponents(string: raw), parts.percentEncodedHost?.lowercased() == host,
              let path = parts.percentEncodedPath.removingPercentEncoding else { return nil }
        for candidate in [parts.percentEncodedPath, path] {
            var checked = candidate
            if (host == "x.com" || host == "twitter.com"),
               let prefix = candidate.range(of: #"^/[A-Za-z0-9_]+/status/(?=[0-9]+$)"#, options: .regularExpression) {
                checked = String(candidate[prefix])
            }
            guard !checked.contains("@"), !sensitive(checked) else { return nil }
        }
        parts.scheme = "https"
        parts.host = host
        parts.query = nil
        parts.fragment = nil
        return parts.url
    }

    static func publication(_ raw: Any?, now: Date) -> Date? {
        guard let text = raw as? String,
              text.range(of: #"T\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)\z"#, options: .regularExpression) != nil,
              let date = ParserUtil.parseISO(text), date <= now else { return nil }
        return date
    }
}

struct RadarSign {
    let text: String
    let detail: String
    let channelID: String
    let accountKey: String?
    let event: RadarOfficialEvent?

    func matches(_ other: RadarSign) -> Bool {
        channelID == other.channelID && accountKey == other.accountKey && event == other.event
    }
}

struct RadarAccount: Equatable {
    let gauges: [String: Date]   // period_id -> UTC reset instant
    let justResetUntil: Date?
    let idle5hReady: Bool
}

struct RadarChannel: Equatable {
    let officialEvent: RadarOfficialEvent?
    let accounts: [String: RadarAccount]
}

/// `reset-radar.json` schema v1 (schema v1): absolute UTC instants only, never precomputed text.
struct ResetRadarSnapshot: Equatable {
    static let byteLimit = 256 * 1024
    static let maxLifetime: TimeInterval = 7200
    static let maxAccounts = 64
    static let maxGauges = 16

    let generatedAt: Date
    let expiresAt: Date
    let channels: [String: RadarChannel]
    // "provider::account" bucket targets and "provider::*" provider-wide notices.
    let surgeTargets: [String: [Date]]
    var surgeUntils: [String: Date] = [:]

    static func validNotice(until: Date?, now: Date) -> Bool {
        guard let until else { return false }
        return until > now && until.timeIntervalSince(now) <= 129600
    }

    static var defaultURL: URL {
        let env = ProcessInfo.processInfo.environment
        if let path = env["AI_QUOTA_RESET_RADAR_FILE"], !path.isEmpty { return URL(fileURLWithPath: path) }
        let home: URL
        if let path = env["AI_QUOTA_HOME"], !path.isEmpty {
            home = URL(fileURLWithPath: path, isDirectory: true)
        } else {
            home = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/ai-quota-hud", isDirectory: true)
        }
        return home.appendingPathComponent("reset-radar.json")
    }

    static func parse(_ root: [String: Any], now: Date = Date()) -> ResetRadarSnapshot? {
        guard ParserUtil.integer(root["schema_version"]) == 1,
              let generated = ParserUtil.parseISO(root["generated_at"]),
              let expires = ParserUtil.parseISO(root["expires_at"]),
              generated <= now, now < expires,
              expires <= generated.addingTimeInterval(maxLifetime) else { return nil }
        var channels: [String: RadarChannel] = [:]
        if let rawChannels = root["channels"] as? [String: Any] {
            for (cid, raw) in rawChannels.prefix(64) {
                guard DaemonProviderMeta.key(cid) != nil, let row = raw as? [String: Any] else { continue }
                var event: RadarOfficialEvent?
                if let rawEvent = row["official_event"] as? [String: Any],
                   let kind = AOSnapshotParser.text(rawEvent["kind"]), !kind.isEmpty {
                    event = RadarOfficialEvent(eventID: AOSnapshotParser.text(rawEvent["event_id"]) ?? "",
                                               kind: kind,
                                               targetAt: ParserUtil.parseReset(rawEvent["target_at"]),
                                               occurredAt: ParserUtil.parseReset(rawEvent["occurred_at"]),
                                               untilAt: ParserUtil.parseReset(rawEvent["until_at"]),
                                               publishedAt: RadarOfficialEvent.publication(rawEvent["published_at"], now: now),
                                               summary: RadarOfficialEvent.cleanSummary(rawEvent["summary"]),
                                               url: RadarOfficialEvent.sourceURL(rawEvent["url"]))
                }
                var accounts: [String: RadarAccount] = [:]
                if let rawAccounts = row["accounts"] as? [String: Any] {
                    for (key, rawAccount) in rawAccounts.prefix(maxAccounts) {
                        guard let key = AccountText.key(key) ?? (key == "default" ? "default" : nil),
                              let entry = rawAccount as? [String: Any] else { continue }
                        var gauges: [String: Date] = [:]
                        if let rawGauges = entry["gauges"] as? [String: Any] {
                            for (pid, rawDate) in rawGauges.prefix(maxGauges) {
                                guard let date = ParserUtil.parseReset(rawDate) else { continue }
                                gauges[pid] = date
                            }
                        }
                        accounts[key] = RadarAccount(gauges: gauges,
                                                     justResetUntil: ParserUtil.parseReset(entry["just_reset_until"]),
                                                     idle5hReady: entry["idle_5h_ready"] as? Bool == true)
                    }
                }
                channels[cid] = RadarChannel(officialEvent: event, accounts: accounts)
            }
        }
        var surgeTargets: [String: [Date]] = [:]
        var surgeUntils: [String: Date] = [:]
        if let surge = root["ao_surge"] as? [String: Any] {
            if let providers = surge["providers"] as? [String: Any] {
                for (provider, raw) in providers.prefix(64) {
                    guard let row = raw as? [String: Any] else { continue }
                    if row["kind"] as? String == "advance_notice_tbd" {
                        surgeUntils[provider] = ParserUtil.parseReset(row["until_at"])
                    } else if let target = ParserUtil.parseReset(row["target_at"]) {
                        surgeTargets["\(provider)::*", default: []].append(target)
                    }
                }
            }
            if let buckets = surge["quota_buckets"] as? [String: Any] {
                for (bucket, raw) in buckets.prefix(maxAccounts * 8) {
                    let parts = bucket.components(separatedBy: "::")
                    guard parts.count == 2, let row = raw as? [String: Any] else { continue }
                    for period in ["weekly", "monthly"] {
                        guard let target = ParserUtil.parseReset(row[period]) else { continue }
                        surgeTargets[bucket, default: []].append(target)
                    }
                }
            }
        }
        return ResetRadarSnapshot(generatedAt: generated, expiresAt: expires,
                                  channels: channels, surgeTargets: surgeTargets, surgeUntils: surgeUntils)
    }

    /// Single O_NOFOLLOW handle, regular file, at most 256 KiB; symlinks and oversized files read nothing.
    static func load(from url: URL = defaultURL, now: Date = Date()) -> ResetRadarSnapshot? {
        // O_NONBLOCK: a FIFO without a writer must be rejected by fstat instead of blocking the UI thread.
        let fd = open(url.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var info = stat()
        guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG, info.st_size <= byteLimit else { return nil }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 65536)
        while true {
            let count = read(fd, &buffer, buffer.count)
            if count < 0 { return nil }
            if count == 0 { break }
            data.append(buffer, count: count)
            if data.count > byteLimit { return nil }
        }
        guard let object = try? JSONSerialization.jsonObject(with: data), let root = object as? [String: Any] else { return nil }
        return parse(root, now: now)
    }

    func isValid(at now: Date) -> Bool { generatedAt <= now && now < expiresAt }

    /// Next instant that changes routing: sidecar expiry, a surge target passing, or a target
    /// entering its 24h window. Computed from the sidecar alone; bridge replies carry no such field.
    func nextBoundary(after mark: Date) -> Date {
        var candidates = [expiresAt]
        candidates.append(contentsOf: surgeUntils.values.filter { $0 > mark })
        for targets in surgeTargets.values {
            for target in targets {
                if target > mark { candidates.append(target) }
                if target > mark.addingTimeInterval(86400) { candidates.append(target.addingTimeInterval(-86400)) }
            }
        }
        return candidates.min() ?? expiresAt
    }

    func account(_ key: String?, for channel: String) -> RadarAccount? {
        channels[channel]?.accounts[key ?? "default"]
    }

    func target(for channel: String, periodID: String, accountKey: String?) -> Date? {
        account(accountKey, for: channel)?.gauges[periodID]
    }

    /// Reset instants that end a surge for `provider`/`accountKey` (same-account buckets plus provider notices).
    func targets(provider: String, accountKey: String?) -> [Date] {
        ((surgeTargets["\(provider)::\(accountKey ?? "default")"] ?? []) + (surgeTargets["\(provider)::*"] ?? []))
            .sorted()
    }
}

enum AccountText {
    private static let sourceAllowed: CharacterSet = {
        var set = CharacterSet.alphanumerics
        set.insert(charactersIn: " .()·/+~:-_…")
        return set
    }()
    private static let localChars = Set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.!#$%&'*+/=?^_`{|}~-"
    )
    private static let domainChars = Set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"
    )
    /// Credential shapes must never be echoed: key prefixes, bearer, a real JWT header and
    /// long hex runs. The generic three-segment token shape is applied to the local part only,
    /// so ordinary multi-level domains such as research.institute.test stay valid.
    private static let sensitivePattern = #"(?:^|[^a-z0-9])(?:sk-[a-z0-9_-]{8,}|sess_[a-z0-9_-]{6,}|gh[pousr]_[a-z0-9]{12,}|bearer\b)|eyj[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}|[a-f0-9]{16}"#

    static func looksSensitive(_ text: String) -> Bool {
        text.range(of: sensitivePattern, options: [.regularExpression, .caseInsensitive]) != nil
    }

    static func safe(_ raw: Any?) -> String? {
        guard let s = DaemonProviderMeta.text(raw),
              s.range(of: #"\A[\w .()·/+-]+\z"#, options: .regularExpression) != nil,
              s.range(of: "[a-f0-9]{16}|sk-|sess_|bearer ", options: [.regularExpression, .caseInsensitive]) == nil
        else { return nil }
        return s
    }

    static func key(_ raw: Any?) -> String? { safe(DaemonProviderMeta.key(raw)) }

    private static func looksTokenLocal(_ local: String) -> Bool {
        if local.lowercased().hasPrefix("eyj") { return true }
        let segments = local.split(separator: ".", omittingEmptySubsequences: false)
        guard segments.count >= 3 else { return false }
        return segments.allSatisfy { segment in
            segment.count >= 8 && segment.allSatisfy { character in
                character.isASCII && (character.isLetter || character.isNumber || character == "-" || character == "_")
            }
        }
    }

    /// Mailbox addresses are shown as-is; `safe` rejects the `@` separator, so validate them here.
    static func email(_ raw: Any?) -> String? {
        guard let s = DaemonProviderMeta.text(raw, limit: 120),
              s.rangeOfCharacter(from: .whitespacesAndNewlines.union(.controlCharacters)) == nil,
              !looksSensitive(s)
        else { return nil }
        let parts = s.split(separator: "@", omittingEmptySubsequences: false)
        guard parts.count == 2 else { return nil }
        let local = String(parts[0]), domain = String(parts[1])
        guard (1...64).contains(local.count), !local.hasPrefix("."), !local.hasSuffix("."),
              !local.contains(".."), local.allSatisfy({ localChars.contains($0) }),
              !looksTokenLocal(local)
        else { return nil }
        let labels = domain.split(separator: ".", omittingEmptySubsequences: false)
        guard labels.count >= 2 else { return nil }
        for label in labels {
            let text = String(label)
            guard (1...63).contains(text.count), !text.hasPrefix("-"), !text.hasSuffix("-"),
                  text.allSatisfy({ domainChars.contains($0) })
            else { return nil }
        }
        guard let tld = labels.last.map(String.init), tld.count >= 2,
              tld.allSatisfy({ $0.isASCII && $0.isLetter })
        else { return nil }
        return s
    }

    /// Internal synthetic identifiers must never be rendered as user-facing names.
    static func isInternalKey(_ value: String) -> Bool {
        let lowered = value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return lowered.hasPrefix("acc_") || lowered.hasPrefix("aoa_")
    }

    static func readable(_ raw: String?) -> String? {
        guard let value = raw?.trimmingCharacters(in: .whitespacesAndNewlines),
              !value.isEmpty,
              !isInternalKey(value) else { return nil }
        return value
    }

    /// Compact account prefix matching Overview outer cards:
    /// alias -> email local-part prefix -> organization.
    static func compactLabel(
        alias: String?,
        email: String?,
        organization: String?,
        maxPrefix: Int = 8,
        ellipsisForStrippedDomain: Bool = true
    ) -> String? {
        func shortened(_ text: String) -> String {
            text.count > maxPrefix ? String(text.prefix(maxPrefix)) + "..." : text
        }
        if let alias = readable(alias) { return shortened(alias) }
        if let email = readable(email) {
            let local = email.prefix { $0 != "@" }
            if ellipsisForStrippedDomain && local.count < email.count {
                return String(local.prefix(maxPrefix)) + "..."
            }
            return shortened(String(local))
        }
        if let organization = readable(organization) { return shortened(organization) }
        return nil
    }

    /// Human-readable origin of an account directory or local credential store.
    static func source(_ raw: Any?) -> String? {
        guard let s = DaemonProviderMeta.text(raw, limit: 80),
              s.unicodeScalars.allSatisfy({ sourceAllowed.contains($0) }),
              !looksSensitive(s)
        else { return nil }
        return s
    }
}

struct AccountIdentityHint: Equatable {
    let id: String
    let alias: String?
    let email: String?
    let organization: String?
    let isDefault: Bool
    let removed: Bool
}

struct AccountName: Equatable {
    let key: String
    let alias: String?
    let organization: String?

    init(_ key: String, alias: Any?, organization: Any?) {
        self.key = AccountText.key(key) ?? "无效账号"
        self.alias = AccountText.readable(AccountText.safe(alias))
        self.organization = AccountText.readable(AccountText.safe(organization))
    }

    private var title: String {
        [alias ?? key, organization].compactMap { $0 }.joined(separator: " · ")
    }

    func label(among peers: [AccountName]) -> String {
        let displayKey = key == "无效账号" ? L10n.tr("无效账号") : key
        let name = [alias ?? displayKey, organization].compactMap { $0 }.joined(separator: " · ")
        if peers.contains(where: { $0.key != key && $0.title == title }) {
            return "\(name) · \(displayKey)"
        }
        return name
    }
}

struct QuotaCapability: Decodable, Equatable {
    var quota_scope: String?
    var manage_mode: String?
    var isolation_verified: Bool?
    var supports_add_remove: Bool?
}

struct QuotaAccount: Equatable, Identifiable {
    let id: String
    let name: AccountName
    let claimDigest: String?
    let identityVerified: Bool?
    let isDefault: Bool
    let reading: ChannelQuota
    let removed: Bool
    let updatedAt: Date?
    let round: Int?
    var summary: String {
        if let alert = reading.alert { return alert.displayBadge }
        return reading.minRemaining.map { String(format: "%.0f%%", $0) } ?? reading.subText ?? L10n.tr("未知")
    }
}

struct ChannelQuota: Equatable {
    let id: String             // channel key, e.g. "codex", "agy-gemini"
    let name: String           // display name
    let gauges: [GaugeDatum]   // one gauge per quota period, sorted 月 -> 周 -> hourly
    let subText: String?       // compact second line under a single ring (WorkBuddy credits)
    let detailTooltip: String? // full hover text for subText
    fileprivate(set) var isStale: Bool // updatedAt older than the freshness window
    fileprivate(set) var isDegradedAntigravity = false
    fileprivate(set) var antigravityUpdatedAt: Date? = nil

    var defaultIcon: String? = nil
    var alert: ChannelAlert? = nil
    var accounts: [QuotaAccount] = []
    var selectedKey: String?
    var accountIssue: String?
    // Reset-radar overlay; nil once the sidecar is absent or outside its window.
    var radarEvent: RadarOfficialEvent? = nil
    var justResetUntil: Date? = nil
    var radarGeneratedAt: Date? = nil
    var radarExpiresAt: Date? = nil
    var localizedName: String { name == "百炼" ? L10n.tr("百炼") : name }
    var accountModeLabel: String {
        if let accountIssue { return L10n.tr(accountIssue) }
        if let alert, alert.isError { return alert.displayBadge }
        guard !accounts.isEmpty else { return L10n.tr("本机默认单号") }
        let selected = accounts.first { $0.id == selectedKey }
        return selected?.identityVerified == true ? L10n.tr("逐号已证") : L10n.tr("逐号查看")
    }
    var hasAccountMenu: Bool { accounts.count > 1 || accountIssue != nil }
    var displayName: String {
        guard hasAccountMenu, let item = accounts.first(where: { $0.id == selectedKey }) else { return localizedName }
        return "\(localizedName) · \(item.name.label(among: accounts.map(\.name)))"
    }
    var minRemaining: Double? { gauges.compactMap(\.remaining).min() }
    /// True when the machine's own default account has no member row yet and the channel reading applies.
    func showsLiveFallback(for memberID: String, removed: Bool) -> Bool {
        !removed && accounts.isEmpty && memberID == "default"
    }
    var needsAntigravityBackup: Bool {
        (id == "agy-gemini" || id == "agy-claude") && (isDegradedAntigravity || minRemaining == nil)
    }

    func applyingAntigravityWeeklyFallback(_ fallbackPct: Double?) -> ChannelQuota {
        guard id == "agy-gemini" || id == "agy-claude",
              let pct = fallbackPct, (0...100).contains(pct),
              let week = gauges.first, isDegradedAntigravity || week.remaining == nil else { return self }
        var updated = gauges
        updated[0] = GaugeDatum(period: "周", remaining: pct, resetText: week.resetText,
                                resetStyle: week.resetStyle, periodID: week.periodID, resetAt: week.resetAt)
        return ChannelQuota(id: id, name: name, gauges: updated, subText: subText,
                            detailTooltip: detailTooltip, isStale: isStale,
                            isDegradedAntigravity: isDegradedAntigravity, antigravityUpdatedAt: antigravityUpdatedAt)
    }

    /// For the Kimi card: fills in the monthly ring's reset text (MM-dd, .normal) from
    /// AO bridge `provider_resets.kimi_monthly` only when the widget snapshot has no valid
    /// monthly reset date (muted with nil or "—" text). Snapshot values always win.
    func applyingKimiMonthlyResetFallback(_ date: Date?) -> ChannelQuota {
        guard id == "kimi",
              let valid = ParserUtil.validResetDate(date),
              let mmdd = ParserUtil.mmdd(valid) else { return self }
        let updated = gauges.map { g -> GaugeDatum in
            guard g.period == "月",
                  g.resetStyle == .muted,
                  g.resetText == nil || g.resetText == "—" else {
                return g
            }
            return GaugeDatum(period: g.period, remaining: g.remaining,
                              resetText: mmdd, resetStyle: .normal, periodID: g.periodID, resetAt: valid)
        }
        return ChannelQuota(id: id, name: name, gauges: updated,
                            subText: subText, detailTooltip: detailTooltip, isStale: isStale)
    }

    /// Pick the label and its source together. A local refill hides any official event.
    func radarSign(now: Date, narrow: Bool) -> RadarSign? {
        guard let generated = radarGeneratedAt, let expires = radarExpiresAt,
              generated <= now, now < expires else { return nil }
        func sign(_ text: String, _ detail: String, _ event: RadarOfficialEvent?) -> RadarSign {
            RadarSign(text: narrow ? "⚡" : text, detail: detail, channelID: id, accountKey: selectedKey, event: event)
        }
        let reset = L10n.tr("已重置")
        if let until = justResetUntil, until > now { return sign(reset, reset, nil) }
        guard let event = radarEvent else { return nil }
        if event.kind == "recent_reset", let occurred = event.occurredAt {
            let age = now.timeIntervalSince(occurred)
            if age >= 0, age <= 21600 { return sign(reset, reset, event) }
        }
        if event.kind == "advance_notice_tbd" {
            guard ResetRadarSnapshot.validNotice(until: event.untilAt, now: now) else { return nil }
            return sign(L10n.tr("⚡ 即将重置"), L10n.tr("官方已预告重置（时间待定）"), event)
        }
        guard let target = event.targetAt, target > now,
              let countdown = ParserUtil.formatCountdown(target.timeIntervalSince(now)) else { return nil }
        let detail = event.isRedeemDeadline
            ? L10n.fmt("重置卡截止：{0}", countdown)
            : L10n.fmt("官方重置预告：{0}", countdown)
        return sign("⚡ " + countdown, detail, event)
    }

    fileprivate func replacing(gauges: [GaugeDatum], accounts: [QuotaAccount]? = nil) -> ChannelQuota {
        ChannelQuota(id: id, name: name, gauges: gauges, subText: subText, detailTooltip: detailTooltip,
                     isStale: isStale, isDegradedAntigravity: isDegradedAntigravity,
                     antigravityUpdatedAt: antigravityUpdatedAt, defaultIcon: defaultIcon, alert: alert,
                     accounts: accounts ?? self.accounts, selectedKey: selectedKey, accountIssue: accountIssue)
    }

    /// Overlay (or clear) the reset radar for the selected account row and every member reading.
    /// `accountKey` overrides the row's own selection (member readings carry their key in `id`).
    func applyingRadar(_ radar: ResetRadarSnapshot?, now: Date, accountKey explicitKey: String? = nil) -> ChannelQuota {
        func member(_ item: QuotaAccount, reading: ChannelQuota) -> QuotaAccount {
            QuotaAccount(id: item.id, name: item.name, claimDigest: item.claimDigest,
                         identityVerified: item.identityVerified, isDefault: item.isDefault,
                         reading: reading, removed: item.removed, updatedAt: item.updatedAt, round: item.round)
        }
        let members = accounts.map { member($0, reading: $0.reading.applyingRadar(radar, now: now, accountKey: $0.id)) }
        let key = explicitKey ?? selectedKey ?? (accounts.isEmpty ? "default" : nil)
        guard let radar, radar.isValid(at: now) else {
            return replacing(gauges: gauges.map { $0.withoutRadar() }, accounts: members)
        }
        func overlay(_ g: GaugeDatum) -> GaugeDatum {
            var updated = g
            let entry = radar.account(key, for: id)
            updated.radarTargetAt = entry?.gauges[g.periodID ?? ""]
            updated.radarGeneratedAt = radar.generatedAt
            updated.radarExpiresAt = radar.expiresAt
            updated.idle5hReady = g.periodID == "5h" && entry?.idle5hReady == true
            return updated
        }
        var updated = replacing(gauges: gauges.map(overlay), accounts: members)
        updated.radarEvent = radar.channels[id]?.officialEvent
        updated.justResetUntil = radar.account(key, for: id)?.justResetUntil
        updated.radarGeneratedAt = radar.generatedAt
        updated.radarExpiresAt = radar.expiresAt
        return updated
    }
}

extension GaugeDatum {
    func withoutRadar() -> GaugeDatum {
        var plain = self
        plain.radarTargetAt = nil
        plain.radarExpiresAt = nil
        plain.radarGeneratedAt = nil
        plain.idle5hReady = false
        return plain
    }
}

extension WidgetSnapshot {
    func applyingRadar(_ radar: ResetRadarSnapshot?, now: Date) -> WidgetSnapshot {
        WidgetSnapshot(generatedAt: generatedAt, channels: channels.map { $0.applyingRadar(radar, now: now) },
                       autoRefreshEnabled: autoRefreshEnabled, providerRegistry: providerRegistry)
    }
}

struct DaemonProviderMeta: Equatable, Identifiable {
    let id: String
    let displayName: String
    var localizedName: String { displayName == "百炼" ? L10n.tr("百炼") : displayName }
    let channelIDs: [String]
    let defaultLane: String
    let defaultTimeout: Double
    let defaultRetries: Int
    let detected: Bool

    struct Period: Equatable {
        let id: String
        let label: String
    }
    struct Channel: Equatable {
        let id: String
        let name: String
        let periods: [Period]
        let icon: String
    }
    var aliases: [String] = []
    var channels: [Channel] = []
    var quota = QuotaCapability()

    // Build-time projection of the installed providers for old or missing snapshots.
    static let builtInDefaults: [Self] = {
        guard let url = Bundle.main.url(forResource: "provider-registry", withExtension: "json"),
              let data = try? Data(contentsOf: url),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return [] }
        return parseList(from: root, defaults: [])
    }()

    static func number(_ any: Any?) -> Double? {
        guard let value = any as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID(),
              value.doubleValue.isFinite else { return nil }
        return value.doubleValue
    }

    static func text(_ any: Any?, limit: Int = 48) -> String? {
        guard let s = any as? String, (1...limit).contains(s.unicodeScalars.count),
              s.trimmingCharacters(in: .whitespacesAndNewlines) == s,
              s.rangeOfCharacter(from: .controlCharacters.union(.newlines)) == nil else { return nil }
        return s
    }

    static func key(_ any: Any?) -> String? {
        guard let s = any as? String, s.utf8.count <= 48,
              s.range(of: #"\A[a-z0-9][a-z0-9_-]*\z"#, options: .regularExpression) != nil else { return nil }
        return s
    }

    static func canonical(_ key: String, in providers: [Self]) -> String {
        if providers.contains(where: { $0.id == key }) { return key }
        if let channel = providers.first(where: { $0.channelIDs.contains(key) }) { return channel.id }
        let matches = providers.filter { $0.aliases.contains(key) }
        return matches.count == 1 ? matches[0].id : key
    }

    private static func channel(_ row: [String: Any]) -> Channel? {
        guard let id = key(row["id"]), let name = text(row["name"]),
              let raw = row["periods"] as? [[String: Any]], (1...8).contains(raw.count) else { return nil }
        var periods: [Period] = []
        for period in raw {
            guard let key = key(period["id"]), let label = text(period["label"], limit: 6),
                  label.unicodeScalars.allSatisfy(CharacterSet.alphanumerics.contains),
                  !periods.contains(where: { $0.id == key || $0.label == label }) else { return nil }
            periods.append(Period(id: key, label: label))
        }
        let icon = row["icon"] as? String ?? ""
        return Channel(id: id, name: name, periods: periods, icon: icon.utf8.count <= 4096 ? icon : "")
    }

    static func parseList(from root: [String: Any], defaults: [Self] = builtInDefaults) -> [Self] {
        guard let list = root["provider_registry"] as? [Any] else { return [] }
        var result: [Self] = []
        var owners: [String: String] = [:]
        for p in defaults {
            for key in [p.id] + p.channelIDs + p.aliases { owners[key] = p.id }
        }
        for case let row as [String: Any] in list {
            guard let id = key(row["id"]), owners[id] == nil || owners[id] == id,
                  !result.contains(where: { $0.id == id }) else { continue }
            let fallback = defaults.first { $0.id == id }
            let rawIDs = row["channel_ids"] as? [String] ?? fallback?.channelIDs ?? [id]
            var ids: [String] = []
            for cid in rawIDs.prefix(16) {
                guard key(cid.lowercased()) != nil, !ids.contains(cid),
                      owners[cid.lowercased()] == nil || owners[cid.lowercased()] == id else { continue }
                ids.append(cid)
            }
            guard !ids.isEmpty else { continue }
            for cid in ids + [id] { owners[cid.lowercased()] = id }
            var channels: [Channel] = []
            for case let detail as [String: Any] in row["channels"] as? [Any] ?? [] {
                if let ch = channel(detail), ids.contains(ch.id), !channels.contains(where: { $0.id == ch.id }) {
                    channels.append(ch)
                }
            }
            let timeout = number(row["default_timeout"]) ?? 15
            let retries = number(row["default_retries"]) ?? 0
            let det = row["detected"] as? NSNumber
            let aliases = row["aliases"] as? [String] ?? fallback?.aliases ?? []
            result.append(Self(
                id: id, displayName: text(row["display_name"]) ?? fallback?.displayName ?? id.capitalized,
                channelIDs: ids, defaultLane: row["default_lane"] as? String == "slow" ? "slow" : "fast",
                defaultTimeout: (5...180).contains(timeout) ? timeout : 15,
                defaultRetries: (0...3).contains(retries) && retries.rounded() == retries ? Int(retries) : 0,
                detected: det.map { CFGetTypeID($0) == CFBooleanGetTypeID() && $0.boolValue } ?? false,
                aliases: aliases.prefix(16).compactMap(key).filter { owners[$0] == nil || owners[$0] == id },
                channels: channels,
                quota: QuotaCapability(quota_scope: key(row["quota_scope"]), manage_mode: key(row["manage_mode"]),
                                       isolation_verified: ParserUtil.boolean(row["isolation_verified"]),
                                       supports_add_remove: ParserUtil.boolean(row["supports_add_remove"]))
            ))
        }
        return result
    }
}

struct WidgetSnapshot: Equatable {
    let generatedAt: Date?
    let channels: [ChannelQuota]
    var autoRefreshEnabled: Bool? = nil // nil denotes a legacy widget snapshot
    var providerRegistry: [DaemonProviderMeta] = []

    // Keep the source card's timestamp across refreshes, never the newer root's timestamp.
    func preservingAntigravity(from other: WidgetSnapshot?, previous: WidgetSnapshot?,
                               now: Date = Date()) -> WidgetSnapshot {
        let repaired = channels.map { card -> ChannelQuota in
            guard card.needsAntigravityBackup else { return card }
            var best = card
            var bestDate = Date.distantPast
            for source in [other, previous] {
                guard var backup = source?.channels.first(where: { $0.id == card.id }),
                      !backup.needsAntigravityBackup, let date = backup.antigravityUpdatedAt,
                      date > bestDate, (0...86400).contains(now.timeIntervalSince(date)) else { continue }
                backup.isStale = backup.isStale || now.timeIntervalSince(date) > WidgetSnapshotParser.staleAfterSeconds
                best = backup
                bestDate = date
            }
            return best
        }
        return WidgetSnapshot(generatedAt: generatedAt, channels: repaired)
    }
}

/// 渠道卡片右上角的极简中文异常提示（替代主面板底部英文告警行）。
struct ChannelAlert: Equatable {
    let badge: String    // 卡片右上角短签，2~4 字
    let detail: String   // 完整中文说明，用于悬停 tooltip
    let isError: Bool    // true = 红色（需人工处理），false = 琥珀橙（自动恢复）

    var code: String? = nil

    // Visual equality is independent of the action attached to the alert.
    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.badge == rhs.badge && lhs.detail == rhs.detail && lhs.isError == rhs.isError
    }

    var displayBadge: String { L10n.tr(badge) }
    var displayDetail: String { L10n.tr(detail) }

    /// 合并卡片原有积分/重置 tooltip 与异常说明：换行拼接，两者皆无时返回 nil。
    static func mergedTooltip(base: String?, detail: String?) -> String? {
        let parts = [base, detail].compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: "\n")
    }
}

struct CandidatePacing: Equatable {
    let state: String
    let surplusPct: Double?
    let daysLeft: Double?
    let scoreDelta: Double
    let boostPreview: String?
    var deficitGuardDisabled = false
    var label: String? = nil
    var rho: Double? = nil
    var mult: Double? = nil
    var burstMult: Double? = nil
    // 24h reset surge (only present when the bridge observed a valid radar sidecar).
    var surge24h = false
    var surgeEtaSec: Int? = nil

    /// Expired surge: flag cleared, countdown dropped and the surge-generated upgrade preview removed.
    func maskingSurge() -> CandidatePacing {
        CandidatePacing(state: state, surplusPct: surplusPct, daysLeft: daysLeft, scoreDelta: scoreDelta,
                        boostPreview: nil, deficitGuardDisabled: deficitGuardDisabled, label: label,
                        rho: rho, mult: mult, burstMult: burstMult)
    }
}

extension AOCandidate {
    func replacingPacing(_ pacing: CandidatePacing?) -> AOCandidate {
        var updated = AOCandidate(model: model, shortName: shortName, provider: provider, score: score,
                                  quotaPct: quotaPct, eligible: eligibility, skipReason: skipReason,
                                  pacing: pacing, weight: weight, effort: effort, channel: channel, fast: fast)
        updated.candidateKey = candidateKey
        updated.resolvedAccount = resolvedAccount
        updated.quotaAccountKey = quotaAccountKey
        updated.account = account
        updated.bindingMode = bindingMode
        updated.accountAlias = accountAlias
        updated.orgName = orgName
        updated.accountLabel = accountLabel
        return updated
    }
}

struct AOCandidate: Equatable, Identifiable {
    var candidateKey: String?
    var resolvedAccount: String?
    var quotaAccountKey: String?
    var account: String?
    var bindingMode: String?
    var accountAlias: String?
    var orgName: String?
    var accountLabel: String?
    var id: String { candidateKey ?? model }
    let model: String
    let shortName: String
    let provider: String
    let score: Double
    let quotaPct: Double?
    // Older bridges omit eligibility. Keep the conservative flag for existing consumers.
    let eligibility: Bool?
    var eligible: Bool { eligibility ?? false }
    let skipReason: String?
    let pacing: CandidatePacing?
    let weight: Double
    let effort: String?
    let channel: String?
    let fast: Bool

    init(
        model: String,
        shortName: String,
        provider: String,
        score: Double,
        quotaPct: Double?,
        eligible: Bool?,
        skipReason: String?,
        pacing: CandidatePacing?,
        weight: Double = 1,
        effort: String? = nil,
        channel: String? = nil,
        fast: Bool = false
    ) {
        self.model = model
        self.shortName = shortName
        self.provider = provider
        self.score = score
        self.quotaPct = quotaPct
        self.eligibility = eligible
        self.skipReason = skipReason
        self.pacing = pacing
        self.weight = weight
        self.effort = effort
        self.channel = channel
        self.fast = fast
    }
}

struct RoleRotationPool: Equatable {
    let role: String
    let state: String
    let candidates: [AOCandidate]
    let previewModels: [String]
    let omittedCount: Int
    var previewProviders: [String] = []  // keyless previews associate only inside this provider

    var priorityRanks: [String: Int] {
        let available = candidates.filter { $0.skipReason == nil && $0.eligibility != false }
        var ranks: [String: Int] = [:]
        // A weighted preview can repeat a model. Each row gets only its first rank.
        for model in previewModels.prefix(3) {
            let match = candidates.first { $0.id == model }
                ?? candidates.first { $0.candidateKey == nil && $0.shortName == model }
            if let match, available.contains(match), ranks[match.id] == nil {
                ranks[match.id] = ranks.count + 1
            }
        }
        for candidate in available where ranks.count < 3 && ranks[candidate.id] == nil {
            ranks[candidate.id] = ranks.count + 1
        }
        return ranks
    }
}

struct AOPacingSettings: Equatable {
    var enabled: Bool
    var surplusBoostEnabled: Bool
    var deficitGuardDisabledProviders: Set<String> = []

    var guardSummary: String {
        let exempt = deficitGuardDisabledProviders.compactMap(PacingProvider.init(rawValue:))
        if exempt.isEmpty { return L10n.tr("全部开启") }
        if exempt.count == 1 { return L10n.fmt("已豁免 {0}", exempt[0].title) }
        return L10n.fmt("已豁免 {0} 项", String(exempt.count))
    }
}

enum PacingProvider: String, CaseIterable {
    case codex, gemini = "agy-gemini", claude = "agy-claude", kimi = "kimi-code"
    case bailian, minimax, codebuddy

    var title: String {
        switch self {
        case .codex: "Codex"
        case .gemini: "Gemini"
        case .claude: "Claude"
        case .kimi: "Kimi"
        case .bailian: L10n.tr("百炼")
        case .minimax: "MiniMax"
        case .codebuddy: "WorkBuddy"
        }
    }

    static func present(in roles: [String: RoleRotationPool]) -> [Self] {
        let ids = Set(roles.values.flatMap { $0.candidates.map(\.provider) })
        return allCases.filter { ids.contains($0.rawValue) }
    }
}

struct AOSnapshot: Equatable {
    let nextModel: String?          // short model name, e.g. "gpt-6.2-sol"
    let nextModelRemaining: Double? // 0...100
    let watchdogState: String?      // raw state, e.g. "healthy"
    let codexAlignment: String?     // e.g. "aligned"
    let alerts: [String]            // short human-readable sync alerts
    let channelAlerts: [String: ChannelAlert] // HUD 卡片 id -> 卡片内中文异常提示
    let autoRefreshEnabled: Bool    // global auto-refresh switch from bridge
    let bailianCredits: ProviderCredits? // real absolute credits from provider_credits.bailian
    let kimiMonthlyResetAt: Date?   // fallback Kimi monthly reset date from provider_resets.kimi_monthly
    let candidates: [AOCandidate]
    let previewModels: [String]
    let nextBoostPreview: String?
    let rotationRoles: [String: RoleRotationPool]
    let agyWeeklyFallback: [String: Double]
    // Bridge keys behind `previewModels`, fetch instant and the radar clock boundary.
    var previewKeys: [String] = []
    var previewProviders: [String] = []
    var aoFetchedAt: Date? = nil
    var radarNextBoundaryTs: Date? = nil

    func pool(for role: String) -> RoleRotationPool? {
        rotationRoles[role]
    }

    var hasSurge: Bool {
        let pool = candidates + rotationRoles.values.flatMap(\.candidates)
        return pool.contains { $0.pacing?.surge24h == true }
    }

    /// Shared preview -> candidate association (first card, role pools and masking): an entry
    /// that equals a candidate_key matches exactly; otherwise only the unique candidate inside
    /// the entry's provider whose own model or surge upgrade target (boost_preview) is named.
    /// A bare model name never crosses providers and an ambiguous match borrows nothing.
    static func previewCandidate(_ entry: String, provider: String?, in candidates: [AOCandidate]) -> AOCandidate? {
        if let keyed = candidates.first(where: { $0.candidateKey == entry }) { return keyed }
        let scope = provider.flatMap { $0.isEmpty ? nil : $0 }
        let named = candidates.filter { candidate in
            guard candidate.candidateKey == nil, scope == nil || candidate.provider == scope else { return false }
            if candidate.model == entry { return true }
            guard let pacing = candidate.pacing, pacing.surge24h, let target = pacing.boostPreview else { return false }
            return target == entry
        }
        return named.count == 1 ? named.first : nil
    }

    /// Hides expired 24h surge state in memory: flag, countdown, upgrade preview and the
    /// affected preview slots (top-level and per role), so a stale bridge reply never repaints 🔥.
    ///
    /// Untimed notices use only the provider deadline. Timed replies expire when a matching
    /// target passes after the fetch, even if another window remains open.
    func maskingExpiredSurge(now: Date, radar: ResetRadarSnapshot?) -> AOSnapshot {
        let radarValid = radar?.isValid(at: now) ?? false
        func mask(_ candidate: AOCandidate) -> AOCandidate {
            guard let pacing = candidate.pacing, pacing.surge24h else { return candidate }
            let active: Bool
            if let eta = pacing.surgeEtaSec {
                let targets = radar?.targets(provider: candidate.provider, accountKey: candidate.quotaAccountKey) ?? []
                let expired = aoFetchedAt.map { fetched in
                    now >= fetched.addingTimeInterval(TimeInterval(eta)) || targets.contains { $0 > fetched && $0 <= now }
                } ?? false
                active = !expired && targets.contains { $0 > now && $0.timeIntervalSince(now) <= 86400 }
            } else {
                active = ResetRadarSnapshot.validNotice(until: radar?.surgeUntils[candidate.provider], now: now)
            }
            return radarValid && active ? candidate : candidate.replacingPacing(pacing.maskingSurge())
        }
        func maskPool(_ pool: RoleRotationPool) -> RoleRotationPool {
            let masked = pool.candidates.map(mask)
            func entryMasked(_ entry: String, _ provider: String?) -> Bool {
                guard let match = Self.previewCandidate(entry, provider: provider, in: pool.candidates) else { return false }
                return mask(match) != match
            }
            let previews = pool.previewModels.enumerated().map { index, entry -> String in
                let provider = index < pool.previewProviders.count ? pool.previewProviders[index] : nil
                return entryMasked(entry, provider) ? L10n.tr("刷新中…") : entry
            }
            return RoleRotationPool(role: pool.role, state: pool.state, candidates: masked,
                                    previewModels: previews, omittedCount: pool.omittedCount,
                                    previewProviders: pool.previewProviders)
        }
        let topCandidates = candidates.map(mask)
        let placeholder = L10n.tr("刷新中…")
        func topMasked(_ index: Int) -> Bool {
            guard index < previewKeys.count,
                  let match = Self.previewCandidate(previewKeys[index], provider: index < previewProviders.count ? previewProviders[index] : nil, in: candidates)
            else { return false }
            return mask(match) != match
        }
        let previewModels = zip(self.previewModels, previewModels.indices).map { name, index in
            topMasked(index) ? placeholder : name
        }
        return AOSnapshot(
            nextModel: previewModels.first ?? nextModel,
            nextModelRemaining: nextModelRemaining,
            watchdogState: watchdogState,
            codexAlignment: codexAlignment,
            alerts: alerts,
            channelAlerts: channelAlerts,
            autoRefreshEnabled: autoRefreshEnabled,
            bailianCredits: bailianCredits,
            kimiMonthlyResetAt: kimiMonthlyResetAt,
            candidates: topCandidates,
            previewModels: previewModels,
            nextBoostPreview: topMasked(0) ? nil : nextBoostPreview,
            rotationRoles: rotationRoles.mapValues(maskPool),
            agyWeeklyFallback: agyWeeklyFallback,
            previewKeys: previewKeys,
            previewProviders: previewProviders,
            aoFetchedAt: aoFetchedAt,
            radarNextBoundaryTs: radarNextBoundaryTs
        )
    }

    func applyingAccountHints(_ hints: [String: [AccountIdentityHint]]) -> AOSnapshot {
        let updatedCandidates = AOSnapshotParser.resolveCandidateLabels(candidates, hints: hints)
        var updatedRoles: [String: RoleRotationPool] = [:]
        for (role, pool) in rotationRoles {
            updatedRoles[role] = RoleRotationPool(
                role: pool.role,
                state: pool.state,
                candidates: AOSnapshotParser.resolveCandidateLabels(pool.candidates, hints: hints),
                previewModels: pool.previewModels,
                omittedCount: pool.omittedCount,
                previewProviders: pool.previewProviders
            )
        }
        return AOSnapshot(
            nextModel: nextModel,
            nextModelRemaining: nextModelRemaining,
            watchdogState: watchdogState,
            codexAlignment: codexAlignment,
            alerts: alerts,
            channelAlerts: channelAlerts,
            autoRefreshEnabled: autoRefreshEnabled,
            bailianCredits: bailianCredits,
            kimiMonthlyResetAt: kimiMonthlyResetAt,
            candidates: updatedCandidates,
            previewModels: previewModels,
            nextBoostPreview: nextBoostPreview,
            rotationRoles: updatedRoles,
            agyWeeklyFallback: agyWeeklyFallback,
            previewKeys: previewKeys,
            previewProviders: previewProviders,
            aoFetchedAt: aoFetchedAt,
            radarNextBoundaryTs: radarNextBoundaryTs
        )
    }
}

enum RolePoolFormatter {
    static let primaryRoles = ["worker", "researcher", "planner", "reviewer"]

    static func displayName(for role: String) -> String {
        switch role {
        case "worker": return "Worker"
        case "researcher": return "Researcher"
        case "planner": return "Planner"
        case "reviewer": return "Reviewer"
        default: return role.capitalized
        }
    }

    static func orderedRoleKeys(in roles: [String: RoleRotationPool]) -> [String] {
        let extras = roles.keys.filter { !primaryRoles.contains($0) }.sorted()
        return primaryRoles + extras
    }

    static func watchdogLabels(snapshot: AOSnapshot?) -> (card: String?, detail: String) {
        guard let snapshot else { return (L10n.tr("离线"), L10n.tr("Watchdog 未知")) }
        let state = snapshot.watchdogState
        let status = state.map { $0 == "healthy" ? L10n.tr("正常") : L10n.tr("异常") } ?? L10n.tr("未知")
        let drift = snapshot.codexAlignment == "drift"
        let card: String?
        if state == "healthy" {
            card = drift ? L10n.tr("未对齐") : nil
        } else {
            card = drift ? L10n.tr("守护异常 · 未对齐") : L10n.tr("守护异常")
        }
        return (card, drift ? L10n.fmt("Watchdog {0} · Codex 未对齐", status) : "Watchdog \(status)")
    }

    static func weightText(_ weight: Double) -> String {
        weight.formatted(.number.grouping(.never).precision(.fractionLength(0...1)))
    }

    static func effortTag(for candidate: AOCandidate) -> String? {
        let parts = [candidate.effort, candidate.fast ? "fast" : nil].compactMap { $0 }.filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    static func splitModelAndEffort(shortName: String, effort: String?) -> (modelName: String, effort: String?) {
        if let explicit = effort?.trimmingCharacters(in: .whitespacesAndNewlines), !explicit.isEmpty {
            return (shortName, explicit)
        }
        guard let dash = shortName.lastIndex(of: "-"), dash != shortName.startIndex else { return (shortName, nil) }
        let suffix = shortName[shortName.index(after: dash)...].lowercased()
        guard ["xhigh", "high", "medium", "low", "ultra", "max"].contains(suffix) else { return (shortName, nil) }
        return (String(shortName[..<dash]), suffix)
    }

    static func pacingPrimaryLine(for candidate: AOCandidate) -> String {
        let split = splitModelAndEffort(shortName: candidate.shortName, effort: candidate.effort)
        let score = L10n.fmt("得分 {0}", String(format: "%.2f", candidate.score))
        return [split.modelName, split.effort, candidate.fast ? "fast" : nil, score]
            .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
    }

    static func channelIconID(for candidate: AOCandidate) -> String? {
        // ao-kimi is shared by several providers, so the channel alone cannot identify its brand.
        for raw in [candidate.provider, candidate.channel] {
            switch raw?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
            case "codex", "ao-codex": return "codex"
            case "agy-gemini", "antigravity", "ao-agy": return "agy-gemini"
            case "agy-claude": return "agy-claude"
            case "kimi-code", "kimi": return "kimi"
            case "bailian", "alibabatokenplan": return "alibabatokenplan"
            case "minimax": return "minimax"
            case "codebuddy", "workbuddy", "codebuddy-cli": return "workbuddy"
            case "claude-code": return "claude-code"
            default: continue
            }
        }
        return nil
    }

    static func channelDisplayName(for candidate: AOCandidate) -> String {
        switch channelIconID(for: candidate) {
        case "codex": return PacingProvider.codex.title
        case "agy-gemini": return PacingProvider.gemini.title
        case "agy-claude": return PacingProvider.claude.title
        case "kimi": return PacingProvider.kimi.title
        case "alibabatokenplan": return PacingProvider.bailian.title
        case "minimax": return PacingProvider.minimax.title
        case "workbuddy": return PacingProvider.codebuddy.title
        case "claude-code": return "Claude Code"
        default: return channelLabel(for: candidate)
        }
    }

    static func pacingSecondaryLine(for candidate: AOCandidate) -> String {
        let subject = candidate.accountLabel ?? channelDisplayName(for: candidate)
        let quota = candidate.quotaPct.map { String(format: "%.0f%%", $0) } ?? "—"
        return L10n.fmt("{0} · 余量 {1}", subject, quota)
    }

    static func channelLabel(for candidate: AOCandidate) -> String {
        let provider = candidate.provider
        if let channel = candidate.channel, !channel.isEmpty, channel != "other" {
            if provider.isEmpty || provider == "unknown" {
                return channel
            }
            if channel == "ao-\(provider)" {
                return channel
            }
            return "\(provider) · \(channel)"
        }
        return provider.isEmpty ? L10n.tr("未知渠道") : provider
    }
}

enum PacingBadgeFormatter {
    enum Category: Equatable {
        case boost, protect, skip, neutral
    }

    static func badge(for candidate: AOCandidate) -> (label: String, category: Category) {
        if let reason = candidate.skipReason {
            switch reason {
            case "exhausted": return (L10n.tr("已耗尽"), .skip)
            case "account_missing": return (L10n.tr("已移除"), .skip)
            case "low_quota": return (L10n.tr("低余量"), .skip)
            case "cooldown": return (L10n.tr("冷却中"), .skip)
            case "auth_blocked": return (L10n.tr("鉴权拦截"), .skip)
            default: return (L10n.tr("跳过"), .skip)
            }
        }
        guard let pacing = candidate.pacing else { return (L10n.tr("均衡"), .neutral) }
        if pacing.surge24h {
            if let preview = pacing.boostPreview, !preview.isEmpty, preview != "MAX" {
                return (L10n.fmt("🔥 24h冲刺 ↑{0}", preview), .boost)
            }
            return (L10n.tr("🔥 24h冲刺"), .boost)
        }
        if let rho = pacing.rho {
            let ratio = String(format: "ρ=%.2f", rho)
            if pacing.deficitGuardDisabled
                && (rho < 1.0 || pacing.state.hasPrefix("deficit")
                    || pacing.label?.contains("免保护") == true) {
                return (L10n.fmt("{0} 免保护", ratio), .neutral)
            }
            switch pacing.state {
            case "surplus_urgent", "surplus":
                if let preview = pacing.boostPreview, !preview.isEmpty {
                    return ("\(ratio) ↑\(preview)", .boost)
                }
                return (L10n.fmt("{0} 盈余", ratio), .neutral)
            case "deficit_severe", "deficit":
                return (L10n.fmt("{0} ↓保护", ratio), .protect)
            default:
                return (L10n.fmt("{0} 均衡", ratio), .neutral)
            }
        }
        let percent = pacing.surplusPct.map { String(format: "%+.0f%% ", $0) } ?? ""
        if pacing.deficitGuardDisabled, (pacing.surplusPct ?? 0) < 0 || pacing.label?.contains("免保护") == true {
            return (L10n.fmt("{0}免保护", percent), .neutral)
        }
        switch pacing.state {
        case "surplus_urgent", "surplus":
            return (percent + "↑" + (pacing.boostPreview ?? L10n.tr("升档")), .boost)
        case "deficit_severe", "deficit":
            return (L10n.fmt("{0}↓保护", percent), .protect)
        default:
            return (L10n.tr("均衡"), .neutral)
        }
    }
}

enum PacingConfigStore {
    static var defaultURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".ao/state/quota-pacing.json")
    }

    private static let guardKey = "deficit_guard_disabled_providers"

    private static func disabledProviders(in config: [String: Any]) -> Set<String> {
        let values = config[guardKey] as? [Any] ?? []
        return Set(values.compactMap { value in
            guard let id = value as? String else { return nil }
            return PacingProvider(rawValue: id)?.rawValue
        })
    }

    static func read(from url: URL) -> AOPacingSettings {
        let config = (try? readObject(from: url)) ?? [:]
        return AOPacingSettings(
            enabled: ParserUtil.boolean(config["enabled"]) ?? true,
            surplusBoostEnabled: ParserUtil.boolean(config["surplus_boost_enabled"]) ?? true,
            deficitGuardDisabledProviders: disabledProviders(in: config)
        )
    }

    static func updateToggle(at url: URL, enabled: Bool?, surplusBoostEnabled: Bool?) throws {
        try update(at: url, createOnly: enabled == nil && surplusBoostEnabled == nil) { config in
            if let enabled { config["enabled"] = enabled }
            if let surplusBoostEnabled { config["surplus_boost_enabled"] = surplusBoostEnabled }
            if config[guardKey] != nil { config[guardKey] = disabledProviders(in: config).sorted() }
        }
    }

    static func setProviderDeficitGuard(at url: URL, provider: String, enabled: Bool) throws {
        guard PacingProvider(rawValue: provider) != nil else { return }
        try update(at: url) { config in
            var ids = disabledProviders(in: config)
            if enabled { ids.remove(provider) } else { ids.insert(provider) }
            config[guardKey] = ids.sorted()
        }
    }

    private static func update(at url: URL, createOnly: Bool = false,
                               mutate: (inout [String: Any]) -> Void) throws {
        let directory = url.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])

        // The AO CLI uses this same lock when initializing or replacing the config.
        let lockFD = Darwin.open(url.appendingPathExtension("lock").path,
                                 O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard lockFD >= 0 else { throw posixError() }
        defer { _ = Darwin.close(lockFD) }
        guard flock(lockFD, LOCK_EX | LOCK_NB) == 0 else { throw posixError() }

        var config: [String: Any]
        do {
            config = try readObject(from: url)
            if createOnly { return }
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile || error.code == .fileNoSuchFile {
            config = ["version": 1]
        }
        mutate(&config)
        let data = try JSONSerialization.data(withJSONObject: config, options: [.prettyPrinted, .sortedKeys])

        var template = directory.appendingPathComponent(".quota-pacing.XXXXXX").path.utf8CString
        let fd = template.withUnsafeMutableBufferPointer { mkstemp($0.baseAddress!) }
        guard fd >= 0 else { throw posixError() }
        let tempPath = template.withUnsafeBufferPointer { String(cString: $0.baseAddress!) }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { _ = unlink(tempPath) }
        guard fchmod(fd, 0o600) == 0 else { throw posixError() }
        try file.write(contentsOf: data)
        try file.synchronize()
        try file.close()
        guard rename(tempPath, url.path) == 0 else { throw posixError() }
    }

    private static func readObject(from url: URL) throws -> [String: Any] {
        let data = try Data(contentsOf: url)
        guard let config = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw CocoaError(.fileReadCorruptFile)
        }
        if let version = config["version"] {
            if ParserUtil.boolean(version) != nil { throw CocoaError(.fileReadCorruptFile) }
            guard let number = version as? Int, number == 1 || number == 2 else {
                throw CocoaError(.fileReadCorruptFile)
            }
        }
        return config
    }

    private static func posixError() -> POSIXError {
        POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
    }
}

/// Absolute credit balance of a credits-based provider (bridge `provider_credits`).
/// Formatting is shared with the WorkBuddy credits line so both cards read identically.
struct ProviderCredits: Equatable {
    let remaining: Double
    let total: Double

    /// "74,786/171.2k分"
    var compactText: String {
        L10n.fmt("{0}/{1}分", WidgetSnapshotParser.groupedDigits(String(Int(remaining.rounded()))),
                 WidgetSnapshotParser.abbreviatedCredits(total))
    }

    /// "剩余 74,786 / 171,235 积分"
    var tooltipText: String {
        let left = WidgetSnapshotParser.groupedDigits(String(Int(remaining.rounded())))
        let all = WidgetSnapshotParser.groupedDigits(String(Int(total.rounded())))
        return L10n.fmt("剩余 {0} / {1} 积分", left, all)
    }
}

// MARK: - Helpers

struct StatusIconChoice: Equatable {
    let symbolNames: [String]
    let summary: String
    let refreshTitle: String

    init(manualRefreshing: Bool, autoRefreshEnabled: Bool, aoOnline: Bool,
         minRemaining: Double?, refreshDone: Int = 0, refreshTotal: Int = 0) {
        let lowQuota = minRemaining.map { $0 < 10 } ?? false
        refreshTitle = manualRefreshing
            ? Self.refreshingTitle(done: refreshDone, total: refreshTotal)
            : L10n.tr("立即真实刷新")

        let detail: String
        if manualRefreshing {
            symbolNames = ["arrow.triangle.2.circlepath", "arrow.clockwise"]
            detail = refreshTitle
        } else if !autoRefreshEnabled {
            symbolNames = ["pause.circle"]
            detail = L10n.tr("自动刷新已暂停")
        } else {
            symbolNames = lowQuota
                ? ["gauge.with.dots.needle.0percent", "gauge.low", "gauge"]
                : ["gauge.with.dots.needle.67percent", "gauge.medium", "gauge"]
            if !aoOnline {
                detail = L10n.tr("AO 桥离线")
            } else {
                detail = lowQuota ? L10n.tr("余量不足 10%") : L10n.tr("正常")
            }
        }
        summary = L10n.fmt("AI 余量 · {0}", detail)
    }

    private static func refreshingTitle(done: Int, total: Int) -> String {
        total > 0 ? L10n.fmt("刷新中 {0}/{1}…", String(done), String(total)) : L10n.tr("刷新中…")
    }
}

struct AOBridgeHealthTracker {
    private static let failureThreshold = 2
    private var consecutiveFailures = 0

    var isOnline: Bool { consecutiveFailures < Self.failureThreshold }

    mutating func record(success: Bool) -> Bool {
        consecutiveFailures = success ? 0 : min(consecutiveFailures + 1, Self.failureThreshold)
        return isOnline
    }
}

enum ParserUtil {
    static func integer(_ value: Any?) -> Int? {
        guard let number = value as? NSNumber, CFGetTypeID(number) == CFNumberGetTypeID(),
              String(cString: number.objCType) != "d", String(cString: number.objCType) != "f",
              number.doubleValue == Double(number.intValue) else { return nil }
        return number.intValue
    }

    static func boolean(_ value: Any?) -> Bool? {
        guard let number = value as? NSNumber, CFGetTypeID(number) == CFBooleanGetTypeID() else {
            return nil
        }
        return number.boolValue
    }

    static func num(_ any: Any?) -> Double? {
        if let d = any as? Double { return d }
        if let i = any as? Int { return Double(i) }
        if let s = any as? String { return Double(s) }
        return nil
    }

    static func parseISO(_ s: Any?) -> Date? {
        guard let s = s as? String else { return nil }
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = f.date(from: s) { return d }
        f.formatOptions = [.withInternetDateTime]
        return f.date(from: s)
    }

    static func clampRemaining(usedPercent: Double?) -> Double? {
        guard let u = usedPercent, u.isFinite else { return nil }
        return max(0, min(100, 100 - u))
    }

    static func mmdd(_ date: Date?) -> String? {
        guard let date else { return nil }
        return localString("MM-dd", from: date)
    }

    static func hhmm(_ date: Date) -> String {
        localString("HH:mm", from: date)
    }

    private static func localString(_ format: String, from date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = format
        return f.string(from: date)
    }

    /// Drops placeholder reset times: anything before 2000-01-01 is not a real
    /// reset (e.g. Antigravity reports 1970-01-01T00:00:00Z while the 5h window is full).
    static func validResetDate(_ date: Date?) -> Date? {
        guard let date, date.timeIntervalSince1970.isFinite, date.timeIntervalSince1970 >= 946_684_800 else { return nil }
        return date
    }

    // ISO8601DateFormatter alone accepts trailing garbage and rolls February 30 into March.
    private static func resetParser(_ format: String) -> DateFormatter {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = format
        return f
    }
    private static let wholeSeconds = resetParser("yyyy-MM-dd'T'HH:mm:ssXXXXX")
    private static let fractionalSeconds = resetParser("yyyy-MM-dd'T'HH:mm:ss.SSSXXXXX")

    static func parseReset(_ value: Any?) -> Date? {
        guard let text = value as? String else { return nil }
        let parser = text.contains(".") ? fractionalSeconds : wholeSeconds
        return validResetDate(parser.date(from: text))
    }

    /// Reset line under a ring.
    /// - Hourly windows (period ends in "h"): HH:mm when the reset is within 24h, else MM-dd;
    ///   without a valid time, a full window reads 满额 and anything else reads "—".
    /// - Weekly / monthly windows: MM-dd when the reset time is known, else "—".
    static func resetLabel(period: String, date: Date?, remaining: Double?, now: Date = Date(),
                           periodID: String? = nil) -> (text: String, style: ResetStyle) {
        let hourly = periodID.map { $0 == "5h" } ?? period.hasSuffix("h")
        guard let date = validResetDate(date) else {
            if hourly, let remaining, remaining >= 99.95 { return (L10n.tr("满额"), .muted) }
            return ("—", .muted)
        }
        if hourly, date.timeIntervalSince(now) < 24 * 3600 {
            return (hhmm(date), .hourly)
        }
        return (mmdd(date) ?? "—", .normal)
    }

    /// Live reset countdown, at most six ASCII characters: <1m / 42m / 14h22m / 2d14h.
    /// Returns nil when the value is not positive or would exceed the width.
    static func formatCountdown(_ seconds: TimeInterval) -> String? {
        guard seconds.isFinite, seconds > 0 else { return nil }
        let total = Int(seconds.rounded(.down))
        if total < 60 { return "<1m" }
        if total < 3600 { return "\(total / 60)m" }
        if total < 86400 { return String(format: "%dh%02dm", total / 3600, total % 3600 / 60) }
        let days = total / 86400
        guard days < 100 else { return nil }
        return String(format: "%dd%02dh", days, total % 86400 / 3600)
    }

    /// "AI 余量" header absolute timestamp: MM-dd HH:mm:ss ("" when the date is unknown).
    static func headerTimestamp(_ date: Date?, timeZone: TimeZone = .current) -> String {
        guard let date else { return "" }
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = timeZone
        f.dateFormat = "MM-dd HH:mm:ss"
        return f.string(from: date)
    }

    /// "AI 余量" header relative timestamp: 刚刚 / Nm前 / Nh前 / Nd前
    static func relativeAge(from date: Date?, now: Date = Date()) -> String {
        guard let date else { return "" }
        let s = now.timeIntervalSince(date)
        if s < 45 { return L10n.tr("刚刚") }
        if s < 3600 { return L10n.fmt("{0}m前", String(Int(s / 60))) }
        if s < 86400 { return L10n.fmt("{0}h前", String(Int(s / 3600))) }
        return L10n.fmt("{0}d前", String(Int(s / 86400)))
    }
}

// MARK: - Legacy widget-snapshot.json parser

enum WidgetSnapshotParser {
    static let staleAfterSeconds: TimeInterval = 15 * 60

    /// Period label from a quota window's length in minutes.
    static func periodLabel(windowMinutes: Double?) -> String {
        guard let m = windowMinutes else { return "剩" }
        if m <= 60 { return "1h" }
        if m <= 1440 { return "\(Int(m / 60))h" }
        if m <= 14400 { return "周" }
        return "月"
    }

    static func parse(_ root: [String: Any], now: Date = Date()) -> WidgetSnapshot {
        let generatedAt = ParserUtil.parseISO(root["generatedAt"])
        var byProvider: [String: [String: Any]] = [:]
        for entry in entryDicts(from: root) {
            if let p = entry["provider"] as? String { byProvider[p] = entry }
        }
        func stale(_ entry: [String: Any]?) -> Bool {
            guard let entry, let updatedAt = ParserUtil.parseISO(entry["updatedAt"]) else { return true }
            return now.timeIntervalSince(updatedAt) > staleAfterSeconds
        }
        func row(_ entry: [String: Any]?, _ id: String) -> [String: Any]? {
            (entry?["usageRows"] as? [[String: Any]])?.first { $0["id"] as? String == id }
        }
        // usageRows carry percentLeft directly; windows carry usedPercent. Row wins.
        // Reset time: the row's own window wins, then the provider window.
        func gauge(_ period: String, row r: [String: Any]?, fallbackWin win: [String: Any]?,
                   fixedPeriod: Bool = false) -> GaugeDatum {
            let reset = ParserUtil.parseReset((r?["window"] as? [String: Any])?["resetsAt"])
                ?? ParserUtil.parseReset(win?["resetsAt"])
            if let p = ParserUtil.num(r?["percentLeft"]) {
                let remaining = max(0, min(100, p))
                return makeGauge(period: period, remaining: remaining, reset: reset, now: now)
            }
            let resolvedPeriod = fixedPeriod ? period : (win.map { periodLabel(windowMinutes: num($0["windowMinutes"])) } ?? period)
            return makeGauge(period: resolvedPeriod, remaining: remainingOf(win), reset: reset, now: now)
        }
        func makeGauge(period: String, remaining: Double?, reset: Date?, now: Date) -> GaugeDatum {
            let label = ParserUtil.resetLabel(period: period, date: reset, remaining: remaining, now: now)
            return GaugeDatum(period: period, remaining: remaining,
                              resetText: label.text, resetStyle: label.style, resetAt: reset)
        }
        func sortedGauges(_ gs: [GaugeDatum]) -> [GaugeDatum] {
            func rank(_ period: String) -> Int {
                if period == "月" { return 0 }
                if period == "周" { return 1 }
                return 2
            }
            return gs.sorted { rank($0.period) < rank($1.period) }
        }

        var channels: [ChannelQuota] = []

        // 1. Codex — weekly
        let codex = byProvider["codex"]
        let codexWin = codex.flatMap { window($0, "secondary") ?? window($0, "primary") }
        channels.append(ChannelQuota(
            id: "codex", name: "Codex",
            gauges: [gauge("周", row: row(codex, "weekly"), fallbackWin: codexWin)],
            subText: nil, detailTooltip: nil,
            isStale: stale(codex)))

        // 2–3. AGY: only an explicit 300-minute window belongs in the right ring.
        let agy = byProvider["antigravity"]
        let agyPrimary = agy.flatMap { window($0, "primary") }
        let agySecondary = agy.flatMap { window($0, "secondary") }
        let prefix = "antigravity-quota-summary-"
        let hasSummary = (agy?["usageRows"] as? [[String: Any]])?.contains {
            ($0["id"] as? String)?.hasPrefix(prefix) == true
        } ?? false
        let degraded = agy != nil && !hasSummary && num(agyPrimary?["windowMinutes"]) == nil
            && num(agySecondary?["windowMinutes"]) == nil
        func agyCard(_ id: String, _ name: String, _ key: String, _ win: [String: Any]?) -> ChannelQuota {
            let fiveHour = num(win?["windowMinutes"]) == 300
            return ChannelQuota(id: id, name: name, gauges: [
                gauge("周", row: row(agy, prefix + key + "-weekly"), fallbackWin: fiveHour ? nil : win, fixedPeriod: true),
                gauge("5h", row: row(agy, prefix + key + "-5h"), fallbackWin: fiveHour ? win : nil),
            ], subText: nil, detailTooltip: nil, isStale: stale(agy),
               isDegradedAntigravity: degraded, antigravityUpdatedAt: ParserUtil.parseISO(agy?["updatedAt"]) ?? generatedAt)
        }
        channels.append(agyCard("agy-gemini", "Gemini", "gemini", agyPrimary))
        channels.append(agyCard("agy-claude", "Claude", "3p", agySecondary))

        // 4. Kimi Code — monthly + weekly + 5h
        let kimi = byProvider["kimi"]
        let kimiPrimary = kimi.flatMap { window($0, "primary") }
        let kimiSecondary = kimi.flatMap { window($0, "secondary") }
        channels.append(ChannelQuota(
            id: "kimi", name: "Kimi",
            gauges: sortedGauges([
                gauge("月", row: row(kimi, "kimi-monthly"), fallbackWin: nil),
                gauge("周", row: row(kimi, "primary"), fallbackWin: kimiPrimary),
                gauge("5h", row: row(kimi, "secondary"), fallbackWin: kimiSecondary),
            ]),
            subText: nil, detailTooltip: nil,
            isStale: stale(kimi)))

        // 5. 阿里百炼 — monthly
        let bailian = byProvider["alibabatokenplan"]
        let bailianWin = bailian.flatMap { window($0, "primary") }
        channels.append(ChannelQuota(
            id: "alibabatokenplan", name: "百炼",
            gauges: [gauge("月", row: row(bailian, "primary"), fallbackWin: bailianWin)],
            subText: nil, detailTooltip: nil,
            isStale: stale(bailian)))

        // 6. MiniMax — weekly (throttling) + 5h
        let mm = byProvider["minimax"]
        let mmPrimary = mm.flatMap { window($0, "primary") }
        let mmSecondary = mm.flatMap { window($0, "secondary") }
        channels.append(ChannelQuota(
            id: "minimax", name: "MiniMax",
            gauges: sortedGauges([
                gauge("周", row: row(mm, "secondary"), fallbackWin: mmSecondary),
                gauge("5h", row: row(mm, "primary"), fallbackWin: mmPrimary),
            ]),
            subText: nil, detailTooltip: nil,
            isStale: stale(mm)))

        // 7. WorkBuddy — credit pack
        let wb = byProvider["workbuddy"]
        let wbWin = wb.flatMap { window($0, "primary") }
        let wbResetsAt = ParserUtil.parseReset(wbWin?["resetsAt"])
        let credits = creditParts(wbWin?["resetDescription"] as? String)
        channels.append(ChannelQuota(
            id: "workbuddy", name: "WorkBuddy",
            gauges: [gauge(wbResetsAt != nil ? "月" : "余", row: row(wb, "primary"), fallbackWin: wbWin)],
            subText: credits.map { L10n.fmt("{0}/{1}分", $0.left, $0.totalShort) },
            detailTooltip: credits.map { L10n.fmt("剩余 {0} / {1} 积分", $0.left, $0.total) },
            isStale: stale(wb)))

        return WidgetSnapshot(generatedAt: generatedAt, channels: channels)
    }

    /// "1,050.43 / 52,100 credits left" -> (left: "1,050", total: "52,100", totalShort: "52.1k").
    /// Totals of 10,000 and up are abbreviated with a single non-zero decimal (52.1k, 50k).
    private static func creditParts(_ desc: String?) -> (left: String, total: String, totalShort: String)? {
        guard let desc else { return nil }
        let parts = desc.components(separatedBy: "/")
        guard parts.count >= 2,
              let left = creditInteger(parts[0]),
              let total = creditInteger(parts[1]),
              let totalValue = Double(total.replacingOccurrences(of: ",", with: "")) else { return nil }
        return (left, total, abbreviatedCredits(totalValue))
    }

    /// "1,050.43 credits left" -> "1,050" (whole part only, thousands separated)
    private static func creditInteger(_ raw: String) -> String? {
        let head = raw.split(separator: ".", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? raw
        let digits = head.filter(\.isNumber)
        guard !digits.isEmpty else { return nil }
        return groupedDigits(digits)
    }

    static func groupedDigits(_ digits: String) -> String {
        var rest = Substring(digits)
        var out = ""
        while rest.count > 3 {
            out = "," + rest.suffix(3) + out
            rest = rest.dropLast(3)
        }
        return rest + out
    }

    static func abbreviatedCredits(_ value: Double) -> String {
        guard value >= 10_000 else { return groupedDigits(String(Int(value))) }
        let k = String(format: "%.1f", value / 1000)
        return (k.hasSuffix(".0") ? String(k.dropLast(2)) : k) + "k"
    }

    /// `entries` has been observed both as an array and as a provider-keyed object; accept both.
    static func entryDicts(from root: [String: Any]) -> [[String: Any]] {
        if let arr = root["entries"] as? [[String: Any]] { return arr }
        if let obj = root["entries"] as? [String: Any] {
            return obj.compactMap { key, value in
                guard var v = value as? [String: Any] else { return nil }
                if v["provider"] == nil { v["provider"] = key }
                return v
            }
        }
        return []
    }

    /// 双快照择新：Legacy 原生快照与桥接手动快照（manual-widget-snapshot.json）
    /// 谁 generatedAt 更新读谁；任一缺失或无合法 generatedAt 时用另一份。
    static func pickNewerRoot(_ a: [String: Any]?, _ b: [String: Any]?) -> [String: Any]? {
        orderedRoots(a, b).first
    }

    static func orderedRoots(_ a: [String: Any]?, _ b: [String: Any]?) -> [[String: Any]] {
        [a, b].compactMap { $0 }.sorted {
            (ParserUtil.parseISO($0["generatedAt"]) ?? .distantPast) >
            (ParserUtil.parseISO($1["generatedAt"]) ?? .distantPast)
        }
    }

    private static func window(_ entry: [String: Any], _ key: String) -> [String: Any]? {
        entry[key] as? [String: Any]
    }

    private static func remainingOf(_ win: [String: Any]?) -> Double? {
        ParserUtil.clampRemaining(usedPercent: ParserUtil.num(win?["usedPercent"]))
    }

    private static func num(_ any: Any?) -> Double? { ParserUtil.num(any) }

}

// MARK: - refresh-now --stream NDJSON 进度

/// 一行 `ao-quota-bridge refresh-now --stream` 进度事件。
struct RefreshStreamEvent: Equatable {
    let event: String       // start / provider / ao_pool / ao_pool_agy / done
    let provider: String?   // provider 事件：widget 快照 provider 名
    let ok: Bool?
    let done: Int?
    let total: Int?
    let pending: [String]?  // 尚未完成的快照 provider 名

    var reloadsAOOnly: Bool {
        switch event {
        case "ao_pool", "ao_pool_fast", "ao_pool_agy": return true
        default: return false
        }
    }
}

enum RefreshStreamParser {
    static let allProviders = DaemonProviderMeta.builtInDefaults.map(\.id)
    static let allChannelIDs = DaemonProviderMeta.builtInDefaults.flatMap(\.channelIDs)

    /// 解析单行 NDJSON；非 JSON、缺 event 字段一律返回 nil（调用方直接忽略）。
    static func parse(line: String) -> RefreshStreamEvent? {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let data = trimmed.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data),
              let root = obj as? [String: Any],
              let event = root["event"] as? String, !event.isEmpty else { return nil }
        let providers = root["providers"] as? [String]
        return RefreshStreamEvent(
            event: event,
            provider: root["provider"] as? String,
            ok: root["ok"] as? Bool,
            done: root["done"] as? Int,
            total: root["total"] as? Int ?? providers?.count,
            pending: root["pending"] as? [String] ?? providers)
    }

    static func channelIDs(forProvider provider: String,
                           registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) -> [String] {
        let key = DaemonProviderMeta.canonical(provider, in: registry)
        return registry.first { $0.id == key }?.channelIDs ?? []
    }

    static func pendingChannelIDs(fromProviders pending: [String],
                                  registry: [DaemonProviderMeta] = DaemonProviderMeta.builtInDefaults) -> Set<String> {
        Set(pending.flatMap { channelIDs(forProvider: $0, registry: registry) })
    }

    /// 顶栏进度文字：「刷新 3/6…」；total 未知时「刷新中…」。
    static func progressText(done: Int, total: Int) -> String {
        total > 0 ? L10n.fmt("刷新 {0}/{1}…", String(done), String(total)) : L10n.tr("刷新中…")
    }
}

// MARK: - AO bridge /v1/snapshot parser

enum AOSnapshotParser {
    static func parse(_ root: [String: Any], now: Date = Date()) -> AOSnapshot {
        let rotation = root["rotation"] as? [String: Any]
        let preview = rotation?["preview"] as? [[String: Any]]
        let first = preview?.first
        let firstModel = first?["model"] as? String
        let nextModel = shortModelName(firstModel)
        let nextRemaining = ParserUtil.num(first?["quota_pct"])
        let previewModels = preview?.prefix(3).compactMap { shortModelName($0["model"] as? String) } ?? []
        let previewKeys = preview?.prefix(3).compactMap { text($0["candidate_key"]) ?? text($0["model"]) } ?? []
        let previewProviders = preview?.prefix(3).compactMap { text($0["provider"]) ?? "" } ?? []
        let candidates = parseCandidates(rotation?["candidates"])
        // The first preview names its candidate by key; a keyless preview may only borrow the
        // unique candidate inside the preview's provider (own model or surge target).
        let nextBoostPreview = previewKeys.first.flatMap { entry in
            AOSnapshot.previewCandidate(entry, provider: previewProviders.first, in: candidates)?.pacing?.boostPreview
        }

        var rotationRoles: [String: RoleRotationPool] = [:]
        var measured: [String: Double] = [:]
        var stale: [String: Double] = [:]
        func collectWeekly(_ pool: [String: Any]) {
            for case let row as [String: Any] in pool["candidates"] as? [Any] ?? [] {
                if let value = row["quota_pct"] as? NSNumber, CFGetTypeID(value) == CFBooleanGetTypeID() { continue }
                guard let id = text(row["provider"]), id == "agy-gemini" || id == "agy-claude",
                      let pct = finiteNumber(row["quota_pct"]), (0...100).contains(pct) else { continue }
                switch text(row["quota_state"]) {
                case "measured": measured[id] = pct
                case "stale": stale[id] = pct
                default: break
                }
            }
        }
        if let rotation { collectWeekly(rotation) }
        if let rawRoles = root["rotation_roles"] as? [String: Any] {
            for roleKey in rawRoles.keys.sorted() {
                guard let roleDict = rawRoles[roleKey] as? [String: Any] else { continue }
                collectWeekly(roleDict)
                let roleName = text(roleDict["role"]) ?? roleKey
                rotationRoles[roleKey] = parseRolePool(role: roleName, raw: roleDict)
            }
        }
        if rotationRoles["worker"] == nil, let rotation {
            rotationRoles["worker"] = parseRolePool(role: text(rotation["role"]) ?? "worker", raw: rotation)
        }

        let watchdog = root["watchdog"] as? [String: Any]
        let watchdogState = watchdog?["state"] as? String

        let codex = root["codex"] as? [String: Any]
        let alignment = codex?["alignment"] as? String

        var alerts: [String] = []
        if let alignment, alignment != "aligned" {
            alerts.append("Codex \(alignment)")
        }
        if let channels = root["channels"] as? [[String: Any]] {
            for ch in channels {
                guard let id = ch["identity_id"] as? String else { continue }
                if let actionState = ch["last_action_state"] as? String,
                   !["done", "running", "queued", "ok", "idle", "app_user_confirmed"].contains(actionState) {
                    alerts.append("\(id) \(translate(actionState))")
                    continue
                }
                if let fp = ch["fp_status"] as? String,
                   fp == "missing" || fp == "unreachable" {
                    // workbuddy_billing is expected to have no billing credential; not an alert
                    if id == "workbuddy_billing" && fp == "missing" { continue }
                    // monitor channels flap with app/browser reachability; only routing/exec
                    // channel fingerprint problems are actionable faults
                    if ch["kind"] as? String == "monitor" { continue }
                    alerts.append("\(id) \(translate(fp))")
                    continue
                }
                if ch["needs_app_refresh"] as? Bool == true {
                    // monitor channels flap with app/browser reachability; not actionable
                    if ch["kind"] as? String == "monitor" { continue }
                    alerts.append(L10n.fmt("{0} 待刷新", id))
                }
            }
        }
        let autoRefresh = root["auto_refresh"] as? [String: Any]
        let autoRefreshEnabled = autoRefresh?["enabled"] as? Bool ?? true

        let channelAlerts = Self.channelAlerts(from: root["channels"] as? [[String: Any]] ?? [])

        var bailianCredits: ProviderCredits?
        if let credits = (root["provider_credits"] as? [String: Any])?["bailian"] as? [String: Any],
           let remaining = ParserUtil.num(credits["remaining"]), remaining.isFinite,
           let total = ParserUtil.num(credits["total"]), total.isFinite, total > 0 {
            bailianCredits = ProviderCredits(remaining: remaining, total: total)
        }

        let providerResets = root["provider_resets"] as? [String: Any]
        let kimiMonthlyResetAt = ParserUtil.parseReset(providerResets?["kimi_monthly"])

        return AOSnapshot(
            nextModel: nextModel,
            nextModelRemaining: nextRemaining,
            watchdogState: watchdogState,
            codexAlignment: alignment,
            alerts: alerts,
            channelAlerts: channelAlerts,
            autoRefreshEnabled: autoRefreshEnabled,
            bailianCredits: bailianCredits,
            kimiMonthlyResetAt: kimiMonthlyResetAt,
            candidates: candidates,
            previewModels: previewModels,
            nextBoostPreview: nextBoostPreview,
            rotationRoles: rotationRoles,
            agyWeeklyFallback: measured.merging(stale) { current, _ in current },
            previewKeys: Array(previewKeys),
            previewProviders: Array(previewProviders),
            aoFetchedAt: now,
            radarNextBoundaryTs: ParserUtil.parseReset(text(root["radar_next_boundary_ts"]))
        )
    }

    // MARK: - 卡片内中文异常提示

    /// 桥接通道 id -> HUD 卡片 id；antigravity 对应 Gemini / Claude 两张卡。
    /// `antigravity-*` 是同一组卡的历史别名，与 `agy-*` 同步产出。
    static func cardIDs(forBridgeChannel id: String) -> [String] {
        switch id {
        case "codex", "codex_device": return ["codex"]
        case "antigravity":
            return ["agy-gemini", "agy-claude", "antigravity-gemini", "antigravity-claude"]
        case "kimi": return ["kimi"]
        case "bailian": return ["alibabatokenplan"]
        case "minimax", "minimax_exec": return ["minimax"]
        case "workbuddy_billing", "workbuddy_chrome": return ["workbuddy"]
        default: return []
        }
    }

    private static let authErrorKeywords = ["auth", "unauthorized", "token", "login", "denied"]

    /// 桥接 channels -> HUD 卡片 id -> 中文异常提示。
    /// 同一张卡对应多个桥接通道时按 需重登 > 其他失败 > 待同步 取最严重的一条。
    static func channelAlerts(from channels: [[String: Any]]) -> [String: ChannelAlert] {
        var ranked: [String: (alert: ChannelAlert, rank: Int)] = [:]
        for ch in channels {
            guard let id = (ch["identity_id"] as? String) ?? (ch["id"] as? String) else { continue }
            let actionState = lowered(ch["last_action_state"])
            let errorClass = lowered(ch["last_error_class"])
            let isMonitor = (ch["kind"] as? String) == "monitor"
            // monitor 通道的 needs_app_refresh 随 App/浏览器可达性抖动，不作为异常。
            let needsRefresh = lowered(ch["sync_state"]) == "needs_refresh"
                || (ch["needs_app_refresh"] as? Bool == true && !isMonitor)

            var candidate: (alert: ChannelAlert, rank: Int)?
            if actionState == "failed" {
                if errorClass == "timeout" {
                    candidate = (ChannelAlert(badge: "刷新超时",
                                               detail: "上次同步超时，当前展示缓存数据",
                                               isError: false), 1)
                } else if let errorClass, authErrorKeywords.contains(where: { errorClass.contains($0) }) {
                    candidate = (ChannelAlert(badge: "需重登",
                                               detail: "账号登录态异常，请重新登录",
                                               isError: true, code: "relogin"), 0)
                } else {
                    candidate = (ChannelAlert(badge: "同步异常",
                                               detail: "上次同步失败，稍后自动重试",
                                               isError: false), 1)
                }
            } else if needsRefresh {
                candidate = (ChannelAlert(badge: "待同步",
                                           detail: "检测到账号切换，正在等待同步",
                                           isError: false), 2)
            }
            guard let candidate else { continue }
            for cardID in cardIDs(forBridgeChannel: id) {
                if let existing = ranked[cardID], existing.rank <= candidate.rank { continue }
                ranked[cardID] = candidate
            }
        }
        return ranked.mapValues(\.alert)
    }

    private static func lowered(_ value: Any?) -> String? {
        guard let text = (value as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
              !text.isEmpty else { return nil }
        return text
    }

    private static func parseRolePool(role: String, raw: [String: Any]?) -> RoleRotationPool {
        let state = text(raw?["state"]) ?? "unavailable"
        let preview = raw?["preview"] as? [[String: Any]]
        let previewModels = preview?.prefix(3).compactMap { text($0["candidate_key"]) ?? text($0["model"]) } ?? []
        let previewProviders = preview?.prefix(3).compactMap { text($0["provider"]) ?? "" } ?? []
        let candidates = parseCandidates(raw?["candidates"])
        let omittedCount = (raw?["omitted_count"] as? Int) ?? 0
        return RoleRotationPool(
            role: role,
            state: state,
            candidates: candidates,
            previewModels: previewModels,
            omittedCount: omittedCount,
            previewProviders: previewProviders
        )
    }

    static func directoryProviderID(channel: String?, provider: String? = nil) -> String? {
        for raw in [channel, provider] {
            guard let key = raw?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
                  !key.isEmpty else { continue }
            switch key {
            case "ao-codex", "codex":
                return "codex"
            case "ao-agy", "agy-gemini", "agy-claude", "antigravity":
                return "antigravity"
            default:
                continue
            }
        }
        return nil
    }

    fileprivate static func matchedHint(
        quotaAccountKey: String?,
        channel: String?,
        provider: String? = nil,
        hints: [String: [AccountIdentityHint]]
    ) -> AccountIdentityHint? {
        guard let quotaKey = AccountText.key(quotaAccountKey),
              let providerID = directoryProviderID(channel: channel, provider: provider),
              let members = hints[providerID] else { return nil }
        return members.first { !$0.removed && $0.id == quotaKey }
    }

    fileprivate static func orderedDistinctKeys(_ entries: [(key: String, isDefault: Bool)]) -> [String] {
        var defaultKeys: [String] = []
        var otherKeys: [String] = []
        var seen = Set<String>()
        for entry in entries where entry.isDefault {
            if seen.insert(entry.key).inserted { defaultKeys.append(entry.key) }
        }
        for entry in entries where !entry.isDefault {
            if seen.insert(entry.key).inserted { otherKeys.append(entry.key) }
        }
        return defaultKeys + otherKeys
    }

    fileprivate struct DisplayIdentity {
        let key: String
        let base: String?
        let emailCompact: String?
        let orgCompact: String?
        let slot: Int
    }

    fileprivate static func disambiguatedLabels(for items: [DisplayIdentity]) -> [String] {
        var keysByBase: [String: Set<String>] = [:]
        var emailsByBase: [String: [String: String]] = [:]
        var orgsByBase: [String: [String: String]] = [:]
        for item in items {
            guard let base = item.base else { continue }
            keysByBase[base, default: []].insert(item.key)
            if let email = item.emailCompact, email != base {
                emailsByBase[base, default: [:]][item.key] = email
            }
            if let org = item.orgCompact, org != base {
                orgsByBase[base, default: [:]][item.key] = org
            }
        }
        func uniqueValue(_ value: String?, in map: [String: String]?) -> String? {
            guard let value, let map else { return nil }
            let matches = map.values.filter { $0 == value }.count
            return matches == 1 ? value : nil
        }
        return items.map { item in
            let fallback = L10n.fmt("账号{0}", String(item.slot))
            guard let base = item.base else { return fallback }
            guard (keysByBase[base]?.count ?? 0) > 1 else {
                return AccountText.isInternalKey(base) ? fallback : base
            }
            let suffix = uniqueValue(item.emailCompact, in: emailsByBase[base])
                ?? uniqueValue(item.orgCompact, in: orgsByBase[base])
                ?? fallback
            let label = "\(base) · \(suffix)"
            return AccountText.isInternalKey(label) ? fallback : label
        }
    }

    private static func nonDefaultKey(_ value: String?) -> String? {
        guard let key = AccountText.key(value), key != "default" else { return nil }
        return key
    }

    private static func candidateIdentityKey(_ candidate: AOCandidate) -> String? {
        nonDefaultKey(candidate.resolvedAccount)
            ?? nonDefaultKey(candidate.quotaAccountKey)
            ?? nonDefaultKey(candidate.account)
    }

    private static func candidateChannelKey(_ candidate: AOCandidate) -> String {
        text(candidate.channel) ?? text(candidate.provider) ?? ""
    }

    static func resolveCandidateLabels(
        _ candidates: [AOCandidate],
        hints: [String: [AccountIdentityHint]] = [:]
    ) -> [AOCandidate] {
        struct ResolvedMeta {
            let channelKey: String
            let identityKey: String?
            let member: AccountIdentityHint?
            let alias: String?
            let email: String?
            let organization: String?
            let base: String?
            let hasMultiDirectory: Bool
            let isExplicitlyBound: Bool
        }
        let metadata = candidates.map { candidate -> ResolvedMeta in
            let channelKey = candidateChannelKey(candidate)
            let identityKey = candidateIdentityKey(candidate)
            let providerID = directoryProviderID(channel: candidate.channel, provider: candidate.provider)
            let member = matchedHint(quotaAccountKey: candidate.quotaAccountKey,
                                     channel: candidate.channel,
                                     provider: candidate.provider,
                                     hints: hints)
            let alias = AccountText.readable(candidate.accountAlias) ?? AccountText.readable(member?.alias)
            let email = AccountText.readable(member?.email)
            let organization = AccountText.readable(candidate.orgName) ?? AccountText.readable(member?.organization)
            let base = AccountText.compactLabel(alias: alias, email: email, organization: organization,
                                                maxPrefix: 24, ellipsisForStrippedDomain: false)
            let hasMultiDirectory = providerID.map { (hints[$0]?.filter { !$0.removed }.count ?? 0) >= 2 } ?? false
            let isExplicitlyBound = candidate.bindingMode == "strict"
                || (text(candidate.account).map { $0 != "default" } ?? false)
            return ResolvedMeta(
                channelKey: channelKey,
                identityKey: identityKey,
                member: member,
                alias: alias,
                email: email,
                organization: organization,
                base: base,
                hasMultiDirectory: hasMultiDirectory,
                isExplicitlyBound: isExplicitlyBound
            )
        }

        var rawEntriesByChannel: [String: [(key: String, isDefault: Bool)]] = [:]
        var firstMetaByChannelKey: [String: [String: ResolvedMeta]] = [:]
        for meta in metadata {
            guard let identityKey = meta.identityKey else { continue }
            rawEntriesByChannel[meta.channelKey, default: []].append(
                (key: identityKey, isDefault: meta.member?.isDefault == true)
            )
            if firstMetaByChannelKey[meta.channelKey]?[identityKey] == nil {
                firstMetaByChannelKey[meta.channelKey, default: [:]][identityKey] = meta
            }
        }

        var labelsByChannelKey: [String: [String: String]] = [:]
        var distinctCountByChannel: [String: Int] = [:]
        for (channelKey, entries) in rawEntriesByChannel {
            let orderedKeys = orderedDistinctKeys(entries)
            distinctCountByChannel[channelKey] = orderedKeys.count
            let items = orderedKeys.enumerated().map { idx, key -> DisplayIdentity in
                let meta = firstMetaByChannelKey[channelKey]?[key]
                return DisplayIdentity(
                    key: key,
                    base: meta?.base,
                    emailCompact: AccountText.compactLabel(alias: nil, email: meta?.email, organization: nil,
                                                           maxPrefix: 24, ellipsisForStrippedDomain: false),
                    orgCompact: AccountText.compactLabel(alias: nil, email: nil,
                                                         organization: meta?.organization, maxPrefix: 24,
                                                         ellipsisForStrippedDomain: false),
                    slot: idx + 1
                )
            }
            let labels = disambiguatedLabels(for: items)
            var mapping: [String: String] = [:]
            for (item, label) in zip(items, labels) {
                mapping[item.key] = label
            }
            labelsByChannelKey[channelKey] = mapping
        }

        return zip(candidates, metadata).map { original, meta in
            var candidate = original
            let hasExplicitAliasOrOrg = meta.alias != nil || meta.organization != nil
            let needsDistinction = (distinctCountByChannel[meta.channelKey] ?? 0) >= 2
            let shouldShow = hasExplicitAliasOrOrg
                || meta.isExplicitlyBound
                || needsDistinction
                || (meta.member != nil && meta.hasMultiDirectory)
            if let identityKey = meta.identityKey {
                candidate.accountLabel = shouldShow ? labelsByChannelKey[meta.channelKey]?[identityKey] : nil
            } else {
                candidate.accountLabel = hasExplicitAliasOrOrg ? meta.base : nil
            }
            return candidate
        }
    }

    private static func parseCandidates(_ value: Any?, hints: [String: [AccountIdentityHint]] = [:]) -> [AOCandidate] {
        let rows = (value as? [Any] ?? []).compactMap { $0 as? [String: Any] }
        let parsed = rows.compactMap(parseCandidate)
        return resolveCandidateLabels(parsed, hints: hints)
    }

    private static func parseCandidate(_ row: [String: Any]) -> AOCandidate? {
        guard let model = row["model"] as? String,
              let name = shortModelName(model) else { return nil }
        let pacing = (row["pacing"] as? [String: Any]).map { fields in
            let rawETA = fields["surge_eta_sec"]
            let eta = ParserUtil.integer(rawETA).flatMap { (1...86400).contains($0) ? $0 : nil }
            return CandidatePacing(
                state: text(fields["state"]) ?? "neutral",
                surplusPct: finiteNumber(fields["surplus_pct"]),
                daysLeft: finiteNumber(fields["days_left"]),
                scoreDelta: finiteNumber(fields["score_delta"]) ?? 0,
                boostPreview: text(fields["boost_preview"]),
                deficitGuardDisabled: fields["deficit_guard_disabled"] as? Bool ?? false,
                label: text(fields["label"]),
                rho: finiteNumber(fields["rho"]),
                mult: finiteNumber(fields["mult"]),
                burstMult: finiteNumber(fields["burst_mult"]),
                surge24h: ParserUtil.boolean(fields["surge_24h"]) == true
                    && (rawETA == nil || rawETA is NSNull || eta != nil),
                surgeEtaSec: eta
            )
        }
        var candidate = AOCandidate(
            model: model, shortName: name,
            provider: text(row["provider"]) ?? "",
            score: finiteNumber(row["score"]) ?? 0,
            quotaPct: finiteNumber(row["quota_pct"]),
            eligible: row["eligible"] as? Bool,
            skipReason: text(row["skip_reason"]),
            pacing: pacing,
            weight: finiteNumber(row["weight"]) ?? 1,
            effort: text(row["effort"]),
            channel: text(row["channel"]),
            fast: row["fast"] as? Bool ?? false
        )
        candidate.candidateKey = text(row["candidate_key"])
        candidate.resolvedAccount = AccountText.key(row["resolved_account"])
        candidate.quotaAccountKey = AccountText.key(row["quota_account_key"])
        candidate.account = text(row["account"])
        candidate.bindingMode = text(row["binding_mode"])
        candidate.accountAlias = AccountText.readable(AccountText.safe(row["account_alias"]))
        candidate.orgName = AccountText.readable(AccountText.safe(row["org_name"]))
        return candidate
    }

    fileprivate static func text(_ value: Any?) -> String? {
        guard let text = (value as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !text.isEmpty else { return nil }
        return text
    }

    private static func finiteNumber(_ value: Any?) -> Double? {
        guard let number = ParserUtil.num(value), number.isFinite else { return nil }
        return number
    }

    static func shortModelName(_ model: String?) -> String? {
        guard let model, !model.isEmpty else { return nil }
        if let idx = model.lastIndex(of: "/") {
            return String(model[model.index(after: idx)...])
        }
        return model
    }

    private static func translate(_ raw: String) -> String {
        switch raw {
        case "app_unobserved": return L10n.tr("待确认")
        case "missing": return L10n.tr("指纹缺失")
        case "unreachable": return L10n.tr("不可达")
        default: return raw
        }
    }
}

// MARK: - Menu bar anchor layout

enum MenuBarAnchorLayout {
    /// Computes the panel's bottom-left origin directly below a menu bar status item
    /// in AppKit screen coordinates, clamping horizontally within `visibleFrame` and
    /// protecting the bottom edge when a tall panel would dip below `visibleFrame.minY`.
    static func originBelowStatusItem(
        buttonScreenFrame: CGRect,
        panelSize: CGSize,
        visibleFrame: CGRect,
        topGap: CGFloat = 6,
        edgeMargin: CGFloat = 8
    ) -> CGPoint {
        let minX = visibleFrame.minX + edgeMargin
        let maxX = max(minX, visibleFrame.maxX - panelSize.width - edgeMargin)
        let rawX = buttonScreenFrame.midX - panelSize.width / 2
        let x = min(max(rawX, minX), maxX)

        let rawY = visibleFrame.maxY - panelSize.height - topGap
        let y = max(visibleFrame.minY + edgeMargin, rawY)

        return CGPoint(x: round(x), y: round(y))
    }
}

enum QuotaSnapshotV2Parser {
    static func parse(_ root: [String: Any], now: Date = Date()) -> WidgetSnapshot {
        typealias Meta = DaemonProviderMeta
        let registry = Meta.parseList(from: root)
        var seen = Set<String>()
        let channels = (root["channels"] as? [Any] ?? []).compactMap { item -> ChannelQuota? in
            guard let row = item as? [String: Any], let detected = row["detected"] as? NSNumber,
                  CFGetTypeID(detected) == CFBooleanGetTypeID(), detected.boolValue,
                  let id = row["id"] as? String, Meta.key(id.lowercased()) != nil else { return nil }
            let owner = registry.first { $0.channelIDs.contains(id) }
            let fallback = Meta.builtInDefaults.first { $0.channelIDs.contains(id) }
            if let provider = row["provider"] {
                guard let pid = Meta.key(provider) else { return nil }
                if let expected = owner ?? fallback, pid != expected.id && !expected.aliases.contains(pid) { return nil }
                if owner == nil && registry.contains(where: { $0.id == pid && !$0.channels.isEmpty }) { return nil }
            }
            guard seen.insert(id).inserted else { return nil }
            let spec = owner?.channels.first { $0.id == id }
            let name = spec?.name ?? Meta.text(row["name"]) ?? id
            let members = row["accounts"] as? [[String: Any]] ?? []
            let isolationFailed = row["accounts_error"] as? String == "isolation_unverified" ||
                (!members.isEmpty && owner?.quota.isolation_verified == false)
            func reading(_ fields: [String: Any]) -> ChannelQuota {
                parseReading(fields, id: id, name: name, spec: spec, now: now, isolationFailed: isolationFailed)
            }
            var card = reading(row)
            var keys = Set<String>()
            if let raw = row["accounts"], !(raw is NSNull), members.isEmpty && !isolationFailed {
                card.accountIssue = raw is [[String: Any]] ? "暂无账号" : "账号列表异常"
            }
            for member in members {
                guard let key = AccountText.key(member["account_key"]), keys.insert(key).inserted else {
                    card.accounts = []
                    card.accountIssue = "账号列表异常"
                    break
                }
                let identity = AccountName(key, alias: member["alias"], organization: member["org_name"])
                let item = QuotaAccount(id: key, name: identity,
                                        claimDigest: member["claim_digest"] as? String,
                                        identityVerified: ParserUtil.boolean(member["identity_verified"]),
                                        isDefault: member["is_default"] as? Bool == true, reading: reading(member),
                                        removed: member["state"] as? String == "account_missing" ||
                                            member["error_code"] as? String == "account_missing" ||
                                            member["status"] as? String == "account_missing",
                                        updatedAt: ParserUtil.parseISO(member["updated_at"]), round: member["round"] as? Int)
                card.accounts.append(item)
            }
            let defaults = card.accounts.filter(\.isDefault)
            card.selectedKey = AccountText.key(row["account_key"]) ?? (defaults.count == 1 ? defaults[0].id : nil)
            if card.accounts.isEmpty && (row["error_code"] as? String == "account_missing" || row["status"] as? String == "account_missing") {
                card.accountIssue = "所选账号已移除"
            }
            if let error = row["accounts_error"] as? String, !isolationFailed,
               !card.accounts.isEmpty || !["unsupported", "source_missing"].contains(error) {
                card.accountIssue = "账号列表不可用"
            }
            return card
        }
        let auto = root["auto_refresh"] as? [String: Any]
        return WidgetSnapshot(generatedAt: ParserUtil.parseISO(root["generated_at"]), channels: channels,
                              autoRefreshEnabled: auto?["enabled"] as? Bool ?? true,
                              providerRegistry: registry)
    }

    private static func parseReading(_ row: [String: Any], id: String, name: String,
                                     spec: DaemonProviderMeta.Channel?, now: Date, isolationFailed: Bool) -> ChannelQuota {
        typealias Meta = DaemonProviderMeta
        let status = row["status"] as? String
        let error = row["error_code"] as? String
        if isolationFailed || error == "isolation_unverified" || status == "isolation_unverified" ||
            row["state"] as? String == "isolation_unverified" {
            var blocked = ChannelQuota(id: id, name: name, gauges: [], subText: nil, detailTooltip: nil, isStale: false)
            blocked.defaultIcon = spec?.icon
            blocked.alert = ChannelAlert(badge: "隔离未证", detail: "账号隔离尚未核验，暂不显示额度", isError: true)
            return blocked
        }
        var values: [String: GaugeDatum] = [:]
        var order: [String] = []
        for case let g as [String: Any] in row["gauges"] as? [Any] ?? [] {
            guard let label = Meta.text(g["period"], limit: 6),
                  let pct = Meta.number(g["remaining_pct"]), (0...100).contains(pct) else { continue }
            if let raw = g["window_minutes"], !(raw is NSNull) {
                guard let m = Meta.number(raw), (1...5256000).contains(m), m.rounded() == m else { continue }
            }
            let pid: String
            if let spec {
                guard let p = spec.periods.first(where: { $0.label == label }),
                      g["period_id"] == nil || g["period_id"] as? String == p.id else { continue }
                pid = p.id
            } else {
                // Original v2 wire labels, only when declarations are absent.
                guard let old = ["月": "month", "周": "week", "日": "day", "5h": "5h"][label],
                      g["period_id"] == nil || g["period_id"] as? String == old else { continue }
                pid = old
            }
            guard values[pid] == nil else { continue }
            let date = ParserUtil.parseReset(Meta.text(g["resets_at"], limit: 64))
            let reset = ParserUtil.resetLabel(period: label, date: date, remaining: pct, now: now, periodID: pid)
            values[pid] = GaugeDatum(period: label, remaining: pct, resetText: reset.text,
                                     resetStyle: reset.style, periodID: pid, resetAt: date)
            order.append(pid)
        }
        let gauges = (spec?.periods.map(\.id) ?? order).compactMap { values[$0] }
        var credits: ProviderCredits?
        if let raw = row["credits"] as? [String: Any],
           let left = DaemonProviderMeta.number(raw["remaining"]), left >= 0, left < Double(Int.max),
           let total = DaemonProviderMeta.number(raw["total"]), total > 0, total < Double(Int.max) {
            credits = ProviderCredits(remaining: left, total: total)
        }
        var card = ChannelQuota(id: id, name: name, gauges: gauges,
                                subText: credits?.compactText, detailTooltip: credits?.tooltipText,
                                isStale: status == "stale")
        card.defaultIcon = spec?.icon
        if status == "auth_blocked" || error == "auth_blocked" || status == "auth_required" || error == "auth_required" {
            card.alert = ChannelAlert(badge: "需重登", detail: "登录已失效，请重新连接账号", isError: true, code: "relogin")
        } else if error == "account_missing" || status == "account_missing" {
            card.alert = ChannelAlert(badge: "已移除", detail: "所选账号已移除", isError: true)
        } else if error == "limits_missing" || error == "unsupported" {
            card.alert = ChannelAlert(badge: "未知", detail: error == "unsupported" ? "来源暂不支持" : "暂无额度窗口", isError: false)
        } else if status == "timeout" || error == "timeout" {
            card.alert = ChannelAlert(badge: "刷新超时", detail: "刷新超时，稍后可重试", isError: false)
        } else if status == "error" || status == "stale" || error != nil {
            card.alert = ChannelAlert(badge: "同步异常", detail: "额度同步异常，请稍后重试", isError: false)
        }
        return card
    }
}

// MARK: - Optional pool editor protocol

struct ExecutionCapability: Decodable, Equatable {
    let exec_scope: String?
    let runtime_lock_basis: String?
    let runtime_lock_verified: Bool?
    let exec_verified: Bool?

    var canPin: Bool {
        (exec_scope == "native_selectable" || exec_scope == "isolated_exec") &&
        runtime_lock_basis == "platform_native_lock" && runtime_lock_verified == true && exec_verified == true
    }

    var label: String {
        if canPin { return L10n.tr("已实证全程锁定可执行") }
        return runtime_lock_basis == "observable_only" ? L10n.tr("仅启动可观测") : L10n.tr("仅查看／目标")
    }
}

struct PoolAccount: Decodable, Identifiable, Equatable {
    struct Bucket: Decodable, Equatable {
        let remaining_pct: Double?
        let status: String?
        let error_code: String?

        var label: String {
            if status == "auth_blocked" || error_code == "auth_blocked" { return L10n.tr("需重登") }
            if status == "account_missing" || error_code == "account_missing" { return L10n.tr("已移除") }
            guard let pct = remaining_pct, (0...100).contains(pct) else { return L10n.tr("未知") }
            return String(format: "%.0f%%", pct)
        }
    }

    let id: String
    let quotaAccountKey: String?
    let name: AccountName
    let isDefault: Bool
    let capability: ExecutionCapability
    let buckets: [String: Bucket]
    let authState: String?
    var resolvedAlias: String? = nil
    var resolvedEmail: String? = nil
    var resolvedOrganization: String? = nil

    enum CodingKeys: String, CodingKey { case account_key, quota_account_key, alias, org_name, is_default, buckets, auth_state }
    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .account_key)
        quotaAccountKey = AccountText.key(try fields.decodeIfPresent(String.self, forKey: .quota_account_key))
        name = AccountName(id, alias: try fields.decodeIfPresent(String.self, forKey: .alias),
                           organization: try fields.decodeIfPresent(String.self, forKey: .org_name))
        isDefault = try fields.decodeIfPresent(Bool.self, forKey: .is_default) ?? false
        capability = try ExecutionCapability(from: decoder)
        buckets = try fields.decodeIfPresent([String: Bucket].self, forKey: .buckets) ?? [:]
        authState = try fields.decodeIfPresent(String.self, forKey: .auth_state)
    }

    var blockedReason: String? {
        if AccountText.key(id) == nil { return L10n.tr("账号标识无效") }
        if let state = authState, ["auth_blocked","broken","signed_out","unauthorized","account_missing"].contains(state) {
            return L10n.tr("账号不可用，请检查登录状态")
        }
        return capability.canPin ? nil : L10n.fmt("{0}，未验证全程锁定与执行，不能固定账号", capability.label)
    }

    fileprivate var readableAlias: String? {
        AccountText.readable(name.alias) ?? AccountText.readable(resolvedAlias)
    }

    fileprivate var readableEmail: String? {
        AccountText.readable(resolvedEmail)
    }

    fileprivate var readableOrganization: String? {
        AccountText.readable(name.organization) ?? AccountText.readable(resolvedOrganization)
    }

    fileprivate var compactBaseLabel: String? {
        AccountText.compactLabel(alias: readableAlias, email: readableEmail,
                                 organization: readableOrganization, maxPrefix: 8)
    }

    fileprivate static func displayLabels(for accounts: [PoolAccount]) -> [String] {
        let orderedKeys = AOSnapshotParser.orderedDistinctKeys(
            accounts.map { (key: $0.id, isDefault: $0.isDefault) }
        )
        var slotByKey: [String: Int] = [:]
        for (idx, key) in orderedKeys.enumerated() { slotByKey[key] = idx + 1 }
        let items = accounts.enumerated().map { idx, account in
            AOSnapshotParser.DisplayIdentity(
                key: account.id,
                base: account.compactBaseLabel,
                emailCompact: AccountText.compactLabel(alias: nil, email: account.readableEmail,
                                                       organization: nil, maxPrefix: 8),
                orgCompact: AccountText.compactLabel(alias: nil, email: nil,
                                                     organization: account.readableOrganization, maxPrefix: 8),
                slot: slotByKey[account.id] ?? (idx + 1)
            )
        }
        return AOSnapshotParser.disambiguatedLabels(for: items)
    }

    func title(provider: String?, among peers: [PoolAccount] = []) -> String {
        let list: [PoolAccount]
        if peers.isEmpty {
            list = [self]
        } else if peers.contains(where: { $0.id == id }) {
            list = peers
        } else {
            list = peers + [self]
        }
        let labels = Self.displayLabels(for: list)
        let idx = list.firstIndex { $0.id == id } ?? 0
        let display = idx < labels.count ? labels[idx] : L10n.fmt("账号{0}", "1")
        let quota = provider.flatMap { buckets[$0]?.label } ?? L10n.tr("未知")
        return "\(display) · \(quota)"
    }
}

struct AOModelCapability: Decodable, Equatable {
    let quotaProvider: String?
    let effortMode: String
    let allowedEfforts: [String]
    let supportsFast: Bool
    let effortHint: String

    enum CodingKeys: String, CodingKey {
        case quotaProvider = "quota_provider"
        case effortMode = "effort_mode", allowedEfforts = "allowed_efforts"
        case supportsFast = "supports_fast", effortHint = "effort_hint"
    }
}

struct AOChannelSchema: Decodable, Equatable {
    let channel: String
    let models: [String]
}

struct AOPoolRoleEntry: Decodable, Identifiable, Equatable {
    let index: Int
    let channel, model: String
    let effort, tier, note: String?
    let account: String?
    let quotaAccountKey: String?
    let accountName: AccountName?
    let weight: Double
    let enabled, fast: Bool
    let capability: AOModelCapability
    var resolvedAlias: String? = nil
    var resolvedEmail: String? = nil
    var resolvedOrganization: String? = nil
    var id: Int { index }

    enum CodingKeys: String, CodingKey {
        case index, channel, model, effort, tier, note, weight, enabled, fast, account, account_alias, org_name, quota_account_key
    }
    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        index = try fields.decode(Int.self, forKey: .index)
        channel = try fields.decode(String.self, forKey: .channel)
        model = try fields.decode(String.self, forKey: .model)
        effort = try fields.decodeIfPresent(String.self, forKey: .effort)
        tier = try fields.decodeIfPresent(String.self, forKey: .tier)
        note = try fields.decodeIfPresent(String.self, forKey: .note)
        weight = try fields.decode(Double.self, forKey: .weight)
        enabled = try fields.decode(Bool.self, forKey: .enabled)
        fast = try fields.decode(Bool.self, forKey: .fast)
        account = try fields.decodeIfPresent(String.self, forKey: .account)
        quotaAccountKey = AccountText.key(try fields.decodeIfPresent(String.self, forKey: .quota_account_key))
        accountName = try account.map {
            AccountName($0, alias: try fields.decodeIfPresent(String.self, forKey: .account_alias),
                        organization: try fields.decodeIfPresent(String.self, forKey: .org_name))
        }
        capability = try AOModelCapability(from: decoder)
    }

    fileprivate var readableAlias: String? {
        AccountText.readable(accountName?.alias) ?? AccountText.readable(resolvedAlias)
    }

    fileprivate var readableEmail: String? {
        AccountText.readable(resolvedEmail)
    }

    fileprivate var readableOrganization: String? {
        AccountText.readable(accountName?.organization) ?? AccountText.readable(resolvedOrganization)
    }

    fileprivate var compactBaseLabel: String? {
        AccountText.compactLabel(alias: readableAlias, email: readableEmail,
                                 organization: readableOrganization, maxPrefix: 8)
    }
}

struct AOPoolCatalogResponse: Decodable {
    struct Summary: Decodable {
        let refreshed: [String]
        let failed: [String: String]
        let skipped: [String]
    }

    let ok: Bool
    let pools: AOPoolsPayload
    let catalogSummary: Summary
    enum CodingKeys: String, CodingKey {
        case ok, pools, catalogSummary = "catalog_summary"
    }
}

struct AOPoolsPayload: Decodable, Equatable {
    let ok: Bool
    let revision: String?
    let roles: [String: [AOPoolRoleEntry]]
    let channels: [AOChannelSchema]
    let channelAccounts: [String: [PoolAccount]]?
    let poolsPath: String?
    let modelCapabilities: [String: [String: AOModelCapability]]
    enum CodingKeys: String, CodingKey {
        case channelAccounts = "channel_accounts", poolsPath = "pools_path"
        case ok, revision, roles, channels, modelCapabilities = "model_capabilities"
    }

    var requiresSource: Bool {
        poolsPath != nil || channelAccounts != nil || roles.values.contains { $0.contains { $0.account != nil } }
    }

    func applyingAccountHints(_ hints: [String: [AccountIdentityHint]]) -> AOPoolsPayload {
        let updatedAccounts = channelAccounts.map { map in
            map.reduce(into: [String: [PoolAccount]]()) { out, entry in
                let (channel, list) = entry
                out[channel] = list.map { account in
                    var copy = account
                    let match = AOSnapshotParser.matchedHint(
                        quotaAccountKey: account.quotaAccountKey,
                        channel: channel,
                        hints: hints
                    )
                    copy.resolvedAlias = AccountText.readable(match?.alias)
                    copy.resolvedEmail = AccountText.readable(match?.email)
                    copy.resolvedOrganization = AccountText.readable(match?.organization)
                    return copy
                }
            }
        }
        let updatedRoles = roles.reduce(into: [String: [AOPoolRoleEntry]]()) { out, entry in
            let (role, list) = entry
            out[role] = list.map { row in
                var copy = row
                let match = AOSnapshotParser.matchedHint(
                    quotaAccountKey: row.quotaAccountKey,
                    channel: row.channel,
                    hints: hints
                )
                copy.resolvedAlias = AccountText.readable(match?.alias)
                copy.resolvedEmail = AccountText.readable(match?.email)
                copy.resolvedOrganization = AccountText.readable(match?.organization)
                return copy
            }
        }
        return AOPoolsPayload(
            ok: ok,
            revision: revision,
            roles: updatedRoles,
            channels: channels,
            channelAccounts: updatedAccounts,
            poolsPath: poolsPath,
            modelCapabilities: modelCapabilities
        )
    }

    private func orderedOrphanKeys(for channel: String, excluding known: Set<String>) -> [String] {
        var keys: [String] = []
        var seen = Set<String>()
        for roleKey in roles.keys.sorted() {
            for row in roles[roleKey] ?? [] where row.channel == channel {
                guard let key = row.account, key != "default", !known.contains(key),
                      AccountText.key(key) != nil, seen.insert(key).inserted else { continue }
                keys.append(key)
            }
        }
        return keys
    }

    func bindingLabel(_ row: AOPoolRoleEntry) -> String? {
        let options = channelAccounts?[row.channel] ?? []
        guard let key = row.account, key != "default" else { return options.count > 1 ? L10n.tr("自动") : nil }
        let labels = PoolAccount.displayLabels(for: options)
        if let index = options.firstIndex(where: { $0.id == key }), index < labels.count {
            return L10n.fmt("固定 {0}", labels[index])
        }
        guard AccountText.key(key) != nil else { return L10n.tr("固定 无效账号") }
        let orphanKeys = orderedOrphanKeys(for: row.channel, excluding: Set(options.map(\.id)))
        let slot = (orphanKeys.firstIndex(of: key).map { options.count + $0 + 1 }) ?? (options.count + 1)
        let fallback = L10n.fmt("账号{0}", String(slot))
        if let base = row.compactBaseLabel {
            let collidesWithOption = options.contains { $0.compactBaseLabel == base }
            let collidesWithOrphan = roles.values.joined().contains { other in
                other.channel == row.channel && other.account != "default" && other.account != key &&
                !options.contains(where: { $0.id == other.account }) && other.compactBaseLabel == base
            }
            let display = (collidesWithOption || collidesWithOrphan) ? "\(base) · \(fallback)" : base
            return L10n.fmt("固定 {0}", AccountText.isInternalKey(display) ? fallback : display)
        }
        return L10n.fmt("固定 {0}", fallback)
    }

    func pinError(channel: String, account: String?) -> String? {
        guard let account, account != "default" else { return nil }
        guard let row = channelAccounts?[channel]?.first(where: { $0.id == account }) else {
            return L10n.tr("该来源无此账号，请重新选择")
        }
        return row.blockedReason
    }

    func capability(_ channel: String, _ model: String) -> AOModelCapability? {
        modelCapabilities[channel]?[model]
    }
}

struct AOPoolChange: Encodable {
    let role, action: String
    let pools_path: String?
    let revision: String?
    let index: Int?
    var channel, model, effort, account: String?
    var enabled, fast: Bool?
    var weight: Double?
}

struct AOPoolDraft {
    let index: Int?
    let revision: String?
    private let original: AOPoolRoleEntry?
    private let poolsPath: String?
    var account: String?
    private var bindingChannel: String?
    private(set) var isCustomModel = false
    var channel, model: String
    var weight: Double
    var enabled, fast: Bool
    var effort: String?

    init(row: AOPoolRoleEntry?, pools: AOPoolsPayload) {
        original = row
        poolsPath = pools.poolsPath
        account = row?.account
        bindingChannel = row?.channel
        index = row?.index
        revision = pools.revision
        channel = row?.channel ?? pools.channels.first?.channel ?? ""
        model = row?.model ?? pools.channels.first?.models.first ?? ""
        weight = row?.weight ?? 1
        enabled = row?.enabled ?? true
        fast = row?.fast ?? false
        effort = row?.effort
        if row == nil { adapt(to: pools.capability(channel, model)) }
    }

    private func listedModels(in pools: AOPoolsPayload) -> [String] {
        pools.channels.first { $0.channel == channel }?.models ?? []
    }

    func modelChoices(in pools: AOPoolsPayload) -> [String] {
        var names = listedModels(in: pools)
        if !model.isEmpty && !names.contains(model) { names.insert(model, at: 0) }
        if let original, original.channel == channel, !names.contains(original.model) {
            names.insert(original.model, at: 0)
        }
        return names
    }

    mutating func selectAccount(_ key: String) {
        account = key
        bindingChannel = channel
    }

    private var onlyDisabling: Bool {
        guard let original, let account, account != "default" else { return false }
        return original.enabled && !enabled && original.account == account && original.channel == channel &&
            original.model == model && original.weight == weight && original.fast == fast && original.effort == effort
    }

    func pinError(in pools: AOPoolsPayload) -> String? {
        if onlyDisabling { return nil }
        if let account, account != "default", bindingChannel != channel { return L10n.tr("来源已更改，请重新选择账号") }
        return pools.pinError(channel: channel, account: account)
    }

    mutating func selectChannel(_ name: String, in pools: AOPoolsPayload) {
        guard name != channel else { return }
        channel = name
        let models = listedModels(in: pools)
        if !isCustomModel && !models.contains(model) { model = models.first ?? "" }
        adapt(to: pools.capability(channel, model))
    }

    mutating func selectModel(_ name: String, in pools: AOPoolsPayload) {
        guard name != model else { return }
        model = name
        adapt(to: pools.capability(channel, model))
    }

    mutating func setCustomModel(_ active: Bool, in pools: AOPoolsPayload) {
        isCustomModel = active
        if !active && model.isEmpty {
            selectModel(modelChoices(in: pools).first ?? "", in: pools)
        }
    }

    mutating func adapt(to cap: AOModelCapability?) {
        if cap?.supportsFast != true { fast = false }
        let choices = cap?.effortMode == "none" ? [] : cap?.allowedEfforts ?? []
        if !choices.contains(effort ?? "") { effort = choices.first }
    }

    func request(role: String, delete: Bool = false) -> AOPoolChange {
        var change = AOPoolChange(role: role, action: delete ? "delete" : index == nil ? "add" : "update",
                                  pools_path: poolsPath, revision: revision, index: index)
        if !delete && onlyDisabling {
            change.enabled = false
        } else if !delete {
            change.account = account
            change.channel = channel
            change.model = model
            change.effort = effort
            change.enabled = enabled
            change.fast = fast
            change.weight = weight
        }
        return change
    }
}
