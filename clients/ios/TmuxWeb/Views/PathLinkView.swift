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
    static func candidates(in text: String) -> [String] {
        let pattern = #"(?:~|/[\w.\-]+)(?:/[\w.\-~]+)+|(?:[\w.\-]+/)+[\w.\-]+\.[A-Za-z0-9]{1,10}"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return [] }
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
    @State private var expanded = false

    var body: some View {
        let paths = PathDetector.candidates(in: text)
        if !paths.isEmpty {
            DisclosureGroup(isExpanded: $expanded) {
                ForEach(paths, id: \.self) { path in
                    Button {
                        Task { @MainActor in var d = dispatch; await d.open(client: client, pane: pane, path: path); dispatch = d }
                    } label: {
                        Label(path, systemImage: "doc")
                            .font(.caption.monospaced())
                            .lineLimit(1)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.plain)
                    .padding(.vertical, 2)
                }
            } label: {
                Label("相关文件 (\(paths.count))", systemImage: "paperclip")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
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
        do {
            let stat = try await client.fileStat(pane: pane, path: path)
            guard stat.exists, let resolved = stat.path else {
                error = "路径不存在：\(path)"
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
        content
            .sheet(item: directoryBinding) { item in
                FilesView(client: client, pane: pane, initialPath: item.path)
            }
            .sheet(item: $dispatch.fileEntry) { entry in
                FilePreviewView(client: client, pane: pane, entry: entry)
            }
            .alert("无法打开", isPresented: errorPresented) {
                Button("好", role: .cancel) { dispatch.error = nil }
            } message: {
                Text(dispatch.error ?? "")
            }
    }

    private struct DirectoryItem: Identifiable {
        let path: String
        var id: String { path }
    }

    private var directoryBinding: Binding<DirectoryItem?> {
        Binding(
            get: { dispatch.directoryPath.map(DirectoryItem.init) },
            set: { dispatch.directoryPath = $0?.path })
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
