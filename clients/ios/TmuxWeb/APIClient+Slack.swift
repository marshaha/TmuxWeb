import Foundation

// Slack Bridge API (0.238-0.240), option (a): setup is
// Web-settings only. Native keeps the credential-free
// surface — status, synthetic test, disconnect — and
// links out to Web for everything that touches a token
// or secret. No manual Origin, no credential bodies.
//
//   GET    /api/ext-bots/{name}/slack -> SlackStatus
//   DELETE /api/ext-bots/{name}/slack?revision=
//   POST   /api/ext-bots/{name}/slack/test?revision=&probe=1

extension APIClient {
    private func slackSegment(_ name: String) -> String {
        name.addingPercentEncoding(
            withAllowedCharacters: .alphanumerics) ?? name
    }

    private func slackPath(_ name: String) -> String {
        "/api/ext-bots/\(slackSegment(name))/slack"
    }

    func slackStatus(botName: String) async throws
        -> SlackStatus {
        try await extSend(try extRequest(
            slackPath(botName),
            headers: ["Cache-Control": "no-store"]))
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
}
