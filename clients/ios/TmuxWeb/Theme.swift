import SwiftUI

/// The nine web console themes (web/assets/theme.js), mapped to
/// iOS-native styling: a theme only picks the accent color and
/// the light/dark preference — surfaces, labels, separators and
/// bars always use iOS semantic colors and materials, never the
/// web page colors (whole-page web tinting reads as a web page
/// on iOS). The choice is stored locally and synced to the
/// server via PUT /api/prefs {"theme": name} so the web console
/// and other devices follow. Names/labels match theme.js THEMES;
/// momo/studio also carry a recommended layout there.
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

    /// iOS rendering of the theme: scheme + accent only.
    var hint: String {
        switch self {
        case .orca: return "深色 · 浅蓝强调"
        case .warm: return "随系统切换浅色与深色"
        case .chatgpt: return "浅色 · 绿色强调"
        case .claude: return "浅色 · 陶土橙强调"
        case .github: return "浅色 · 蓝色强调"
        case .claudeCode: return "深色 · 橙色强调"
        case .night: return "深色 · 蓝色强调"
        case .momo: return "浅色 · 紫色强调"
        case .studio: return "浅色 · 深青强调"
        }
    }

    /// theme.js `layout` field: only momo/studio recommend one.
    var recommendedLayout: AppLayout {
        switch self {
        case .momo: return .compact
        case .studio: return .workbench
        default: return .classic
        }
    }

    /// Accent from theme.js — the app tint and the user chat
    /// bubble fill. This is the only web color that reaches the
    /// interface; everything else is iOS semantic.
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

/// Console layout (web theme.js getLayout): auto follows the
/// theme's recommendation; compact is narrow-only and workbench
/// wide-only, otherwise classic — same fallback as web (760pt).
/// Stored locally in "appLayout" and synced via /api/prefs.
enum AppLayout: String, CaseIterable, Identifiable {
    case auto
    case classic
    case compact
    case workbench

    var id: String { rawValue }

    var label: String {
        switch self {
        case .auto: return "自动"
        case .classic: return "经典"
        case .compact: return "紧凑"
        case .workbench: return "工作台"
        }
    }

    static var stored: AppLayout {
        get {
            let raw = UserDefaults.standard.string(forKey: "appLayout") ?? ""
            return AppLayout(rawValue: raw) ?? .auto
        }
        set {
            UserDefaults.standard.set(newValue.rawValue, forKey: "appLayout")
        }
    }

    /// Effective layout for a window width, mirroring theme.js:
    /// requested = auto ? theme recommendation : preference;
    /// compact on wide / workbench on narrow falls back to classic.
    static func effective(width: CGFloat, theme: AppTheme) -> AppLayout {
        let preferred = stored
        let requested = preferred == .auto ? theme.recommendedLayout : preferred
        let narrow = width <= 760
        if (requested == .compact && !narrow)
            || (requested == .workbench && narrow) {
            return .classic
        }
        return requested
    }
}

/// iOS semantic colors. Use these for every surface/label instead
/// of fixed or theme page colors, so light/dark (theme preference
/// or system) adapts automatically.
extension Color {
    static var twSystemBackground: Color { Color(uiColor: .systemBackground) }
    static var twSecondaryBackground: Color {
        Color(uiColor: .secondarySystemBackground)
    }
    static var twGroupedBackground: Color {
        Color(uiColor: .systemGroupedBackground)
    }
    static var twSecondaryGroupedBackground: Color {
        Color(uiColor: .secondarySystemGroupedBackground)
    }
    static var twTertiaryFill: Color { Color(uiColor: .tertiarySystemFill) }
    static var twSeparator: Color { Color(uiColor: .separator) }
    static var twLabel: Color { Color(uiColor: .label) }
    static var twSecondaryLabel: Color { Color(uiColor: .secondaryLabel) }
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
/// An extension-center theme applied on this device: the
/// shared prefs theme holds the package id (Web renders the
/// full palette), iOS keeps only accent + base scheme, the
/// same mapping as the built-in themes. Stored at apply time
/// from the catalog colors; an unknown id (applied on Web,
/// never applied here) falls back to warm until the user
/// applies it from the extension center.
enum ExtensionThemeStore {
    static func save(id: String, label: String,
                     accentHex: String?, base: String?) {
        let d = UserDefaults.standard
        d.set(id, forKey: "extThemeId")
        d.set(label, forKey: "extThemeLabel")
        d.set(accentHex, forKey: "extThemeAccent")
        d.set(base, forKey: "extThemeBase")
    }

    static func accent(for id: String) -> Color? {
        let d = UserDefaults.standard
        guard d.string(forKey: "extThemeId") == id else { return nil }
        return Color(extHex: d.string(forKey: "extThemeAccent"))
    }

    static func scheme(for id: String) -> ColorScheme? {
        let d = UserDefaults.standard
        guard d.string(forKey: "extThemeId") == id else { return nil }
        return d.string(forKey: "extThemeBase") == "dark"
            ? .dark : .light
    }
}

struct AppThemeModifier: ViewModifier {
    @AppStorage("appTheme") private var themeRaw = AppTheme.warm.rawValue

    func body(content: Content) -> some View {
        let theme = AppTheme(rawValue: themeRaw)
        content
            .tint(theme?.accentColor
                  ?? ExtensionThemeStore.accent(for: themeRaw)
                  ?? AppTheme.warm.accentColor)
            .preferredColorScheme(theme?.colorScheme
                  ?? ExtensionThemeStore.scheme(for: themeRaw))
            // Native translucent bars everywhere, like system apps.
            .toolbarBackground(Color.twSystemBackground.opacity(0.96),
                               for: .navigationBar, .tabBar)
    }
}

extension View {
    func appThemed() -> some View {
        modifier(AppThemeModifier())
    }
}

/// Muse-style compact top-bar icon: 16pt glyph in a 36pt hit
/// target, no glass disc. Pair with twCompactItem so iOS 26
/// does not wrap it in the big shared toolbar background.
struct CompactBarIcon: View {
    let systemName: String
    var secondary = false
    /// Hit-target width; the detail bar packs back+sidebar,
    /// title+mode pill and three trailing icons into one row,
    /// so its icons run narrower or the row overflows both
    /// edges (2026-12-20 ui9 screenshot: back chevron clipped,
    /// … menu off-screen).
    var width: CGFloat = 36
    var height: CGFloat = 36
    var glyph: CGFloat = 16
    var body: some View {
        Image(systemName: systemName)
            .font(.system(size: glyph, weight: .medium))
            .foregroundStyle(secondary ? Color.secondary : Color.primary)
            .frame(width: width, height: height)
            .contentShape(Rectangle())
    }
}

/// Toolbar item without the iOS 26 shared glass background
/// (the oversized discs); plain small icons like Muse.
@ToolbarContentBuilder
func twCompactItem<Content: View>(
    placement: ToolbarItemPlacement,
    @ViewBuilder content: () -> Content
) -> some ToolbarContent {
    if #available(iOS 26.0, *) {
        ToolbarItem(placement: placement) { content() }
            .sharedBackgroundVisibility(.hidden)
    } else {
        ToolbarItem(placement: placement) { content() }
    }
}

/// Muse-style glass user bubble: ultraThinMaterial (lighter
/// than the composer's regularMaterial, same language) with a
/// faint accent wash, a top sheen, a hairline rim that flips
/// white/black with the scheme, and a soft shadow. Content
/// scrolling beneath tints through the material.
struct GlassBubbleModifier: ViewModifier {
    var highlighted = false
    var failed = false
    @Environment(\.colorScheme) private var scheme

    private var shape: RoundedRectangle {
        RoundedRectangle(cornerRadius: 20, style: .continuous)
    }

    func body(content: Content) -> some View {
        content
            .background {
                // Solid translucent fill, not ultraThinMaterial:
                // ~40 material bubbles forced backdrop-blur
                // sampling for every row on open/scroll/typing.
                shape.fill(Color.twSecondaryBackground.opacity(
                    scheme == .dark ? 0.85 : 0.92))
                    .overlay {
                        shape.fill(Color.accentColor.opacity(
                            scheme == .dark ? 0.14 : 0.08))
                    }
                    .overlay {
                        // Top sheen, like light catching glass.
                        shape.fill(LinearGradient(
                            colors: [
                                Color.white.opacity(
                                    scheme == .dark ? 0.16 : 0.40),
                                Color.white.opacity(0),
                            ],
                            startPoint: .top, endPoint: .center))
                    }
            }
            .overlay {
                if highlighted {
                    shape.strokeBorder(Color.yellow, lineWidth: 2)
                } else if failed {
                    shape.strokeBorder(Color.red.opacity(0.5),
                                       lineWidth: 1)
                } else {
                    shape.strokeBorder(
                        scheme == .dark
                            ? Color.white.opacity(0.22)
                            : Color.black.opacity(0.06),
                        lineWidth: 0.5)
                }
            }
            .shadow(color: .black.opacity(
                        scheme == .dark ? 0.25 : 0.06),
                    radius: 6, y: 2)
    }
}

extension View {
    func glassUserBubble(highlighted: Bool = false,
                         failed: Bool = false) -> some View {
        modifier(GlassBubbleModifier(highlighted: highlighted,
                                     failed: failed))
    }
}


/// Assistant reply bubble: same glass language as the user
/// bubble but quieter and neutral — no accent wash, a faint
/// secondary-system fill over ultraThinMaterial, hairline rim,
/// barely-there shadow — so long model replies read as one
/// soft left-aligned card without competing with the user's
/// tinted glass. Code blocks / tables keep their own inner
/// surfaces and horizontal scrolling inside the bubble.
struct AssistantBubbleModifier: ViewModifier {
    var highlighted = false
    var failed = false
    @Environment(\.colorScheme) private var scheme

    private var shape: RoundedRectangle {
        RoundedRectangle(cornerRadius: 18, style: .continuous)
    }

    func body(content: Content) -> some View {
        content
            .background {
                shape.fill(Color.twSecondaryBackground
                    .opacity(scheme == .dark ? 0.85 : 0.92))
                    .overlay {
                        shape.fill(LinearGradient(
                            colors: [
                                Color.white.opacity(
                                    scheme == .dark ? 0.07 : 0.28),
                                Color.white.opacity(0),
                            ],
                            startPoint: .top, endPoint: .center))
                    }
            }
            .overlay {
                if highlighted {
                    shape.strokeBorder(Color.yellow, lineWidth: 2)
                } else if failed {
                    shape.strokeBorder(Color.red.opacity(0.5),
                                       lineWidth: 1)
                } else {
                    shape.strokeBorder(
                        scheme == .dark
                            ? Color.white.opacity(0.14)
                            : Color.black.opacity(0.05),
                        lineWidth: 0.5)
                }
            }
            .shadow(color: .black.opacity(
                        scheme == .dark ? 0.18 : 0.04),
                    radius: 5, y: 1)
    }
}

extension View {
    func assistantBubble(highlighted: Bool = false,
                         failed: Bool = false) -> some View {
        modifier(AssistantBubbleModifier(highlighted: highlighted,
                                         failed: failed))
    }
}

/// Theme mark shown beside the message timestamp under each
/// bubble (web momo: bunny avatar before .msg-actions).
/// Vector-only, 16pt, no image decode — perf-neutral.
struct ThemeFooterIcon: View {
    let theme: AppTheme

    var body: some View {
        if theme == .momo {
            BunnyIcon()
                .stroke(theme.accentColor,
                        style: StrokeStyle(lineWidth: 1.4,
                                           lineCap: .round))
                .frame(width: 16, height: 16)
                .accessibilityHidden(true)
        } else {
            Image(systemName: theme.footerSymbol)
                .font(.system(size: 10))
                .foregroundStyle(theme.accentColor.opacity(0.75))
                .frame(width: 16, height: 16)
                .accessibilityHidden(true)
        }
    }
}

extension AppTheme {
    var footerSymbol: String {
        switch self {
        case .orca: return "water.waves"
        case .warm: return "sun.max"
        case .chatgpt: return "sparkles"
        case .claude, .claudeCode: return "asterisk"
        case .github: return "chevron.left.forwardslash.chevron.right"
        case .night: return "moon.stars"
        case .momo: return "hare"
        case .studio: return "leaf"
        }
    }
}

/// Web --momo-avatar SVG, redrawn as a Shape: two ears, rounded
/// face, dot eyes, small mouth.
struct BunnyIcon: Shape {
    func path(in rect: CGRect) -> Path {
        let w = rect.width, h = rect.height
        func x(_ v: CGFloat) -> CGFloat { rect.minX + v / 24 * w }
        func y(_ v: CGFloat) -> CGFloat { rect.minY + v / 24 * h }
        var p = Path()
        // Ears
        p.move(to: CGPoint(x: x(7), y: y(9)))
        p.addCurve(to: CGPoint(x: x(6.5), y: y(2)),
                   control1: CGPoint(x: x(5), y: y(7)),
                   control2: CGPoint(x: x(4), y: y(2)))
        p.addCurve(to: CGPoint(x: x(10), y: y(7)),
                   control1: CGPoint(x: x(8.5), y: y(2)),
                   control2: CGPoint(x: x(9.5), y: y(5)))
        p.move(to: CGPoint(x: x(14), y: y(7)))
        p.addCurve(to: CGPoint(x: x(17.5), y: y(2)),
                   control1: CGPoint(x: x(14.5), y: y(5)),
                   control2: CGPoint(x: x(15.5), y: y(2)))
        p.addCurve(to: CGPoint(x: x(17), y: y(9)),
                   control1: CGPoint(x: x(20), y: y(2)),
                   control2: CGPoint(x: x(19), y: y(7)))
        // Face
        p.addRoundedRect(
            in: CGRect(x: x(3), y: y(8), width: w * 18 / 24,
                       height: h * 12 / 24),
            cornerSize: CGSize(width: w * 6 / 24, height: h * 6 / 24))
        // Eyes + mouth
        p.move(to: CGPoint(x: x(8.5), y: y(13)))
        p.addLine(to: CGPoint(x: x(8.6), y: y(13)))
        p.move(to: CGPoint(x: x(15.5), y: y(13)))
        p.addLine(to: CGPoint(x: x(15.6), y: y(13)))
        p.move(to: CGPoint(x: x(11), y: y(16)))
        p.addQuadCurve(to: CGPoint(x: x(13), y: y(16)),
                       control: CGPoint(x: x(12), y: y(17)))
        return p
    }
}
