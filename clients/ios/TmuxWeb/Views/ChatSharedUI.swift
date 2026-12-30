import SwiftUI
import UIKit

/// Shared Chat chrome (pane Chat + structured dsh/Muse Chat):
/// one implementation per surface, parameterized by value inputs
/// and callbacks -- never copied per provider. Everything here
/// is a plain value-driven view: no @ObservedObject, no polling,
/// no per-row work beyond the row itself (performance first).
/// Terminal-only surfaces have no component here and never
/// render in a chat without a terminal.

// MARK: - Activity / composer status

/// The one activity judgement both Chats render: pane Chat maps
/// PaneActivity onto it, structured Chat maps its SSE state
/// frame. Colours match the sidebar dots / composer frame.
enum ChatActivityKind: Equatable {
    case idle, busy, offline, needsAnswer

    var color: Color {
        switch self {
        case .idle: return .green
        case .busy: return .orange
        case .offline: return .gray
        case .needsAnswer: return .orange
        }
    }

    /// Sidebar dot colour (quieter than the composer frame).
    var dotColor: Color {
        switch self {
        case .idle: return .green.opacity(0.7)
        case .busy: return Color(red: 0.85, green: 0.60, blue: 0.24)
        case .offline: return .gray.opacity(0.45)
        case .needsAnswer: return .orange
        }
    }
}

/// Status embedded in the composer frame's top edge.
struct ComposerStatus: Equatable {
    var label: String
    var kind: ChatActivityKind = .idle
    /// Turn start; elapsed ticks inside the capsule only.
    var since: Date? = nil
}

/// The floating glass composer capsule both Chats share: frame,
/// hairline border, shadow, and the status label breaking the
/// top edge (coloured segments either side, … roaming the top
/// line while busy). Content is the + / field / send row; the
/// caller owns the field, its FocusState and the buttons.
struct ComposerShell<Content: View>: View {
    let status: ComposerStatus
    var onTap: (() -> Void)? = nil
    @ViewBuilder var content: () -> Content

    var body: some View {
        content()
            .padding(.leading, 6)
            .padding(.trailing, 6)
            .padding(.vertical, 6)
            .contentShape(RoundedRectangle(cornerRadius: 24))
            .onTapGesture { onTap?() }
            .background(Color.twSecondaryBackground.opacity(0.96),
                        in: RoundedRectangle(cornerRadius: 24))
            .overlay {
                RoundedRectangle(cornerRadius: 24)
                    .strokeBorder(Color.twSeparator, lineWidth: 0.5)
            }
            .overlay { statusFrame }
            .shadow(color: .black.opacity(0.08), radius: 10, y: 2)
            .padding(.horizontal, 12)
            .padding(.top, 4)
            .padding(.bottom, 6)
    }

    /// Label centered on the top line (the line breaks around
    /// it), top-line segments green idle / orange busy, with …
    /// dots roaming while busy. No strip below the composer.
    /// Elapsed uses a 1s TimelineView scoped to the capsule, so
    /// ticking never re-evaluates the Chat body or its rows.
    private var statusFrame: some View {
        GeometryReader { geo in
            let color = status.kind.color
            ZStack(alignment: .top) {
                HStack(spacing: 0) {
                    Rectangle().fill(color)
                        .frame(width: 52, height: 1.6)
                    Spacer()
                    Rectangle().fill(color)
                        .frame(width: 52, height: 1.6)
                }
                .padding(.horizontal, 30)
                .offset(y: -0.8)
                if status.kind == .busy {
                    TimelineView(.animation(
                        minimumInterval: 1.0 / 30.0)) { ctx in
                        let t = ctx.date
                            .timeIntervalSinceReferenceDate
                        let span = max(geo.size.width - 90, 60)
                        let phase = CGFloat(
                            t.truncatingRemainder(dividingBy: 2.6)
                                / 2.6)
                        HStack(spacing: 3) {
                            ForEach(0..<3, id: \.self) { i in
                                Circle().fill(Color.orange)
                                    .frame(width: 3.2, height: 3.2)
                                    .opacity(0.45 + 0.55 * abs(
                                        sin(t * 3
                                            + Double(i) * 0.7)))
                            }
                        }
                        .position(x: 45 + phase * span, y: 0)
                    }
                }
                HStack(spacing: 5) {
                    Circle().fill(color)
                        .frame(width: 5.5, height: 5.5)
                    Text(status.label)
                        .lineLimit(1).truncationMode(.tail)
                    if status.kind == .busy, let since = status.since {
                        TimelineView(.periodic(from: .now,
                                               by: 1)) { ctx in
                            Text(Self.elapsed(since: since,
                                              now: ctx.date))
                                .font(.caption2.monospaced())
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                .font(.caption2.weight(.medium))
                .foregroundStyle(status.kind == .busy
                                 ? Color.orange : Color.secondary)
                .padding(.horizontal, 8)
                .padding(.vertical, 2)
                .background(Color.twSecondaryBackground.opacity(0.92),
                            in: Capsule())
                .overlay {
                    Capsule().strokeBorder(color.opacity(0.35),
                                           lineWidth: 0.5)
                }
                .frame(maxWidth: geo.size.width * 0.72)
                .offset(y: -7)
            }
            .frame(width: geo.size.width, height: geo.size.height,
                   alignment: .top)
        }
        .allowsHitTesting(false)
        .accessibilityLabel(status.label)
    }

    static func elapsed(since: Date, now: Date) -> String {
        let secs = max(0, Int(now.timeIntervalSince(since)))
        return secs >= 60 ? "\(secs / 60)m\(secs % 60)s" : "\(secs)s"
    }
}

// MARK: - Message footer

/// Timestamp parsing shared by both Chats: epoch seconds/ms as
/// a number or string, else ISO. Cached; rows never re-parse.
enum ChatTimestamp {
    private static var cache: [String: Date] = [:]
    private static let lock = NSLock()

    static func parse(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else { return nil }
        if let epoch = Double(raw) {
            return Date(timeIntervalSince1970:
                        epoch > 1e12 ? epoch / 1000 : epoch)
        }
        lock.lock()
        let hit = cache[raw]
        lock.unlock()
        if let hit { return hit }
        let parsed = SharedFormat.parseISO(raw)
        if let parsed {
            lock.lock()
            if cache.count > 1000 { cache.removeAll() }
            cache[raw] = parsed
            lock.unlock()
        }
        return parsed
    }
}

/// Theme mark + HH:mm under a bubble (web .msg-actions time).
struct ChatTimestampLabel: View {
    let date: Date?
    @AppStorage("appTheme") private var themeRaw =
        AppTheme.warm.rawValue

    var body: some View {
        if let date {
            HStack(spacing: 4) {
                ThemeFooterIcon(
                    theme: AppTheme(rawValue: themeRaw) ?? .warm)
                Text(date, format: .dateTime.hour().minute())
                    .font(.caption2.monospaced())
                    .foregroundStyle(.tertiary)
            }
        }
    }
}

/// Footer under a bubble, mirroring web .msg-actions: timestamp
/// at the left, 编辑 (user only) / 翻译 (assistant only) /
/// 复制全部 at the bottom-right corner. `expand` stretches the
/// row so buttons reach the trailing edge (assistant); the user
/// footer stays bubble-width, trailing-aligned. The whole-row
/// context menu lives ONLY here (background, outside the
/// buttons) so long-press partial text selection in the bubble
/// is never stolen. Renders nothing when there is nothing to
/// show.
struct ChatMessageFooter: View {
    var timestamp: Date? = nil
    var expand = true
    var isUser = false
    /// Whole original message text (Markdown source); empty
    /// hides 复制全部.
    var text = ""
    var onEdit: (() -> Void)? = nil
    var onQuote: (() -> Void)? = nil
    /// nil hides the translate button; the title carries the
    /// state （翻译 / 翻译中… / 显示译文 / 收起译文）.
    var translateTitle: String? = nil
    var onTranslate: (() -> Void)? = nil
    @ObservedObject private var extActions =
        ExtensionActionsStore.shared
    @State private var copied = false
    @State private var copyResetTask: Task<Void, Never>?

    private var hasFooter: Bool {
        !text.isEmpty || (isUser && onEdit != nil)
            || timestamp != nil
    }

    var body: some View {
        if hasFooter {
            HStack(spacing: 6) {
                ChatTimestampLabel(date: timestamp)
                if expand { Spacer(minLength: 6) }
                if isUser, let onEdit {
                    actionButton(title: "编辑",
                                 systemImage: "pencil",
                                 accessibility: "编辑后再次发送",
                                 action: onEdit)
                }
                if let translateTitle, let onTranslate, !text.isEmpty {
                    actionButton(title: translateTitle,
                                 systemImage: "character.bubble",
                                 accessibility: "翻译回复",
                                 action: onTranslate)
                }
                if extActions.quoteEnabled, let onQuote,
                   !text.isEmpty {
                    actionButton(title: "引用",
                                 systemImage: "quote.bubble",
                                 accessibility: "引用到草稿",
                                 action: onQuote)
                }
                if !text.isEmpty {
                    actionButton(
                        title: copied ? "已复制" : "复制全部",
                        systemImage: copied
                            ? "checkmark" : "doc.on.doc",
                        tint: copied ? .green : .secondary,
                        accessibility: "复制整条消息") {
                        copyWholeMessage()
                    }
                }
            }
            .background {
                Color.clear
                    .contentShape(Rectangle())
                    .contextMenu { menuItems }
            }
        }
    }

    @ViewBuilder
    private var menuItems: some View {
        if !text.isEmpty {
            Button { copyWholeMessage() } label: {
                Label("复制全部", systemImage: "doc.on.doc")
            }
            if let onQuote {
                Button { onQuote() } label: {
                    Label("引用", systemImage: "quote.bubble")
                }
            }
        }
        if isUser, let onEdit {
            Button { onEdit() } label: {
                Label("编辑重发", systemImage: "pencil")
            }
        }
    }

    /// Web .msg-copy: transparent, muted 11pt label with an
    /// 11pt glyph, 7pt side padding, min-height 28.
    private func actionButton(
        title: String, systemImage: String,
        tint: Color = .secondary, accessibility: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: systemImage)
                    .font(.system(size: 11))
                Text(title).font(.system(size: 11))
            }
            .foregroundStyle(tint)
            .padding(.horizontal, 7)
            .frame(minHeight: 28)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(accessibility)
    }

    /// Copy the Markdown source (code/table fences included),
    /// then show 已复制 for 1.4s like web copyFeedback.
    private func copyWholeMessage() {
        UIPasteboard.general.string = text
        withAnimation(.easeInOut(duration: 0.15)) { copied = true }
        copyResetTask?.cancel()
        copyResetTask = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 1_400_000_000)
            guard !Task.isCancelled else { return }
            withAnimation(.easeInOut(duration: 0.15)) {
                copied = false
            }
        }
    }
}

// MARK: - Immersive top bar

/// Slim floating top row for compact width, shared by pane
/// Chat and structured Chat: #N (never truncated) + title
/// (double-tap renames when onRename is set) + caller leading
/// (Chat|终端 pill; empty for terminal-less chats) + spacer +
/// caller trailing （交接 / …). No full-width background: a
/// gradient fades scrolling text out under the island, ending
/// exactly at the row's bottom edge. In the layout flow, not
/// an overlay, so buttons always receive touches.
struct ChatTopBar<Leading: View, Trailing: View>: View {
    var number: Int? = nil
    let title: String
    var onRename: (() -> Void)? = nil
    /// Back/close chevron before #N, for chats presented
    /// without the canvas splice (structured Chat push/cover).
    /// Pane Chat leaves it nil: the sidebar canvas is its back.
    var onBack: (() -> Void)? = nil
    @ViewBuilder var leading: () -> Leading
    @ViewBuilder var trailing: () -> Trailing

    var body: some View {
        HStack(spacing: 4) {
            if let onBack {
                Button(action: onBack) {
                    CompactBarIcon(systemName: "chevron.left",
                                   width: 24, height: 30,
                                   glyph: 15)
                }
                .accessibilityLabel("返回")
            }
            if let number {
                Text("#\(number)")
                    .font(.footnote.weight(.bold))
                    .foregroundStyle(Color.accentColor)
                    .fixedSize()
                    .layoutPriority(1)
            }
            Text(title)
                .font(.footnote.weight(.semibold))
                .lineLimit(1)
                .truncationMode(.tail)
                .frame(maxWidth: 200, alignment: .leading)
                .contentShape(Rectangle())
                .onTapGesture(count: 2) { onRename?() }
                .accessibilityHint(onRename == nil
                                   ? "" : "双击改对话名")
            leading()
            Spacer(minLength: 0)
            trailing()
        }
        .padding(.horizontal, 12)
        .frame(height: 21)
        .background {
            LinearGradient(
                stops: [
                    .init(color: Color.twSystemBackground,
                          location: 0),
                    .init(color: Color.twSystemBackground
                              .opacity(0.96), location: 0.92),
                    .init(color: Color.twSystemBackground
                              .opacity(0), location: 1),
                ],
                startPoint: .top, endPoint: .bottom)
                .frame(height: 74)
                .offset(y: -26)
                .allowsHitTesting(false)
        }
        .offset(y: lift)
        .zIndex(1)
    }

    /// How far the row rises into the top safe area (Dynamic
    /// Island devices hug it; notch devices shift 2pt).
    private var lift: CGFloat {
        let top = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .flatMap { $0.windows }
            .first { $0.isKeyWindow }?.safeAreaInsets.top ?? 0
        return top >= 54 ? -5 : 2
    }
}

/// 🤝🏻 handoff entry for the top bar (web: right of share,
/// which lives in … here). Disabled state mirrors web's
/// #handoff-open for non-agent targets.
struct ChatHandoffButton: View {
    var enabled = true
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text("🤝🏻")
                .font(.system(size: 15))
                .frame(width: 24, height: 30)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .opacity(enabled ? 1 : 0.35)
        .accessibilityLabel("交接到其他会话")
    }
}

/// Workspace tab strip toggle (Web #tabs-toggle), one
/// shared component sitting immediately left of the 🤝
/// handoff button in the pane top bar (immersive and
/// regular alike). The saved landscapeTabsHidden key is
/// the single source across rotations and orientations:
/// folding in portrait stays folded in landscape until
/// the user expands it here. Structured (DSH) chats do
/// not render it -- their sessions are not pane tabs, so
/// they share no workspace tab list to toggle.
/// Icon mirrors Web: a rounded rect with a top divider
/// and a short vertical divider in the top strip.
struct WorkspaceTabsToggleButton: View {
    @AppStorage("landscapeTabsHidden")
    private var landscapeTabsHidden = false

    var body: some View {
        Button {
            withAnimation(.spring(response: 0.32,
                                  dampingFraction: 0.86)) {
                landscapeTabsHidden.toggle()
            }
        } label: {
            ZStack {
                RoundedRectangle(cornerRadius: 2.5)
                    .stroke(lineWidth: 1.4)
                    .frame(width: 17, height: 14)
                // Top divider (Web path M3.5 10h17).
                Rectangle()
                    .frame(width: 17, height: 1.2)
                    .offset(y: -2)
                // Short vertical in the top strip
                // (Web path M10 5v5).
                Rectangle()
                    .frame(width: 1.2, height: 5)
                    .offset(x: -2, y: -4.5)
            }
            .frame(width: 24, height: 30)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        // Web: aria-expanded=false paints the toggle in
        // the accent colour while the strip is folded.
        .foregroundStyle(landscapeTabsHidden
                         ? Color.accentColor : Color.primary)
        .accessibilityLabel(landscapeTabsHidden
                            ? "显示分页栏" : "隐藏分页栏")
        .accessibilityValue(landscapeTabsHidden
                            ? "已隐藏" : "已显示")
        .accessibilityAddTraits(landscapeTabsHidden
                                ? [] : [.isSelected])
    }
}

// MARK: - Composer + sheet

struct ChatPlusRow {
    var title: String
    var icon: String
    var destructive = false
    var enabled = true
    var action: () -> Void
}

struct ChatPlusSection {
    var header: String? = nil
    var rows: [ChatPlusRow]
}

/// Composer + menu as a scrollable sheet (the anchored SwiftUI
/// Menu could not scroll its top items into reach). Recent
/// photos strip on top when attachments are allowed; rows are
/// caller-built so each Chat gates on its own capabilities.
/// Tapping a row dismisses first, then runs the action after
/// the sheet settles so a follow-up picker is not dropped.
struct ChatPlusSheet: View {
    var title = "附件与工具"
    var showRecentPhotos = false
    var onPickImage: ((UIImage) -> Void)? = nil
    var sections: [ChatPlusSection]
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                if showRecentPhotos, let onPickImage {
                    Section {
                        RecentPhotosStrip { img in
                            dismiss()
                            DispatchQueue.main.asyncAfter(
                                deadline: .now() + 0.4) {
                                onPickImage(img)
                            }
                        }
                        .listRowInsets(EdgeInsets(
                            top: 6, leading: 12,
                            bottom: 6, trailing: 12))
                    }
                }
                ForEach(Array(sections.enumerated()),
                        id: \.offset) { _, section in
                    Section {
                        ForEach(Array(section.rows.enumerated()),
                                id: \.offset) { _, row in
                            Button(role: row.destructive
                                   ? .destructive : nil) {
                                dismiss()
                                let action = row.action
                                DispatchQueue.main.asyncAfter(
                                    deadline: .now() + 0.4) {
                                    action()
                                }
                            } label: {
                                Label(row.title,
                                      systemImage: row.icon)
                            }
                            .disabled(!row.enabled)
                        }
                    } header: {
                        if let header = section.header {
                            Text(header)
                        }
                    }
                }
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                }
            }
        }
    }
}

// MARK: - Sidebar row

/// Official Muse squiggle-M mark (Assets MuseLogo, vector).
/// Value-only + Equatable: callers use .equatable() so a
/// sidebar re-render never re-rasterizes the static glyph.
struct MuseLogoIcon: View, Equatable {
    var size: CGFloat = 18
    var body: some View {
        Image("MuseLogo")
            .resizable()
            .scaledToFit()
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

/// DeepSeek Harness whale (Assets DSHLogo, vector), same
/// value-only + Equatable contract as MuseLogoIcon: the dsh
/// node header and each dsh row lead with it.
struct DSHLogoIcon: View, Equatable {
    var size: CGFloat = 18
    var body: some View {
        Image("DSHLogo")
            .resizable()
            .scaledToFit()
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

/// One sidebar row shape for panes and structured chats alike:
/// status dot, title, one meta line (#N · target/workspace ·
/// state), optional trailing badge. Selection wash is the
/// caller's listRowBackground (same accent tint both sides).
struct ChatSidebarRow<Trailing: View>: View {
    let kind: ChatActivityKind
    var statusLabel = ""
    let title: String
    var meta = ""
    /// Muse rows lead with the Muse logo; the shared status
    /// judgement still rides as a dot on its corner, so busy /
    /// idle / offline reads exactly like every other row.
    var museLogo = false
    /// dsh rows lead with the DeepSeek whale, same corner-dot
    /// status judgement as the Muse logo rows.
    var dshLogo = false
    @ViewBuilder var trailing: () -> Trailing

    var body: some View {
        HStack(spacing: 10) {
            if museLogo || dshLogo {
                Group {
                    if museLogo {
                        MuseLogoIcon(size: 18).equatable()
                    } else {
                        DSHLogoIcon(size: 18).equatable()
                    }
                }
                    .overlay(alignment: .bottomTrailing) {
                        Circle().fill(kind.dotColor)
                            .frame(width: 7, height: 7)
                            .overlay {
                                Circle().strokeBorder(
                                    Color.twSecondaryGroupedBackground,
                                    lineWidth: 1.5)
                            }
                            .offset(x: 2, y: 2)
                            .accessibilityLabel(statusLabel)
                    }
            } else {
                Circle().fill(kind.dotColor)
                    .frame(width: 7, height: 7)
                    .accessibilityLabel(statusLabel)
            }
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(.system(size: 15, weight: .medium))
                    .lineLimit(1)
                if !meta.isEmpty {
                    Text(meta)
                        .font(.caption2).foregroundStyle(.secondary)
                        .lineLimit(1).truncationMode(.middle)
                }
            }
            Spacer(minLength: 8)
            trailing()
        }
        .padding(.vertical, 1)
        .contentShape(Rectangle())
    }
}

extension ChatSidebarRow where Trailing == EmptyView {
    init(kind: ChatActivityKind, statusLabel: String = "",
         title: String, meta: String = "", museLogo: Bool = false,
         dshLogo: Bool = false) {
        self.init(kind: kind, statusLabel: statusLabel,
                  title: title, meta: meta,
                  museLogo: museLogo, dshLogo: dshLogo) { EmptyView() }
    }
}

/// Muse option widgets, shared by pane Chat and the Muse/DSH
/// session view (0.177: rendering existed only in pane Chat, so
/// Muse account sessions never showed buttons). Dashed
/// full-width choices like the Muse app; unknown kinds are a
/// placeholder, never the raw [[hatch_widget:...]] token.
///
/// Optimistic tap (0.178): `chosen` flips synchronously in the
/// button action and the parent is called back in the same
/// frame to add the user bubble + 生成中 status, instead of
/// waiting out the two-step upstream respond (seconds of dead
/// UI before anything moved). The parent returns a token
/// identifying its bubble; failure rolls `chosen` back here
/// and hands the token + message to the parent to roll back
/// bubble/status and surface the error. Callbacks are not
/// render inputs: both row views exclude them from their
/// Equatable ==, and they only touch parent @State storage
/// (shared across view copies) plus immutable ids.
struct MuseWidgetsView: View {
    let api: APIClient
    let sid: String
    let widgets: [MuseWidget]
    var assistantMessageId: String? = nil
    var onOptimisticTap: ((String) -> String)? = nil
    var onOptimisticSuccess: ((String) -> Void)? = nil
    var onOptimisticFailure: ((String, String) -> Void)? = nil
    @State private var busy = false
    @State private var error: String?
    @State private var chosen: [String: Int] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(widgets) { widget in
                if widget.isOption {
                    ForEach(Array((widget.options ?? []).enumerated()),
                            id: \.offset) { index, option in
                        let isChosen = widget.selectedIndex == index
                            || chosen[widget.widgetId] == index
                        Button {
                            tap(widget, index: index)
                        } label: {
                            HStack {
                                Text(option)
                                    .multilineTextAlignment(.leading)
                                Spacer()
                                if isChosen {
                                    Image(systemName: "checkmark")
                                }
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 10)
                            .frame(maxWidth: .infinity,
                                   alignment: .leading)
                            .overlay(
                                RoundedRectangle(cornerRadius: 12)
                                    .strokeBorder(
                                        isChosen ? Color.accentColor
                                            : Color.secondary.opacity(0.5),
                                        style: StrokeStyle(
                                            lineWidth: 1,
                                            dash: isChosen ? [] : [5, 4])))
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(
                            isChosen ? Color.accentColor : Color.twLabel)
                        .disabled(busy || widget.isSelected
                                  || chosen[widget.widgetId] != nil)
                    }
                } else {
                    Text("不支持的交互组件")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .overlay(
                            RoundedRectangle(cornerRadius: 12)
                                .strokeBorder(
                                    Color.secondary.opacity(0.5),
                                    style: StrokeStyle(
                                        lineWidth: 1, dash: [5, 4])))
                }
            }
            if let error {
                Text(error)
                    .font(.caption)
                    .foregroundStyle(.red)
            }
        }
        .padding(.top, 4)
    }

    /// Synchronous entry: chosen + parent bubble/status land
    /// in the tap frame; only the network leg is async.
    private func tap(_ widget: MuseWidget, index: Int) {
        guard !busy, !widget.isSelected,
              chosen[widget.widgetId] == nil else { return }
        busy = true
        error = nil
        chosen[widget.widgetId] = index
        let token = onOptimisticTap?(
            widget.options?[index] ?? "")
        Task {
            do {
                try await api.respondMuseWidget(
                    sid: sid, widgetId: widget.widgetId,
                    optionIndex: index,
                    assistantMessageId: assistantMessageId)
                if let token { onOptimisticSuccess?(token) }
            } catch {
                // Roll back the optimistic selection (buttons
                // re-enable) and let the parent remove its
                // bubble/status; the error shows here under
                // the options and via the parent banner.
                chosen[widget.widgetId] = nil
                self.error = error.localizedDescription
                if let token {
                    onOptimisticFailure?(
                        token, error.localizedDescription)
                }
            }
            busy = false
        }
    }
}

/// Muse egress approval cards above the composer, shared by
/// pane Chat and the Muse session view (0.177: existed only in
/// pane Chat). Polls pending approvals every 15s.
struct MuseApprovalsBar: View {
    let api: APIClient
    let sid: String
    @State private var approvals: [MuseApproval] = []
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        Group {
            if !approvals.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(approvals) { approval in
                        VStack(alignment: .leading, spacing: 6) {
                            Text("授权请求")
                                .font(.subheadline.weight(.semibold))
                            if let purpose = approval.purpose,
                               !purpose.isEmpty {
                                Text(purpose).font(.footnote)
                            }
                            let meta = [approval.method, approval.host,
                                        approval.path]
                                .compactMap { $0 }
                                .filter { !$0.isEmpty }
                                .joined(separator: " ")
                            if !meta.isEmpty {
                                Text(meta)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            HStack(spacing: 8) {
                                ForEach(approval.decisionOptions ?? [],
                                        id: \.self) { decision in
                                    let deny = decision.contains("deny")
                                        || decision == "reject"
                                    Button(approval.label(decision)) {
                                        Task {
                                            await decide(approval, decision)
                                        }
                                    }
                                    .buttonStyle(.borderedProminent)
                                    .tint(deny ? .red : .accentColor)
                                    .disabled(busy)
                                }
                            }
                            if let error {
                                Text(error).font(.caption)
                                    .foregroundStyle(.red)
                            }
                        }
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.twSecondaryBackground,
                                    in: RoundedRectangle(cornerRadius: 16))
                        .overlay(
                            RoundedRectangle(cornerRadius: 16)
                                .strokeBorder(
                                    Color.secondary.opacity(0.35)))
                    }
                }
                .padding(.horizontal, 10).padding(.top, 6)
            }
        }
        .task { await poll() }
    }

    private func poll() async {
        while !Task.isCancelled {
            if let rows = try? await api.museApprovals(sid: sid) {
                if rows != approvals { approvals = rows }
            }
            try? await Task.sleep(nanoseconds: 15_000_000_000)
        }
    }

    private func decide(_ approval: MuseApproval,
                        _ decision: String) async {
        guard !busy else { return }
        busy = true
        do {
            try await api.decideMuseApproval(
                sid: sid, approvalId: approval.approvalId,
                decision: decision)
            approvals.removeAll { $0.id == approval.id }
        } catch let failure {
            error = failure.localizedDescription
        }
        busy = false
    }
}
