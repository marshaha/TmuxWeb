import SwiftUI
import SwiftTerm
import UIKit

/// Native terminal: SwiftTerm renders, /ws/terminal carries bytes.
/// Server → client is binary PTY output; client → server is JSON
/// {"type":"input"|"resize"} (CONTRACT.md). Cookie auth, minted by
/// APIClient.establishSession() before this screen appears.
///
/// Orca-style mobile terminal: one slim key row (SwiftTerm's own
/// accessory bar is disabled — two stacked bars ate half the
/// screen), and resize reports are deduped + debounced so the
/// keyboard animation doesn't make tmux redraw at every frame
/// (that was the overlapping-glyph mess on device).
struct TerminalScreen: View {
    let client: APIClient
    let pane: Pane
    @State private var bridge = TerminalBridge()
    @State private var keyboardVisible = false
    @State private var extOpen = false
    @State private var extGroup = "nav"

    var body: some View {
        VStack(spacing: 0) {
            TerminalRepresentable(bridge: bridge)
            // Web shows the key bar whenever terminal mode is on
            // (mobile CSS), not only while the soft keyboard is
            // up. Gating on keyboardWillShow lost the bar when
            // switching Chat -> terminal with the keyboard
            // already up (no fresh notification fires).
            extraKeys
        }
        .background(Color.black)
        .overlay(alignment: .top) {
            if let status = bridge.status {
                Text(status).font(.caption)
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(.thinMaterial, in: Capsule())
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
        .onAppear { bridge.connect(client: client, pane: pane) }
        .onDisappear { bridge.disconnect() }
    }

    /// Key bar aligned with Web (web/index.html #terminal-keys):
    /// main row scrolls, more/keyboard pinned right; "more"
    /// opens the extended pad with 导航/控制/符号 groups.
    private var extraKeys: some View {
        VStack(spacing: 0) {
            HStack(spacing: 5) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 5) {
                        keyButton("↑", "\u{1B}[A")
                        keyButton("↓", "\u{1B}[B")
                        keyButton("←", "\u{1B}[D")
                        keyButton("→", "\u{1B}[C")
                        keyButton("Enter", "\r")
                        keyButton("Tab", "\t")
                        keyButton("Esc", "\u{1B}")
                        modButton("ctrl", armed: bridge.ctrlArmed) {
                            bridge.ctrlArmed.toggle()
                        }
                        modButton("alt", armed: bridge.altArmed) {
                            bridge.altArmed.toggle()
                        }
                        keyButton("^C", "\u{03}", raw: true)
                        Button {
                            if let text = UIPasteboard.general.string {
                                bridge.sendInput(
                                    text.replacingOccurrences(
                                        of: "\r\n", with: "\r")
                                    .replacingOccurrences(
                                        of: "\n", with: "\r"))
                            }
                        } label: {
                            Image(systemName: "doc.on.clipboard")
                        }
                        .buttonStyle(TerminalKeyButtonStyle())
                        .font(.caption)
                        .accessibilityLabel("粘贴")
                        keyButton("shift tab", "\u{1B}[Z")
                    }
                    .padding(.leading, 8)
                    .padding(.vertical, 6)
                }
                Button {
                    extOpen.toggle()
                    if extOpen {
                        bridge.terminalView?.resignFirstResponder()
                    }
                } label: {
                    Image(systemName: "square.grid.2x2")
                }
                .buttonStyle(TerminalKeyButtonStyle(armed: extOpen))
                .font(.caption)
                .accessibilityLabel("更多按键")
                Button {
                    if keyboardVisible {
                        bridge.terminalView?.resignFirstResponder()
                    } else {
                        extOpen = false
                        bridge.terminalView?.becomeFirstResponder()
                    }
                } label: {
                    Image(systemName: "keyboard")
                }
                .buttonStyle(TerminalKeyButtonStyle())
                .font(.caption)
                .accessibilityLabel("显示或隐藏键盘")
                .padding(.trailing, 8)
            }
            if extOpen { extPad }
        }
        .background(Color(red: 0.09, green: 0.09, blue: 0.09))
    }

    private var extPad: some View {
        VStack(spacing: 4) {
            HStack(spacing: 5) {
                groupButton("导航", "nav")
                groupButton("控制", "control")
                groupButton("符号", "symbol")
                Spacer()
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 5) {
                    if extGroup == "nav" {
                        keyButton("enter", "\r")
                        keyButton("home", "\u{1B}[H")
                        keyButton("end", "\u{1B}[F")
                        keyButton("pgUp", "\u{1B}[5~")
                        keyButton("pgDn", "\u{1B}[6~")
                        keyButton("←", "\u{1B}[D")
                        keyButton("↑", "\u{1B}[A")
                        keyButton("↓", "\u{1B}[B")
                        keyButton("→", "\u{1B}[C")
                        Button("paste") {
                            if let text = UIPasteboard.general.string {
                                bridge.sendInput(
                                    text.replacingOccurrences(
                                        of: "\r\n", with: "\r")
                                    .replacingOccurrences(
                                        of: "\n", with: "\r"))
                            }
                        }
                        .buttonStyle(TerminalKeyButtonStyle())
                        .font(.caption.monospaced())
                        keyButton("del", "\u{1B}[3~")
                    } else if extGroup == "control" {
                        keyButton("esc", "\u{1B}")
                        keyButton("tab", "\t")
                        modButton("ctrl", armed: bridge.ctrlArmed) {
                            bridge.ctrlArmed.toggle()
                        }
                        modButton("alt", armed: bridge.altArmed) {
                            bridge.altArmed.toggle()
                        }
                        keyButton("^C", "\u{03}", raw: true)
                        keyButton("^D", "\u{04}", raw: true)
                        keyButton("^Z", "\u{1A}", raw: true)
                        keyButton("^L", "\u{0C}", raw: true)
                        keyButton("^R", "\u{12}", raw: true)
                        keyButton("^U", "\u{15}", raw: true)
                        keyButton("^K", "\u{0B}", raw: true)
                        keyButton("^W", "\u{17}", raw: true)
                    } else {
                        ForEach(
                            ["|", "~", "-", "=", ":", ";", "!", "$",
                             "%", "^", "<", ">", "(", ")", "{", "}",
                             "[", "]", "/", "?", "@", "&"],
                            id: \.self) { symbol in
                            keyButton(symbol, symbol)
                        }
                    }
                }
            }
        }
        .padding(.horizontal, 8)
        .padding(.bottom, 6)
    }

    private func groupButton(_ label: String, _ group: String)
        -> some View {
        Button(label) { extGroup = group }
            .buttonStyle(TerminalKeyButtonStyle(
                armed: extGroup == group))
            .font(.caption)
    }

    private func modButton(
        _ label: String, armed: Bool, action: @escaping () -> Void
    ) -> some View {
        Button(label, action: action)
            .buttonStyle(TerminalKeyButtonStyle(armed: armed))
            .font(.caption.monospaced())
    }

    /// Web sendTerminalKey: sticky ctrl maps single chars to
    /// control codes, sticky alt prefixes ESC; both clear after.
    private func keyButton(
        _ label: String, _ data: String, raw: Bool = false
    ) -> some View {
        Button(label) { bridge.sendKey(data, raw: raw) }
            .buttonStyle(TerminalKeyButtonStyle())
            .font(.caption.monospaced())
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
                DispatchQueue.main.async {
                    self.terminalView?.feed(byteArray: [UInt8](data)[...])
                }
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

    func sendKey(_ data: String, raw: Bool = false) {
        var out = data
        if !raw, ctrlArmed, out.count == 1,
           let b = out.utf8.first,
           (0x61...0x7A).contains(b) || (0x41...0x5A).contains(b)
            || (0x5B...0x5F).contains(b) {
            out = String(decoding: [b & 0x1F], as: UTF8.self)
        }
        if altArmed { out = "\u{1B}" + out }
        ctrlArmed = false
        altArmed = false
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

    func makeUIView(context: Context) -> TerminalView {
        let view = TmuxTerminalView(frame: .zero)
        view.terminalDelegate = bridge
        // Explicit monospaced font with system CJK fallback;
        // SwiftTerm measures cell size from this font, so CJK
        // double-width cells stay aligned.
        view.font = UIFont.monospacedSystemFont(ofSize: 13, weight: .regular)
        view.nativeBackgroundColor = .black
        view.nativeForegroundColor = .white
        bridge.terminalView = view
        return view
    }

    func updateUIView(_ uiView: TerminalView, context: Context) {}
}

/// Web .terminal-key density (min-width 34, height 32, 12px
/// mono, 6px side padding). SwiftUI .bordered pills were far
/// wider/taller, pushing Esc off the first screenful.
struct TerminalKeyButtonStyle: ButtonStyle {
    var armed = false
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, design: .monospaced))
            .foregroundStyle(.white)
            .padding(.horizontal, 6)
            .frame(minWidth: 34, minHeight: 32)
            .background(
                RoundedRectangle(cornerRadius: 6)
                    .fill(armed || configuration.isPressed
                        ? Color.orange
                        : Color.white.opacity(0.12)))
            .contentShape(RoundedRectangle(cornerRadius: 6))
    }
}
