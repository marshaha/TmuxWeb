import SwiftUI
import WidgetKit

/// Home-screen widget: needs-you count + most recent pane, read
/// from the App Group defaults the main app keeps fresh (30s poll
/// while running). Tapping opens the app via tmuxweb:// deep link:
/// needs tab when something waits, else the recent pane.
///
/// Note: unsigned sideloading (AltStore/Sideloadly re-sign) may
/// strip the App Group entitlement or refuse the extension, in
/// which case the widget shows placeholders — code is complete
/// for properly signed builds.
struct NeedsEntry: TimelineEntry {
    let date: Date
    let needsCount: Int
    let recentTitle: String?
    let recentPaneId: String?
    let updatedAt: Date?
}

struct NeedsProvider: TimelineProvider {
    func placeholder(in context: Context) -> NeedsEntry {
        NeedsEntry(date: Date(), needsCount: 0,
                   recentTitle: nil, recentPaneId: nil, updatedAt: nil)
    }

    func getSnapshot(in context: Context,
                     completion: @escaping (NeedsEntry) -> Void) {
        completion(currentEntry())
    }

    func getTimeline(in context: Context,
                     completion: @escaping (Timeline<NeedsEntry>) -> Void) {
        // The app reloads timelines on every write; this 15-minute
        // refresh only covers the app not running for a while.
        let next = Date().addingTimeInterval(15 * 60)
        completion(Timeline(entries: [currentEntry()], policy: .after(next)))
    }

    private func currentEntry() -> NeedsEntry {
        let data = AppGroup.readWidgetData()
        return NeedsEntry(date: Date(),
                          needsCount: data.needsCount,
                          recentTitle: data.recentTitle,
                          recentPaneId: data.recentPaneId,
                          updatedAt: data.updatedAt)
    }
}

struct NeedsWidgetView: View {
    var entry: NeedsEntry
    @Environment(\.widgetFamily) private var family

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: entry.needsCount > 0 ? "bell.badge" : "bell")
                    .foregroundStyle(entry.needsCount > 0 ? .orange : .secondary)
                Text("TmuxWeb")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Spacer()
            }
            if entry.needsCount > 0 {
                Text("\(entry.needsCount) 待处理")
                    .font(.title3.weight(.bold))
                    .foregroundStyle(.orange)
            } else {
                Text("无待处理")
                    .font(.title3.weight(.semibold))
            }
            if family != .systemSmall, let title = entry.recentTitle {
                Label(title, systemImage: "clock.arrow.circlepath")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            if let updatedAt = entry.updatedAt {
                Text(updatedAt, style: .relative)
                    .font(.caption2)
                    .foregroundStyle(.tertiary)
            }
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        .widgetURL(deepLink)
    }

    private var deepLink: URL? {
        if entry.needsCount > 0 {
            return URL(string: "tmuxweb://needs")
        }
        if let paneId = entry.recentPaneId, !paneId.isEmpty {
            let encoded = paneId.addingPercentEncoding(
                withAllowedCharacters: .alphanumerics
                    .union(CharacterSet(charactersIn: "-._~"))) ?? paneId
            return URL(string: "tmuxweb://pane/\(encoded)")
        }
        return URL(string: "tmuxweb://needs")
    }
}

struct TmuxWebNeedsWidget: Widget {
    let kind = "TmuxWebNeedsWidget"

    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: NeedsProvider()) { entry in
            NeedsWidgetView(entry: entry)
                .containerBackground(.fill.tertiary, for: .widget)
        }
        .configurationDisplayName("待处理")
        .description("needs-you 待处理数与最近窗格")
        .supportedFamilies([.systemSmall, .systemMedium])
    }
}

@main
struct TmuxWebWidgetBundle: WidgetBundle {
    var body: some Widget {
        TmuxWebNeedsWidget()
    }
}
