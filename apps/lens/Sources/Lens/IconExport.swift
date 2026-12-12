import AppKit

/// `Lens --export-icon <Lens.iconset>`: writes the PNGs that `iconutil` turns into `Lens.icns`.
@MainActor
enum IconExport {
    static func run(to directory: URL) -> Never {
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            for points in [16, 32, 128, 256, 512] {
                for (scale, suffix) in [(1, ""), (2, "@2x")] {
                    guard let image = LensMark.iconImage(pixels: points * scale),
                          let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])
                    else {
                        throw CocoaError(.fileWriteUnknown)
                    }
                    try png.write(to: directory.appendingPathComponent("icon_\(points)x\(points)\(suffix).png"))
                }
            }
        } catch {
            FileHandle.standardError.write(Data("Icon export failed: \(error.localizedDescription)\n".utf8))
            exit(1)
        }
        exit(0)
    }
}
