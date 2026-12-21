import AppKit
import SwiftUI

/// The Lens app mark: a lens over three records, the middle one in focus, on a mint tile.
/// Drawn with SwiftUI `Path` primitives rather than `Canvas` so macOS never allocates a
/// RenderBox Metal layer (`RBLayer`), which aborts on paravirtualized GPUs whose Metal
/// device reports a nil target device architecture.
struct LensMark: View {
    var size: CGFloat = 32

    var body: some View {
        let unit = size / 32
        let ring = Path(ellipseIn: CGRect(x: 6.5 * unit, y: 6.5 * unit, width: 15 * unit, height: 15 * unit))
        ZStack {
            ring.fill(.white.opacity(0.35))
            ring.stroke(Theme.brandInk, lineWidth: 2 * unit)
            segment(19.6, 19.6, 24.8, 24.8, unit: unit)
                .stroke(Theme.brandInk, style: StrokeStyle(lineWidth: 2.8 * unit, lineCap: .round))
            segment(11.8, 10.8, 16.2, 10.8, unit: unit)
                .stroke(Theme.brandInk.opacity(0.45), style: StrokeStyle(lineWidth: 1.3 * unit, lineCap: .round))
            segment(10.6, 14, 17.4, 14, unit: unit)
                .stroke(Theme.brandInk, style: StrokeStyle(lineWidth: 1.9 * unit, lineCap: .round))
            segment(11.8, 17.2, 14.8, 17.2, unit: unit)
                .stroke(Theme.brandInk.opacity(0.45), style: StrokeStyle(lineWidth: 1.3 * unit, lineCap: .round))
        }
        .frame(width: size, height: size)
        .background(
            LinearGradient(colors: [Theme.brandTop, Theme.brandBottom], startPoint: .top, endPoint: .bottom),
            in: RoundedRectangle(cornerRadius: size * 0.225, style: .continuous))
        .accessibilityHidden(true)
    }

    private func segment(_ x1: CGFloat, _ y1: CGFloat, _ x2: CGFloat, _ y2: CGFloat, unit: CGFloat) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: x1 * unit, y: y1 * unit))
        path.addLine(to: CGPoint(x: x2 * unit, y: y2 * unit))
        return path
    }

    @MainActor
    static func applicationIcon() -> NSImage? {
        iconImage(pixels: 1024).map { NSImage(cgImage: $0, size: NSSize(width: 512, height: 512)) }
    }

    /// The app icon, exactly `pixels` square. The Dock and Finder icons both come from here.
    /// It is drawn into a CoreGraphics context so antialiasing stays deterministic from one
    /// process to the next without invoking Metal-backed rendering.
    @MainActor
    static func iconImage(pixels: Int) -> CGImage? {
        guard let space = CGColorSpace(name: CGColorSpace.sRGB),
              let context = CGContext(
                  data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0,
                  space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        else { return nil }
        // The mark with the standard icon margin, on a 512 point canvas.
        let scale = CGFloat(pixels) / 512
        ImageRenderer(content: LensMark(size: 412).padding(50)).render(rasterizationScale: scale) { _, draw in
            context.scaleBy(x: scale, y: scale)
            draw(context)
        }
        return context.makeImage()
    }
}

/// A lens held over rows of records. Rows under the lens are magnified; `active` sweeps it.
struct LensScan: View {
    enum Content { case records, nothing }

    var active = false
    var content = Content.records
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let rows: [(x: CGFloat, y: CGFloat, width: CGFloat)] = [
        (8, 14, 70), (8, 29, 92), (8, 44, 84), (8, 59, 96), (8, 74, 52),
    ]

    private static let rowsPath: Path = {
        var path = Path()
        for row in rows {
            let bar = CGRect(x: row.x, y: row.y - 2.5, width: row.width, height: 5)
            path.addPath(Path(roundedRect: bar, cornerRadius: 2.5))
        }
        return path
    }()

    var body: some View {
        let moving = active && !reduceMotion
        TimelineView(.animation(minimumInterval: nil, paused: !moving)) { timeline in
            let time = timeline.date.timeIntervalSinceReferenceDate
            let center = moving
                ? CGPoint(x: 52 + 26 * sin(time * 2.2), y: 42 + 14 * sin(time * 3.1))
                : CGPoint(x: 64, y: 44)
            illustration(lens: center)
        }
        .frame(width: 112, height: 88)
        .accessibilityHidden(true)
    }

    private func illustration(lens center: CGPoint) -> some View {
        let radius: CGFloat = 20
        let ring = Path(ellipseIn: CGRect(
            x: center.x - radius, y: center.y - radius, width: radius * 2, height: radius * 2))
        let magnified = CGAffineTransform(translationX: center.x, y: center.y)
            .scaledBy(x: 1.35, y: 1.35)
            .translatedBy(x: -center.x, y: -center.y)
        var handle = Path()
        handle.move(to: CGPoint(x: center.x + radius * 0.78, y: center.y + radius * 0.78))
        handle.addLine(to: CGPoint(x: center.x + radius * 1.32, y: center.y + radius * 1.32))

        return ZStack {
            Self.rowsPath.fill(Theme.tertiary.opacity(0.28))
            ring.fill(Theme.accentSoft)
            if content == .records {
                Self.rowsPath
                    .applying(magnified)
                    .fill(Theme.accent)
                    .clipShape(FixedPath(path: ring))
            }
            ring.stroke(Theme.accent, lineWidth: 3)
            handle.stroke(Theme.accent, style: StrokeStyle(lineWidth: 5, lineCap: .round))
        }
    }
}

private struct FixedPath: Shape {
    let path: Path
    func path(in rect: CGRect) -> Path { path }
}
