import Foundation

// Slack Bridge API (0.238-0.240). Models/logic in
// SlackLogic.swift. Credentials ride only in the one
// request body that needs them — never decoded, stored,
// or logged (the net log records method/path/status only).
//
//   GET    /api/ext-bots/{name}/slack -> SlackStatus
//   PUT    /api/ext-bots/{name}/slack
//          {revision,channel_type,channel,peer,token,secret}
//   DELETE /api/ext-bots/{name}/slack?revision=
//   POST   /api/ext-bots/{name}/slack/test?revision=&probe=1
//   POST   /api/ext-bots/{name}/slack/automatic
//          {action:start,kind,config} |
//          {action:lookup,id,link} |
//          {action:confirm,id,channel,peer} |
//          {action:cancel,id}
//   GET    /api/ext-bots/{name}/slack/install (OAuth entry,
//          opened in the in-app web view, not fetched here)
//
// The automatic route requires the Origin header to be this
// server's own HTTPS origin (same check the Web settings
// page passes naturally); extRequest headers carry it.

extension APIClient {
    private func slackSegment(_ name: String) -> String {
        name.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? name
    }

    private func slackPath(_ name: String) -> String {
        "/api/ext-bots/\(slackSegment(name))/slack"
    }

    /// OAuth install entry for the background-create job.
    /// Nil unless the server is on an HTTPS origin Slack
    /// can call back.
    func slackInstallURL(botName: String) -> URL? {
        guard SlackLogic.httpsOrigin(config.baseURL) != nil
        else { return nil }
        return try? extURL(slackPath(botName) + "/install")
    }

    func slackStatus(botName: String) async throws
        -> SlackStatus {
        try await extSend(try extRequest(
            slackPath(botName),
            headers: ["Cache-Control": "no-store"]))
    }

    /// Manual connect/replace. `revision` is the status
    /// revision the form was opened against ("" when not
    /// yet connected); a moved revision 409s server-side.
    @discardableResult
    func connectSlack(botName: String, revision: String,
                      channelType: String, channel: String,
                      peer: String, token: String,
                      secret: String) async throws
        -> SlackStatus {
        try await extSend(try extRequest(
            slackPath(botName), method: "PUT",
            jsonBody: ["revision": revision,
                       "channel_type": channelType,
                       "channel": channel,
                       "peer": peer,
                       "token": token,
                       "secret": secret]))
    }

    @discardableResult
    func disconnectSlack(botName: String,
                         revision: String) async throws
        -> SlackStatus {
        try await extSend(try extRequest(
            slackPath(botName), method: "DELETE",
            query: [URLQueryItem(name: "revision",
                                 value: revision)]))
    }

    /// Queue the fixed synthetic test (probe=1: thread
    /// reply is matched, never delivered to the real bot).
    func testSlack(botName: String,
                   revision: String) async throws {
        try await extSendVoid(try extRequest(
            slackPath(botName) + "/test", method: "POST",
            query: [URLQueryItem(name: "revision",
                                 value: revision),
                    URLQueryItem(name: "probe", value: "1")]))
    }

    private func slackAutomatic(botName: String,
                                body: [String: Any])
        async throws -> SlackStatus {
        guard let origin = SlackLogic.httpsOrigin(
            config.baseURL) else {
            throw APIError.http(
                0, "请从 Slack 可访问的 HTTPS 地址打开 TmuxWeb。"
                + "当前服务器地址无法生成有效回调。")
        }
        // The 202/200 ack carries no status; re-read it,
        // exactly like Web handle().
        try await extSendVoid(try extRequest(
            slackPath(botName) + "/automatic", method: "POST",
            jsonBody: body, headers: ["Origin": origin]))
        return try await slackStatus(botName: botName)
    }

    /// Start background creation. `configToken` is the
    /// short-lived App Configuration Access Token, used
    /// once by the server and never stored client-side.
    func startSlackSetup(botName: String, kind: String,
                         configToken: String) async throws
        -> SlackStatus {
        try await slackAutomatic(
            botName: botName,
            body: ["action": "start", "kind": kind,
                   "config": configToken])
    }

    /// Identify channel + target member from one top-level
    /// channel message link.
    func lookupSlackTarget(botName: String, setupId: String,
                           link: String) async throws
        -> SlackStatus {
        try await slackAutomatic(
            botName: botName,
            body: ["action": "lookup", "id": setupId,
                   "link": link])
    }

    /// Confirm the identified target; only now does the
    /// server bind the bridge and enable forwarding.
    func confirmSlackSetup(botName: String, setupId: String,
                           channel: String, peer: String)
        async throws -> SlackStatus {
        try await slackAutomatic(
            botName: botName,
            body: ["action": "confirm", "id": setupId,
                   "channel": channel, "peer": peer])
    }

    func cancelSlackSetup(botName: String,
                          setupId: String) async throws
        -> SlackStatus {
        try await slackAutomatic(
            botName: botName,
            body: ["action": "cancel", "id": setupId])
    }
}
