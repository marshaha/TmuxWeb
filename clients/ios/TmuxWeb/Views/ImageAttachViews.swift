import SwiftUI
import Photos
import UIKit
import UniformTypeIdentifiers

struct EditImageItem: Identifiable {
    let id = UUID()
    let image: UIImage
}

// MARK: - Recent photos strip (Muse-style + menu)

struct RecentPhotosStrip: View {
    var onPick: (UIImage) -> Void
    @State private var thumbs: [(String, UIImage)] = []
    @State private var denied = false

    var body: some View {
        Group {
            if denied {
                Button {
                    if let url = URL(string: UIApplication.openSettingsURLString) {
                        UIApplication.shared.open(url)
                    }
                } label: {
                    Label("允许访问照片以显示最近图片", systemImage: "photo.on.rectangle")
                }
            } else if thumbs.isEmpty {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("最近图片…").foregroundStyle(.secondary)
                }
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(thumbs, id: \.0) { id, img in
                            Button { pick(id) } label: {
                                Image(uiImage: img)
                                    .resizable().scaledToFill()
                                    .frame(width: 72, height: 72)
                                    .clipShape(RoundedRectangle(cornerRadius: 10))
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("最近图片")
                        }
                    }
                    .padding(.vertical, 2)
                }
            }
        }
        .task { await load() }
    }

    private func load() async {
        let status = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        guard status == .authorized || status == .limited else {
            denied = true
            return
        }
        let opts = PHFetchOptions()
        opts.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
        opts.fetchLimit = 20
        let assets = PHAsset.fetchAssets(with: .image, options: opts)
        var out: [(String, UIImage)] = []
        let req = PHImageRequestOptions()
        req.isSynchronous = true
        req.deliveryMode = .fastFormat
        assets.enumerateObjects { asset, _, _ in
            PHImageManager.default().requestImage(
                for: asset, targetSize: CGSize(width: 160, height: 160),
                contentMode: .aspectFill, options: req) { img, _ in
                if let img { out.append((asset.localIdentifier, img)) }
            }
        }
        thumbs = out
    }

    private func pick(_ id: String) {
        let assets = PHAsset.fetchAssets(withLocalIdentifiers: [id], options: nil)
        guard let asset = assets.firstObject else { return }
        let req = PHImageRequestOptions()
        req.isNetworkAccessAllowed = true
        PHImageManager.default().requestImageDataAndOrientation(
            for: asset, options: req) { data, _, _, _ in
            if let data, let img = UIImage(data: data) {
                DispatchQueue.main.async { onPick(img) }
            }
        }
    }
}

// MARK: - Camera

struct CameraPicker: UIViewControllerRepresentable {
    var onImage: (UIImage) -> Void
    var onVideo: (URL) -> Void
    @Environment(\.dismiss) private var dismiss

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = UIImagePickerController.isSourceTypeAvailable(.camera)
            ? .camera : .photoLibrary
        picker.mediaTypes = [UTType.image.identifier, UTType.movie.identifier]
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ vc: UIImagePickerController, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    final class Coordinator: NSObject, UIImagePickerControllerDelegate,
                             UINavigationControllerDelegate {
        let parent: CameraPicker
        init(_ parent: CameraPicker) { self.parent = parent }

        func imagePickerController(
            _ picker: UIImagePickerController,
            didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]
        ) {
            parent.dismiss()
            if let img = info[.originalImage] as? UIImage {
                parent.onImage(img)
            } else if let url = info[.mediaURL] as? URL {
                parent.onVideo(url)
            }
        }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) {
            parent.dismiss()
        }
    }
}

// MARK: - Image editor: crop / rotate / pen annotation

struct ImageEditorView: View {
    let source: UIImage
    var onDone: (UIImage) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var image: UIImage
    @State private var aspect: Double? = nil  // width/height, nil = original
    @State private var zoom: CGFloat = 1
    @State private var pan: CGSize = .zero
    @State private var penMode = false
    @State private var penColor: Color = .red
    @State private var strokes: [Stroke] = []
    @State private var current: Stroke?

    struct Stroke {
        var points: [CGPoint]  // normalized to crop frame
        var color: Color
        var width: CGFloat = 4
    }

    init(source: UIImage, onDone: @escaping (UIImage) -> Void) {
        self.source = source
        self.onDone = onDone
        _image = State(initialValue: source)
    }

    private var frameAspect: CGFloat {
        if let aspect { return CGFloat(aspect) }
        return image.size.width / max(image.size.height, 1)
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 12) {
                GeometryReader { geo in
                    let w = geo.size.width
                    let h = min(geo.size.height, w / frameAspect)
                    let frame = CGSize(width: w, height: h)
                    ZStack {
                        Color.black.opacity(0.9)
                        Image(uiImage: image)
                            .resizable().scaledToFill()
                            .frame(width: frame.width, height: frame.height)
                            .scaleEffect(zoom)
                            .offset(pan)
                            .clipped()
                        Canvas { ctx, size in
                            for stroke in strokes + (current.map { [$0] } ?? []) {
                                guard stroke.points.count > 1 else { continue }
                                var path = Path()
                                path.move(to: CGPoint(
                                    x: stroke.points[0].x * size.width,
                                    y: stroke.points[0].y * size.height))
                                for p in stroke.points.dropFirst() {
                                    path.addLine(to: CGPoint(
                                        x: p.x * size.width, y: p.y * size.height))
                                }
                                ctx.stroke(path, with: .color(stroke.color),
                                           style: StrokeStyle(lineWidth: stroke.width,
                                                              lineCap: .round,
                                                              lineJoin: .round))
                            }
                        }
                        .frame(width: frame.width, height: frame.height)
                    }
                    .frame(width: frame.width, height: frame.height)
                    .clipped()
                    .position(x: geo.size.width / 2, y: geo.size.height / 2)
                    .gesture(
                        DragGesture(minimumDistance: 0)
                            .onChanged { v in
                                if penMode {
                                    let p = CGPoint(
                                        x: (v.location.x - (geo.size.width - frame.width) / 2) / frame.width,
                                        y: (v.location.y - (geo.size.height - frame.height) / 2) / frame.height)
                                    if current == nil {
                                        current = Stroke(points: [p], color: penColor)
                                    } else {
                                        current?.points.append(p)
                                    }
                                } else {
                                    pan = CGSize(
                                        width: pan.width + v.translation.width / 20,
                                        height: pan.height + v.translation.height / 20)
                                }
                            }
                            .onEnded { _ in
                                if let current { strokes.append(current) }
                                current = nil
                            })
                }
                if !penMode {
                    HStack {
                        Text("缩放").font(.caption)
                        Slider(value: $zoom, in: 1...3)
                    }.padding(.horizontal)
                }
                HStack(spacing: 18) {
                    Menu {
                        Button("原图比例") { aspect = nil }
                        Button("1:1") { aspect = 1 }
                        Button("4:3") { aspect = 4.0 / 3.0 }
                        Button("16:9") { aspect = 16.0 / 9.0 }
                        Button("3:4") { aspect = 3.0 / 4.0 }
                    } label: {
                        Label("裁剪", systemImage: "crop")
                    }
                    Button { rotate() } label: {
                        Label("旋转", systemImage: "rotate.right")
                    }
                    Button { penMode.toggle() } label: {
                        Label("画笔", systemImage: penMode ? "pencil.tip.crop.circle.fill" : "pencil.tip")
                    }
                    if penMode {
                        ForEach([Color.red, .yellow, .green, .blue, .white], id: \.self) { c in
                            Button { penColor = c } label: {
                                Circle().fill(c).frame(width: 22, height: 22)
                                    .overlay(Circle().stroke(
                                        penColor == c ? Color.accentColor : .secondary,
                                        lineWidth: penColor == c ? 3 : 1))
                            }
                        }
                        Button { _ = strokes.popLast() } label: {
                            Image(systemName: "arrow.uturn.backward")
                        }
                        .disabled(strokes.isEmpty)
                        .accessibilityLabel("撤销标注")
                    }
                }
                .font(.callout)
                .padding(.bottom, 8)
            }
            .navigationTitle("编辑图片")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") {
                        onDone(render())
                        dismiss()
                    }.fontWeight(.semibold)
                }
            }
        }
    }

    private func rotate() {
        let size = CGSize(width: image.size.height, height: image.size.width)
        let renderer = UIGraphicsImageRenderer(size: size)
        image = renderer.image { ctx in
            ctx.cgContext.translateBy(x: size.width / 2, y: size.height / 2)
            ctx.cgContext.rotate(by: .pi / 2)
            image.draw(in: CGRect(x: -image.size.width / 2,
                                  y: -image.size.height / 2,
                                  width: image.size.width,
                                  height: image.size.height))
        }
        pan = .zero
    }

    private func render() -> UIImage {
        // Crop rect in image pixels: aspect + zoom + pan.
        let iw = image.size.width, ih = image.size.height
        var cw = iw / zoom, ch = cw / frameAspect
        if ch > ih / zoom {
            ch = ih / zoom
            cw = ch * frameAspect
        }
        let cx = min(max((iw - cw) / 2 - pan.width * iw / 400, 0), iw - cw)
        let cy = min(max((ih - ch) / 2 - pan.height * ih / 400, 0), ih - ch)
        let crop = CGRect(x: cx, y: cy, width: cw, height: ch)
        let renderer = UIGraphicsImageRenderer(size: crop.size)
        return renderer.image { ctx in
            image.draw(at: CGPoint(x: -cx, y: -cy))
            for stroke in strokes where stroke.points.count > 1 {
                let path = UIBezierPath()
                path.move(to: CGPoint(x: stroke.points[0].x * cw,
                                      y: stroke.points[0].y * ch))
                for p in stroke.points.dropFirst() {
                    path.addLine(to: CGPoint(x: p.x * cw, y: p.y * ch))
                }
                path.lineWidth = stroke.width * cw / 400
                path.lineCapStyle = .round
                path.lineJoinStyle = .round
                UIColor(stroke.color).setStroke()
                path.stroke()
            }
        }
    }
}
