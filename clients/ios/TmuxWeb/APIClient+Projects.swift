import Foundation

// Batch G: pane projects (tmux_web.py pane-projects).
// GET /api/pane-projects -> {names, memberships:{pane:[project]},
// projects:{pane:project}}; POST {project}; PATCH
// /api/panes/{id}/projects {add, remove} (404 if project unknown,
// so create first — the UI only offers existing names for add).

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
        try await twSend(try twRequest("/api/pane-projects"))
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
}
