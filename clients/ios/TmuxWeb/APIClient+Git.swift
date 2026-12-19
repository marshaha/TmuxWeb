import Foundation

// Batch D (git). Reuses ext* plumbing from APIClient+Files.swift.
// All decoding tolerant: fields optional / flexible, unknown ignored.

struct GitChange: Decodable, Identifiable, Hashable {
    var code: String?
    var path: String
    var staged: Bool?
    var untracked: Bool?

    var id: String { path }
    var isStaged: Bool { staged ?? false }
    var isUntracked: Bool { untracked ?? false }

    enum CodingKeys: String, CodingKey { case code, path, staged, untracked }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        code = c.flexibleString(forKey: .code)
        path = c.flexibleString(forKey: .path) ?? ""
        staged = c.flexibleBool(forKey: .staged)
        untracked = c.flexibleBool(forKey: .untracked)
    }
}

struct GitWorktree: Decodable, Identifiable, Hashable {
    var path: String
    var branch: String?
    var id: String { path }
    enum CodingKeys: String, CodingKey { case path, branch }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = c.flexibleString(forKey: .path) ?? ""
        branch = c.flexibleString(forKey: .branch)
    }
}

struct GitCheckpoint: Decodable, Identifiable, Hashable {
    var ref: String
    var sha: String?
    var at: String?
    var checkpointId: String?

    var id: String { ref }
    enum CodingKeys: String, CodingKey { case ref, sha, at, id }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ref = c.flexibleString(forKey: .ref) ?? ""
        sha = c.flexibleString(forKey: .sha)
        at = c.flexibleString(forKey: .at)
        checkpointId = c.flexibleString(forKey: .id)
    }
}

struct GitStatus: Decodable {
    var repo: Bool
    var pane: String?
    var suggestedMessage: String?
    var root: String?
    var branch: String?
    var clean: Bool?
    var changes: [GitChange]
    var worktrees: [GitWorktree]
    var checkpoints: [GitCheckpoint]

    enum CodingKeys: String, CodingKey {
        case repo, pane, root, branch, clean, changes, worktrees, checkpoints
        case suggestedMessage = "suggested_message"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        repo = c.flexibleBool(forKey: .repo) ?? false
        pane = c.flexibleString(forKey: .pane)
        suggestedMessage = c.flexibleString(forKey: .suggestedMessage)
        root = c.flexibleString(forKey: .root)
        branch = c.flexibleString(forKey: .branch)
        clean = c.flexibleBool(forKey: .clean)
        changes = (try? c.decode([GitChange].self, forKey: .changes)) ?? []
        worktrees = (try? c.decode([GitWorktree].self, forKey: .worktrees)) ?? []
        checkpoints = (try? c.decode([GitCheckpoint].self, forKey: .checkpoints)) ?? []
    }
}

struct GitDiff: Decodable {
    var pane: String?
    var base: String?
    var stat: String?
    var patch: String
    var truncated: Bool?
    var revision: String?

    enum CodingKeys: String, CodingKey { case pane, base, stat, patch, truncated, revision }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane)
        base = c.flexibleString(forKey: .base)
        stat = c.flexibleString(forKey: .stat)
        patch = c.flexibleString(forKey: .patch) ?? ""
        truncated = c.flexibleBool(forKey: .truncated)
        revision = c.flexibleString(forKey: .revision)
    }
}

struct GitBranchInfo: Decodable {
    var pane: String?
    var branch: String?
    var upstream: String?
    var ahead: Int?
    var behind: Int?
    var remote: String?
    var gh: Bool?

    enum CodingKeys: String, CodingKey { case pane, branch, upstream, ahead, behind, remote, gh }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pane = c.flexibleString(forKey: .pane)
        branch = c.flexibleString(forKey: .branch)
        upstream = c.flexibleString(forKey: .upstream)
        ahead = c.flexibleInt(forKey: .ahead)
        behind = c.flexibleInt(forKey: .behind)
        remote = c.flexibleString(forKey: .remote)
        gh = c.flexibleBool(forKey: .gh)
    }
}

struct GitCheckpointResult: Decodable {
    var created: Bool?
    var ref: String?
    var sha: String?
    var label: String?
    var detail: String?
    enum CodingKeys: String, CodingKey { case created, ref, sha, label, detail }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        created = c.flexibleBool(forKey: .created)
        ref = c.flexibleString(forKey: .ref)
        sha = c.flexibleString(forKey: .sha)
        label = c.flexibleString(forKey: .label)
        detail = c.flexibleString(forKey: .detail)
    }
}

struct GitRestoreResult: Decodable {
    var ref: String?
    var matches: Bool?
    var remaining: [GitChange]
    var untracked: [GitChange]
    enum CodingKeys: String, CodingKey { case ref, matches, remaining, untracked }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ref = c.flexibleString(forKey: .ref)
        matches = c.flexibleBool(forKey: .matches)
        remaining = (try? c.decode([GitChange].self, forKey: .remaining)) ?? []
        untracked = (try? c.decode([GitChange].self, forKey: .untracked)) ?? []
    }
}

struct GitCommitResult: Decodable {
    var staged: [String]
    var committed: Bool?
    var sha: String?
    var pushed: Bool?
    var prURL: String?
    var needsGh: Bool?
    var detail: String?
    var prOpened: Bool?
    var pane: String?

    enum CodingKeys: String, CodingKey {
        case staged, committed, sha, pushed, detail, pane
        case prURL = "pr_url"
        case needsGh = "needs_gh"
        case prOpened = "pr_opened"
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let list = try? c.decode([String].self, forKey: .staged) {
            staged = list
        } else if let single = c.flexibleString(forKey: .staged), !single.isEmpty {
            staged = [single]
        } else {
            staged = []
        }
        committed = c.flexibleBool(forKey: .committed)
        sha = c.flexibleString(forKey: .sha)
        pushed = c.flexibleBool(forKey: .pushed)
        prURL = c.flexibleString(forKey: .prURL)
        needsGh = c.flexibleBool(forKey: .needsGh)
        detail = c.flexibleString(forKey: .detail)
        prOpened = c.flexibleBool(forKey: .prOpened)
        pane = c.flexibleString(forKey: .pane)
    }
}

struct GitWorktreeResult: Decodable {
    var path: String?
    var branch: String?
    var pane: String?
    enum CodingKeys: String, CodingKey { case path, branch, pane }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        path = c.flexibleString(forKey: .path)
        branch = c.flexibleString(forKey: .branch)
        pane = c.flexibleString(forKey: .pane)
    }
}

extension APIClient {
    private func gitPath(_ pane: Pane, _ suffix: String = "") -> String {
        "/api/panes/\(Self.encodePaneId(pane.id))/git\(suffix)"
    }

    func gitStatus(pane: Pane) async throws -> GitStatus {
        try await extSend(try extRequest(gitPath(pane)))
    }

    func gitDiff(pane: Pane, path: String? = nil) async throws -> GitDiff {
        var query: [URLQueryItem] = []
        if let path, !path.isEmpty {
            query.append(URLQueryItem(name: "path", value: path))
        }
        return try await extSend(try extRequest(gitPath(pane, "/diff"), query: query))
    }

    func gitBranch(pane: Pane) async throws -> GitBranchInfo {
        try await extSend(try extRequest(gitPath(pane, "/branch")))
    }

    func gitCheckpoint(pane: Pane, label: String) async throws -> GitCheckpointResult {
        try await extSend(try extRequest(
            gitPath(pane, "/checkpoint"), method: "POST",
            jsonBody: ["label": label]))
    }

    func gitRestore(pane: Pane, ref: String) async throws -> GitRestoreResult {
        try await extSend(try extRequest(
            gitPath(pane, "/restore"), method: "POST",
            jsonBody: ["ref": ref]))
    }

    func gitCommit(pane: Pane, message: String, paths: [String],
                   push: Bool, pr: Bool) async throws -> GitCommitResult {
        try await extSend(try extRequest(
            gitPath(pane, "/commit"), method: "POST",
            jsonBody: ["message": message, "paths": paths,
                       "push": push, "pr": pr]))
    }

    func gitWorktree(pane: Pane, name: String, branch: String) async throws -> GitWorktreeResult {
        try await extSend(try extRequest(
            gitPath(pane, "/worktree"), method: "POST",
            jsonBody: ["name": name, "branch": branch]))
    }
}
