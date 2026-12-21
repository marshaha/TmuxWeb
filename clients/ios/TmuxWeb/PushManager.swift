import Foundation
import SwiftUI
import UIKit
import UserNotifications

extension Notification.Name {
    /// Posted when a push notification is tapped; userInfo["pane_id"].
    static let openPaneFromPush = Notification.Name("openPaneFromPush")
}

/// APNs registration + notification-tap deep link.
///
/// Flow: AppModel hands us the APIClient once configured; we request
/// authorization (when the user has push enabled), register with
/// APNs, and POST the device token to /api/devices/push-token with
/// the existing credential plumbing (twRequest). Token and client
/// can arrive in either order — whichever lands second triggers the
/// registration. The server sender is a no-op until APNS_* env is
/// configured there, so registering early is harmless.
///
/// Signing caveat: push needs the aps-environment entitlement plus a
/// provisioning profile that carries it. The unsigned CI IPA
/// re-signed by AltStore/Sideloadly usually loses push; a properly
/// signed build (TestFlight / developer profile) is required for
/// delivery. Registration failure is surfaced in Settings, not hidden.
@MainActor
@Observable
final class PushManager: NSObject {
    static let shared = PushManager()

    /// User preference, mirrored in Settings. Default on: the whole
    /// point of the native client over the web console is the wake-up.
    var isEnabled: Bool {
        get { UserDefaults.standard.object(forKey: "pushEnabled") as? Bool ?? true }
        set {
            UserDefaults.standard.set(newValue, forKey: "pushEnabled")
            if newValue {
                Task { await requestAndRegister() }
            } else {
                Task { await unregisterFromServer() }
            }
        }
    }

    private(set) var authorizationStatus: UNAuthorizationStatus = .notDetermined
    private(set) var deviceTokenHex: String?
    private(set) var serverPushConfigured: Bool?
    private(set) var lastError: String?

    /// Pane from a notification tap that arrived before the UI was
    /// ready (cold start); MainTabView drains it on appear.
    var pendingPaneId: String?

    private var client: APIClient?

    override private init() {
        super.init()
        UNUserNotificationCenter.current().delegate = self
    }

    /// Called by AppModel whenever the configured client changes.
    func attach(client: APIClient?) {
        self.client = client
        if client != nil, isEnabled {
            Task { await requestAndRegister() }
        }
    }

    /// Sign-out: drop this device from the server registry
    /// before forgetting the client, so the next account on
    /// this phone does not inherit the previous one's pushes.
    func detach() async {
        await unregisterFromServer()
        client = nil
        serverPushConfigured = nil
        clearBadge()
    }

    /// The server sets the badge on needs-you pushes; opening
    /// the app is the acknowledgement, so clear it there (the
    /// in-app needs tab badge is the live count).
    func clearBadge() {
        UNUserNotificationCenter.current().setBadgeCount(0)
    }

    func requestAndRegister() async {
        let center = UNUserNotificationCenter.current()
        do {
            let granted = try await center.requestAuthorization(
                options: [.alert, .badge, .sound])
            authorizationStatus = await center.notificationSettings().authorizationStatus
            guard granted else { return }
        } catch {
            lastError = error.localizedDescription
            return
        }
        UIApplication.shared.registerForRemoteNotifications()
        // Token may already be known from a previous launch.
        await registerWithServer()
    }

    func refreshStatus() async {
        authorizationStatus = await UNUserNotificationCenter.current()
            .notificationSettings().authorizationStatus
    }

    // MARK: - UIApplicationDelegate callbacks (forwarded by AppDelegate)

    func didRegister(deviceToken: Data) {
        deviceTokenHex = deviceToken.map { String(format: "%02x", $0) }.joined()
        Task { await registerWithServer() }
    }

    func didFailToRegister(error: Error) {
        lastError = error.localizedDescription
    }

    // MARK: - server registry

    private struct RegisterResponse: Decodable {
        var ok: Bool?
        var pushConfigured: Bool?
        enum CodingKeys: String, CodingKey {
            case ok
            case pushConfigured = "push_configured"
        }
    }

    private func registerWithServer() async {
        guard let client, let token = deviceTokenHex, isEnabled else { return }
        let bundleId = Bundle.main.bundleIdentifier ?? ""
        do {
            let response: RegisterResponse = try await client.twSend(
                try client.twRequest(
                    "/api/devices/push-token", method: "POST",
                    jsonBody: ["token": token, "platform": "ios",
                               "bundle_id": bundleId]))
            serverPushConfigured = response.pushConfigured
            lastError = nil
        } catch {
            lastError = error.localizedDescription
        }
    }

    private func unregisterFromServer() async {
        guard let client, let token = deviceTokenHex else { return }
        try? await client.twSendVoid(try client.twRequest(
            "/api/devices/push-token", method: "DELETE",
            jsonBody: ["token": token, "platform": "ios",
                       "bundle_id": Bundle.main.bundleIdentifier ?? ""]))
    }

    var statusText: String {
        if !isEnabled {
            return "已关闭，不会注册推送"
        }
        switch authorizationStatus {
        case .denied:
            return "通知权限已拒绝，请在系统设置中开启"
        case .notDetermined:
            return "尚未请求通知权限"
        default:
            break
        }
        if let lastError {
            return "注册失败：\(lastError)"
        }
        guard let token = deviceTokenHex else {
            return "等待 APNs 设备令牌…"
        }
        let suffix = String(token.suffix(6))
        if serverPushConfigured == false {
            return "已注册（…\(suffix)），服务器尚未配置 APNS_*，暂不会推送"
        }
        return "已注册（…\(suffix)）"
    }
}

extension PushManager: UNUserNotificationCenterDelegate {
    /// Foreground delivery: still show the banner — a needs-you
    /// alert is exactly what the user is waiting on.
    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .badge, .sound]
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        let paneId = response.notification.request.content.userInfo["pane_id"] as? String
        guard let paneId, !paneId.isEmpty else { return }
        await MainActor.run {
            PushManager.shared.pendingPaneId = paneId
            NotificationCenter.default.post(
                name: .openPaneFromPush, object: nil,
                userInfo: ["pane_id": paneId])
        }
    }
}

/// Minimal delegate: SwiftUI App has no device-token callbacks, so
/// forward them to PushManager.
final class AppDelegate: NSObject, UIApplicationDelegate {
    func application(
        _ application: UIApplication,
        didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
    ) {
        Task { @MainActor in PushManager.shared.didRegister(deviceToken: deviceToken) }
    }

    func application(
        _ application: UIApplication,
        didFailToRegisterForRemoteNotificationsWithError error: Error
    ) {
        Task { @MainActor in PushManager.shared.didFailToRegister(error: error) }
    }
}
