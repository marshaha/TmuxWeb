import SwiftUI
import UniformTypeIdentifiers

/// 扩展中心 — iOS port of the Web panel (设置 → 插件 →
/// 扩展中心, settings.js extensionsView): 发现 / 已安装 /
/// 更新 / 开发者 over /api/extensions/v1, with the Web
/// category filter （全部 / 深色主题 / 浅色主题 / 动作， derived
/// from kind + theme.base, searchable by label) stacked on
/// tab + search; Discover groups by category with counts
/// when 全部 is selected. Installs always go
/// through the five-minute plan preview (permissions + theme
/// colors + SHA-256) and land disabled; enable / disable /
/// rollback / uninstall mirror the Web buttons. Applying a
/// theme writes the shared prefs theme (Web follows) and
/// stores the accent locally so AppThemeModifier can render
/// it (scheme + accent only, like the built-in themes).
struct ExtensionsCenterView: View {
    let api: APIClient

    private enum Tab: String, CaseIterable {
        case discover = "发现"
        case installed = "已安装"
        case updates = "更新"
        case developer = "开发者"
    }

    /// Derived category (manifest v1 unchanged): theme +
    /// theme.base dark/light, or kind actions.
    private enum Category: String, CaseIterable {
        case all = "全部"
        case dark = "深色主题"
        case light = "浅色主题"
        case actions = "动作"

        /// Searchable labels, so 「深色」/「dark」 find dark
        /// themes even when name/description never say so.
        var searchTags: String {
            switch self {
            case .all: return "全部"
            case .dark: return "深色主题 深色 主题 dark"
            case .light: return "浅色主题 浅色 主题 light"
            case .actions: return "动作 action"
            }
        }
    }

    private struct PackageGroup: Identifiable {
        let id: String
        let title: String
        let packages: [ExtPackage]
    }

    @State private var data: ExtInstalled?
    @State private var tab: Tab = .discover
    @State private var selectedCategory: Category = .all
    @State private var search = ""
    @State private var busy = false
    @State private var error: String?
    @State private var notice: String?
    @State private var plan: ExtPlan?
    @State private var confirm: (pkg: ExtPackage, op: String)?
    @State private var audit: [ExtAuditItem]?
    @State private var importingManifest = false
    @State private var importingIndex = false
    @State private var pendingIndex: (name: String, raw: Data)?
    @AppStorage("appTheme") private var themeRaw = AppTheme.warm.rawValue

    var body: some View {
        List {
            if let error {
                Text(error).font(.footnote).foregroundStyle(.red)
            }
            if let notice {
                Text(notice).font(.footnote)
                    .foregroundStyle(.secondary)
            }
            Section {
                Picker("页面", selection: $tab) {
                    ForEach(Tab.allCases, id: \.self) { t in
                        Text(t.rawValue).tag(t)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                if tab != .developer {
                    TextField("搜索名称、说明或 ID", text: $search)
                        .autocorrectionDisabled()
                    categoryChips
                }
                if tab == .updates, data?.online == true {
                    Button("同步签名目录") { sync() }
                        .disabled(busy)
                }
            }
            if tab == .developer {
                developerSection
            } else {
                packageSections
            }
        }
        .navigationTitle("扩展中心")
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await load() }
        .task { await load() }
        .sheet(item: $plan) { plan in
            planSheet(plan)
        }
        .confirmationDialog(
            confirmTitle,
            isPresented: Binding(
                get: { confirm != nil },
                set: { if !$0 { confirm = nil } }),
            titleVisibility: .visible
        ) {
            if let confirm {
                Button(confirm.op == "rollback" ? "确认回滚" : "确认卸载",
                       role: confirm.op == "rollback" ? nil : .destructive) {
                    change(confirm.pkg, op: confirm.op)
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text(confirmMessage)
        }
        .fileImporter(isPresented: $importingManifest,
                      allowedContentTypes: [.json]) { result in
            importFile(result, index: false)
        }
        .fileImporter(isPresented: $importingIndex,
                      allowedContentTypes: [.json]) { result in
            importFile(result, index: true)
        }
        .confirmationDialog(
            "导入签名目录",
            isPresented: Binding(
                get: { pendingIndex != nil },
                set: { if !$0 { pendingIndex = nil } }),
            titleVisibility: .visible
        ) {
            Button("校验并更新目录") {
                if let pendingIndex { importIndex(pendingIndex.raw) }
                pendingIndex = nil
            }
            Button("取消", role: .cancel) { pendingIndex = nil }
        } message: {
            Text("导入签名目录 \(pendingIndex?.name ?? "")。已撤回的版本会立即停用。")
        }
    }

    private var confirmTitle: String {
        guard let confirm else { return "" }
        return confirm.op == "rollback" ? "回滚扩展" : "卸载扩展"
    }

    private var confirmMessage: String {
        guard let confirm else { return "" }
        if confirm.op == "rollback" {
            return "回滚到 \(confirm.pkg.previous ?? "") 后需重新启用。"
        }
        return "卸载会停用此扩展。使用中的主题会恢复为默认配色。"
    }

    /// Category filter chips, stacked with tab + search.
    private var categoryChips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(Category.allCases, id: \.self) { cat in
                    Button(cat.rawValue) { selectedCategory = cat }
                        .font(.subheadline)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(
                            selectedCategory == cat
                                ? Color.accentColor
                                : Color.twTertiaryFill,
                            in: Capsule())
                        .foregroundStyle(
                            selectedCategory == cat
                                ? Color.white : Color.primary)
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(
                            selectedCategory == cat ? .isSelected : [])
                }
            }
            .padding(.vertical, 2)
        }
    }

    // MARK: - packages

    /// nil for a package outside the derived categories
    /// (unknown kind, or a theme without base): it still
    /// shows under 全部 (grouped as 其他）, never vanishes.
    private func category(of m: ExtManifest) -> Category? {
        if m.kind == "actions" { return .actions }
        guard m.isTheme else { return nil }
        switch m.themeBase {
        case "dark": return .dark
        case "light": return .light
        default: return nil
        }
    }

    private var visible: [ExtPackage] {
        let terms = search.lowercased()
            .split(whereSeparator: \.isWhitespace).map(String.init)
        return (data?.packages ?? []).filter { pkg in
            switch tab {
            case .updates where !pkg.update: return false
            case .installed where pkg.current == nil: return false
            default: break
            }
            let m = pkg.manifest
            guard selectedCategory == .all
                    || category(of: m) == selectedCategory
            else { return false }
            let text = [m.name, m.id, m.description,
                        category(of: m)?.searchTags
                            ?? (m.isTheme ? "主题" : "动作")]
                .joined(separator: " ").lowercased()
            return terms.allSatisfy { text.contains($0) }
        }
    }

    /// Discover + 全部： one counted Section per category
    /// （深色主题 n / 浅色主题 n / 动作 n), empty groups
    /// omitted; counts follow the active search.
    private var discoverGroups: [PackageGroup] {
        var groups: [PackageGroup] = []
        for cat in [Category.dark, .light, .actions] {
            let pkgs = visible.filter {
                category(of: $0.manifest) == cat
            }
            if !pkgs.isEmpty {
                groups.append(PackageGroup(
                    id: cat.rawValue,
                    title: "\(cat.rawValue) \(pkgs.count)",
                    packages: pkgs))
            }
        }
        let rest = visible.filter {
            category(of: $0.manifest) == nil
        }
        if !rest.isEmpty {
            groups.append(PackageGroup(
                id: "其他", title: "其他 \(rest.count)",
                packages: rest))
        }
        return groups
    }

    @ViewBuilder
    private var packageSections: some View {
        if data == nil && error == nil {
            Text("正在加载…").foregroundStyle(.secondary)
        }
        if tab == .discover && selectedCategory == .all {
            ForEach(discoverGroups) { group in
                Section(group.title) {
                    ForEach(group.packages) { pkg in
                        packageRow(pkg)
                    }
                }
            }
        } else {
            ForEach(visible) { pkg in
                Section { packageRow(pkg) }
            }
        }
        if data != nil && visible.isEmpty {
            Text(!search.isEmpty || selectedCategory != .all
                 ? "没有匹配的扩展"
                 : tab == .updates ? "已是最新版本"
                 : tab == .installed ? "暂无已安装扩展"
                 : "暂无扩展")
                .foregroundStyle(.secondary)
        }
    }

    private func sourceLabel(_ source: String) -> String {
        ["builtin": "内置", "market": "签名目录",
         "local": "本地文件"][source] ?? source
    }

    @ViewBuilder
    private func packageRow(_ pkg: ExtPackage) -> some View {
        let m = pkg.manifest
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Text(m.isTheme ? "Aa" : "↳")
                    .font(.headline)
                    .frame(width: 36, height: 36)
                    .background(
                        Color(extHex: pkg.colors?["surface"])
                            ?? Color.twTertiaryFill,
                        in: RoundedRectangle(cornerRadius: 8))
                    .foregroundStyle(
                        Color(extHex: pkg.colors?["accent"])
                            ?? Color.primary)
                VStack(alignment: .leading, spacing: 2) {
                    Text(m.name).fontWeight(.medium).lineLimit(1)
                    Text([sourceLabel(pkg.source), m.version,
                          category(of: m)?.rawValue ?? "",
                          pkg.current == nil ? ""
                            : pkg.enabled ? "已启用" : "已停用"]
                        .filter { !$0.isEmpty }
                        .joined(separator: " · "))
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer(minLength: 4)
                if pkg.current != nil {
                    Toggle("", isOn: Binding(
                        get: { pkg.enabled },
                        set: { on in
                            change(pkg, op: on ? "enable" : "disable")
                        }))
                        .labelsHidden()
                        .disabled(busy)
                }
            }
            if !m.description.isEmpty {
                Text(m.description).font(.caption)
                    .foregroundStyle(.secondary)
            }
            if m.isTheme, let colors = pkg.colors {
                // Palette strip from the validated color
                // tokens (same helper as the tile/preview).
                HStack(spacing: 4) {
                    ForEach(["page", "surface", "bubble",
                             "accent", "ink"], id: \.self) { token in
                        if let color = Color(extHex: colors[token]) {
                            RoundedRectangle(cornerRadius: 3)
                                .fill(color)
                                .frame(width: 18, height: 10)
                                .overlay(
                                    RoundedRectangle(cornerRadius: 3)
                                        .stroke(Color.secondary
                                            .opacity(0.25)))
                        }
                    }
                }
            }
            HStack(spacing: 14) {
                if pkg.current == nil || pkg.update {
                    Button(pkg.update ? "更新至 \(pkg.latest)"
                                      : "预览安装") {
                        preview(pkg)
                    }
                    .fontWeight(.medium)
                }
                if pkg.current != nil {
                    if pkg.enabled && m.isTheme {
                        Button(themeRaw == m.id ? "使用中" : "应用主题") {
                            applyTheme(pkg)
                        }
                        .disabled(themeRaw == m.id)
                    }
                    if pkg.previous != nil {
                        Button("回滚") { confirm = (pkg, "rollback") }
                    }
                    Button("卸载", role: .destructive) {
                        confirm = (pkg, "uninstall")
                    }
                }
            }
            .font(.subheadline)
            .disabled(busy)
        }
        .padding(.vertical, 2)
    }

    // MARK: - plan preview

    private func planSheet(_ plan: ExtPlan) -> some View {
        NavigationStack {
            List {
                Section {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(plan.manifest.name)
                            .font(.headline)
                        Text([sourceLabel(plan.source),
                              plan.manifest.version]
                            .joined(separator: " · "))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        if !plan.manifest.description.isEmpty {
                            Text(plan.manifest.description)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
                    if let colors = plan.colors {
                        themePreview(colors)
                    }
                    LabeledContent("ID", value: plan.manifest.id)
                    if let license = plan.manifest.license {
                        LabeledContent("许可", value: license)
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text("权限").font(.caption)
                            .foregroundStyle(.secondary)
                        Text(plan.permissions.joined(separator: " · "))
                    }
                    if !plan.added.isEmpty && plan.source != "builtin" {
                        Text("新增权限 · \(plan.added.joined(separator: "、"))")
                            .font(.caption).foregroundStyle(.orange)
                    }
                    DisclosureGroup("SHA-256") {
                        Text(plan.sha256)
                            .font(.caption2.monospaced())
                            .textSelection(.enabled)
                    }
                }
                Section {
                    if plan.source == "local" {
                        Text("此文件没有目录签名。仅允许配色和宿主内置的菜单动作。")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Text("安装或更新后默认停用，请核对权限后启用。")
                        .font(.caption).foregroundStyle(.secondary)
                    Button("确认安装") { apply(plan) }
                        .fontWeight(.medium)
                        .disabled(busy)
                }
            }
            .navigationTitle("安装预览")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("返回") { self.plan = nil }
                }
            }
        }
    }

    /// Web preview card: page / bubble / accent / muted.
    private func themePreview(_ colors: [String: String]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("今天的构建进度如何？")
                .padding(.horizontal, 10).padding(.vertical, 6)
                .background(Color(extHex: colors["bubble"])
                                ?? Color.twTertiaryFill,
                            in: RoundedRectangle(cornerRadius: 10))
            Text("测试已通过").fontWeight(.semibold)
                .foregroundStyle(Color(extHex: colors["accent"])
                                     ?? Color.primary)
            Text("等待发布 · 2 分钟前").font(.caption)
                .foregroundStyle(Color(extHex: colors["muted"])
                                     ?? Color.secondary)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(extHex: colors["page"])
                        ?? Color.twSecondaryGroupedBackground,
                    in: RoundedRectangle(cornerRadius: 12))
        .foregroundStyle(Color(extHex: colors["ink"]) ?? Color.primary)
        .listRowInsets(EdgeInsets(top: 6, leading: 16,
                                  bottom: 6, trailing: 16))
    }

    // MARK: - developer

    @ViewBuilder
    private var developerSection: some View {
        Section {
            Text("导入 v1 JSON 文件。主题只允许配色，动作只允许引用到草稿或复制 Markdown。")
                .font(.caption).foregroundStyle(.secondary)
            Button("导入清单") { importingManifest = true }
                .fontWeight(.medium)
            if data?.signedIndex == true {
                Button("导入签名目录") { importingIndex = true }
            }
            Button("操作记录") { loadAudit() }
        }
        .disabled(busy)
        if let audit {
            Section("最近操作") {
                if audit.isEmpty {
                    Text("暂无操作记录").foregroundStyle(.secondary)
                }
                ForEach(Array(audit.enumerated()), id: \.offset) { _, row in
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(row.id) · \(row.version)")
                            .fontWeight(.medium)
                        Text("\(row.operation) · \(Date(timeIntervalSince1970: TimeInterval(row.at)).formatted())")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
        }
    }

    // MARK: - actions

    private func load() async {
        do {
            data = try await api.extensionsInstalled()
            error = nil
        } catch { self.error = error.localizedDescription }
    }

    /// One in-flight write at a time (Web pending guard); any
    /// failure reloads so a 412 stale revision re-plans fresh.
    private func run(_ work: @escaping () async throws -> String?) {
        guard !busy else { return }
        busy = true
        notice = nil
        Task {
            do {
                notice = try await work()
                error = nil
            } catch {
                self.error = error.localizedDescription
            }
            await load()
            await ExtensionActionsStore.shared.refresh(api: api)
            busy = false
        }
    }

    private func preview(_ pkg: ExtPackage) {
        guard let revision = data?.revision else { return }
        run {
            plan = try await api.extensionPlan(
                id: pkg.manifest.id, version: pkg.latest,
                revision: revision)
            return nil
        }
    }

    private func apply(_ plan: ExtPlan) {
        run {
            _ = try await api.extensionApply(plan: plan)
            self.plan = nil
            tab = .installed
            AppLog.log("extensions",
                       "installed \(plan.manifest.id) \(plan.manifest.version)")
            return "安装成功，请启用后使用"
        }
    }

    private func change(_ pkg: ExtPackage, op: String) {
        guard let revision = data?.revision else { return }
        run {
            let result = try await api.extensionChange(
                id: pkg.manifest.id, op: op, revision: revision)
            if op == "uninstall" { tab = .discover }
            // Disabling / uninstalling / rolling back the theme
            // in use: the server resets prefs to orca, follow it.
            if op != "enable", themeRaw == pkg.manifest.id {
                themeRaw = AppTheme.orca.rawValue
            }
            AppLog.log("extensions", "\(pkg.manifest.id) \(op)")
            return ["enabled": "已启用", "disabled": "已停用",
                    "uninstalled": "已卸载"][result.state ?? ""]
        }
    }

    private func sync() {
        guard let revision = data?.revision else { return }
        run {
            _ = try await api.extensionSync(revision: revision)
            tab = .discover
            return "目录已更新"
        }
    }

    private func importIndex(_ raw: Data) {
        guard let revision = data?.revision else { return }
        run {
            _ = try await api.extensionImportIndex(
                raw: raw, revision: revision)
            tab = .discover
            return "目录已更新"
        }
    }

    private func loadAudit() {
        run {
            audit = try await api.extensionsAudit()
            return nil
        }
    }

    private func applyTheme(_ pkg: ExtPackage) {
        ExtensionThemeStore.save(
            id: pkg.manifest.id, label: pkg.manifest.name,
            accentHex: pkg.colors?["accent"],
            base: pkg.manifest.themeBase)
        themeRaw = pkg.manifest.id
        run {
            _ = try await api.updatePrefs(["theme": pkg.manifest.id])
            AppLog.log("extensions", "theme applied \(pkg.manifest.id)")
            return "已应用 \(pkg.manifest.name)"
        }
    }

    private func importFile(_ result: Result<URL, Error>,
                            index: Bool) {
        guard let revision = data?.revision else { return }
        switch result {
        case .failure(let failure):
            error = failure.localizedDescription
        case .success(let url):
            let scoped = url.startAccessingSecurityScopedResource()
            defer { if scoped { url.stopAccessingSecurityScopedResource() } }
            do {
                let raw = try Data(contentsOf: url)
                if raw.count > (index ? 1_048_576 : 32_768) {
                    error = "文件超过限制"
                    return
                }
                if index {
                    pendingIndex = (url.lastPathComponent, raw)
                } else {
                    run {
                        plan = try await api.extensionPlan(
                            manifestRaw: raw, revision: revision)
                        return nil
                    }
                }
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

extension Color {
    /// "#RRGGBB" from extension palettes; nil when absent/bad.
    init?(extHex: String?) {
        guard let extHex, extHex.hasPrefix("#"), extHex.count == 7,
              let value = UInt32(extHex.dropFirst(), radix: 16)
        else { return nil }
        self.init(hex: value)
    }
}
