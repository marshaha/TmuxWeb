import SwiftUI
import ImageIO

/// Shared, allocation-free formatting + image decoding.
/// Perf rule (2026-12-23): formatters are expensive to create;
/// never build one per row / per body pass.
enum SharedFormat {
    // DateFormatter is thread-safe for formatting since iOS 7
    // when not mutated after creation.
    static let monthDayTime: DateFormatter = {
        let f = DateFormatter(); f.dateFormat = "M/d HH:mm"; return f
    }()
    static let shortDateTime: DateFormatter = {
        let f = DateFormatter()
        f.dateStyle = .short; f.timeStyle = .short; return f
    }()
    static let hourMinute: DateFormatter = {
        let f = DateFormatter(); f.dateFormat = "HH:mm"; return f
    }()
    static let monthDayHourMinute: DateFormatter = {
        let f = DateFormatter(); f.dateFormat = "MM-dd HH:mm"; return f
    }()
    static let photoStamp: DateFormatter = {
        let f = DateFormatter(); f.dateFormat = "yyyyMMdd-HHmmss"; return f
    }()
    static let relative: RelativeDateTimeFormatter = {
        let f = RelativeDateTimeFormatter()
        f.locale = Locale(identifier: "zh_CN")
        f.unitsStyle = .abbreviated
        return f
    }()
    static let byteCount: ByteCountFormatter = {
        let f = ByteCountFormatter()
        f.allowedUnits = [.useKB, .useMB, .useGB]
        f.countStyle = .file
        return f
    }()
    static let isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()
    static let isoPlain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
    static func parseISO(_ raw: String) -> Date? {
        isoFractional.date(from: raw) ?? isoPlain.date(from: raw)
    }
}

enum ImageDecode {
    /// Downsampled decode: a 48MP photo otherwise materializes a
    /// ~192MB bitmap on first draw. Cap the long edge; callers
    /// that truly need pixels (share/export) use original data.
    static func downsampled(_ data: Data, maxPixel: Int = 2048) -> UIImage? {
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixel,
            kCGImageSourceShouldCacheImmediately: true,
        ]
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let cg = CGImageSourceCreateThumbnailAtIndex(
                source, 0, options as CFDictionary) else {
            return UIImage(data: data)
        }
        return UIImage(cgImage: cg)
    }

    private static let cache = NSCache<NSString, UIImage>()
    static func cached(key: String) -> UIImage? {
        cache.object(forKey: key as NSString)
    }
    static func store(_ image: UIImage, key: String) {
        cache.setObject(image, forKey: key as NSString)
    }
}

/// Loading / empty-state quote: static table, index derived from
/// the calendar day — zero timers, zero network, one Text node.
/// One quote per day (每日格言), stable across appearances.
struct QuoteView: View {
    var label: String?
    var showSpinner = true

    private static let quotes: [(String, String)] = [
        ("我们登上并非我们所选择的舞台，演出并非我们所选择的剧本。", "爱比克泰德"),
        ("未经审视的人生不值得过。", "苏格拉底"),
        ("人是被判定为自由的。", "萨特"),
        ("知道自己无知，是智慧的开端。", "苏格拉底"),
        ("一切坚固的东西都烟消云散了。", "马克思"),
        ("幸福不是目标，而是副产品。", "爱默生"),
        ("我们所恐惧的，往往正是我们所渴望的。", "荣格"),
        ("时间是最伟大的作者，总能写出完美的结局。", "卓别林"),
        ("生活不是等待风暴过去，而是学会在雨中起舞。", "维维安·格林"),
        ("思想的深度，决定人生的高度。", "帕斯卡"),
        ("人不能两次踏入同一条河流。", "赫拉克利特"),
        ("重要的不是治愈，而是带着伤痛生活。", "加缪"),
        ("在隆冬，我终于知道，我身上有一个不可战胜的夏天。", "加缪"),
        ("阅读是随身携带的避难所。", "毛姆"),
        ("岁月不饶人，我亦未曾饶过岁月。", "木心"),
        ("心有猛虎，细嗅蔷薇。", "西格弗里德·萨松"),
        ("黑夜给了我黑色的眼睛，我却用它寻找光明。", "顾城"),
        ("面朝大海，春暖花开。", "海子"),
        ("人生如逆旅，我亦是行人。", "苏轼"),
        ("不畏浮云遮望眼，自缘身在最高层。", "王安石"),
        ("路漫漫其修远兮，吾将上下而求索。", "屈原"),
        ("知之者不如好之者，好之者不如乐之者。", "孔子"),
        ("上善若水，水善利万物而不争。", "老子"),
        ("吾生也有涯，而知也无涯。", "庄子"),
    ]

    private var quote: (String, String) {
        // Days since epoch in local time: same quote all day.
        let day = Calendar.current.ordinality(
            of: .day, in: .era, for: Date()) ?? 0
        return Self.quotes[abs(day) % Self.quotes.count]
    }

    var body: some View {
        VStack(spacing: 10) {
            if showSpinner { ProgressView() }
            if let label {
                Text(label).font(.caption).foregroundStyle(.secondary)
            }
            Text("「\(quote.0)」")
                .font(.callout)
                .multilineTextAlignment(.center)
                .foregroundStyle(.secondary)
            Text("—— \(quote.1)")
                .font(.caption2).foregroundStyle(.tertiary)
        }
        .padding(.horizontal, 32)
        .frame(maxWidth: .infinity)
    }
}

struct ShareTextBox: Identifiable {
    let text: String
    var id: String { String(text.hashValue) }
}

struct TextShareSheet: UIViewControllerRepresentable {
    let text: String
    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [text], applicationActivities: nil)
    }
    func updateUIViewController(_ vc: UIActivityViewController, context: Context) {}
}
