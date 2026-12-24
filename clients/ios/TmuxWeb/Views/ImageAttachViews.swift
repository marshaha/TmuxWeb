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
            if let data, let img = ImageDecode.downsampled(data) {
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

// MARK: - Image editor: draggable crop box / rotate / pen annotation

struct ImageEditorView: View {
    let source: UIImage
    var onDone: (UIImage) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var image: UIImage
    /// Crop rect normalized to the image (0...1 on both axes).
    @State private var crop = CGRect(x: 0, y: 0, width: 1, height: 1)
    /// Locked crop aspect (width/height in image pixels); nil = freeform.
    @State private var aspect: Double? = nil
    @State private var penMode = false
    @State private var penColor: Color = .red
    @State private var penWidth: CGFloat = 5
    @State private var strokes: [Stroke] = []
    @State private var current: Stroke?
    @State private var dragStart: CGRect?
    @State private var isDraggingCrop = false

    struct Stroke {
        var points: [CGPoint]  // normalized to the image, so re-cropping keeps ink in place
        var color: Color
        var width: CGFloat = 5
    }

    enum CropHandle {
        case move, topLeft, top, topRight, right, bottomRight, bottom, bottomLeft, left
    }

    init(source: UIImage, onDone: @escaping (UIImage) -> Void) {
        self.source = source
        self.onDone = onDone
        _image = State(initialValue: source)
    }

    /// crop.width / crop.height in normalized units for the locked aspect.
    private var normalizedRatio: CGFloat? {
        aspect.map { CGFloat($0) * image.size.height / max(image.size.width, 1) }
    }

    var body: some View {
        NavigationStack {
            ZStack {
                Color.black.ignoresSafeArea()
                VStack(spacing: 14) {
                    canvas
                    Text(penMode ? "在图片上涂抹标注" : "拖动四角或四边调整裁剪范围，拖框内移动")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.55))
                    if penMode {
                        annotationBar
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    } else {
                        aspectBar
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                    mainBar
                }
                .padding(.horizontal, 14)
                .padding(.bottom, 12)
                .animation(.easeInOut(duration: 0.22), value: penMode)
            }
            .navigationTitle("编辑图片")
            .navigationBarTitleDisplayMode(.inline)
            .toolbarColorScheme(.dark, for: .navigationBar)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("取消") { dismiss() }
                        .foregroundStyle(.white)
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") {
                        onDone(render())
                        dismiss()
                    }
                    .fontWeight(.semibold)
                }
            }
        }
    }

    // MARK: Canvas

    private var canvas: some View {
        GeometryReader { geo in
            let display = fittedRect(in: geo.size)
            let box = cropDisplayRect(display)
            ZStack {
                Image(uiImage: image)
                    .resizable()
                    .frame(width: display.width, height: display.height)
                    .position(x: display.midX, y: display.midY)
                strokesCanvas(display: display, size: geo.size)
                // Dim everything outside the crop box.
                Path { p in
                    p.addRect(display)
                    p.addRect(box)
                }
                .fill(Color.black.opacity(0.55), style: FillStyle(eoFill: true))
                gridLines(box: box)
                Rectangle()
                    .path(in: box)
                    .stroke(Color.white.opacity(0.9), lineWidth: 1.5)
                    .shadow(color: .black.opacity(0.4), radius: 3, y: 1)
                if !penMode {
                    cornerBracket(at: CGPoint(x: box.minX, y: box.minY), dx: 1, dy: 1)
                    cornerBracket(at: CGPoint(x: box.maxX, y: box.minY), dx: -1, dy: 1)
                    cornerBracket(at: CGPoint(x: box.maxX, y: box.maxY), dx: -1, dy: -1)
                    cornerBracket(at: CGPoint(x: box.minX, y: box.maxY), dx: 1, dy: -1)
                }
                // Interior layer: move the box, or draw when the pen is active.
                if penMode {
                    Color.white.opacity(0.001)
                        .frame(width: display.width, height: display.height)
                        .position(x: display.midX, y: display.midY)
                        .gesture(penGesture(display: display))
                } else {
                    Color.white.opacity(0.001)
                        .frame(width: box.width, height: box.height)
                        .position(x: box.midX, y: box.midY)
                        .gesture(cropDrag(.move, display: display))
                        .accessibilityLabel("裁剪框，拖动移动")
                    edgeHandle(at: CGPoint(x: box.midX, y: box.minY), horizontal: true,
                               handle: .top, label: "上边", display: display)
                    edgeHandle(at: CGPoint(x: box.midX, y: box.maxY), horizontal: true,
                               handle: .bottom, label: "下边", display: display)
                    edgeHandle(at: CGPoint(x: box.minX, y: box.midY), horizontal: false,
                               handle: .left, label: "左边", display: display)
                    edgeHandle(at: CGPoint(x: box.maxX, y: box.midY), horizontal: false,
                               handle: .right, label: "右边", display: display)
                    cornerHit(at: CGPoint(x: box.minX, y: box.minY), handle: .topLeft,
                              label: "左上角", display: display)
                    cornerHit(at: CGPoint(x: box.maxX, y: box.minY), handle: .topRight,
                              label: "右上角", display: display)
                    cornerHit(at: CGPoint(x: box.maxX, y: box.maxY), handle: .bottomRight,
                              label: "右下角", display: display)
                    cornerHit(at: CGPoint(x: box.minX, y: box.maxY), handle: .bottomLeft,
                              label: "左下角", display: display)
                }
            }
        }
    }

    private func strokesCanvas(display: CGRect, size: CGSize) -> some View {
        Canvas { ctx, _ in
            for stroke in strokes + (current.map { [$0] } ?? []) {
                guard stroke.points.count > 1 else { continue }
                var path = Path()
                path.move(to: CGPoint(
                    x: display.minX + stroke.points[0].x * display.width,
                    y: display.minY + stroke.points[0].y * display.height))
                for p in stroke.points.dropFirst() {
                    path.addLine(to: CGPoint(
                        x: display.minX + p.x * display.width,
                        y: display.minY + p.y * display.height))
                }
                ctx.stroke(path, with: .color(stroke.color),
                           style: StrokeStyle(lineWidth: stroke.width,
                                              lineCap: .round,
                                              lineJoin: .round))
            }
        }
        .frame(width: size.width, height: size.height)
        .allowsHitTesting(false)
    }

    private func gridLines(box: CGRect) -> some View {
        Path { p in
            for i in 1...2 {
                let x = box.minX + box.width * CGFloat(i) / 3
                p.move(to: CGPoint(x: x, y: box.minY))
                p.addLine(to: CGPoint(x: x, y: box.maxY))
                let y = box.minY + box.height * CGFloat(i) / 3
                p.move(to: CGPoint(x: box.minX, y: y))
                p.addLine(to: CGPoint(x: box.maxX, y: y))
            }
        }
        .stroke(Color.white.opacity(penMode ? 0.12 : (isDraggingCrop ? 0.55 : 0.3)),
                lineWidth: 1)
        .allowsHitTesting(false)
    }

    private func cornerBracket(at point: CGPoint, dx: CGFloat, dy: CGFloat) -> some View {
        Path { p in
            p.move(to: CGPoint(x: point.x + dx * 24, y: point.y))
            p.addLine(to: point)
            p.addLine(to: CGPoint(x: point.x, y: point.y + dy * 24))
        }
        .stroke(Color.white,
                style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
        .shadow(color: .black.opacity(0.45), radius: 3, y: 1)
        .allowsHitTesting(false)
    }

    private func edgeHandle(at point: CGPoint, horizontal: Bool, handle: CropHandle,
                            label: String, display: CGRect) -> some View {
        ZStack {
            Capsule()
                .fill(Color.white)
                .frame(width: horizontal ? 38 : 6, height: horizontal ? 6 : 38)
                .shadow(color: .black.opacity(0.45), radius: 3, y: 1)
            Color.white.opacity(0.001)
                .frame(width: horizontal ? 72 : 44, height: horizontal ? 44 : 72)
        }
        .position(point)
        .gesture(cropDrag(handle, display: display))
        .accessibilityLabel("裁剪\(label)，拖动调整")
    }

    private func cornerHit(at point: CGPoint, handle: CropHandle,
                           label: String, display: CGRect) -> some View {
        Circle()
            .fill(Color.white.opacity(0.001))
            .frame(width: 52, height: 52)
            .position(point)
            .gesture(cropDrag(handle, display: display))
            .accessibilityLabel("裁剪\(label)，拖动调整")
    }

    // MARK: Toolbars (rounded capsules, soft shadows)

    private var capsuleBackground: some View {
        Capsule()
            .fill(Color.twSecondaryBackground.opacity(0.92))
            .overlay(Capsule().stroke(Color.white.opacity(0.14), lineWidth: 1))
            .shadow(color: .black.opacity(0.4), radius: 16, y: 6)
    }

    private var mainBar: some View {
        HStack(spacing: 8) {
            toolButton(title: "重置框", icon: "crop", active: false) {
                withAnimation(.easeInOut(duration: 0.2)) {
                    crop = CGRect(x: 0, y: 0, width: 1, height: 1)
                    aspect = nil
                }
            }
            toolButton(title: "旋转", icon: "rotate.right", active: false) { rotate() }
            toolButton(title: "画笔",
                       icon: penMode ? "pencil.tip.crop.circle.fill" : "pencil.tip",
                       active: penMode) { penMode.toggle() }
        }
        .padding(8)
        .background(capsuleBackground)
        .environment(\.colorScheme, .dark)
    }

    private func toolButton(title: String, icon: String, active: Bool,
                            action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 3) {
                Image(systemName: icon)
                    .font(.system(size: 17, weight: .medium))
                Text(title).font(.caption2)
            }
            .foregroundStyle(Color.white)
            .frame(minWidth: 60)
            .padding(.vertical, 8)
            .padding(.horizontal, 8)
            .background(
                Capsule()
                    .fill(active ? Color.accentColor : Color.white.opacity(0.08))
                    .shadow(color: active ? Color.accentColor.opacity(0.45) : .clear,
                            radius: 8, y: 3))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
    }

    private var aspectBar: some View {
        let presets: [(String, Double?)] = [
            ("自由", nil),
            ("原图", Double(image.size.width / max(image.size.height, 1))),
            ("1:1", 1),
            ("4:3", 4.0 / 3.0),
            ("16:9", 16.0 / 9.0),
            ("3:4", 3.0 / 4.0),
            ("9:16", 9.0 / 16.0),
        ]
        return ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(presets, id: \.0) { name, value in
                    let selected = isSelectedAspect(value)
                    Button { applyAspect(value) } label: {
                        Text(name)
                            .font(.subheadline.weight(selected ? .semibold : .regular))
                            .foregroundStyle(Color.white)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 9)
                            .background(
                                Capsule()
                                    .fill(selected ? Color.accentColor
                                                   : Color.white.opacity(0.14))
                                    .shadow(color: selected
                                                ? Color.accentColor.opacity(0.45)
                                                : .black.opacity(0.25),
                                            radius: 8, y: 3))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("裁剪比例 \(name)")
                }
            }
            .padding(.horizontal, 4)
            .padding(.vertical, 6)
        }
    }

    private var annotationBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 12) {
                ForEach([Color.red, .yellow, .green, .blue, .white, .black],
                        id: \.self) { c in
                    Button { penColor = c } label: {
                        Circle()
                            .fill(c)
                            .frame(width: 26, height: 26)
                            .overlay(Circle().stroke(
                                penColor == c ? Color.white : Color.white.opacity(0.25),
                                lineWidth: penColor == c ? 3 : 1))
                            .shadow(color: .black.opacity(0.35), radius: 4, y: 2)
                            .scaleEffect(penColor == c ? 1.15 : 1)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("画笔颜色")
                }
                Divider()
                    .frame(height: 26)
                    .overlay(Color.white.opacity(0.2))
                ForEach([CGFloat(3), 5, 9], id: \.self) { w in
                    Button { penWidth = w } label: {
                        Circle()
                            .fill(penColor == .black ? Color.white : penColor)
                            .frame(width: w + 3, height: w + 3)
                            .frame(width: 32, height: 32)
                            .background(
                                Circle().fill(penWidth == w
                                              ? Color.white.opacity(0.22)
                                              : Color.white.opacity(0.06)))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("画笔粗细 \(Int(w))")
                }
                Button { _ = strokes.popLast() } label: {
                    Image(systemName: "arrow.uturn.backward")
                        .font(.system(size: 15, weight: .medium))
                        .foregroundStyle(Color.white)
                        .frame(width: 34, height: 34)
                        .background(Circle().fill(Color.white.opacity(0.1)))
                }
                .buttonStyle(.plain)
                .disabled(strokes.isEmpty)
                .opacity(strokes.isEmpty ? 0.35 : 1)
                .accessibilityLabel("撤销标注")
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 12)
        }
        .background(capsuleBackground)
        .environment(\.colorScheme, .dark)
        .animation(.easeInOut(duration: 0.18), value: penColor)
        .animation(.easeInOut(duration: 0.18), value: penWidth)
    }

    // MARK: Geometry helpers

    private func fittedRect(in size: CGSize) -> CGRect {
        let iw = max(image.size.width, 1), ih = max(image.size.height, 1)
        let scale = min(size.width / iw, size.height / ih)
        let w = iw * scale, h = ih * scale
        return CGRect(x: (size.width - w) / 2, y: (size.height - h) / 2,
                      width: w, height: h)
    }

    private func cropDisplayRect(_ display: CGRect) -> CGRect {
        CGRect(x: display.minX + crop.minX * display.width,
               y: display.minY + crop.minY * display.height,
               width: crop.width * display.width,
               height: crop.height * display.height)
    }

    private func clamp(_ v: CGFloat, _ lo: CGFloat, _ hi: CGFloat) -> CGFloat {
        min(max(v, lo), max(lo, hi))
    }

    private func isSelectedAspect(_ value: Double?) -> Bool {
        switch (aspect, value) {
        case (nil, nil): return true
        case let (a?, v?): return abs(a - v) < 0.001
        default: return false
        }
    }

    private func applyAspect(_ value: Double?) {
        aspect = value
        guard let ratio = normalizedRatio else { return }
        // Largest box of this ratio that fits the image, centered on the old box.
        let w = min(1, ratio)
        let h = w / ratio
        withAnimation(.easeInOut(duration: 0.2)) {
            crop = CGRect(x: clamp(crop.midX - w / 2, 0, 1 - w),
                          y: clamp(crop.midY - h / 2, 0, 1 - h),
                          width: w, height: h)
        }
    }

    // MARK: Gestures

    private func cropDrag(_ handle: CropHandle, display: CGRect) -> some Gesture {
        DragGesture(minimumDistance: 0)
            .onChanged { v in
                if dragStart == nil {
                    dragStart = crop
                    isDraggingCrop = true
                }
                guard let start = dragStart else { return }
                crop = adjustedCrop(handle: handle, start: start,
                                    dx: v.translation.width / max(display.width, 1),
                                    dy: v.translation.height / max(display.height, 1),
                                    display: display)
            }
            .onEnded { _ in
                dragStart = nil
                isDraggingCrop = false
            }
    }

    private func penGesture(display: CGRect) -> some Gesture {
        DragGesture(minimumDistance: 0)
            .onChanged { v in
                // The pen layer is placed with .position, which makes the
                // gesture's local space the whole canvas, not the image rect:
                // location must be offset by the displayed image's origin
                // before normalizing, or ink lands shifted by that origin
                // (far right for portrait images letterboxed on the sides).
                let p = CGPoint(
                    x: clamp((v.location.x - display.minX) / max(display.width, 1), 0, 1),
                    y: clamp((v.location.y - display.minY) / max(display.height, 1), 0, 1))
                if current == nil {
                    current = Stroke(points: [p], color: penColor, width: penWidth)
                } else {
                    current?.points.append(p)
                }
            }
            .onEnded { _ in
                if var current {
                    // A tap leaves a dot: duplicate the lone point so the
                    // round-cap stroke renders.
                    if current.points.count == 1 {
                        current.points.append(current.points[0])
                    }
                    strokes.append(current)
                }
                current = nil
            }
    }

    private func adjustedCrop(handle: CropHandle, start: CGRect,
                              dx: CGFloat, dy: CGFloat, display: CGRect) -> CGRect {
        let minW = max(0.05, 44 / max(display.width, 1))
        let minH = max(0.05, 44 / max(display.height, 1))
        if handle == .move {
            return CGRect(x: clamp(start.minX + dx, 0, 1 - start.width),
                          y: clamp(start.minY + dy, 0, 1 - start.height),
                          width: start.width, height: start.height)
        }
        if let ratio = normalizedRatio {
            return aspectAdjusted(handle: handle, start: start, dx: dx, dy: dy,
                                  ratio: ratio, minW: minW, minH: minH)
        }
        var x0 = start.minX, x1 = start.maxX, y0 = start.minY, y1 = start.maxY
        switch handle {
        case .topLeft: x0 += dx; y0 += dy
        case .top: y0 += dy
        case .topRight: x1 += dx; y0 += dy
        case .right: x1 += dx
        case .bottomRight: x1 += dx; y1 += dy
        case .bottom: y1 += dy
        case .bottomLeft: x0 += dx; y1 += dy
        case .left: x0 += dx
        case .move: break
        }
        x0 = clamp(x0, 0, start.maxX - minW)
        x1 = clamp(x1, start.minX + minW, 1)
        y0 = clamp(y0, 0, start.maxY - minH)
        y1 = clamp(y1, start.minY + minH, 1)
        // A corner drag can move both edges past each other only via clamping
        // against the start rect, so the result always keeps min size.
        if x1 - x0 < minW { x1 = min(1, x0 + minW) }
        if y1 - y0 < minH { y1 = min(1, y0 + minH) }
        return CGRect(x: x0, y: y0, width: x1 - x0, height: y1 - y0)
    }

    /// Aspect-locked drag: corners anchor the opposite corner, edges keep the
    /// opposite edge fixed and re-center on the other axis.
    private func aspectAdjusted(handle: CropHandle, start: CGRect,
                                dx: CGFloat, dy: CGFloat, ratio: CGFloat,
                                minW: CGFloat, minH: CGFloat) -> CGRect {
        let floorW = max(minW, minH * ratio)
        switch handle {
        case .topLeft, .topRight, .bottomRight, .bottomLeft:
            let leftSide = handle == .topLeft || handle == .bottomLeft
            let topSide = handle == .topLeft || handle == .topRight
            let anchorX = leftSide ? start.maxX : start.minX
            let anchorY = topSide ? start.maxY : start.minY
            let widthFromX = start.width + (leftSide ? -dx : dx)
            let widthFromY = (start.height + (topSide ? -dy : dy)) * ratio
            let availW = leftSide ? anchorX : 1 - anchorX
            let availH = topSide ? anchorY : 1 - anchorY
            let capW = min(availW, availH * ratio)
            let w = clamp(max(widthFromX, widthFromY), min(floorW, capW), capW)
            let h = w / ratio
            return CGRect(x: leftSide ? anchorX - w : anchorX,
                          y: topSide ? anchorY - h : anchorY,
                          width: w, height: h)
        case .left, .right:
            let leftSide = handle == .left
            let fixedX = leftSide ? start.maxX : start.minX
            let availW = leftSide ? fixedX : 1 - fixedX
            let capW = min(availW, ratio)
            let w = clamp(start.width + (leftSide ? -dx : dx),
                          min(floorW, capW), capW)
            let h = w / ratio
            return CGRect(x: leftSide ? fixedX - w : fixedX,
                          y: clamp(start.midY - h / 2, 0, 1 - h),
                          width: w, height: h)
        case .top, .bottom:
            let topSide = handle == .top
            let fixedY = topSide ? start.maxY : start.minY
            let availH = topSide ? fixedY : 1 - fixedY
            let capH = min(availH, 1 / ratio)
            let h = clamp(start.height + (topSide ? -dy : dy),
                          min(max(minH, minW / ratio), capH), capH)
            let w = h * ratio
            return CGRect(x: clamp(start.midX - w / 2, 0, 1 - w),
                          y: topSide ? fixedY - h : fixedY,
                          width: w, height: h)
        case .move:
            return start
        }
    }

    // MARK: Rotate / render

    private func rotate() {
        let size = CGSize(width: image.size.height, height: image.size.width)
        let renderer = UIGraphicsImageRenderer(size: size)
        let old = image
        image = renderer.image { ctx in
            ctx.cgContext.translateBy(x: size.width / 2, y: size.height / 2)
            ctx.cgContext.rotate(by: .pi / 2)
            old.draw(in: CGRect(x: -old.size.width / 2,
                                y: -old.size.height / 2,
                                width: old.size.width,
                                height: old.size.height))
        }
        // 90° clockwise: (x, y) -> (1 - y, x) for box, ink, and locked aspect.
        crop = CGRect(x: 1 - crop.maxY, y: crop.minX,
                      width: crop.height, height: crop.width)
        strokes = strokes.map { stroke in
            var s = stroke
            s.points = stroke.points.map { CGPoint(x: 1 - $0.y, y: $0.x) }
            return s
        }
        if let a = aspect { aspect = 1 / a }
    }

    private func render() -> UIImage {
        let iw = image.size.width, ih = image.size.height
        let cx = crop.minX * iw, cy = crop.minY * ih
        let cw = max(crop.width * iw, 1), ch = max(crop.height * ih, 1)
        let renderer = UIGraphicsImageRenderer(size: CGSize(width: cw, height: ch))
        return renderer.image { _ in
            image.draw(at: CGPoint(x: -cx, y: -cy))
            for stroke in strokes where stroke.points.count > 1 {
                let path = UIBezierPath()
                path.move(to: CGPoint(x: stroke.points[0].x * iw - cx,
                                      y: stroke.points[0].y * ih - cy))
                for p in stroke.points.dropFirst() {
                    path.addLine(to: CGPoint(x: p.x * iw - cx, y: p.y * ih - cy))
                }
                path.lineWidth = stroke.width * iw / 400
                path.lineCapStyle = .round
                path.lineJoinStyle = .round
                UIColor(stroke.color).setStroke()
                path.stroke()
            }
        }
    }
}
