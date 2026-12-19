import SwiftUI

/// Git panel for one pane: status/changes, per-file diff, checkpoint,
/// restore, commit (+push/PR), worktree. Mirrors web diff-review basics.
struct GitView: View {
    let client: APIClient
    let pane: Pane

    @State private var status: GitStatus?
    @State private var branchInfo: GitBranchInfo?
    @State private var loading = false
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?
    @State private var diffPath: String?
    @State private var showDiffAll = false
    @State private var selectedPaths: Set<String> = []
    @State private var commitMessage = ""
    @State private var pushAfterCommit = false
    @State private var openPR = false
    @State private var checkpointLabel = ""
    @State private var showCheckpoint = false
    @State private var restoreTarget: GitCheckpoint?
    @State private var worktreeName = ""
    @State private var worktreeBranch = ""
    @State private var showWorktree = false

    var body: some View {
        List {
            if let error {
                Section { Text(error).foregroundStyle(.red) }
            }
            if let notice {
                Section { Text(notice).font(.callout) }
            }
            if let status {
                if status.repo {
                    repoSections(status)
                } else {
                    Section {
                        Label("当前目录不是 git 仓库", systemImage: "folder.badge.questionmark")
                            .foregroundStyle(.secondary)
                        if let path = pane.path {
                            Text(path).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            } else if loading {
                HStack { Spacer(); ProgressView(); Spacer() }
            }
        }
        .navigationTitle("Git")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    Task { await load() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .disabled(loading || busy)
            }
        }
        .refreshable { await load() }
        .task { await load() }
        .sheet(isPresented: $showDiffAll) {
            NavigationStack {
                GitDiffView(client: client, pane: pane, path: nil)
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { showDiffAll = false }
                        }
                    }
            }
        }
        .sheet(item: diffPathBinding) { item in
            NavigationStack {
                GitDiffView(client: client, pane: pane, path: item.path)
                    .toolbar {
                        ToolbarItem(placement: .topBarLeading) {
                            Button("关闭") { diffPath = nil }
                        }
                    }
            }
        }
        .alert("新建 checkpoint", isPresented: $showCheckpoint) {
            TextField("标签（可空）", text: $checkpointLabel)
            Button("取消", role: .cancel) {}
            Button("创建") { Task { await createCheckpoint() } }
        } message: {
            Text("把当前工作区状态存为一个可恢复的 checkpoint。")
        }
        .alert("新建 worktree", isPresented: $showWorktree) {
            TextField("名称", text: $worktreeName)
            TextField("分支（可空）", text: $worktreeBranch)
            Button("取消", role: .cancel) {}
            Button("创建") { Task { await createWorktree() } }
                .disabled(worktreeName.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .confirmationDialog(
            "恢复到 checkpoint？",
            isPresented: Binding(
                get: { restoreTarget != nil },
                set: { if !$0 { restoreTarget = nil } }),
            titleVisibility: .visible
        ) {
            Button("恢复", role: .destructive) {
                if let target = restoreTarget {
                    Task { await restore(target) }
                }
                restoreTarget = nil
            }
            Button("取消", role: .cancel) { restoreTarget = nil }
        } message: {
            Text("工作区将恢复到 \(restoreTarget?.ref ?? "")，未提交改动可能丢失。")
        }
    }

    private struct DiffItem: Identifiable {
        let path: String
        var id: String { path }
    }

    private var diffPathBinding: Binding<DiffItem?> {
        Binding(
            get: { diffPath.map(DiffItem.init(path:)) },
            set: { diffPath = $0?.path })
    }

    @ViewBuilder
    private func repoSections(_ status: GitStatus) -> some View {
        Section("仓库") {
            LabeledContent("分支", value: status.branch ?? branchInfo?.branch ?? "—")
            if let upstream = branchInfo?.upstream, !upstream.isEmpty {
                LabeledContent("上游", value: upstream)
            }
            if let ahead = branchInfo?.ahead, let behind = branchInfo?.behind,
               ahead > 0 || behind > 0 {
                LabeledContent("同步", value: "领先 \(ahead) · 落后 \(behind)")
            }
            if let root = status.root {
                LabeledContent("根目录") {
                    Text(root).font(.caption).lineLimit(2)
                }
            }
            LabeledContent("状态", value: (status.clean ?? status.changes.isEmpty)
                ? "干净" : "\(status.changes.count) 处改动")
            Button {
                showDiffAll = true
            } label: {
                Label("查看全部 diff", systemImage: "doc.text.magnifyingglass")
            }
            .disabled(status.changes.isEmpty)
        }

        if !status.changes.isEmpty {
            Section {
                ForEach(status.changes) { change in
                    HStack(spacing: 10) {
                        Button {
                            toggle(change.path)
                        } label: {
                            Image(systemName: selectedPaths.contains(change.path)
                                  ? "checkmark.circle.fill" : "circle")
                                .foregroundStyle(selectedPaths.contains(change.path)
                                                 ? Color.accentColor : Color.secondary)
                        }
                        .buttonStyle(.plain)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(change.path).font(.callout).lineLimit(2)
                            HStack(spacing: 6) {
                                if let code = change.code, !code.isEmpty {
                                    Text(code).font(.caption.monospaced())
                                }
                                if change.isStaged {
                                    Text("已暂存").font(.caption2).foregroundStyle(.green)
                                }
                                if change.isUntracked {
                                    Text("未跟踪").font(.caption2).foregroundStyle(.orange)
                                }
                            }
                            .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("diff") { diffPath = change.path }
                            .font(.caption)
                            .buttonStyle(.borderless)
                    }
                }
            } header: {
                HStack {
                    Text("改动（勾选要提交的文件）")
                    Spacer()
                    Button(selectedPaths.count == status.changes.count ? "全不选" : "全选") {
                        if selectedPaths.count == status.changes.count {
                            selectedPaths = []
                        } else {
                            selectedPaths = Set(status.changes.map(\.path))
                        }
                    }
                    .font(.caption)
                }
            }

            Section("提交") {
                TextField("提交信息", text: $commitMessage, axis: .vertical)
                    .lineLimit(2...4)
                Toggle("提交后 push", isOn: $pushAfterCommit)
                Toggle("开 PR", isOn: $openPR)
                    .disabled(!pushAfterCommit)
                Button(busy ? "提交中…" : "提交 \(selectedPaths.count) 个文件") {
                    Task { await commit() }
                }
                .disabled(busy || selectedPaths.isEmpty
                          || commitMessage.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }

        Section("Checkpoint") {
            Button {
                checkpointLabel = ""
                showCheckpoint = true
            } label: {
                Label("新建 checkpoint", systemImage: "bookmark")
            }
            .disabled(busy)
            ForEach(status.checkpoints) { checkpoint in
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(checkpoint.ref).font(.callout).lineLimit(1)
                        HStack(spacing: 6) {
                            if let sha = checkpoint.sha {
                                Text(String(sha.prefix(8))).font(.caption.monospaced())
                            }
                            if let at = checkpoint.at {
                                Text(at).font(.caption)
                            }
                        }
                        .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("恢复", role: .destructive) { restoreTarget = checkpoint }
                        .font(.caption)
                        .buttonStyle(.borderless)
                        .disabled(busy)
                }
            }
            if status.checkpoints.isEmpty {
                Text("暂无 checkpoint").font(.caption).foregroundStyle(.secondary)
            }
        }

        Section("Worktree") {
            ForEach(status.worktrees) { worktree in
                VStack(alignment: .leading, spacing: 2) {
                    Text(worktree.path).font(.callout).lineLimit(2)
                    if let branch = worktree.branch {
                        Text(branch).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            Button {
                worktreeName = ""
                worktreeBranch = ""
                showWorktree = true
            } label: {
                Label("新建 worktree", systemImage: "plus")
            }
            .disabled(busy)
        }
    }

    private func toggle(_ path: String) {
        if selectedPaths.contains(path) {
            selectedPaths.remove(path)
        } else {
            selectedPaths.insert(path)
        }
    }

    private func load() async {
        loading = true
        defer { loading = false }
        do {
            let fresh = try await client.gitStatus(pane: pane)
            status = fresh
            error = nil
            if commitMessage.isEmpty, let suggested = fresh.suggestedMessage {
                commitMessage = suggested
            }
            selectedPaths.formIntersection(Set(fresh.changes.map(\.path)))
            if fresh.repo {
                branchInfo = try? await client.gitBranch(pane: pane)
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func createCheckpoint() async {
        busy = true
        defer { busy = false }
        do {
            let result = try await client.gitCheckpoint(
                pane: pane, label: checkpointLabel.trimmingCharacters(in: .whitespaces))
            notice = (result.created ?? false)
                ? "checkpoint 已创建\(result.ref.map { "：\($0)" } ?? "")"
                : (result.detail ?? "checkpoint 未创建")
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func restore(_ checkpoint: GitCheckpoint) async {
        busy = true
        defer { busy = false }
        do {
            let result = try await client.gitRestore(pane: pane, ref: checkpoint.ref)
            var text = (result.matches ?? false) ? "已恢复，工作区与 checkpoint 一致" : "已恢复"
            if !result.remaining.isEmpty {
                text += "；仍有 \(result.remaining.count) 处改动"
            }
            if !result.untracked.isEmpty {
                text += "；未跟踪 \(result.untracked.count) 个"
            }
            notice = text
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func commit() async {
        busy = true
        defer { busy = false }
        do {
            let result = try await client.gitCommit(
                pane: pane,
                message: commitMessage.trimmingCharacters(in: .whitespacesAndNewlines),
                paths: Array(selectedPaths).sorted(),
                push: pushAfterCommit,
                pr: pushAfterCommit && openPR)
            var parts: [String] = []
            if result.committed ?? false {
                parts.append("已提交\(result.sha.map { " \(String($0.prefix(8)))" } ?? "")")
            }
            if result.pushed ?? false { parts.append("已 push") }
            if result.prOpened ?? false { parts.append("PR 已开") }
            if let url = result.prURL, !url.isEmpty { parts.append(url) }
            if result.needsGh ?? false { parts.append("需要 gh 才能开 PR") }
            if let detail = result.detail, !detail.isEmpty { parts.append(detail) }
            notice = parts.isEmpty ? "提交无结果" : parts.joined(separator: "；")
            if result.committed ?? false {
                commitMessage = ""
                selectedPaths = []
            }
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func createWorktree() async {
        busy = true
        defer { busy = false }
        do {
            let result = try await client.gitWorktree(
                pane: pane,
                name: worktreeName.trimmingCharacters(in: .whitespaces),
                branch: worktreeBranch.trimmingCharacters(in: .whitespaces))
            notice = "worktree 已创建\(result.path.map { "：\($0)" } ?? "")"
            await load()
        } catch {
            self.error = error.localizedDescription
        }
    }
}

/// Unified-diff viewer: per-line coloring, monospaced, horizontal scroll.
struct GitDiffView: View {
    let client: APIClient
    let pane: Pane
    let path: String?

    @State private var diff: GitDiff?
    @State private var error: String?

    var body: some View {
        Group {
            if let diff {
                ScrollView([.vertical, .horizontal]) {
                    VStack(alignment: .leading, spacing: 0) {
                        if let stat = diff.stat, !stat.isEmpty {
                            Text(stat)
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                                .padding(.bottom, 8)
                        }
                        if diff.truncated ?? false {
                            Text("diff 过大，已截断")
                                .font(.caption).foregroundStyle(.orange)
                                .padding(.bottom, 8)
                        }
                        if diff.patch.isEmpty {
                            Text("无 diff").foregroundStyle(.secondary)
                        }
                        ForEach(Array(diff.patch.components(separatedBy: "\n").enumerated()),
                                id: \.offset) { _, line in
                            Text(line.isEmpty ? " " : line)
                                .font(.caption.monospaced())
                                .foregroundStyle(color(for: line))
                                .background(background(for: line))
                                .fixedSize(horizontal: true, vertical: false)
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else if let error {
                ContentUnavailableView("加载失败", systemImage: "exclamationmark.triangle",
                                       description: Text(error))
            } else {
                ProgressView()
            }
        }
        .navigationTitle(path.map { ($0 as NSString).lastPathComponent } ?? "全部 diff")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            do {
                diff = try await client.gitDiff(pane: pane, path: path)
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func color(for line: String) -> Color {
        if line.hasPrefix("@@") { return .blue }
        if line.hasPrefix("+++") || line.hasPrefix("---") { return .secondary }
        if line.hasPrefix("+") { return .green }
        if line.hasPrefix("-") { return .red }
        if line.hasPrefix("diff ") || line.hasPrefix("index ") { return .secondary }
        return .primary
    }

    private func background(for line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") {
            return Color.green.opacity(0.08)
        }
        if line.hasPrefix("-") && !line.hasPrefix("---") {
            return Color.red.opacity(0.08)
        }
        return .clear
    }
}
