import SwiftUI

/// Embedded native plugin settings: a plugin declares
/// `[settings] native = "<id>"` in plugin.toml, /api/plugins
/// surfaces it, and the plugins list shows a gear that pushes
/// the native page for that id here. Unknown ids (newer
/// server plugin, older app) render an explicit placeholder
/// naming the id — never a dead button.
struct PluginSettingsView: View {
    let api: APIClient
    let plugin: PluginRow

    var body: some View {
        Group {
            switch plugin.settings?.native {
            case "workbuddy":
                WorkBuddySettingsView(api: api)
            case "muse-accounts":
                MuseAccountsView(api: api)
            case "translate":
                TranslateSettingsView(
                    store: TranslationStore(api: api))
            default:
                Form {
                    Section {
                        Label(
                            "此插件声明了原生设置「\(plugin.settings?.native ?? "?")」，当前 App 版本还不支持，请升级 App 后再打开。",
                            systemImage: "puzzlepiece.extension")
                            .foregroundStyle(.secondary)
                    }
                }
                .appThemed()
            }
        }
        .navigationTitle(plugin.settings?.title
                         ?? plugin.displayName ?? plugin.name)
        .navigationBarTitleDisplayMode(.inline)
    }
}

