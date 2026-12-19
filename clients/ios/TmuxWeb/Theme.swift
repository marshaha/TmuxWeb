import SwiftUI

/// The nine web console themes (web/assets/theme.js), mapped to
/// native accent + color scheme. The choice is stored locally and
/// synced to the server via PUT /api/prefs {"theme": name} so the
/// web console and other devices follow.
///
/// Integration note: SettingsView applies tint/scheme to itself.
/// To theme the whole app, apply in App.swift / RootView:
///   RootView().modifier(AppThemeModifier())
/// (left to the integrator; App.swift is outside this batch).
enum AppTheme: String, CaseIterable, Identifiable {
    case orca
    case warm
    case chatgpt
    case claude
    case github
    case claudeCode = "claude-code"
    case night
    case momo
    case studio

    var id: String { rawValue }

    var label: String {
        switch self {
        case .orca: return "Orca"
        case .warm: return "随系统"
        case .chatgpt: return "ChatGPT"
        case .claude: return "Claude"
        case .github: return "GitHub"
        case .claudeCode: return "Claude Code"
        case .night: return "夜间"
        case .momo: return "绒紫 · 可爱"
        case .studio: return "松墨 · 商务"
        }
    }

    var hint: String {
        switch self {
        case .orca: return "深色工作区"
        case .warm: return "随系统切换浅色与深色"
        case .chatgpt: return "白底 + 绿色强调"
        case .claude: return "米白 + 陶土橙"
        case .github: return "白底 + 蓝色强调"
        case .claudeCode: return "深色终端 + 橙色强调"
        case .night: return "中性深灰 + 蓝色强调"
        case .momo: return "淡紫底 · 软圆气泡"
        case .studio: return "深青顶栏 · 商务"
        }
    }

    /// Page background from theme.js (swatch display).
    var pageColor: Color {
        switch self {
        case .orca: return Color(hex: 0x202020)
        case .warm: return Color(hex: 0xF2F2F7)
        case .chatgpt: return Color(hex: 0xFFFFFF)
        case .claude: return Color(hex: 0xFAF9F5)
        case .github: return Color(hex: 0xFFFFFF)
        case .claudeCode: return Color(hex: 0x1A1917)
        case .night: return Color(hex: 0x15161A)
        case .momo: return Color(hex: 0xF8F4FF)
        case .studio: return Color(hex: 0xFFFFFF)
        }
    }

    /// Accent from theme.js — used as the app tint.
    var accentColor: Color {
        switch self {
        case .orca: return Color(hex: 0x9EBEFF)
        case .warm: return Color(hex: 0x005FC7)
        case .chatgpt: return Color(hex: 0x10A37F)
        case .claude: return Color(hex: 0xD97757)
        case .github: return Color(hex: 0x0969DA)
        case .claudeCode: return Color(hex: 0xD97757)
        case .night: return Color(hex: 0x7AA2F7)
        case .momo: return Color(hex: 0x6541AA)
        case .studio: return Color(hex: 0x0A605B)
        }
    }

    /// nil = follow system (warm).
    var colorScheme: ColorScheme? {
        switch self {
        case .orca, .claudeCode, .night: return .dark
        case .warm: return nil
        case .chatgpt, .claude, .github, .momo, .studio: return .light
        }
    }

    static var stored: AppTheme {
        get {
            let raw = UserDefaults.standard.string(forKey: "appTheme") ?? ""
            return AppTheme(rawValue: raw) ?? .warm
        }
        set {
            UserDefaults.standard.set(newValue.rawValue, forKey: "appTheme")
        }
    }
}

extension Color {
    init(hex: UInt32) {
        self.init(
            red: Double((hex >> 16) & 0xFF) / 255,
            green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255)
    }
}

/// Applies the stored theme's tint + color scheme. Re-reads the
/// stored value on each render; SettingsView bumps `themeRevision`
/// in UserDefaults via @AppStorage to trigger re-render there.
struct AppThemeModifier: ViewModifier {
    @AppStorage("appTheme") private var themeRaw = AppTheme.warm.rawValue

    func body(content: Content) -> some View {
        let theme = AppTheme(rawValue: themeRaw) ?? .warm
        content
            .tint(theme.accentColor)
            .preferredColorScheme(theme.colorScheme)
    }
}

extension View {
    func appThemed() -> some View {
        modifier(AppThemeModifier())
    }
}
