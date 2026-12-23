import SwiftUI

extension FileEntry {
    /// Memberwise-style init for stat dispatch (the Decodable init
    /// suppresses the synthesized one).
    init(name: String, path: String, type: String, size: Int64? = nil) {
        self.name = name
        self.path = path
        self.type = type
        self.size = size
        self.mtime = nil
        self.mode = nil
    }
}

/// Path detection shared by PathLinkText and RelatedFilesView.
/// Matches absolute paths, ~/ paths and relative paths with at
/// least one slash; trailing sentence punctuation is trimmed.
enum PathDetector {
    // Compiled once + result cache: this ran per message row
    // per Chat body render (every composer keystroke).
    private static let regex = try? NSRegularExpression(
        pattern: #"(?:~|/[\w.\-]+)(?:/[\w.\-~]+)+|(?:[\w.\-]+/)+[\w.\-]+\.[A-Za-z0-9]{1,10}"#)
    private static var cache: [String: [String]] = [:]
    private static let cacheLock = NSLock()

    static func candidates(in text: String) -> [String] {
        let key = "\(text.hashValue)-\(text.count)"
        cacheLock.lock()
        let hit = cache[key]
        cacheLock.unlock()
        if let hit { return hit }
        let result = scan(text)
        cacheLock.lock()
        if cache.count > 300 { cache.removeAll() }
        cache[key] = result
        cacheLock.unlock()
        return result
    }

    private static func scan(_ text: String) -> [String] {
        guard let regex else { return [] }
        let ns = text as NSString
        var seen = Set<String>()
        var out: [String] = []
        for match in regex.matches(in: text, range: NSRange(location: 0, length: ns.length)) {
            var candidate = ns.substring(with: match.range)
            while let last = candidate.last, ".,;:!?，。、；：".contains(last) {
                candidate.removeLast()
            }
            // Skip bare version-ish or date-ish fragments.
            guard candidate.contains("/"), candidate.count >= 3 else { continue }
            if seen.insert(candidate).inserted { out.append(candidate) }
        }
        return out
    }
}

/// Text with tappable file paths. Tapping stats the path on the
/// server (relative paths resolve against pane cwd server-side)
/// and dispatches: directory → FilesView at that path, file →
/// FilePreviewView, missing → error alert.
struct PathLinkText: View {
    let client: APIClient
    let pane: Pane
    let text: String

    @State private var dispatch = PathDispatch()

    var body: some View {
        Text(attributed)
            .environment(\.openURL, OpenURLAction { url in
                guard url.scheme == "twpath",
                      let raw = url.absoluteString
                        .dropFirst("twpath://".count)
                        .removingPercentEncoding else { return .systemAction }
                Task { @MainActor in var d = dispatch; await d.open(client: client, pane: pane, path: String(raw)); dispatch = d }
                return .handled
            })
            .pathDispatchSheets(client: client, pane: pane, dispatch: $dispatch)
    }

    private var attributed: AttributedString {
        var result = AttributedString(text)
        for candidate in PathDetector.candidates(in: text) {
            var searchFrom = result.startIndex
            while let range = result[searchFrom...].range(of: candidate) {
                let encoded = candidate.addingPercentEncoding(
                    withAllowedCharacters: .alphanumerics.union(CharacterSet(charactersIn: "-._~/%")))
                    ?? candidate
                if let url = URL(string: "twpath://" + encoded) {
                    result[range].link = url
                    result[range].foregroundColor = .accentColor
                    result[range].underlineStyle = .single
                }
                searchFrom = range.upperBound
            }
        }
        return result
    }
}

/// Collapsible "相关文件" section listing local paths mentioned in
/// a message; tapping one dispatches like PathLinkText. Renders
/// nothing when the text mentions no paths.
struct RelatedFilesView: View {
    let client: APIClient
    let pane: Pane
    let text: String

    @State private var dispatch = PathDispatch()

    var body: some View {
        let paths = PathDetector.candidates(in: text)
        if !paths.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(paths.prefix(6), id: \.self) { path in
                    Button {
                        Task { @MainActor in var d = dispatch; await d.open(client: client, pane: pane, path: path); dispatch = d }
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "doc")
                                .font(.caption)
                            Text((path as NSString).lastPathComponent)
                                .font(.caption.weight(.medium))
                                .lineLimit(1)
                            Text(path)
                                .font(.caption2.monospaced())
                                .foregroundStyle(.tertiary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Spacer(minLength: 0)
                            Image(systemName: "eye")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 7)
                        .background(.quaternary.opacity(0.5),
                                    in: RoundedRectangle(cornerRadius: 10))
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
                if paths.count > 6 {
                    Text("另有 \(paths.count - 6) 个路径，见 … 菜单「文件」")
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                }
            }
            .padding(.top, 2)
            .pathDispatchSheets(client: client, pane: pane, dispatch: $dispatch)
        }
    }
}

// MARK: - Dispatch plumbing

struct PathDispatch {
    var directoryPath: String?
    var fileEntry: FileEntry?
    var error: String?
    var busy = false

    mutating func open(client: APIClient, pane: Pane, path: String) async {
        busy = true
        defer { busy = false }
        // Align with Web path-links.js: relative paths join the pane
        // cwd before stat; ~/ and absolute go as typed (server
        // expands ~ against the pane host's home). If the joined
        // probe misses, retry the raw relative form so the server
        // can probe its other bases (parent/home/suffix search).
        var attempts = [path]
        if !path.hasPrefix("/"), !path.hasPrefix("~/"), path != "~",
           let cwd = pane.path, !cwd.isEmpty {
            attempts = [cwd.hasSuffix("/") ? cwd + path : cwd + "/" + path, path]
        }
        do {
            var stat: FileStat?
            var tried: [String] = []
            for attempt in attempts {
                let result = try await client.fileStat(pane: pane, path: attempt)
                tried.append(result.path ?? attempt)
                stat = result
                if result.exists { break }
            }
            guard let stat, stat.exists, let resolved = stat.path else {
                error = "路径不存在：\(path)\n已尝试：\(tried.joined(separator: "、"))"
                return
            }
            if stat.isDirectory {
                directoryPath = resolved
            } else {
                fileEntry = FileEntry(
                    name: stat.name ?? (resolved as NSString).lastPathComponent,
                    path: resolved, type: "file", size: stat.size)
            }
        } catch {
            self.error = error.localizedDescription
        }
    }
}

private struct PathDispatchSheets: ViewModifier {
    let client: APIClient
    let pane: Pane
    @Binding var dispatch: PathDispatch

    func body(content: Content) -> some View {
        // Single sheet: two .sheet modifiers on one view conflict
        // in SwiftUI and one of them silently never presents.
        // FilesView needs a NavigationStack or its toolbar
        // (upload/select/menu) and preview push do not exist.
        content
            .sheet(item: sheetBinding) { item in
                switch item {
                case .directory(let path):
                    NavigationStack {
                        FilesView(client: client, pane: pane, initialPath: path)
                            .toolbar {
                                ToolbarItem(placement: .topBarLeading) {
                                    Button("关闭") { dispatch.directoryPath = nil }
                                }
                            }
                    }
                case .file(let entry):
                    FilePreviewView(client: client, pane: pane, entry: entry)
                }
            }
            .alert("无法打开", isPresented: errorPresented) {
                Button("好", role: .cancel) { dispatch.error = nil }
            } message: {
                Text(dispatch.error ?? "")
            }
    }

    private enum SheetItem: Identifiable {
        case directory(String)
        case file(FileEntry)
        var id: String {
            switch self {
            case .directory(let path): return "dir:" + path
            case .file(let entry): return "file:" + entry.path
            }
        }
    }

    private var sheetBinding: Binding<SheetItem?> {
        Binding(
            get: {
                if let path = dispatch.directoryPath { return .directory(path) }
                if let entry = dispatch.fileEntry { return .file(entry) }
                return nil
            },
            set: { item in
                if item == nil {
                    dispatch.directoryPath = nil
                    dispatch.fileEntry = nil
                }
            })
    }

    private var errorPresented: Binding<Bool> {
        Binding(get: { dispatch.error != nil },
                set: { if !$0 { dispatch.error = nil } })
    }
}

extension View {
    fileprivate func pathDispatchSheets(client: APIClient, pane: Pane,
                                        dispatch: Binding<PathDispatch>) -> some View {
        modifier(PathDispatchSheets(client: client, pane: pane, dispatch: dispatch))
    }
}
