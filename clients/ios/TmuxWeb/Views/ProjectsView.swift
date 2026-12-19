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

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            ForEach(projects.names, id: \.self) { name in
                Section(name) {
                    let members = panes.filter { projects.projects(of: $0.id).contains(name) }
                    if members.isEmpty {
                        Text("暂无窗格").foregroundStyle(.secondary)
                    }
                    ForEach(members) { pane in
                        paneRow(pane)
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
