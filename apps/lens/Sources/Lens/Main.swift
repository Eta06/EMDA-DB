import AppKit
import LensCore
import SwiftUI

@main
enum LensMain {
    @MainActor
    static func main() {
        let arguments = CommandLine.arguments
        if arguments.contains("--check-runtime") {
            RuntimeCheck.run()
        }
        if arguments.contains("--check-accessibility") {
            AccessibilityCheck.run()
        }
        if arguments.contains("--export-icon") {
            guard let output = value(after: "--export-icon", in: arguments) else {
                FileHandle.standardError.write(Data("usage: Lens --export-icon <Lens.iconset>\n".utf8))
                exit(64)
            }
            IconExport.run(to: URL(fileURLWithPath: output))
        }
        guard arguments.contains("--snapshot") || arguments.contains("--snapshot-theme") else {
            LensApp.main()
            return
        }
        // Dark unless asked otherwise, never the system setting, so output is reproducible.
        let theme: AppearanceChoice? = arguments.contains("--snapshot-theme")
            ? value(after: "--snapshot-theme", in: arguments).flatMap(AppearanceChoice.init) : .dark
        guard let output = value(after: "--snapshot", in: arguments), let theme, theme != .system else {
            FileHandle.standardError.write(
                Data("usage: Lens --snapshot <output.png> [--snapshot-theme light|dark]\n".utf8))
            exit(64)
        }
        Snapshot.render(to: URL(fileURLWithPath: output), theme: theme)
    }

    private static func value(after flag: String, in arguments: [String]) -> String? {
        guard let index = arguments.firstIndex(of: flag), arguments.indices.contains(index + 1),
              !arguments[index + 1].hasPrefix("--") else { return nil }
        return arguments[index + 1]
    }
}

struct LensApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var store = ProfileStore(fileURL: ProfileStore.defaultFileURL)
    @StateObject private var session = SessionModel(bridge: ProcessBridge())
    @StateObject private var theme = ThemeController()

    var body: some Scene {
        Window("Lens", id: "main") {
            RootView(store: store, session: session, theme: theme)
                .onAppear { theme.apply() }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1080, height: 820)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Connection") { store.add() }
                    .keyboardShortcut("n")
                Button("Duplicate Connection") { store.duplicateSelected() }
                    .keyboardShortcut("d")
            }
            CommandGroup(before: .toolbar) {
                Picker("Appearance", selection: $theme.choice) {
                    ForEach(AppearanceChoice.allCases) { Text($0.title).tag($0) }
                }
            }
            CommandMenu("Connection") {
                Button("Disconnect") { session.disconnect() }
                    .keyboardShortcut("d", modifiers: [.command, .shift])
                Button("Previous Profile") { store.step(-1) }
                    .keyboardShortcut("[", modifiers: [.command, .shift])
                Button("Next Profile") { store.step(1) }
                    .keyboardShortcut("]", modifiers: [.command, .shift])
            }
        }
    }
}

extension ProfileStore {
    /// Selects a neighboring profile, wrapping around at either end.
    func step(_ offset: Int) {
        let ids = profiles.map(\.id)
        guard let index = ids.firstIndex(of: selectedID) else { return }
        selectedID = ids[(index + offset + ids.count) % ids.count]
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationWillFinishLaunching(_ notification: Notification) {
        // A SwiftPM executable has no bundle, so opt in to the Dock and keyboard focus.
        NSApp.setActivationPolicy(.regular)
        // Before the first window, so it never flashes in the wrong theme.
        ThemeController().apply()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.applicationIconImage = LensMark.applicationIcon()
        NSApp.activate()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}
