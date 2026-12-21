import Foundation

// Batch G: pane projects (tmux_web.py pane-projects).
// GET /api/pane-projects -> {names, memberships:{pane:[project]},
// projects:{pane:project}}; POST {project}; PATCH
// /api/panes/{id}/projects {add, remove} (404 if project unknown,
// so create first — the UI only offers existing names for add).
// Rename/delete are real endpoints since the parity-residual
// batch: PATCH /api/pane-projects {from, to} and DELETE
// /api/pane-projects {project} (name in the body — names may
// contain "/"). Against an older server without those routes
// (404/405 without the 项目不存在 detail) rename/delete fall
// back to member migration, which leaves the old name behind
// as an empty project shell; the UI wording covers both.

struct PaneProjects: Decodable {
    var names: [String] = []
    var memberships: [String: [String]] = [:]
    var projects: [String: String] = [:]

    init() {}

    enum CodingKeys: String, CodingKey { case names, memberships, projects }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        names = (try? c.decode([String].self, forKey: .names)) ?? []
        memberships = (try? c.decode([String: [String]].self, forKey: .memberships)) ?? [:]
        projects = (try? c.decode([String: String].self, forKey: .projects)) ?? [:]
    }

    func projects(of paneId: String) -> [String] {
        if let list = memberships[paneId], !list.isEmpty { return list }
        if let single = projects[paneId] { return [single] }
        return []
    }
}

extension APIClient {
    func paneProjects() async throws -> PaneProjects {
        let data = try await extSendData(try extRequest("/api/pane-projects"))
        OfflineCache.saveProjectsData(data)
        return try JSONDecoder().decode(PaneProjects.self, from: data)
    }

    func createProject(_ name: String) async throws {
        try await twSendVoid(try twRequest(
            "/api/pane-projects", method: "POST", jsonBody: ["project": name]))
    }

    func updatePaneProjects(paneId: String, add: [String], remove: [String]) async throws {
        try await twSendVoid(try twRequest(
            "/api/panes/\(Self.encodePaneId(paneId))/projects", method: "PATCH",
            jsonBody: ["add": add, "remove": remove]))
    }

    /// Member pane ids of one project, from a fresh snapshot
    /// (includes panes no longer in the live list; removal works
    /// for those too, addition does not — the server 404s).
    func projectMembers(_ name: String) async throws -> [String] {
        let snapshot = try await paneProjects()
        return snapshot.memberships
            .filter { $0.value.contains(name) }
            .map { $0.key }
            .sorted()
    }

    /// True when the server predates the rename/delete routes:
    /// FastAPI answers 404/405 for a missing route, while the
    /// real endpoints 404 with a 项目不存在 detail for a missing
    /// project — only the former may fall back to migration,
    /// otherwise a typo'd name would silently create a project.
    private func isMissingRoute(_ error: Error) -> Bool {
        guard case APIError.http(let code, let detail) = error,
              code == 404 || code == 405 else { return false }
        return !detail.contains("项目不存在")
    }

    /// Rename via PATCH /api/pane-projects; member migration
    /// against an older server (see header note). Migration is
    /// sequential PATCHes; a failure midway leaves some members
    /// moved — the caller re-reads and reports, no rollback.
    func renameProject(from old: String, to new: String) async throws {
        do {
            try await twSendVoid(try twRequest(
                "/api/pane-projects", method: "PATCH",
                jsonBody: ["from": old, "to": new]))
        } catch where isMissingRoute(error) {
            try await createProject(new)
            for paneId in try await projectMembers(old) {
                try await updatePaneProjects(paneId: paneId,
                                             add: [new], remove: [old])
            }
        }
    }

    /// Delete via DELETE /api/pane-projects (project + its
    /// memberships; member panes untouched); clearing
    /// memberships against an older server (see header note).
    func deleteProject(_ name: String) async throws {
        do {
            try await twSendVoid(try twRequest(
                "/api/pane-projects", method: "DELETE",
                jsonBody: ["project": name]))
        } catch where isMissingRoute(error) {
            for paneId in try await projectMembers(name) {
                try await updatePaneProjects(paneId: paneId,
                                             add: [], remove: [name])
            }
        }
    }
}
