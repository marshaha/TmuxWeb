import SwiftUI

/// Pinch-to-zoom image viewer (1–6x) with drag pan while zoomed
/// and double-tap to toggle 1x / 2.5x. Used by file preview and
/// markdown images.
struct ImageViewerView: View {
    let image: UIImage

    @State private var scale: CGFloat = 1
    @State private var lastScale: CGFloat = 1
    @State private var offset: CGSize = .zero
    @State private var lastOffset: CGSize = .zero

    var body: some View {
        GeometryReader { geo in
            Image(uiImage: image)
                .resizable()
                .scaledToFit()
                .frame(width: geo.size.width, height: geo.size.height)
                .scaleEffect(scale)
                .offset(offset)
                .gesture(magnify)
                .simultaneousGesture(pan)
                .onTapGesture(count: 2) { toggleZoom() }
                .accessibilityLabel("图片，捏合缩放")
        }
        .clipped()
        .background(Color.black.opacity(0.9))
    }

    private var magnify: some Gesture {
        MagnifyGesture()
            .onChanged { value in
                scale = min(6, max(1, lastScale * value.magnification))
            }
            .onEnded { _ in
                lastScale = scale
                if scale <= 1 { resetPan() }
            }
    }

    private var pan: some Gesture {
        DragGesture()
            .onChanged { value in
                guard scale > 1 else { return }
                offset = CGSize(
                    width: lastOffset.width + value.translation.width,
                    height: lastOffset.height + value.translation.height)
            }
            .onEnded { _ in lastOffset = offset }
    }

    private func toggleZoom() {
        withAnimation(.easeInOut(duration: 0.2)) {
            if scale > 1 {
                scale = 1
                lastScale = 1
                resetPan()
            } else {
                scale = 2.5
                lastScale = 2.5
            }
        }
    }

    private func resetPan() {
        offset = .zero
        lastOffset = .zero
    }
}

/// Full-screen image presentation: pinch zoom viewer + close +
/// share/save. `shareURL` is a local temp file when available;
/// otherwise the in-memory image is shared directly.
struct FullScreenImageView: View {
    let image: UIImage
    var title: String = ""
    var shareURL: URL? = nil
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ImageViewerView(image: image)
                .ignoresSafeArea(edges: .bottom)
                .navigationTitle(title)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) {
                        Button {
                            dismiss()
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                        .accessibilityLabel("关闭")
                    }
                    ToolbarItem(placement: .topBarTrailing) {
                        if let shareURL {
                            ShareLink(item: shareURL) {
                                Image(systemName: "square.and.arrow.up")
                            }
                            .accessibilityLabel("分享 / 保存")
                        } else if let data = image.pngData() {
                            ShareLink(item: data,
                                      preview: SharePreview(title.isEmpty ? "图片" : title,
                                                            image: Image(uiImage: image))) {
                                Image(systemName: "square.and.arrow.up")
                            }
                            .accessibilityLabel("分享 / 保存")
                        }
                    }
                }
        }
    }
}
