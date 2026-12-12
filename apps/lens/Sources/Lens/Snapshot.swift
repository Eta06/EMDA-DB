import AppKit
import LensCore
import SwiftUI

/// Renders the main window's view hierarchy to a PNG without capturing the screen.
/// Uses a fixed blank profile in memory: no saved connections are read and nothing connects.
@MainActor
enum Snapshot {
    static func render(to url: URL, theme choice: AppearanceChoice) {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        let theme = ThemeController(fixed: choice)
        theme.apply()

        let blank = ConnectionProfile(id: UUID(uuid: (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1)))
        let store = ProfileStore(fileURL: nil, blank: blank)
        let session = SessionModel(bridge: ProcessBridge())

        let size = NSSize(width: 1080, height: 820)
        let window = NSWindow(
            contentRect: NSRect(origin: .zero, size: size), styleMask: [.titled, .fullSizeContentView],
            backing: .buffered, defer: false)
        window.appearance = choice.appearance
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        let view = NSHostingView(rootView: RootView(store: store, session: session, theme: theme))
        view.frame = NSRect(origin: .zero, size: size)
        window.contentView = view
        view.layoutSubtreeIfNeeded()
        // Let SwiftUI finish its deferred layout and entrance transitions.
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.8))
        view.layoutSubtreeIfNeeded()

        guard let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { fail("no bitmap") }
        view.cacheDisplay(in: view.bounds, to: bitmap)
        guard let png = bitmap.representation(using: .png, properties: [:]) else { fail("no PNG data") }
        do { try png.write(to: url) } catch { fail(error.localizedDescription) }
        exit(0)
    }

    private static func fail(_ reason: String) -> Never {
        FileHandle.standardError.write(Data("Snapshot failed: \(reason)\n".utf8))
        exit(1)
    }
}
