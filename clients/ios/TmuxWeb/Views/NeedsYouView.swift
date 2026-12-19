import SwiftUI

/// Open needs-you items. Answering happens in the pane's Chat /
/// terminal (menu revision flow); this list is the inbox + jump-off.
/// Once the server has a push-token endpoint, APNs deep-links here.
struct NeedsYouView: View {
    let client: APIClient
    @State private var items: [NeedsYouItem] = []
    @State private var error: String?

    var body: some View {
        List {
            if let error {
                Text(error).foregroundStyle(.red)
            }
            if items.isEmpty && error == nil {
                ContentUnavailableView("没有待处理的", systemImage: "checkmark.circle",
                                       description: Text("agent 需要你时会出现在这里"))
            }
            ForEach(items) { item in
                NavigationLink {
                    PaneDetailView(client: client, pane: Pane(id: item.paneId))
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.title ?? "等待输入").lineLimit(2)
                        HStack(spacing: 6) {
                            Text(item.paneId).font(.caption.monospaced())
                            if item.paneAlive == false {
                                Text("pane 已不存在").foregroundStyle(.orange)
                            }
                            if let ts = item.createdAt {
                                Text(Date(timeIntervalSince1970: ts), style: .relative)
                            }
                        }
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    }
                }
                .disabled(item.paneAlive == false)
            }
        }
        .navigationTitle("待处理")
        .refreshable { await load() }
        .task { await load() }
    }

    private func load() async {
        do {
            items = try await client.needsYou()
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }
}
