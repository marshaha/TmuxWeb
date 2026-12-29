import SwiftUI
import UniformTypeIdentifiers
import WebKit
import PDFKit

/// File browser for one pane (absolute paths from the pane's cwd)
/// or one Muse session (relative paths from the session root,
/// root "", parent nil there; caps.files gates the entry, and
/// there is no zip / direct transfer): navigate, preview
/// text/images, download/share, rename, delete, upload, mkdir.
/// Account-session listings carry readonly=true (the account
/// workspace over worker fs.* ops): write affordances hide and
/// only navigate/preview/download remain.
struct FilesView: View {
    let client: APIClient
    let source: FileBrowserSource
    /// Start directory (path-link dispatch); nil = pane cwd /
    /// Muse session root.
    var initialPath: String? = nil

    init(client: APIClient, pane: Pane, initialPath: String? = nil) {
        self.client = client
        self.source = .pane(pane)
        self.initialPath = initialPath
    }

    init(client: APIClient, museSessionId sid: String,
         initialPath: String? = nil) {
        self.client = client
        self.source = .museSession(sid: sid)
        self.initialPath = initialPath
    }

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
    @State private var mkdirPresented = false
    @State private var mkdirText = ""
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
                    TextField(source.isMuse ? "相对路径（空 = 根目录）" : "路径",
                              text: $pathText)
                        .font(.caption.monospaced())
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .submitLabel(.go)
                        .onSubmit { Task { await load(path: pathText) } }
                    Button("跳转") { Task { await load(path: pathText) } }
                        .font(.caption)
                        .disabled(!source.isMuse
                            && pathText.trimmingCharacters(in: .whitespaces).isEmpty)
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
        .navigationTitle(browserTitle)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if selecting && !isReadonly {
                    if !source.isMuse {
                        Button {
                            Task { await zipSelected() }
                        } label: { Image(systemName: "archivebox") }
                        .accessibilityLabel("打包 zip")
                        .disabled(selected.isEmpty || busy)
                    }
                    Button(role: .destructive) {
                        batchDeleteConfirm = true
                    } label: { Image(systemName: "trash") }
                    .accessibilityLabel("批量删除")
                    .disabled(selected.isEmpty || busy)
                    Button("完成") {
                        selecting = false
                        selected = []
                    }
                } else if !isReadonly {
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
                    if !isReadonly {
                        Button {
                            importing = true
                        } label: {
                            Label("上传文件到当前目录", systemImage: "square.and.arrow.up")
                        }
                        .disabled(listing == nil || busy)
                    }
                    if source.isMuse && !isReadonly {
                        Button {
                            mkdirText = ""
                            mkdirPresented = true
                        } label: {
                            Label("新建文件夹", systemImage: "folder.badge.plus")
                        }
                        .disabled(listing == nil || busy)
                    }
                    Button {
                        Task { await load(path: listing?.path) }
                    } label: {
                        Label("刷新", systemImage: "arrow.clockwise")
                    }
                    if !source.isMuse {
                        Divider()
                        Toggle("直连传输", isOn: $transferEnabled)
                        Text("下载/打包/上传优先走局域网或 Tailscale 直连源站，失败自动回落。")
                            .font(.caption)
                    }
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
            FilePreviewView(client: client, source: source, entry: entry, embedded: true)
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
                Task { await perform { try await client.renameFile(source: source, path: entry.path, name: newName) } }
            }
        } message: { entry in
            Text(entry.name)
        }
        .alert("新建文件夹", isPresented: $mkdirPresented) {
            TextField("文件夹名", text: $mkdirText)
            Button("取消", role: .cancel) {}
            Button("创建") {
                let name = mkdirText.trimmingCharacters(in: .whitespaces)
                guard case .museSession(let sid) = source,
                      !name.isEmpty, !name.contains("/") else {
                    if !name.isEmpty { error = "文件夹名不能含 /" }
                    return
                }
                let dir = listing?.path ?? ""
                let path = dir.isEmpty ? name : dir + "/" + name
                Task { await perform { try await client.museMkdir(sid: sid, path: path) } }
            }
        } message: {
            Text("当前目录：\(currentDirLabel)")
        }
        .confirmationDialog("删除 \(deleteEntry?.name ?? "")？",
                            isPresented: deletePresented, titleVisibility: .visible,
                            presenting: deleteEntry) { entry in
            if entry.isDirectory {
                Button("递归删除整个目录", role: .destructive) {
                    deleteEntry = nil
                    Task { await perform { try await client.deleteFiles(source: source, paths: [entry.path], recursive: true) } }
                }
                Button("删除（仅空目录）", role: .destructive) {
                    deleteEntry = nil
                    Task { await perform { try await client.deleteFiles(source: source, paths: [entry.path], recursive: false) } }
                }
            } else {
                Button("删除", role: .destructive) {
                    deleteEntry = nil
                    Task { await perform { try await client.deleteFiles(source: source, paths: [entry.path], recursive: false) } }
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
                        try await client.deleteFiles(source: source, paths: paths, recursive: true)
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
                guard !urls.isEmpty, let listing else { return }
                Task { await uploadMany(urls, directory: listing.path) }
            case .failure(let err):
                error = err.localizedDescription
            }
        }
    }

    private var isReadonly: Bool { listing?.readonly == true }

    private var currentDirLabel: String {
        guard let path = listing?.path, !path.isEmpty else { return "根目录" }
        return path
    }

    private var browserTitle: String {
        guard let listing else { return source.isMuse ? "会话文件" : "文件" }
        if listing.path.isEmpty { return "会话文件" }
        return (listing.path as NSString).lastPathComponent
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
            if !isReadonly {
                Button(role: .destructive) {
                    deleteEntry = entry
                } label: { Label("删除", systemImage: "trash") }
                Button {
                    renameText = entry.name
                    renameEntry = entry
                } label: { Label("改名", systemImage: "pencil") }
                .tint(.orange)
            }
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
        // Muse paths are relative; tolerate a typed leading slash.
        let target = source.isMuse
            ? path.map { String($0.drop(while: { $0 == "/" })) } : path
        do {
            listing = try await client.listFiles(source: source, path: target, hidden: showHidden)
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
            await load(path: listing?.path)  // load owns `error`
        } catch {
            // Partial failures (muse batch delete) still changed
            // the directory: reload, then keep the error visible.
            let message = error.localizedDescription
            await load(path: listing?.path)
            self.error = message
        }
    }

    private func zipSelected() async {
        guard case .pane(let pane) = source, let base = listing?.path else { return }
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
                _ = try await client.uploadFile(source: source, fileURL: url, directory: directory)
            } catch {
                failures.append("\(url.lastPathComponent)：\(error.localizedDescription)")
            }
        }
        error = failures.isEmpty ? nil : "上传失败：\(failures.joined(separator: "；"))"
        await load(path: listing?.path)
    }

    private func download(_ entry: FileEntry) async {
        busy = true
        defer { busy = false }
        do {
            let url = try await client.downloadFile(source: source, entry: entry)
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
    let source: FileBrowserSource
    let entry: FileEntry
    /// Pushed inside FilesView's NavigationStack (no own stack/close).
    var embedded = false
    /// Chat-attachment bytes have no file-browser source (history
    /// attachment id / pane upload name); callers inject loaders
    /// and reuse this same preview + download rendering instead
    /// of a share-only chip.
    var dataLoader: (() async throws -> Data)?
    var downloadLoader: (() async throws -> URL)?

    init(client: APIClient, pane: Pane, entry: FileEntry,
         embedded: Bool = false) {
        self.client = client
        self.source = .pane(pane)
        self.entry = entry
        self.embedded = embedded
    }

    init(client: APIClient, source: FileBrowserSource, entry: FileEntry,
         embedded: Bool = false) {
        self.client = client
        self.source = source
        self.entry = entry
        self.embedded = embedded
    }

    init(client: APIClient, entry: FileEntry,
         dataLoader: @escaping () async throws -> Data,
         downloadLoader: @escaping () async throws -> URL) {
        self.client = client
        // Placeholder source; loaders above take precedence in
        // every fetch below and hide the route menu.
        self.source = .museSession(sid: "")
        self.entry = entry
        self.dataLoader = dataLoader
        self.downloadLoader = downloadLoader
    }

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
            if !source.isMuse {
                candidates = await client.routeCandidates()
            }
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
                    if !source.isMuse {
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
                    }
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
        // Loader-backed attachments have no sibling files to resolve.
        if dataLoader != nil { return nil }
        let resolved: String
        if path.hasPrefix("/") && !source.isMuse {
            resolved = path
        } else {
            let dir = (entry.path as NSString).deletingLastPathComponent
            let rel = String(path.drop(while: { $0 == "/" }))
            resolved = dir.isEmpty ? rel : dir + "/" + rel
        }
        if let hit = ImageDecode.cached(key: resolved) { return hit }
        guard let data = try? await client.rawFileData(source: source, path: resolved),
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

    /// Raw preview bytes: pane keeps direct-route preference,
    /// Muse reads .../files/raw on the main route.
    private func previewRawData() async throws -> Data {
        if let dataLoader {
            usedRoute = .main
            return try await dataLoader()
        }
        switch source {
        case .pane(let pane):
            let (data, route) = try await client.rawFileDataRouted(
                pane: pane, path: entry.path, forceMain: forceMain)
            usedRoute = route
            return data
        case .museSession(let sid):
            usedRoute = .main
            return try await client.museRawFileData(sid: sid, path: entry.path)
        }
    }

    private func previewDownloadURL() async throws -> URL {
        if let downloadLoader {
            usedRoute = .main
            return try await downloadLoader()
        }
        switch source {
        case .pane(let pane):
            let (url, route) = try await client.downloadFileRouted(
                pane: pane, entry: entry, forceMain: forceMain)
            usedRoute = route
            return url
        case .museSession(let sid):
            usedRoute = .main
            return try await client.museDownloadFile(sid: sid, entry: entry)
        }
    }

    private func loadPreview() async {
        defer { loading = false }
        do {
            if entry.fileExtension == "pdf" {
                let data = try await previewRawData()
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
                videoURL = try await previewDownloadURL()
                return
            }
            if entry.isImage {
                let data = try await previewRawData()
                if let img = ImageDecode.downsampled(data, maxPixel: 4096) {
                    image = img
                    return
                }
            }
            if entry.isTextLike || isHTML || entry.isImage {
                let data: Data
                let cut: Bool
                if let dataLoader {
                    let full = try await dataLoader()
                    data = Data(full.prefix(Self.textLimit))
                    cut = full.count > Self.textLimit
                    usedRoute = .main
                } else if case .pane(let pane) = source, !forceMain,
                   (entry.size ?? 0) <= 2 * 1024 * 1024,
                   let routed = try? await client.rawFileDataRouted(
                       pane: pane, path: entry.path) {
                    data = Data(routed.0.prefix(Self.textLimit))
                    cut = routed.0.count > Self.textLimit
                    usedRoute = routed.1
                } else {
                    (data, cut) = try await client.rawFilePrefix(
                        source: source, path: entry.path, limit: Self.textLimit)
                    usedRoute = .main
                }
                truncated = cut
                let decoded = String(decoding: data, as: UTF8.self)
                text = decoded
                if isHTML { html = decoded }
                return
            }
            shareURL = try await previewDownloadURL()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func downloadForShare() async {
        do {
            shareURL = try await previewDownloadURL()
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
