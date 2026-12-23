import SwiftUI
import UniformTypeIdentifiers
import WebKit
import PDFKit

/// File browser for one pane: navigate from the pane's cwd, preview
/// text/images, download/share, rename, delete, upload.
struct FilesView: View {
    let client: APIClient
    let pane: Pane
    /// Start directory (path-link dispatch); nil = pane cwd.
    var initialPath: String? = nil

    @State private var listing: FileListing?
    @State private var showHidden = false
    @State private var loading = false
    @State private var busy = false
    @State private var error: String?
    @State private var previewEntry: FileEntry?
    @State private var renameEntry: FileEntry?
    @State private var renameText = ""
    @State private var deleteEntry: FileEntry?
    @State private var shareItem: ShareItem?
    @State private var importing = false
    @State private var pathText = ""
    @State private var selecting = false
    @State private var selected: Set<String> = []
    @State private var batchDeleteConfirm = false
    @State private var uploadStatus: String?
    /// Direct-origin transfer switch (APIClient.transferEnabled
    /// reads the same key); default on, falls back silently.
    @AppStorage("transferEnabled") private var transferEnabled = true

    private struct ShareItem: Identifiable {
        let url: URL
        var id: String { url.path }
    }

    var body: some View {
        List {
            Section {
                HStack(spacing: 8) {
                    TextField("路径", text: $pathText)
                        .font(.caption.monospaced())
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .submitLabel(.go)
                        .onSubmit { Task { await load(path: pathText) } }
                    Button("跳转") { Task { await load(path: pathText) } }
                        .font(.caption)
                        .disabled(pathText.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            if selecting, let listing {
                Section {
                    HStack {
                        Text("已选 \(selected.count) 项").font(.caption)
                        Spacer()
                        Button(selected.count == listing.entries.count ? "取消全选" : "全选") {
                            if selected.count == listing.entries.count {
                                selected = []
                            } else {
                                selected = Set(listing.entries.map(\.path))
                            }
                        }
                        .font(.caption)
                    }
                }
            }
            if let listing {
                if let parent = listing.parent {
                    Button {
                        Task { await load(path: parent) }
                    } label: {
                        Label("上级目录", systemImage: "arrow.up.left")
                    }
                }
                ForEach(listing.sortedEntries) { entry in
                    row(entry)
                }
                if listing.truncated {
                    Text("目录过大，仅显示前一部分")
                        .font(.caption).foregroundStyle(.secondary)
                }
                if listing.entries.isEmpty {
                    QuoteView(label: "空目录", showSpinner: false)
                }
            } else if loading {
                QuoteView(label: "加载目录…")
            }
        }
        .navigationTitle(listing.map { ($0.path as NSString).lastPathComponent } ?? "文件")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if selecting {
                    Button {
                        Task { await zipSelected() }
                    } label: { Image(systemName: "archivebox") }
                    .accessibilityLabel("打包 zip")
                    .disabled(selected.isEmpty || busy)
                    Button(role: .destructive) {
                        batchDeleteConfirm = true
                    } label: { Image(systemName: "trash") }
                    .accessibilityLabel("批量删除")
                    .disabled(selected.isEmpty || busy)
                    Button("完成") {
                        selecting = false
                        selected = []
                    }
                } else {
                    Button("选择") { selecting = true }
                }
                // One menu instead of four loose icons: with the
                // leading 关闭 and the title they crowded the
                // iOS 26 glass bar the same way Chat's toolbar did.
                Menu {
                    Button {
                        showHidden.toggle()
                        Task { await load(path: listing?.path) }
                    } label: {
                        Label(showHidden ? "隐藏隐藏文件" : "显示隐藏文件",
                              systemImage: showHidden ? "eye.slash" : "eye")
                    }
                    Button {
                        importing = true
                    } label: {
                        Label("上传文件到当前目录", systemImage: "square.and.arrow.up")
                    }
                    .disabled(listing == nil || busy)
                    Button {
                        Task { await load(path: listing?.path) }
                    } label: {
                        Label("刷新", systemImage: "arrow.clockwise")
                    }
                    Divider()
                    Toggle("直连传输", isOn: $transferEnabled)
                    Text("下载/打包/上传优先走局域网或 Tailscale 直连源站，失败自动回落。")
                        .font(.caption)
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
                .accessibilityLabel("文件工具")
            }
        }
        .overlay(alignment: .bottom) {
            if let error {
                Text(error)
                    .font(.caption).foregroundStyle(.white)
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(.red.opacity(0.85), in: Capsule())
                    .padding(.bottom, 12)
            } else if let uploadStatus {
                HStack(spacing: 8) {
                    ProgressView()
                    Text(uploadStatus).font(.caption)
                }
                .padding(.horizontal, 12).padding(.vertical, 8)
                .background(Color.twSecondaryBackground.opacity(0.92), in: Capsule())
                .padding(.bottom, 12)
            } else if busy {
                ProgressView().padding(.bottom, 12)
            }
        }
        .onChange(of: transferEnabled) { _, enabled in
            if !enabled { TransferOriginCache.shared.forget() }
        }
        .task { await load(path: initialPath) }
        .refreshable { await load(path: listing?.path) }
        .navigationDestination(item: $previewEntry) { entry in
            FilePreviewView(client: client, pane: pane, entry: entry, embedded: true)
        }
        .sheet(item: $shareItem) { item in
            VStack(spacing: 16) {
                Text(item.url.lastPathComponent).font(.headline)
                ShareLink(item: item.url) {
                    Label("分享 / 保存文件", systemImage: "square.and.arrow.up")
                }
            }
            .padding()
            .presentationDetents([.large])
        }
        .alert("重命名", isPresented: renamePresented, presenting: renameEntry) { entry in
            TextField("新名称", text: $renameText)
            Button("取消", role: .cancel) { renameEntry = nil }
            Button("确定") {
                let newName = renameText.trimmingCharacters(in: .whitespaces)
                renameEntry = nil
                guard !newName.isEmpty, newName != entry.name else { return }
                Task { await perform { try await client.renameFile(pane: pane, path: entry.path, name: newName) } }
            }
        } message: { entry in
            Text(entry.name)
        }
        .confirmationDialog("删除 \(deleteEntry?.name ?? "")？",
                            isPresented: deletePresented, titleVisibility: .visible,
                            presenting: deleteEntry) { entry in
            if entry.isDirectory {
                Button("递归删除整个目录", role: .destructive) {
                    deleteEntry = nil
                    Task { await perform { try await client.deleteFiles(pane: pane, paths: [entry.path], recursive: true) } }
                }
                Button("删除（仅空目录）", role: .destructive) {
                    deleteEntry = nil
                    Task { await perform { try await client.deleteFiles(pane: pane, paths: [entry.path], recursive: false) } }
                }
            } else {
                Button("删除", role: .destructive) {
                    deleteEntry = nil
                    Task { await perform { try await client.deleteFiles(pane: pane, paths: [entry.path], recursive: false) } }
                }
            }
            Button("取消", role: .cancel) { deleteEntry = nil }
        }
        .confirmationDialog("删除选中的 \(selected.count) 项？",
                            isPresented: $batchDeleteConfirm, titleVisibility: .visible) {
            Button("递归删除", role: .destructive) {
                let paths = Array(selected)
                Task {
                    await perform {
                        try await client.deleteFiles(pane: pane, paths: paths, recursive: true)
                    }
                    selected = []
                    selecting = false
                }
            }
            Button("取消", role: .cancel) {}
        }
        .fileImporter(isPresented: $importing, allowedContentTypes: [.item],
                      allowsMultipleSelection: true) { result in
            switch result {
            case .success(let urls):
                guard !urls.isEmpty, let dir = listing?.path else { return }
                Task { await uploadMany(urls, directory: dir) }
            case .failure(let err):
                error = err.localizedDescription
            }
        }
    }

    private var renamePresented: Binding<Bool> {
        Binding(get: { renameEntry != nil }, set: { if !$0 { renameEntry = nil } })
    }

    private var deletePresented: Binding<Bool> {
        Binding(get: { deleteEntry != nil }, set: { if !$0 { deleteEntry = nil } })
    }

    @ViewBuilder
    private func row(_ entry: FileEntry) -> some View {
        Button {
            if selecting {
                if selected.contains(entry.path) {
                    selected.remove(entry.path)
                } else {
                    selected.insert(entry.path)
                }
            } else if entry.isDirectory {
                Task { await load(path: entry.path) }
            } else if entry.isImage || entry.isTextLike
                        || ["pdf", "html", "htm", "mp4", "mov", "m4v"].contains(entry.fileExtension) {
                previewEntry = entry
            } else {
                Task { await download(entry) }
            }
        } label: {
            HStack(spacing: 10) {
                if selecting {
                    Image(systemName: selected.contains(entry.path)
                          ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(selected.contains(entry.path) ? .blue : .secondary)
                }
                Image(systemName: iconName(entry))
                    .foregroundStyle(entry.isDirectory ? .blue : .secondary)
                    .frame(width: 22)
                VStack(alignment: .leading, spacing: 2) {
                    Text(entry.name).foregroundStyle(.primary).lineLimit(1)
                    Text(subtitle(entry))
                        .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer()
                if entry.isDirectory {
                    Image(systemName: "chevron.right")
                        .font(.caption).foregroundStyle(.tertiary)
                }
            }
        }
        .swipeActions(edge: .trailing, allowsFullSwipe: false) {
            Button(role: .destructive) {
                deleteEntry = entry
            } label: { Label("删除", systemImage: "trash") }
            Button {
                renameText = entry.name
                renameEntry = entry
            } label: { Label("改名", systemImage: "pencil") }
            .tint(.orange)
            if !entry.isDirectory {
                Button {
                    Task { await download(entry) }
                } label: { Label("下载", systemImage: "arrow.down.circle") }
                .tint(.blue)
            }
        }
    }

    private func iconName(_ entry: FileEntry) -> String {
        if entry.isDirectory { return "folder.fill" }
        if entry.type == "link" { return "link" }
        let ext = entry.fileExtension
        if entry.isImage { return "photo" }
        if ext == "md" || ext == "markdown" { return "doc.richtext" }
        if entry.isTextLike { return "doc.text" }
        if ["zip", "tar", "gz", "xz", "7z", "rar"].contains(ext) { return "archivebox" }
        if ext == "pdf" { return "doc.fill" }
        return "doc"
    }

    private func subtitle(_ entry: FileEntry) -> String {
        var parts: [String] = []
        if !entry.isDirectory, !entry.sizeText.isEmpty { parts.append(entry.sizeText) }
        if !entry.mtimeText.isEmpty { parts.append(entry.mtimeText) }
        if let mode = entry.mode, !mode.isEmpty { parts.append(mode) }
        return parts.joined(separator: " · ")
    }

    private func load(path: String?) async {
        loading = true
        defer { loading = false }
        do {
            listing = try await client.listFiles(pane: pane, path: path, hidden: showHidden)
            pathText = listing?.path ?? pathText
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// Run a mutation, then reload the current directory.
    private func perform(_ action: () async throws -> Void) async {
        busy = true
        defer { busy = false }
        do {
            try await action()
            error = nil
            await load(path: listing?.path)
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func zipSelected() async {
        guard let base = listing?.path else { return }
        busy = true
        defer { busy = false }
        do {
            let url = try await client.zipFilesTransferFirst(
                pane: pane, paths: Array(selected), base: base)
            error = nil
            shareItem = ShareItem(url: url)
            selecting = false
            selected = []
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func uploadMany(_ urls: [URL], directory: String) async {
        busy = true
        defer { busy = false; uploadStatus = nil }
        var failures: [String] = []
        for (index, url) in urls.enumerated() {
            uploadStatus = "上传 \(index + 1)/\(urls.count) \(url.lastPathComponent)"
            do {
                _ = try await client.uploadFileTransferFirst(pane: pane, fileURL: url, directory: directory)
            } catch {
                failures.append(url.lastPathComponent)
            }
        }
        error = failures.isEmpty ? nil : "上传失败：\(failures.joined(separator: ", "))"
        await load(path: listing?.path)
    }

    private func download(_ entry: FileEntry) async {
        busy = true
        defer { busy = false }
        do {
            let url = try await client.downloadFileTransferFirst(pane: pane, entry: entry)
            error = nil
            shareItem = ShareItem(url: url)
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// Inline preview: image (pinch zoom), markdown rendered/source,
/// HTML in a sandboxed WKWebView, PDF via PDFKit, video via
/// AVPlayer, text via a 128 KiB Range read. Anything else offers
/// download/share.
struct FilePreviewView: View {
    let client: APIClient
    let pane: Pane
    let entry: FileEntry
    /// Pushed inside FilesView's NavigationStack (no own stack/close).
    var embedded = false

    @Environment(\.dismiss) private var dismiss
    @State private var image: UIImage?
    @State private var text: String?
    @State private var html: String?
    @State private var pdfDocument: PDFDocument?
    @State private var videoURL: URL?
    @State private var showSource = false
    @State private var truncated = false
    @State private var shareURL: URL?
    @State private var error: String?
    @State private var loading = true
    /// Route preference + route actually used (shown in toolbar).
    @State private var forceMain = false
    @State private var usedRoute: APIClient.FileRoute?
    @State private var routePref = APIClient.transferRoutePref
    @State private var candidates: [APIClient.RouteCandidate] = []

    private static let textLimit = 128 * 1024
    private var isMarkdown: Bool {
        ["md", "markdown"].contains(entry.fileExtension)
    }
    private var isHTML: Bool {
        ["html", "htm"].contains(entry.fileExtension)
    }
    private var isVideo: Bool {
        ["mp4", "mov", "m4v", "webm"].contains(entry.fileExtension)
    }

    var body: some View {
        Group {
            if embedded {
                content
            } else {
                NavigationStack { content }
            }
        }
        .task {
            candidates = await client.routeCandidates()
            await loadPreview()
        }
    }

    private var content: some View {
            Group {
                if loading {
                    ProgressView()
                } else if let image {
                    ImageViewerView(image: image)
                } else if let pdfDocument {
                    PDFKitView(document: pdfDocument)
                } else if let videoURL {
                    VideoCardView(client: client, url: videoURL, title: entry.name)
                        .padding()
                } else if let html, !showSource {
                    SandboxedHTMLView(html: html)
                } else if let text {
                    VStack(spacing: 0) {
                        if truncated {
                            Text("文件较大，仅预览前 128 KiB")
                                .font(.caption).foregroundStyle(.orange)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 6)
                                .background(.orange.opacity(0.12))
                        }
                        ScrollView {
                            if isMarkdown && !showSource {
                                MarkdownView(text: text) { path in
                                    await resolveMarkdownImage(path)
                                }
                                .padding()
                            } else {
                                Text(text)
                                    .font(.system(.footnote, design: .monospaced))
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding()
                            }
                        }
                    }
                } else {
                    VStack(spacing: 12) {
                        Image(systemName: "doc").font(.largeTitle).foregroundStyle(.secondary)
                        Text(error ?? "此类型不支持预览")
                            .font(.callout).foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                        if let shareURL {
                            ShareLink(item: shareURL) {
                                Label("分享 / 保存文件", systemImage: "square.and.arrow.up")
                            }
                        }
                    }
                    .padding()
                }
            }
            .navigationTitle(entry.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if !embedded {
                    ToolbarItem(placement: .topBarLeading) {
                        Button("关闭") { dismiss() }
                    }
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Menu {
                        Button {
                            pickRoute("auto")
                        } label: {
                            Label("自动（Tailscale 优先）",
                                  systemImage: routePref == "auto" ? "checkmark" : "wand.and.stars")
                        }
                        ForEach(candidates) { cand in
                            Button {
                                pickRoute(cand.kind == "public" ? "cf" : cand.kind)
                            } label: {
                                Label("\(cand.routeLabel) · \(cand.label)",
                                      systemImage: routePref == (cand.kind == "public" ? "cf" : cand.kind)
                                          ? "checkmark" : "network")
                            }
                        }
                        if candidates.isEmpty {
                            Text("无可用直连候选")
                        }
                    } label: {
                        Label(usedRoute?.label ?? "路线",
                              systemImage: "arrow.triangle.branch")
                            .font(.caption)
                    }
                    .accessibilityLabel("下载路线，当前\(usedRoute?.label ?? "自动")")
                    if isMarkdown || isHTML {
                        Button(showSource ? "渲染" : "源码") {
                            showSource.toggle()
                        }
                        .font(.caption)
                    }
                    if let shareURL {
                        ShareLink(item: shareURL) {
                            Image(systemName: "square.and.arrow.up")
                        }
                    } else {
                        Button {
                            Task { await downloadForShare() }
                        } label: {
                            Image(systemName: "arrow.down.circle")
                        }
                        .accessibilityLabel("下载")
                    }
                }
            }
    }

    /// Markdown relative image: resolve against the md file's
    /// directory, fetch bytes authenticated.
    private func resolveMarkdownImage(_ path: String) async -> UIImage? {
        let resolved: String
        if path.hasPrefix("/") {
            resolved = path
        } else {
            let dir = (entry.path as NSString).deletingLastPathComponent
            resolved = dir + "/" + path
        }
        if let hit = ImageDecode.cached(key: resolved) { return hit }
        guard let data = try? await client.rawFileData(pane: pane, path: resolved),
              let img = ImageDecode.downsampled(data) else {
            return nil
        }
        ImageDecode.store(img, key: resolved)
        return img
    }

    private func pickRoute(_ pref: String) {
        routePref = pref
        APIClient.transferRoutePref = pref
        forceMain = pref == "cf"
        shareURL = nil
        loading = true
        Task { await loadPreview() }
    }

    private func loadPreview() async {
        defer { loading = false }
        do {
            if entry.fileExtension == "pdf" {
                let (data, route) = try await client.rawFileDataRouted(
                    pane: pane, path: entry.path, forceMain: forceMain)
                usedRoute = route
                if let doc = PDFDocument(data: data) {
                    pdfDocument = doc
                } else {
                    error = "PDF 无法打开"
                }
                return
            }
            if isVideo {
                // Download then play locally; remote auth headers do
                // not reach AVPlayer reliably.
                let (url, route) = try await client.downloadFileRouted(
                    pane: pane, entry: entry, forceMain: forceMain)
                videoURL = url
                usedRoute = route
                return
            }
            if entry.isImage {
                let (data, route) = try await client.rawFileDataRouted(
                    pane: pane, path: entry.path, forceMain: forceMain)
                usedRoute = route
                if let img = ImageDecode.downsampled(data, maxPixel: 4096) {
                    image = img
                    return
                }
            }
            if entry.isTextLike || isHTML || entry.isImage {
                let data: Data
                let cut: Bool
                if !forceMain, (entry.size ?? 0) <= 2 * 1024 * 1024,
                   let routed = try? await client.rawFileDataRouted(
                       pane: pane, path: entry.path) {
                    data = Data(routed.0.prefix(Self.textLimit))
                    cut = routed.0.count > Self.textLimit
                    usedRoute = routed.1
                } else {
                    (data, cut) = try await client.rawFilePrefix(
                        pane: pane, path: entry.path, limit: Self.textLimit)
                    usedRoute = .main
                }
                truncated = cut
                let decoded = String(decoding: data, as: UTF8.self)
                text = decoded
                if isHTML { html = decoded }
                return
            }
            let (url, route) = try await client.downloadFileRouted(
                pane: pane, entry: entry, forceMain: forceMain)
            shareURL = url
            usedRoute = route
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func downloadForShare() async {
        do {
            let (url, route) = try await client.downloadFileRouted(
                pane: pane, entry: entry, forceMain: forceMain)
            shareURL = url
            usedRoute = route
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// Sandboxed HTML: JavaScript disabled, no base URL so relative
/// subresources and network loads do not resolve.
private struct SandboxedHTMLView: UIViewRepresentable {
    let html: String

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.defaultWebpagePreferences.allowsContentJavaScript = false
        let view = WKWebView(frame: .zero, configuration: config)
        view.loadHTMLString(html, baseURL: nil)
        return view
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}
}

private struct PDFKitView: UIViewRepresentable {
    let document: PDFDocument

    func makeUIView(context: Context) -> PDFView {
        let view = PDFView()
        view.document = document
        view.autoScales = true
        return view
    }

    func updateUIView(_ uiView: PDFView, context: Context) {
        if uiView.document !== document { uiView.document = document }
    }
}
