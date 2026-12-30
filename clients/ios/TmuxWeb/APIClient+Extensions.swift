import Foundation
import SwiftUI

// Extension center (docs/extensions/README.md, Web 设置 →
// 插件 → 扩展中心 since 0.198.0): declarative themes and
// message actions, no author code. Owner-cookie only on the
// server (share links / bots / API tokens get 403), so a
// token-login profile surfaces 仅管理员可用 here.
//   GET  /api/extensions/v1/installed
//          -> {revision, packages, signedIndex, sequence, online}
//   POST /api/extensions/v1/plan {id, version} | {manifest}
//          -> five-minute install plan (preview + permissions)
//   POST /api/extensions/v1/apply {planId}
//   POST /api/extensions/v1/{id}/{enable,disable,rollback,uninstall} {}
//   POST /api/extensions/v1/index  <signed index object>
//   POST /api/extensions/v1/sync   {}
//   GET  /api/extensions/v1/audit  -> {items: [...]}
// Writes (except plan) carry If-Match: "<revision>" and an
// Idempotency-Key; a stale revision is 412, so callers reload
// the list and re-plan after any error (Web parity).

struct ExtManifest: Decodable, Equatable, Hashable {
    var id: String
    var name: String
    var version: String
    var description: String
    var kind: String            // theme | action
    var license: String?
    var themeBase: String?      // theme.base: light | dark

    enum CodingKeys: String, CodingKey {
        case id, name, version, description, kind, license, theme
    }
    struct Theme: Decodable { var base: String? }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        name = c.flexibleString(forKey: .name) ?? id
        version = c.flexibleString(forKey: .version) ?? ""
        description = c.flexibleString(forKey: .description) ?? ""
        kind = c.flexibleString(forKey: .kind) ?? ""
        license = c.flexibleString(forKey: .license)
        themeBase = (try? c.decode(Theme.self, forKey: .theme))?.base
    }

    var isTheme: Bool { kind == "theme" }
}

/// One catalog row: the installed variant when there is one,
/// otherwise the newest discoverable version (Web summary()).
struct ExtPackage: Decodable, Identifiable, Equatable, Hashable {
    var manifest: ExtManifest
    var source: String          // builtin | market | local
    var sha256: String
    var enabled: Bool
    var current: String?        // installed version, nil = not installed
    var permissions: [String]
    var colors: [String: String]?
    var latest: String
    var update: Bool
    var previous: String?       // rollback target version

    var id: String { manifest.id }

    enum CodingKeys: String, CodingKey {
        case manifest, source, sha256, enabled, current
        case permissions, colors, latest, update, previous
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        manifest = try c.decode(ExtManifest.self, forKey: .manifest)
        source = c.flexibleString(forKey: .source) ?? ""
        sha256 = c.flexibleString(forKey: .sha256) ?? ""
        enabled = c.flexibleBool(forKey: .enabled) ?? false
        current = c.flexibleString(forKey: .current)
        permissions = (try? c.decode([String].self,
                                     forKey: .permissions)) ?? []
        colors = try? c.decode([String: String].self, forKey: .colors)
        latest = c.flexibleString(forKey: .latest) ?? manifest.version
        update = c.flexibleBool(forKey: .update) ?? false
        previous = c.flexibleString(forKey: .previous)
    }
}

struct ExtInstalled: Decodable, Equatable {
    var revision: Int
    var packages: [ExtPackage]
    var signedIndex: Bool
    var sequence: Int
    var online: Bool

    enum CodingKeys: String, CodingKey {
        case revision, packages, signedIndex, sequence, online
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        revision = c.flexibleInt(forKey: .revision) ?? 0
        packages = (try? c.decode([ExtPackage].self,
                                  forKey: .packages)) ?? []
        signedIndex = c.flexibleBool(forKey: .signedIndex) ?? false
        sequence = c.flexibleInt(forKey: .sequence) ?? 0
        online = c.flexibleBool(forKey: .online) ?? false
    }
}

/// Install preview returned by POST /plan; apply binds to it.
struct ExtPlan: Decodable, Equatable, Identifiable {
    var id: String { planId }
    var planId: String
    var revision: Int
    var expires: Int
    var manifest: ExtManifest
    var sha256: String
    var source: String
    var permissions: [String]
    var added: [String]
    var colors: [String: String]?

    enum CodingKeys: String, CodingKey {
        case planId, revision, expires, manifest, sha256
        case source, permissions, added, colors
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        planId = c.flexibleString(forKey: .planId) ?? ""
        revision = c.flexibleInt(forKey: .revision) ?? 0
        expires = c.flexibleInt(forKey: .expires) ?? 0
        manifest = try c.decode(ExtManifest.self, forKey: .manifest)
        sha256 = c.flexibleString(forKey: .sha256) ?? ""
        source = c.flexibleString(forKey: .source) ?? ""
        permissions = (try? c.decode([String].self,
                                     forKey: .permissions)) ?? []
        added = (try? c.decode([String].self, forKey: .added)) ?? []
        colors = try? c.decode([String: String].self, forKey: .colors)
    }
}

struct ExtChange: Decodable {
    var id: String?
    var version: String?
    var state: String?          // enabled|disabled|uninstalled|updated
    var revision: Int?
}

struct ExtAuditItem: Decodable, Identifiable {
    var id: String
    var version: String
    var operation: String
    var at: Int

    enum CodingKeys: String, CodingKey {
        case id, version, operation, at
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = c.flexibleString(forKey: .id) ?? ""
        version = c.flexibleString(forKey: .version) ?? ""
        operation = c.flexibleString(forKey: .operation) ?? ""
        at = c.flexibleInt(forKey: .at) ?? 0
    }
}

private struct ExtAudit: Decodable { var items: [ExtAuditItem] }

extension APIClient {

    // NOT extRequest: that name is the generic path builder in
    // APIClient+Files.swift; a same-named overload here hijacked
    // single-argument calls (muse accounts, hosts agents, ...)
    // and prefixed them with /api/extensions/v1/ -> 404 (0.222.1).
    func extCenterRequest(_ op: String, method: String = "GET",
                            rawBody: Data? = nil,
                            revision: Int? = nil) throws -> URLRequest {
        var req = try twRequest("/api/extensions/v1/\(op)",
                                method: method)
        if let rawBody {
            req.httpBody = rawBody
            req.setValue("application/json",
                         forHTTPHeaderField: "Content-Type")
        }
        if method == "POST" {
            // 8–80 chars of [A-Za-z0-9_-]; UUID fits.
            req.setValue(UUID().uuidString,
                         forHTTPHeaderField: "Idempotency-Key")
            if let revision {
                req.setValue("\"\(revision)\"",
                             forHTTPHeaderField: "If-Match")
            }
        }
        return req
    }

    private func extJSON(_ object: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: object)
    }

    func extensionsInstalled() async throws -> ExtInstalled {
        try await twSend(try extCenterRequest("installed"))
    }

    /// Preview installing a catalog version (Web 预览安装/更新至).
    func extensionPlan(id: String, version: String,
                       revision: Int) async throws -> ExtPlan {
        try await twSend(try extCenterRequest(
            "plan", method: "POST",
            rawBody: try extJSON(["id": id, "version": version]),
            revision: revision))
    }

    /// Preview a local manifest file's raw JSON (开发者 → 导入清单).
    func extensionPlan(manifestRaw: Data,
                       revision: Int) async throws -> ExtPlan {
        var body = Data("{\"manifest\":".utf8)
        body.append(manifestRaw)
        body.append(Data("}".utf8))
        return try await twSend(try extCenterRequest(
            "plan", method: "POST", rawBody: body, revision: revision))
    }

    func extensionApply(plan: ExtPlan) async throws -> ExtChange {
        try await twSend(try extCenterRequest(
            "apply", method: "POST",
            rawBody: try extJSON(["planId": plan.planId]),
            revision: plan.revision))
    }

    /// enable / disable / rollback / uninstall one package.
    func extensionChange(id: String, op: String,
                         revision: Int) async throws -> ExtChange {
        let segment = id.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? id
        return try await twSend(try extCenterRequest(
            "\(segment)/\(op)", method: "POST",
            rawBody: try extJSON([:]), revision: revision))
    }

    /// Import a signed catalog index file (开发者 → 导入签名目录).
    func extensionImportIndex(raw: Data,
                              revision: Int) async throws -> ExtChange {
        try await twSend(try extCenterRequest(
            "index", method: "POST", rawBody: raw,
            revision: revision))
    }

    /// Sync the admin-configured online catalog (更新 tab).
    func extensionSync(revision: Int) async throws -> ExtChange {
        try await twSend(try extCenterRequest(
            "sync", method: "POST", rawBody: try extJSON([:]),
            revision: revision))
    }

    func extensionsAudit() async throws -> [ExtAuditItem] {
        let resp: ExtAudit = try await twSend(try extCenterRequest("audit"))
        return resp.items
    }
}

private struct ExtCatalog: Decodable {
    struct Action: Decodable { var command: String? }
    var actions: [Action]?
}

/// Enabled message actions from the catalog, shared by every
/// chat footer: Web shows the 引用 button only while a
/// composer.quote extension is enabled (复制全部 always).
/// Refreshed at launch and after any extension-center change;
/// a failed refresh keeps the last known state.
@MainActor
final class ExtensionActionsStore: ObservableObject {
    static let shared = ExtensionActionsStore()
    @Published private(set) var quoteEnabled = false

    func refresh(api: APIClient) async {
        if let catalog: ExtCatalog = try? await api.twSend(
            try api.extCenterRequest("catalog")) {
            let on = (catalog.actions ?? []).contains {
                $0.command == "composer.quote"
            }
            if on != quoteEnabled { quoteEnabled = on }
        }
    }
}
