import SwiftUI
import AVKit

/// Inline video card: plays a remote URL with AVPlayer; when the
/// direct URL fails (upstream serves octet-stream / attachment,
/// which AVPlayer refuses), retries once through the server media
/// proxy GET /api/media/proxy?url= which fixes content-type and
/// passes Range through.
struct VideoCardView: View {
    let client: APIClient
    let url: URL
    var title: String?

    @State private var player: AVPlayer?
    @State private var usedProxy = false
    @State private var failed = false
    @State private var statusObserver: NSKeyValueObservation?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let title, !title.isEmpty {
                Text(title).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            ZStack {
                RoundedRectangle(cornerRadius: 10).fill(Color.black)
                if let player {
                    VideoPlayer(player: player)
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                } else if failed {
                    VStack(spacing: 8) {
                        Image(systemName: "play.slash").font(.title2)
                        Text("视频无法播放").font(.caption)
                        Link("在浏览器打开", destination: url).font(.caption)
                    }
                    .foregroundStyle(.white)
                } else {
                    ProgressView().tint(.white)
                }
            }
            .aspectRatio(16.0 / 9.0, contentMode: .fit)
            if usedProxy && !failed {
                Text("经服务器代理播放").font(.caption2).foregroundStyle(.secondary)
            }
        }
        .onAppear { start(with: url, proxy: false) }
        .onDisappear {
            player?.pause()
            statusObserver?.invalidate()
            statusObserver = nil
        }
    }

    private func start(with target: URL, proxy: Bool) {
        let item = AVPlayerItem(url: target)
        let newPlayer = AVPlayer(playerItem: item)
        player = newPlayer
        usedProxy = proxy
        statusObserver?.invalidate()
        statusObserver = item.observe(\.status, options: [.new]) { observed, _ in
            guard observed.status == .failed else { return }
            DispatchQueue.main.async {
                if !proxy, let proxyURL = client.mediaProxyURL(for: url) {
                    start(with: proxyURL, proxy: true)
                } else {
                    failed = true
                    player = nil
                }
            }
        }
    }
}
