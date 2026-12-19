import SwiftUI
import UniformTypeIdentifiers

/// File browser for one pane: navigate from the pane's cwd, preview
/// text/images, download/share, rename, delete, upload.
struct FilesView: View {
    let client: APIClient
    let pane: Pane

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

    private struct ShareItem: Identifiable {
        let url: URL
        var id: String { url.path }
    }

    var body: some View {
        List {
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
                    Text("空目录").foregroundStyle(.secondary)
                }
            } else if loading {
                HStack { Spacer(); ProgressView(); Spacer() }
            }
        }
        .navigationTitle(listing.map { ($0.path as NSString).lastPathComponent } ?? "文件")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button {
                    showHidden.toggle()
                    Task { await load(path: listing?.path) }
                } label: {
                    Image(systemName: showHidden ? "eye" : "eye.slash")
                }
                .accessibilityLabel(showHidden ? "隐藏隐藏文件" : "显示隐藏文件")
                Button {
                    importing = true
                } label: {
                    Image(systemName: "square.and.arrow.up")
                }
                .accessibilityLabel("上传文件到当前目录")
                .disabled(listing == nil || busy)
                Button {
                    Task { await load(path: listing?.path) }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .accessibilityLabel("刷新")
            }
        }
        .overlay(alignment: .bottom) {
            if let error {
                Text(error)
                    .font(.caption).foregroundStyle(.white)
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(.red.opacity(0.85), in: Capsule())
                    .padding(.bottom, 12)
            } else if busy {
                ProgressView().padding(.bottom, 12)
            }
        }
        .task { await load(path: nil) }
        .refreshable { await load(path: listing?.path) }
        .sheet(item: $previewEntry) { entry in
            FilePreviewView(client: client, pane: pane, entry: entry)
        }
        .sheet(item: $shareItem) { item in
            VStack(spacing: 16) {
                Text(item.url.lastPathComponent).font(.headline)
                ShareLink(item: item.url) {
                    Label("分享 / 保存文件", systemImage: "square.and.arrow.up")
                }
            }
            .padding()
            .presentationDetents([.height(180)])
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
        .fileImporter(isPresented: $importing, allowedContentTypes: [.item],
                      allowsMultipleSelection: false) { result in
            switch result {
            case .success(let urls):
                guard let url = urls.first, let dir = listing?.path else { return }
                Task {
                    await perform {
                        _ = try await client.uploadFile(pane: pane, fileURL: url, directory: dir)
                    }
                }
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
            if entry.isDirectory {
                Task { await load(path: entry.path) }
            } else if entry.isImage || entry.isTextLike {
                previewEntry = entry
            } else {
                Task { await download(entry) }
            }
        } label: {
            HStack(spacing: 10) {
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
        if entry.isImage { return "photo" }
        if entry.fileExtension == "md" || entry.fileExtension == "markdown" { return "doc.richtext" }
        if entry.isTextLike { return "doc.text" }
        if ["zip", "tar", "gz", "xz", "7z", "rar"].contains(entry.fileExtension) { return "archivebox" }
        if entry.fileExtension == "pdf" { return "doc.fill" }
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

    private func download(_ entry: FileEntry) async {
        busy = true
        defer { busy = false }
        do {
            let url = try await client.downloadFile(pane: pane, entry: entry)
            error = nil
            shareItem = ShareItem(url: url)
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// Inline preview: image via authenticated download, text truncated
/// at 128 KiB with a notice, anything else offers download/share.
struct FilePreviewView: View {
    let client: APIClient
    let pane: Pane
    let entry: FileEntry

    @Environment(\.dismiss) private var dismiss
    @State private var image: UIImage?
    @State private var text: String?
    @State private var truncated = false
    @State private var shareURL: URL?
    @State private var error: String?
    @State private var loading = true

    private static let textLimit = 128 * 1024

    var body: some View {
        NavigationStack {
            Group {
                if loading {
                    ProgressView()
                } else if let image {
                    ScrollView([.vertical, .horizontal]) {
                        Image(uiImage: image)
                            .resizable()
                            .scaledToFit()
                    }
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
                            Text(text)
                                .font(.system(.footnote, design: .monospaced))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding()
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
                ToolbarItem(placement: .topBarLeading) {
                    Button("关闭") { dismiss() }
                }
                ToolbarItem(placement: .topBarTrailing) {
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
        .task { await loadPreview() }
    }

    private func loadPreview() async {
        defer { loading = false }
        do {
            let data = try await client.rawFileData(pane: pane, path: entry.path)
            if entry.isImage, let img = UIImage(data: data) {
                image = img
                return
            }
            if entry.isTextLike || entry.isImage {
                truncated = data.count > Self.textLimit
                let slice: Data = truncated ? Data(data.prefix(Self.textLimit)) : data
                // Lossy UTF-8: a cut multi-byte sequence at the limit
                // must not blank the whole preview.
                text = String(decoding: slice, as: UTF8.self)
                return
            }
            shareURL = try await client.downloadFile(pane: pane, entry: entry)
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func downloadForShare() async {
        do {
            shareURL = try await client.downloadFile(pane: pane, entry: entry)
        } catch {
            self.error = error.localizedDescription
        }
    }
}
