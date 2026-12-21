import SwiftUI

/// Panes grouped by project; long-press a pane to add/remove projects.
struct ProjectsView: View {
    let api: APIClient
    let panes: [Pane]
    let onOpenPane: (String) -> Void
    @State private var projects = PaneProjects()
    @State private var error: String?
    @State private var newProject = ""
    @State private var showNewProject = false
    @State private var editingProject: String?

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            ForEach(projects.names, id: \.self) { name in
                Section {
                    let members = panes.filter { projects.projects(of: $0.id).contains(name) }
                    if members.isEmpty {
                        Text("暂无窗格").foregroundStyle(.secondary)
                    }
                    ForEach(members) { pane in
                        paneRow(pane)
                    }
                } header: {
                    HStack {
                        Text(name)
                        Spacer()
                        Button {
                            editingProject = name
                        } label: {
                            Label("管理成员", systemImage: "person.2")
                                .font(.caption)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("管理 \(name) 的成员")
                    }
                    .contextMenu {
                        Button {
                            editingProject = name
                        } label: {
                            Label("管理成员 / 改名 / 删除", systemImage: "person.2")
                        }
                    }
                }
            }
            Section("未分组") {
                let ungrouped = panes.filter { projects.projects(of: $0.id).isEmpty }
                if ungrouped.isEmpty {
                    Text("全部窗格都已分组").foregroundStyle(.secondary)
                }
                ForEach(ungrouped) { pane in
                    paneRow(pane)
                }
            }
        }
        .navigationTitle("项目")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button { showNewProject = true } label: {
                    Label("新建项目", systemImage: "folder.badge.plus")
                }
            }
        }
        .alert("新建项目", isPresented: $showNewProject) {
            TextField("项目名", text: $newProject)
            Button("创建") { create() }
            Button("取消", role: .cancel) {}
        }
        .refreshable { await load() }
        .task { await load() }
        .sheet(item: Binding(
            get: { editingProject.map { ProjectEditorTarget(name: $0) } },
            set: { editingProject = $0?.name })) { target in
            ProjectMembersEditorView(
                api: api, name: target.name, panes: panes,
                projects: projects) {
                Task { await load() }
            }
        }
    }

    private func paneRow(_ pane: Pane) -> some View {
        Button {
            onOpenPane(pane.id)
        } label: {
            HStack(spacing: 6) {
                if let n = pane.number {
                    Text("#\(n)").font(.caption.monospaced()).foregroundStyle(.secondary)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(pane.displayTitle).lineLimit(1).foregroundStyle(.primary)
                    if let path = pane.path {
                        Text(path).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                    }
                }
                Spacer()
                let mine = projects.projects(of: pane.id)
                if !mine.isEmpty {
                    Text(mine.joined(separator: " · "))
                        .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                }
            }
        }
        .contextMenu {
            Menu("加入项目") {
                ForEach(projects.names.filter { !projects.projects(of: pane.id).contains($0) },
                        id: \.self) { name in
                    Button(name) { update(pane: pane, add: [name], remove: []) }
                }
            }
            Menu("移出项目") {
                ForEach(projects.projects(of: pane.id), id: \.self) { name in
                    Button(name, role: .destructive) {
                        update(pane: pane, add: [], remove: [name])
                    }
                }
            }
        }
    }

    private func load() async {
        do {
            projects = try await api.paneProjects()
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    private func create() {
        let name = newProject.trimmingCharacters(in: .whitespaces)
        guard !name.isEmpty else { return }
        Task {
            do {
                try await api.createProject(name)
                newProject = ""
                await load()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func update(pane: Pane, add: [String], remove: [String]) {
        Task {
            do {
                try await api.updatePaneProjects(paneId: pane.id, add: add, remove: remove)
                await load()
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// Sheet identity for the members editor (project names are the id).
struct ProjectEditorTarget: Identifiable {
    var name: String
    var id: String { name }
}

/// Project members editor (web project editor, group form):
/// search + check panes, members first, 40-row pages, members
/// that left the live list stay listed so they can be removed.
/// Web applies each toggle immediately; here toggles are local
/// and 保存 PATCHes the diff per pane (one request per changed
/// pane, the only shape the API has). Rename/delete ride the
/// same sheet — see APIClient+Projects for the migration
/// semantics and the empty-name-shell caveat.
struct ProjectMembersEditorView: View {
    let api: APIClient
    let name: String
    let panes: [Pane]
    /// Snapshot the editor opens from; refreshed from the server
    /// on open so a stale sidebar copy cannot seed wrong checks.
    let projects: PaneProjects
    var titleFor: (Pane) -> String = { $0.displayTitle }
    var onChanged: () -> Void = {}

    @Environment(\.dismiss) private var dismiss
    @State private var initial: Set<String> = []
    @State private var selected: Set<String> = []
    @State private var seeded = false
    @State private var search = ""
    @State private var limit = 40
    @State private var busy = false
    @State private var error: String?
    @State private var renameText = ""
    @State private var showRename = false
    @State private var showDelete = false

    private struct Candidate: Identifiable {
        var id: String
        var pane: Pane?
        var title: String
        var location: String
        var haystack: String
        var number: Int?
    }

    /// Live panes including Bot panes (parity: a Bot chat can be
    /// a project member) plus member ids no longer live.
    private var candidates: [Candidate] {
        var rows: [Candidate] = []
        var seen: Set<String> = []
        for pane in panes {
            if seen.contains(pane.id) { continue }
            seen.insert(pane.id)
            let title = titleFor(pane)
            let location = [pane.isBot ? "Bot" : nil,
                            pane.number.map { "#\($0)" },
                            pane.hostName ?? pane.hostId,
                            pane.session, pane.path]
                .compactMap { $0 }.filter { !$0.isEmpty }
                .joined(separator: " · ")
            let hay = [title, pane.session ?? "", pane.windowName ?? "",
                       pane.path ?? "", pane.command ?? "",
                       pane.hostName ?? "", pane.id,
                       pane.number.map { "#\($0)" } ?? ""]
                .joined(separator: " ").lowercased()
            rows.append(Candidate(id: pane.id, pane: pane, title: title,
                                  location: location, haystack: hay,
                                  number: pane.number))
        }
        for id in initial where !seen.contains(id) {
            rows.append(Candidate(id: id, pane: nil, title: id,
                                  location: "不在当前列表",
                                  haystack: id.lowercased(), number: nil))
        }
        return rows
    }

    /// Members first, then candidates (web renderGroupEditor);
    /// multi-term AND, `#N` matches the pane number exactly.
    private var visible: [Candidate] {
        let terms = PaneContentSearch.terms(from: search)
        var members: [Candidate] = []
        var others: [Candidate] = []
        for row in candidates {
            let member = selected.contains(row.id)
            if !member && row.pane == nil { continue }
            let hit = terms.allSatisfy { term in
                if term.hasPrefix("#"), let n = Int(term.dropFirst()) {
                    return row.number == n
                }
                return PaneContentSearch.matches(row.haystack,
                                                 terms: [term])
            }
            if hit {
                if member { members.append(row) } else { others.append(row) }
            }
        }
        return members + others
    }

    private var dirty: Bool { selected != initial }

    var body: some View {
        NavigationStack {
            List {
                if let error {
                    Text(error).foregroundStyle(.red)
                }
                Section {
                    let rows = visible
                    if rows.isEmpty {
                        Text("没有匹配的会话").foregroundStyle(.secondary)
                    }
                    ForEach(Array(rows.prefix(limit))) { row in
                        candidateRow(row)
                    }
                    if rows.count > limit {
                        Button("显示更多（还有 \(rows.count - limit)）") {
                            limit += 40
                        }
                        .font(.caption)
                    }
                } header: {
                    Text("成员 \(selected.count) · 勾选后点保存")
                } footer: {
                    Text("保存按窗格逐个提交加入 / 移出；中途失败会停在已提交的部分并重新读取。")
                }
                Section {
                    Button {
                        renameText = name
                        showRename = true
                    } label: {
                        Label("重命名项目", systemImage: "pencil")
                    }
                    .disabled(busy)
                    Button(role: .destructive) {
                        showDelete = true
                    } label: {
                        Label("删除项目", systemImage: "trash")
                    }
                    .disabled(busy)
                }
            }
            .navigationTitle("\(name) · 成员")
            .navigationBarTitleDisplayMode(.inline)
            .searchable(text: $search, prompt: "编号 / 标题 / 路径")
            .onChange(of: search) { _, _ in limit = 40 }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }.disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "保存中…" : "保存") { save() }
                        .disabled(busy || !dirty)
                }
            }
            .alert("重命名项目", isPresented: $showRename) {
                TextField("新项目名", text: $renameText)
                Button("取消", role: .cancel) {}
                Button("重命名") { rename() }
            } message: {
                Text("成员关系随项目一起改名，不关闭窗格。连接旧版服务器时改为逐个迁移成员，旧名会留下一个空项目。")
            }
            .confirmationDialog("删除项目「\(name)」？",
                                isPresented: $showDelete,
                                titleVisibility: .visible) {
                Button("删除（移出全部 \(initial.count) 个成员）",
                       role: .destructive) { deleteProject() }
                Button("取消", role: .cancel) {}
            } message: {
                Text("只删除项目与成员关系，不关闭窗格。连接旧版服务器时只移出成员，项目名会留下一个空项目。")
            }
            .task { await seed() }
        }
    }

    private func candidateRow(_ row: Candidate) -> some View {
        let checked = selected.contains(row.id)
        return Button {
            if checked { selected.remove(row.id) } else { selected.insert(row.id) }
        } label: {
            HStack(spacing: 10) {
                Image(systemName: checked ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(checked ? Color.accentColor : Color.secondary)
                VStack(alignment: .leading, spacing: 2) {
                    Text(row.title).lineLimit(1).foregroundStyle(.primary)
                    if !row.location.isEmpty {
                        Text(row.location).font(.caption)
                            .foregroundStyle(.secondary).lineLimit(1)
                            .truncationMode(.middle)
                    }
                }
                Spacer()
                Text(checked ? "成员" : "加入")
                    .font(.caption2).foregroundStyle(.secondary)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(busy)
        .accessibilityLabel("\(row.title)，\(checked ? "已是成员，点按移出" : "点按加入")")
    }

    private func seed() async {
        if seeded { return }
        seeded = true
        initial = Set(projects.memberships
            .filter { $0.value.contains(name) }.map { $0.key })
        selected = initial
        // Re-read: the sidebar snapshot can be a poll cycle old.
        if let fresh = try? await api.paneProjects() {
            initial = Set(fresh.memberships
                .filter { $0.value.contains(name) }.map { $0.key })
            selected = initial
        }
    }

    private func save() {
        let added = selected.subtracting(initial).sorted()
        let removed = initial.subtracting(selected).sorted()
        if added.isEmpty && removed.isEmpty { return }
        busy = true
        error = nil
        Task {
            var failures: [String] = []
            for paneId in added {
                do {
                    try await api.updatePaneProjects(paneId: paneId,
                                                     add: [name], remove: [])
                } catch {
                    failures.append(error.localizedDescription)
                }
            }
            for paneId in removed {
                do {
                    try await api.updatePaneProjects(paneId: paneId,
                                                     add: [], remove: [name])
                } catch {
                    failures.append(error.localizedDescription)
                }
            }
            busy = false
            onChanged()
            if failures.isEmpty {
                dismiss()
            } else {
                // Partial save: reseed from the server so the
                // checks show what actually landed.
                seeded = false
                await seed()
                error = "\(failures.count) 个窗格保存失败：\(failures[0])"
            }
        }
    }

    private func rename() {
        let new = renameText.trimmingCharacters(in: .whitespaces)
        guard !new.isEmpty, new != name else { return }
        busy = true
        error = nil
        Task {
            do {
                try await api.renameProject(from: name, to: new)
                busy = false
                onChanged()
                dismiss()
            } catch {
                busy = false
                onChanged()
                self.error = "重命名未完成：\(error.localizedDescription)"
            }
        }
    }

    private func deleteProject() {
        busy = true
        error = nil
        Task {
            do {
                try await api.deleteProject(name)
                busy = false
                onChanged()
                dismiss()
            } catch {
                busy = false
                onChanged()
                self.error = "删除未完成：\(error.localizedDescription)"
            }
        }
    }
}
