import SwiftUI
import SwiftTerm
import UIKit
import UniformTypeIdentifiers

/// Native terminal: SwiftTerm renders, /ws/terminal carries bytes.
/// Server → client is binary PTY output; client → server is JSON
/// {"type":"input"|"resize"} (CONTRACT.md). Cookie auth, minted by
/// APIClient.establishSession() before this screen appears.
///
/// Layout/theme follow Termius (user screenshots): dark surface,
/// green monospaced text keys with no fill — main row
/// esc tab ctrl alt ^C ^| ^S ^Z plus a grid button opening the
/// extended pad (Keypad | Snippets | History | Themes). Resize
/// reports are deduped + debounced so keyboard animation doesn't
/// make tmux redraw at every frame.
struct TerminalScreen: View {
    let client: APIClient
    let pane: Pane
    @State private var bridge = TerminalBridge()
    @State private var keyboardVisible = false
    @State private var padOpen = false
    @State private var padTab = PadTab.keypad
    @State private var historySearch = ""
    @State private var history: [String] = TerminalStore.history()
    @State private var snippets: [TerminalSnippet] = TerminalStore.snippets()
    @State private var showCreateSnippet = false
    @State private var showCustomize = false
    @State private var showPassword = false
    @State private var showFileImporter = false
    @State private var notice: String?

    @AppStorage("terminalTheme") private var themeId = TerminalTheme.termiusDark.id
    @AppStorage("terminalFontSize") private var fontSize = 13.0
    @AppStorage("terminalFontName") private var fontName = "SF Mono"
    @AppStorage("terminalMainArrows") private var mainArrows = false
    @AppStorage("terminalMainEnter") private var mainEnter = false

    enum PadTab: String, CaseIterable {
        case keypad = "Keypad"
        case snippets = "Snippets"
        case history = "History"
        case themes = "Themes"
    }

    private var theme: TerminalTheme {
        TerminalTheme.byId(themeId)
    }

    var body: some View {
        VStack(spacing: 0) {
            TerminalRepresentable(bridge: bridge, theme: theme,
                                  fontSize: fontSize, fontName: fontName)
            keyArea
                .reportChipRowFrame()
        }
        .background(theme.background)
        .overlay(alignment: .top) {
            if let status = bridge.status ?? notice {
                Text(status).font(.caption)
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(Color.twSecondaryBackground.opacity(0.92), in: Capsule())
                    .padding(.top, 6)
            }
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardWillShowNotification)) { _ in
            keyboardVisible = true
        }
        .onReceive(NotificationCenter.default.publisher(
            for: UIResponder.keyboardWillHideNotification)) { _ in
            keyboardVisible = false
        }
        .onAppear {
            bridge.onCommand = { command in
                history = TerminalStore.record(command)
            }
            bridge.connect(client: client, pane: pane)
        }
        .onDisappear { bridge.disconnect() }
        .sheet(isPresented: $showCreateSnippet) {
            CreateSnippetView { snippet in
                snippets.append(snippet)
                TerminalStore.saveSnippets(snippets)
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showCustomize) {
            NavigationStack {
                Form {
                    Section("主按键行") {
                        Toggle("显示方向键", isOn: $mainArrows)
                        Toggle("显示 Enter", isOn: $mainEnter)
                    }
                    Section {
                        Text("主行固定为 esc tab ctrl alt ^C ^| ^S ^Z，右侧四格按钮打开扩展垫。")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                .navigationTitle("Customize")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("完成") { showCustomize = false }
                    }
                }
            }
            .presentationDetents([.large])
        }
        .sheet(isPresented: $showPassword) {
            PasswordSendView { password in
                bridge.sendInput(password + "\r")
            }
            .presentationDetents([.large])
        }
        .fileImporter(isPresented: $showFileImporter,
                      allowedContentTypes: [.item],
                      allowsMultipleSelection: false) { result in
            if case .success(let urls) = result, let url = urls.first {
                Task { await uploadAttachment(url) }
            }
        }
    }

    private func uploadAttachment(_ url: URL) async {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        do {
            let name = try await client.uploadAttachment(pane: pane, fileURL: url)
            let path = (pane.path ?? "") + "/upload_files/" + name
            bridge.sendInput(path)
            notice = "已上传 \(name)"
        } catch {
            notice = "上传失败：\(error.localizedDescription)"
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { notice = nil }
    }

    // MARK: - Key area (main row + extended pad)

    private var keyArea: some View {
        VStack(spacing: 0) {
            mainKeyRow
            if padOpen { pad }
        }
        .background(theme.keyBarBackground)
        .overlay(alignment: .top) {
            Rectangle().fill(theme.accent.opacity(0.18)).frame(height: 0.5)
        }
    }

    private var mainKeyRow: some View {
        HStack(spacing: 2) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 2) {
                    // Most used first, always on screen:
                    // enter + ctrl+s without scrolling.
                    keyButton("enter", "\r")
                    keyButton("^S", "\u{13}", raw: true)
                    keyButton("esc", "\u{1B}")
                    keyButton("tab", "\t")
                    modButton("ctrl", armed: bridge.ctrlArmed) {
                        bridge.ctrlArmed.toggle()
                    }
                    modButton("alt", armed: bridge.altArmed) {
                        bridge.altArmed.toggle()
                    }
                    keyButton("^C", "\u{03}", raw: true)
                    keyButton("^|", "\u{1C}", raw: true)
                    keyButton("^Z", "\u{1A}", raw: true)
                    if mainArrows {
                        keyButton("←", "\u{1B}[D")
                        keyButton("↑", "\u{1B}[A")
                        keyButton("↓", "\u{1B}[B")
                        keyButton("→", "\u{1B}[C")
                    }
                }
                .padding(.leading, 6)
            }
            Button {
                withAnimation(.easeInOut(duration: 0.18)) {
                    padOpen.toggle()
                }
                if padOpen {
                    bridge.terminalView?.resignFirstResponder()
                }
            } label: {
                Image(systemName: "square.grid.2x2")
                    .font(.system(size: 17))
                    .foregroundStyle(theme.accent)
                    .frame(width: 40, height: 40)
                    .background(padOpen ? theme.accent.opacity(0.18)
                                         : Color.clear,
                                in: RoundedRectangle(cornerRadius: 6))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("扩展按键垫")
            .padding(.trailing, 4)
        }
        .frame(height: 44)
    }

    private var pad: some View {
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                ForEach(PadTab.allCases, id: \.self) { tab in
                    Button(tab.rawValue) { padTab = tab }
                        .font(.system(size: 14, weight: padTab == tab
                                      ? .semibold : .regular,
                                      design: .monospaced))
                        .foregroundStyle(padTab == tab
                                         ? theme.accent
                                         : theme.foreground.opacity(0.55))
                        .frame(maxWidth: .infinity, minHeight: 40)
                        .background(padTab == tab
                                    ? theme.accent.opacity(0.14)
                                    : Color.clear)
                        .buttonStyle(.plain)
                }
                Button {
                    if keyboardVisible {
                        bridge.terminalView?.resignFirstResponder()
                    } else {
                        bridge.terminalView?.becomeFirstResponder()
                    }
                } label: {
                    Image(systemName: "keyboard")
                        .font(.system(size: 17))
                        .foregroundStyle(theme.accent)
                        .frame(width: 48, height: 40)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("显示或隐藏键盘")
            }
            .overlay(alignment: .bottom) {
                Rectangle().fill(theme.accent.opacity(0.18))
                    .frame(height: 0.5)
            }
            Group {
                switch padTab {
                case .keypad: keypad
                case .snippets: snippetsPage
                case .history: historyPage
                case .themes: themesPage
                }
            }
            .frame(height: 320)
        }
    }

    // MARK: Keypad

    private var keypad: some View {
        ScrollView {
            VStack(spacing: 0) {
                keyGridRow([
                    .key("shift tab", "\u{1B}[Z"), .key("?", "?"),
                    .key("/", "/"), .attachment,
                    .key("esc", "\u{1B}"), .key("tab", "\t"),
                    .mod("ctrl"), .mod("alt"),
                ])
                keyGridRow([
                    .key("^C", "\u{03}", raw: true),
                    .key("^|", "\u{1C}", raw: true),
                    .key("^S", "\u{13}", raw: true),
                    .key("^Z", "\u{1A}", raw: true),
                    .key("|", "|"), .key("~", "~"),
                    .key("-", "-"), .key("_", "_"),
                ])
                keyGridRow([
                    .key("home", "\u{1B}[H"), .key("pgUp", "\u{1B}[5~"),
                    .key("pgDn", "\u{1B}[6~"), .key("end", "\u{1B}[F"),
                    .key("=", "="), .key(":", ":"),
                    .key(";", ";"), .key("!", "!"),
                ])
                keyGridRow([
                    .key("$", "$"), .key("%", "%"), .key("^", "^"),
                    .key("&", "&"), .key("*", "*"), .key("(", "("),
                    .key(")", ")"), .key("+", "+"),
                ])
                keyGridRow([
                    .paste, .key("del", "\u{1B}[3~"),
                    .key("ins", "\u{1B}[2~"), .key("@", "@"),
                    .key("←", "\u{1B}[D"), .key("↑", "\u{1B}[A"),
                    .key("↓", "\u{1B}[B"), .key("→", "\u{1B}[C"),
                ])
                keyGridRow((1...8).map { .key("F\($0)", Self.fKey($0)) })
                keyGridRow((9...12).map { .key("F\($0)", Self.fKey($0)) }
                           + [.key("^_", "\u{1F}", raw: true),
                              .key("^L", "\u{0C}", raw: true),
                              .key("Alt-r", "\u{1B}r"),
                              .key("^X^X", "\u{18}\u{18}", raw: true)])
                HStack(spacing: 0) {
                    Button("Customize") { showCustomize = true }
                        .font(.system(size: 14, design: .monospaced))
                        .foregroundStyle(theme.accent)
                        .frame(maxWidth: .infinity, minHeight: 42)
                        .buttonStyle(.plain)
                    Button("Password") { showPassword = true }
                        .font(.system(size: 14, design: .monospaced))
                        .foregroundStyle(theme.accent)
                        .frame(maxWidth: .infinity, minHeight: 42)
                        .buttonStyle(.plain)
                }
            }
            .padding(.vertical, 4)
        }
    }

    private static func fKey(_ n: Int) -> String {
        switch n {
        case 1: return "\u{1B}OP"
        case 2: return "\u{1B}OQ"
        case 3: return "\u{1B}OR"
        case 4: return "\u{1B}OS"
        case 5: return "\u{1B}[15~"
        case 6: return "\u{1B}[17~"
        case 7: return "\u{1B}[18~"
        case 8: return "\u{1B}[19~"
        case 9: return "\u{1B}[20~"
        case 10: return "\u{1B}[21~"
        case 11: return "\u{1B}[23~"
        default: return "\u{1B}[24~"
        }
    }

    private enum PadKey: Identifiable {
        case key(String, String, raw: Bool = false)
        case mod(String)
        case paste
        case attachment

        var id: String {
            switch self {
            case .key(let label, _, _): return "k-\(label)"
            case .mod(let label): return "m-\(label)"
            case .paste: return "paste"
            case .attachment: return "attachment"
            }
        }
    }

    private func keyGridRow(_ keys: [PadKey]) -> some View {
        HStack(spacing: 0) {
            ForEach(keys) { item in
                padKeyButton(item)
                    .frame(maxWidth: .infinity)
            }
            if keys.count < 8 {
                ForEach(0..<(8 - keys.count), id: \.self) { _ in
                    Color.clear.frame(maxWidth: .infinity, minHeight: 40)
                }
            }
        }
        .overlay(alignment: .bottom) {
            Rectangle().fill(theme.foreground.opacity(0.06))
                .frame(height: 0.5)
        }
    }

    @ViewBuilder
    private func padKeyButton(_ item: PadKey) -> some View {
        switch item {
        case .key(let label, let data, let raw):
            Button(label) { bridge.sendKey(data, raw: raw) }
                .buttonStyle(TerminalKeyButtonStyle(accent: theme.accent))
        case .mod(let label):
            let armed = label == "ctrl" ? bridge.ctrlArmed : bridge.altArmed
            Button(label) {
                if label == "ctrl" {
                    bridge.ctrlArmed.toggle()
                } else {
                    bridge.altArmed.toggle()
                }
            }
            .buttonStyle(TerminalKeyButtonStyle(armed: armed,
                                                accent: theme.accent))
        case .paste:
            Button("paste") { pasteClipboard() }
                .buttonStyle(TerminalKeyButtonStyle(accent: theme.accent))
        case .attachment:
            Button {
                showFileImporter = true
            } label: {
                Image(systemName: "paperclip")
            }
            .buttonStyle(TerminalKeyButtonStyle(accent: theme.accent))
            .accessibilityLabel("附件")
        }
    }

    private func pasteClipboard() {
        if let text = UIPasteboard.general.string {
            bridge.sendInput(
                text.replacingOccurrences(of: "\r\n", with: "\r")
                    .replacingOccurrences(of: "\n", with: "\r"))
        }
    }

    private func keyButton(_ label: String, _ data: String,
                           raw: Bool = false) -> some View {
        Button(label) { bridge.sendKey(data, raw: raw) }
            .buttonStyle(TerminalKeyButtonStyle(accent: theme.accent))
    }

    private func modButton(_ label: String, armed: Bool,
                           action: @escaping () -> Void) -> some View {
        Button(label, action: action)
            .buttonStyle(TerminalKeyButtonStyle(armed: armed,
                                                accent: theme.accent))
    }

    // MARK: Snippets

    private var snippetsPage: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                if snippets.isEmpty {
                    VStack(spacing: 8) {
                        Image(systemName: "text.badge.plus")
                            .font(.title2)
                            .foregroundStyle(theme.foreground.opacity(0.5))
                        Text("No snippets yet")
                            .font(.system(size: 15, design: .monospaced))
                            .foregroundStyle(theme.foreground.opacity(0.7))
                        Text("Create a snippet to send a saved command with one tap.")
                            .font(.caption)
                            .foregroundStyle(theme.foreground.opacity(0.5))
                            .multilineTextAlignment(.center)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.top, 28)
                } else {
                    ForEach(snippets) { snippet in
                        Button {
                            sendCommand(snippet.command)
                        } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(snippet.name)
                                        .font(.system(size: 14, weight: .medium,
                                                      design: .monospaced))
                                    Text(snippet.command)
                                        .font(.system(size: 12, design: .monospaced))
                                        .foregroundStyle(theme.foreground.opacity(0.55))
                                        .lineLimit(1)
                                }
                                Spacer()
                                Image(systemName: "play.fill")
                                    .font(.caption)
                            }
                            .foregroundStyle(theme.accent)
                            .padding(.horizontal, 12).padding(.vertical, 9)
                            .background(theme.foreground.opacity(0.06),
                                        in: RoundedRectangle(cornerRadius: 8))
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .contextMenu {
                            Button(role: .destructive) {
                                snippets.removeAll { $0.id == snippet.id }
                                TerminalStore.saveSnippets(snippets)
                            } label: {
                                Label("删除", systemImage: "trash")
                            }
                        }
                    }
                }
                Button {
                    showCreateSnippet = true
                } label: {
                    Label("Create snippet", systemImage: "plus")
                        .font(.system(size: 14, weight: .semibold,
                                      design: .monospaced))
                        .foregroundStyle(theme.background)
                        .frame(maxWidth: .infinity, minHeight: 42)
                        .background(theme.accent,
                                    in: RoundedRectangle(cornerRadius: 8))
                }
                .buttonStyle(.plain)

                Text("快捷语")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(theme.foreground.opacity(0.55))
                    .padding(.top, 6)
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 76),
                                              spacing: 8)],
                          spacing: 8) {
                    ForEach(["继续", "总结", "检查", "修报错", "解释", "自查"],
                            id: \.self) { phrase in
                        Button(phrase) { sendCommand(phrase) }
                            .font(.system(size: 13, design: .monospaced))
                            .foregroundStyle(theme.accent)
                            .frame(maxWidth: .infinity, minHeight: 36)
                            .background(theme.foreground.opacity(0.06),
                                        in: RoundedRectangle(cornerRadius: 8))
                            .buttonStyle(.plain)
                    }
                }
            }
            .padding(12)
        }
    }

    private func sendCommand(_ command: String) {
        bridge.sendInput(command + "\r")
        history = TerminalStore.record(command)
    }

    // MARK: History

    private var filteredHistory: [String] {
        let terms = PaneContentSearch.terms(from: historySearch)
        if terms.isEmpty { return history }
        return history.filter {
            PaneContentSearch.matches($0, terms: terms)
        }
    }

    private var historyPage: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .foregroundStyle(theme.foreground.opacity(0.5))
                TextField("Search history", text: $historySearch)
                    .font(.system(size: 14, design: .monospaced))
                    .foregroundStyle(theme.foreground)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                if !historySearch.isEmpty {
                    Button { historySearch = "" } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(theme.foreground.opacity(0.5))
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 12)
            .frame(height: 42)
            .background(theme.foreground.opacity(0.06))
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if filteredHistory.isEmpty {
                        Text(history.isEmpty
                             ? "No command history yet"
                             : "No matches")
                            .font(.system(size: 13, design: .monospaced))
                            .foregroundStyle(theme.foreground.opacity(0.5))
                            .frame(maxWidth: .infinity)
                            .padding(.top, 32)
                    }
                    ForEach(filteredHistory, id: \.self) { command in
                        Button {
                            sendCommand(command)
                        } label: {
                            HStack(spacing: 8) {
                                Image(systemName: "clock.arrow.circlepath")
                                    .font(.caption)
                                    .foregroundStyle(theme.foreground.opacity(0.45))
                                Text(command)
                                    .font(.system(size: 13, design: .monospaced))
                                    .lineLimit(1)
                                Spacer()
                            }
                            .foregroundStyle(theme.accent)
                            .padding(.horizontal, 12)
                            .frame(minHeight: 38)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        Divider().overlay(theme.foreground.opacity(0.08))
                    }
                }
            }
        }
    }

    // MARK: Themes

    private var themesPage: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 12) {
                    Text("Font size")
                        .font(.system(size: 13, design: .monospaced))
                        .foregroundStyle(theme.foreground.opacity(0.7))
                    Button("A-") {
                        fontSize = max(9, fontSize - 1)
                    }
                    .buttonStyle(TerminalKeyButtonStyle(accent: theme.accent))
                    Text("\(Int(fontSize))")
                        .font(.system(size: 14, design: .monospaced))
                        .foregroundStyle(theme.foreground)
                        .frame(minWidth: 28)
                    Button("A+") {
                        fontSize = min(20, fontSize + 1)
                    }
                    .buttonStyle(TerminalKeyButtonStyle(accent: theme.accent))
                    Spacer()
                    Menu {
                        ForEach(["SF Mono", "Menlo", "Courier New"],
                                id: \.self) { name in
                            Button {
                                fontName = name
                            } label: {
                                if fontName == name {
                                    Label(name, systemImage: "checkmark")
                                } else {
                                    Text(name)
                                }
                            }
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Text(fontName)
                            Image(systemName: "chevron.up.chevron.down")
                                .font(.caption2)
                        }
                        .font(.system(size: 13, design: .monospaced))
                        .foregroundStyle(theme.accent)
                    }
                }
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 10),
                                    GridItem(.flexible(), spacing: 10)],
                          spacing: 10) {
                    ForEach(TerminalTheme.all) { candidate in
                        Button {
                            themeId = candidate.id
                        } label: {
                            VStack(alignment: .leading, spacing: 6) {
                                ZStack(alignment: .topLeading) {
                                    RoundedRectangle(cornerRadius: 8)
                                        .fill(candidate.background)
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text("$ ls -la")
                                            .foregroundStyle(candidate.accent)
                                        Text("drwxr-xr-x  src")
                                            .foregroundStyle(candidate.foreground)
                                        Text("esc tab ctrl alt")
                                            .foregroundStyle(candidate.accent)
                                    }
                                    .font(.system(size: 11, design: .monospaced))
                                    .padding(8)
                                    if candidate.id == themeId {
                                        Image(systemName: "checkmark.circle.fill")
                                            .foregroundStyle(candidate.accent)
                                            .frame(maxWidth: .infinity,
                                                   alignment: .trailing)
                                            .padding(6)
                                    }
                                }
                                .frame(height: 72)
                                .overlay {
                                    RoundedRectangle(cornerRadius: 8)
                                        .stroke(candidate.id == themeId
                                                ? candidate.accent
                                                : theme.foreground.opacity(0.18),
                                                lineWidth: candidate.id == themeId ? 2 : 0.5)
                                }
                                Text(candidate.name)
                                    .font(.system(size: 13, weight: .medium,
                                                  design: .monospaced))
                                    .foregroundStyle(theme.foreground)
                                    .lineLimit(1)
                            }
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .padding(12)
        }
    }
}

// MARK: - Themes

struct TerminalTheme: Identifiable {
    let id: String
    let name: String
    let background: SwiftUI.Color
    let foreground: SwiftUI.Color
    let accent: SwiftUI.Color

    var keyBarBackground: SwiftUI.Color {
        background.opacity(0.96)
    }
    var uiBackground: UIColor { UIColor(background) }
    var uiForeground: UIColor { UIColor(foreground) }

    static let termiusDark = TerminalTheme(
        id: "termius-dark", name: "Termius Dark",
        background: SwiftUI.Color(hex: 0x0A0F0B),
        foreground: SwiftUI.Color(hex: 0xD7E8D0),
        accent: SwiftUI.Color(hex: 0x3DDC68))
    static let termiusLight = TerminalTheme(
        id: "termius-light", name: "Termius Light",
        background: SwiftUI.Color(hex: 0xF7F7F2),
        foreground: SwiftUI.Color(hex: 0x1E2A1E),
        accent: SwiftUI.Color(hex: 0x128A43))
    static let flexokiDark = TerminalTheme(
        id: "flexoki-dark", name: "Flexoki Dark",
        background: SwiftUI.Color(hex: 0x100F0F),
        foreground: SwiftUI.Color(hex: 0xCECDC3),
        accent: SwiftUI.Color(hex: 0x879A39))
    static let flexokiLight = TerminalTheme(
        id: "flexoki-light", name: "Flexoki Light",
        background: SwiftUI.Color(hex: 0xFFFCF0),
        foreground: SwiftUI.Color(hex: 0x100F0F),
        accent: SwiftUI.Color(hex: 0x66800B))
    static let kanagawa = TerminalTheme(
        id: "kanagawa", name: "Kanagawa",
        background: SwiftUI.Color(hex: 0x1F1F28),
        foreground: SwiftUI.Color(hex: 0xDCD7BA),
        accent: SwiftUI.Color(hex: 0x98BB6C))
    static let dracula = TerminalTheme(
        id: "dracula", name: "Dracula",
        background: SwiftUI.Color(hex: 0x282A36),
        foreground: SwiftUI.Color(hex: 0xF8F8F2),
        accent: SwiftUI.Color(hex: 0x50FA7B))
    static let nord = TerminalTheme(
        id: "nord", name: "Nord",
        background: SwiftUI.Color(hex: 0x2E3440),
        foreground: SwiftUI.Color(hex: 0xD8DEE9),
        accent: SwiftUI.Color(hex: 0xA3BE8C))
    static let solarizedDark = TerminalTheme(
        id: "solarized-dark", name: "Solarized Dark",
        background: SwiftUI.Color(hex: 0x002B36),
        foreground: SwiftUI.Color(hex: 0x93A1A1),
        accent: SwiftUI.Color(hex: 0x859900))
    static let gruvbox = TerminalTheme(
        id: "gruvbox", name: "Gruvbox",
        background: SwiftUI.Color(hex: 0x282828),
        foreground: SwiftUI.Color(hex: 0xEBDBB2),
        accent: SwiftUI.Color(hex: 0xB8BB26))
    static let catppuccin = TerminalTheme(
        id: "catppuccin", name: "Catppuccin",
        background: SwiftUI.Color(hex: 0x1E1E2E),
        foreground: SwiftUI.Color(hex: 0xCDD6F4),
        accent: SwiftUI.Color(hex: 0xA6E3A1))

    static let all: [TerminalTheme] = [
        .termiusDark, .termiusLight, .flexokiDark, .flexokiLight,
        .kanagawa, .dracula, .nord, .solarizedDark, .gruvbox,
        .catppuccin,
    ]

    static func byId(_ id: String) -> TerminalTheme {
        all.first { $0.id == id } ?? .termiusDark
    }
}

// MARK: - Snippets / history storage

struct TerminalSnippet: Codable, Identifiable {
    var id = UUID()
    var name: String
    var command: String
}

enum TerminalStore {
    private static let historyKey = "terminalCommandHistory"
    private static let snippetsKey = "terminalSnippets"

    static func history() -> [String] {
        UserDefaults.standard.stringArray(forKey: historyKey) ?? []
    }

    @discardableResult
    static func record(_ command: String) -> [String] {
        var items = history().filter { $0 != command }
        items.insert(command, at: 0)
        items = Array(items.prefix(200))
        UserDefaults.standard.set(items, forKey: historyKey)
        return items
    }

    static func snippets() -> [TerminalSnippet] {
        guard let data = UserDefaults.standard.data(forKey: snippetsKey),
              let items = try? JSONDecoder().decode(
                [TerminalSnippet].self, from: data) else { return [] }
        return items
    }

    static func saveSnippets(_ items: [TerminalSnippet]) {
        if let data = try? JSONEncoder().encode(items) {
            UserDefaults.standard.set(data, forKey: snippetsKey)
        }
    }
}

private struct CreateSnippetView: View {
    var onCreate: (TerminalSnippet) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var name = ""
    @State private var command = ""

    var body: some View {
        NavigationStack {
            Form {
                TextField("Name", text: $name)
                    .autocorrectionDisabled()
                TextField("Command", text: $command, axis: .vertical)
                    .font(.system(.body, design: .monospaced))
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                    .lineLimit(3...6)
            }
            .navigationTitle("Create snippet")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Create") {
                        onCreate(TerminalSnippet(
                            name: name.isEmpty ? command : name,
                            command: command))
                        dismiss()
                    }
                    .disabled(command.trimmingCharacters(
                        in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }
}

private struct PasswordSendView: View {
    var onSend: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var password = ""

    var body: some View {
        NavigationStack {
            Form {
                SecureField("Password", text: $password)
                    .textContentType(.password)
                Text("发送后不保存。")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .navigationTitle("Password")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("发送") {
                        onSend(password)
                        dismiss()
                    }
                    .disabled(password.isEmpty)
                }
            }
        }
    }
}

/// SwiftTerm ships its own inputAccessoryView key bar; ours above
/// replaces it, so suppress the built-in one.
final class TmuxTerminalView: TerminalView {
    // inputAccessoryView is a mutable stored property on
    // TerminalView (not open for override); clear it after init.
    override init(frame: CGRect) {
        super.init(frame: frame)
        inputAccessoryView = nil
    }
    required init?(coder: NSCoder) {
        super.init(coder: coder)
        inputAccessoryView = nil
    }
}

@Observable
final class TerminalBridge: NSObject, TerminalViewDelegate {
    var status: String? = "连接中…"
    var ctrlArmed = false
    var altArmed = false
    var onCommand: ((String) -> Void)?
    private var lineBuffer = ""
    weak var terminalView: TerminalView?
    private var socket: URLSessionWebSocketTask?
    private var client: APIClient?
    private var pane: Pane?
    private var cols = 80
    private var rows = 24
    private var sentCols = 0
    private var sentRows = 0
    private var closed = false
    private var resizeWork: DispatchWorkItem?
    private var layoutSettled = false
    // Feed batching (Web pushTerminal): a firehose pane can
    // outrun SwiftTerm's main-thread parser; coalesce frames
    // arriving within a frame tick and cap the backlog.
    private var feedBacklog = Data()
    private var feedScheduled = false

    func connect(client: APIClient, pane: Pane) {
        self.client = client
        self.pane = pane
        closed = false
        // Wait for the first stable layout before opening the
        // socket, so the server's first PTY size is the real one
        // (opening at 80x24 then resizing mid-paint garbles).
        // Fallback: open anyway after 800ms.
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            guard let self, !self.closed, self.socket == nil else { return }
            self.layoutSettled = true
            self.openSocket()
        }
    }

    func disconnect() {
        closed = true
        resizeWork?.cancel()
        socket?.cancel(with: .normalClosure, reason: nil)
        socket = nil
    }

    private func openSocket() {
        guard let client, let pane else { return }
        do {
            socket = try client.terminalSocket(pane: pane, cols: cols, rows: rows)
        } catch {
            status = error.localizedDescription
            return
        }
        sentCols = cols
        sentRows = rows
        socket?.resume()
        status = nil
        receiveLoop()
    }

    private func receiveLoop() {
        socket?.receive { [weak self] result in
            guard let self else { return }
            switch result {
            case .success(.data(let data)):
                DispatchQueue.main.async { self.enqueueFeed(data) }
                self.receiveLoop()
            case .success(.string):
                self.receiveLoop()
            case .failure:
                // 4401: cookie expired — re-mint and reconnect once
                // per drop; 900s server cap also lands here.
                guard !self.closed else { return }
                DispatchQueue.main.async { self.status = "重连中…" }
                Task {
                    try? await self.client?.establishSession()
                    try? await Task.sleep(for: .seconds(1))
                    if !self.closed { self.openSocket() }
                }
            @unknown default:
                self.receiveLoop()
            }
        }
    }

    private func enqueueFeed(_ data: Data) {
        feedBacklog.append(data)
        if feedBacklog.count > 1_500_000 {
            let dropped = feedBacklog.count - 700_000
            feedBacklog = Data(
                "\r\n\u{1B}[2m… 输出过快，已跳过 \(dropped) 字节 …\u{1B}[0m\r\n"
                    .utf8) + feedBacklog.suffix(700_000)
        }
        guard !feedScheduled else { return }
        feedScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.016) {
            [weak self] in
            guard let self else { return }
            self.feedScheduled = false
            // Budget per tick: one 1.5MB feed is a multi-frame
            // main-thread stall that self-amplifies the backlog.
            let chunk = self.feedBacklog.prefix(131_072)
            self.feedBacklog = Data(self.feedBacklog.dropFirst(chunk.count))
            if !chunk.isEmpty {
                self.terminalView?.feed(byteArray: [UInt8](chunk)[...])
            }
            if !self.feedBacklog.isEmpty {
                self.enqueueFeed(Data())
            }
        }
    }

    func sendKey(_ data: String, raw: Bool = false) {
        var out = data
        if !raw, ctrlArmed, out.count == 1,
           let b = out.utf8.first,
           (0x61...0x7A).contains(b) || (0x41...0x5A).contains(b)
            || (0x5B...0x5F).contains(b) {
            out = String(decoding: [b & 0x1F], as: UTF8.self)
        }
        if altArmed { out = "\u{1B}" + out }
        // Observation notifies even on same-value writes: only
        // clear when armed, else every key re-renders the screen.
        if ctrlArmed { ctrlArmed = false }
        if altArmed { altArmed = false }
        sendInput(out)
    }

    func sendInput(_ data: String) {
        let payload: [String: Any] = ["type": "input", "data": data]
        guard let json = try? JSONSerialization.data(withJSONObject: payload),
              let text = String(data: json, encoding: .utf8) else { return }
        socket?.send(.string(text)) { _ in }
    }

    private func sendResize() {
        guard cols != sentCols || rows != sentRows else { return }
        sentCols = cols
        sentRows = rows
        let payload: [String: Any] = ["type": "resize", "cols": cols, "rows": rows]
        guard let json = try? JSONSerialization.data(withJSONObject: payload),
              let text = String(data: json, encoding: .utf8) else { return }
        socket?.send(.string(text)) { _ in }
    }

    /// Debounce: keyboard show/hide animates the frame through
    /// many intermediate row counts; only the settled size goes
    /// to the server, once.
    private func scheduleResize() {
        resizeWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, !self.closed else { return }
            if !self.layoutSettled {
                self.layoutSettled = true
                if self.socket == nil { self.openSocket(); return }
            }
            self.sendResize()
        }
        resizeWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25, execute: work)
    }

    // MARK: TerminalViewDelegate (SwiftTerm 1.x)

    func send(source: TerminalView, data: ArraySlice<UInt8>) {
        captureLine([UInt8](data))
        var bytes = [UInt8](data)
        if ctrlArmed, bytes.count == 1 {
            // Sticky ctrl: a-z / [ \ ] ^ _ → control codes.
            let b = bytes[0]
            if (0x61...0x7A).contains(b) || (0x41...0x5A).contains(b)
                || (0x5B...0x5F).contains(b) {
                bytes = [b & 0x1F]
            }
            ctrlArmed = false
        }
        if altArmed {
            bytes = [0x1B] + bytes
            altArmed = false
        }
        sendInput(String(decoding: bytes, as: UTF8.self))
    }

    /// Local command history (Termius History): accumulate
    /// typed printable input, commit on Enter. Pasted blocks
    /// and control sequences are not recorded as commands.
    private func captureLine(_ bytes: [UInt8]) {
        for byte in bytes {
            switch byte {
            case 0x0D, 0x0A:
                let command = lineBuffer
                    .trimmingCharacters(in: .whitespaces)
                lineBuffer = ""
                if !command.isEmpty { onCommand?(command) }
            case 0x7F, 0x08:
                if !lineBuffer.isEmpty { lineBuffer.removeLast() }
            case 0x03, 0x15:
                lineBuffer = ""
            case 0x20...0x7E:
                lineBuffer.append(Character(UnicodeScalar(byte)))
            default:
                if byte >= 0xC0 {
                    lineBuffer += String(decoding: [byte], as: UTF8.self)
                }
            }
        }
    }

    func sizeChanged(source: TerminalView, newCols: Int, newRows: Int) {
        guard newCols > 0, newRows > 0 else { return }
        cols = newCols
        rows = newRows
        scheduleResize()
    }

    func setTerminalTitle(source: TerminalView, title: String) {}
    func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}
    func scrolled(source: TerminalView, position: Double) {}
    func rangeChanged(source: TerminalView, startY: Int, endY: Int) {}
    func clipboardCopy(source: TerminalView, content: Data) {
        if let text = String(data: content, encoding: .utf8) {
            UIPasteboard.general.string = text
        }
    }
    func requestOpenLink(source: TerminalView, link: String, params: [String: String]) {
        if let url = URL(string: link) { UIApplication.shared.open(url) }
    }
    func iTermContent(source: TerminalView, content: ArraySlice<UInt8>) {}
    func bell(source: TerminalView) {}
}

struct TerminalRepresentable: UIViewRepresentable {
    let bridge: TerminalBridge
    var theme: TerminalTheme = .termiusDark
    var fontSize: Double = 13
    var fontName: String = "SF Mono"

    func makeUIView(context: Context) -> TerminalView {
        let view = TmuxTerminalView(frame: .zero)
        view.terminalDelegate = bridge
        apply(to: view)
        bridge.terminalView = view
        return view
    }

    func updateUIView(_ uiView: TerminalView, context: Context) {
        apply(to: uiView)
    }

    private func apply(to view: TerminalView) {
        // Explicit monospaced font with system CJK fallback;
        // SwiftTerm measures cell size from this font, so CJK
        // double-width cells stay aligned.
        let size = CGFloat(fontSize)
        let font: UIFont
        switch fontName {
        case "Menlo":
            font = UIFont(name: "Menlo", size: size)
                ?? UIFont.monospacedSystemFont(ofSize: size, weight: .regular)
        case "Courier New":
            font = UIFont(name: "CourierNewPSMT", size: size)
                ?? UIFont.monospacedSystemFont(ofSize: size, weight: .regular)
        default:
            font = UIFont.monospacedSystemFont(ofSize: size, weight: .regular)
        }
        if view.font != font { view.font = font }
        view.nativeBackgroundColor = theme.uiBackground
        view.nativeForegroundColor = theme.uiForeground
        view.backgroundColor = theme.uiBackground
    }
}

/// Termius-style key: green monospaced text, no fill; pressed
/// or armed (sticky ctrl/alt) gets a faint green wash.
struct TerminalKeyButtonStyle: ButtonStyle {
    var armed = false
    var accent: SwiftUI.Color = TerminalTheme.termiusDark.accent
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 14, design: .monospaced))
            .lineLimit(1)
            .minimumScaleFactor(0.55)
            .allowsTightening(true)
            .foregroundStyle(accent)
            .frame(minWidth: 34, minHeight: 36)
            .padding(.horizontal, 1)
            .background(
                RoundedRectangle(cornerRadius: 6)
                    .fill(armed || configuration.isPressed
                        ? accent.opacity(0.22)
                        : Color.clear))
            .contentShape(Rectangle())
    }
}
