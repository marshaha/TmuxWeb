import Foundation

// Batch G: pane projects (tmux_web.py pane-projects).
// GET /api/pane-projects -> {names, memberships:{pane:[project]},
// projects:{pane:project}}; POST {project}; PATCH
// /api/panes/{id}/projects {add, remove} (404 if project unknown,
// so create first — the UI only offers existing names for add).
// There is no rename/delete endpoint on the server (web has
// neither either): rename = create the new name and move every
// member, delete = remove every member. The emptied old name
// stays in `names` as an empty project until the server grows
// a real endpoint; the UI says so in its confirmations.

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

    /// Rename by migration (see header note). Sequential PATCHes;
    /// a failure midway leaves some members moved — the caller
    /// re-reads the snapshot and reports, nothing is rolled back.
    func renameProject(from old: String, to new: String) async throws {
        try await createProject(new)
        for paneId in try await projectMembers(old) {
            try await updatePaneProjects(paneId: paneId,
                                         add: [new], remove: [old])
        }
    }

    /// Delete by clearing memberships (see header note).
    func deleteProject(_ name: String) async throws {
        for paneId in try await projectMembers(name) {
            try await updatePaneProjects(paneId: paneId,
                                         add: [], remove: [name])
        }
    }
}
