import AppKit
import LensCore
import SwiftUI

/// `Lens --check-accessibility`: mounts Lens views offscreen with an in-memory store and
/// stub bridge (no saved profiles, no network), then verifies the live AppKit/SwiftUI
/// accessibility tree, multiline Tab navigation, and theme contrast across appearances.
@MainActor
enum AccessibilityCheck {
    private static let token = String(repeating: "ab", count: 32)

    static func run() -> Never {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        app.finishLaunching()
        _ = app.perform(
            NSSelectorFromString("accessibilitySetValue:forAttribute:"),
            with: NSNumber(value: true),
            with: "AXEnhancedUserInterface")

        var failures: [String] = []
        checkThemeContrast(&failures)
        checkEditableCodeTabNavigation(&failures)

        Task { @MainActor in
            await checkConnectionAccessibility(&failures)
            await checkWorkspacesAccessibility(&failures)
            if failures.isEmpty {
                print("accessibility ok")
                exit(0)
            }
            for failure in failures {
                FileHandle.standardError.write(Data("accessibility check failed: \(failure)\n".utf8))
            }
            exit(1)
        }
        RunLoop.main.run()
        exit(1)
    }

    // MARK: - Connection & Sidebar

    private static func checkConnectionAccessibility(_ failures: inout [String]) async {
        let bridge = StubBridge(responses: [
            .connect: BridgeResponse(ok: false, error: "denied \(token)"),
        ])
        let profile = ConnectionProfile(
            id: UUID(uuid: (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2)),
            name: "Local")
        let store = ProfileStore(fileURL: nil, blank: profile)
        let session = SessionModel(bridge: bridge)
        let theme = ThemeController(fixed: .light)

        let host = mount(RootView(store: store, session: session, theme: theme))
        let initial = collectNodes(host.view)

        requireNode(initial, role: "AXHeading", text: "Connections", context: "sidebar", into: &failures)
        requireNode(initial, role: "AXButton", text: "New connection", context: "sidebar", into: &failures)
        requireNode(initial, role: "AXHeading", text: "Server", context: "connection form", into: &failures)
        requireNode(initial, role: "AXHeading", text: "Access", context: "connection form", into: &failures)
        requireNode(initial, role: "AXButton", text: "Choose CA certificate", context: "connection form", into: &failures)
        requireNode(initial, role: "AXButton", text: "Connect", context: "connection form", into: &failures)

        for fieldLabel in [
            "Connection name", "IP address", "Port", "TLS server name", "CA certificate",
            "Project", "Credential ID", "Readable prefix", "Access token",
        ] {
            requireLabel(initial, label: fieldLabel, context: "connection form", into: &failures)
        }
        requireValueContaining(initial, label: "Connection route", substring: "incomplete", context: "connection route", into: &failures)
        requireHelpContaining(
            initial, label: "TLS server name", substring: "The name on the server certificate",
            context: "TLS server name help", into: &failures)
        requireAnyText(initial, substring: "Not connected", context: "status pill", into: &failures)
        requireAnyText(initial, substring: "Appearance", context: "appearance switch", into: &failures)

        // Trigger validation hints on invalid fields.
        session.connect(profile)
        tick()
        let invalid = collectNodes(host.view)
        requireHelpContaining(invalid, label: "IP address", substring: "IPv4 or IPv6", context: "invalid host hint", into: &failures)
        requireHelpContaining(
            invalid, label: "TLS server name", substring: "name on the server certificate",
            context: "invalid TLS server name hint", into: &failures)
        requireHelpContaining(invalid, label: "Access token", substring: "64 hexadecimal", context: "invalid token hint", into: &failures)

        // Trigger a bridge failure carrying the token and verify ErrorBanner scrubs it.
        var complete = profile
        complete.host = "127.0.0.1"
        complete.serverName = "localhost"
        complete.caFile = readableFilePath()
        complete.project = "app"
        store.update(complete)
        session.token = token
        session.connect(complete)
        await session.settle()
        tick()
        let errored = collectNodes(host.view)
        requireValueContaining(errored, label: "Error", substring: "denied ••••", context: "connection error banner", into: &failures)
        if errored.contains(where: { $0.contains(token) }) {
            failures.append("connection error banner exposed the access token in the accessibility tree")
        }
    }

    // MARK: - Workspaces (Keys, KeyBrowser, Documents, SQL)

    private static func checkWorkspacesAccessibility(_ failures: inout [String]) async {
        let bridge = StubBridge(responses: [
            .connect: BridgeResponse(ok: true),
            .get: BridgeResponse(ok: true, value: "hello world"),
            .keys: BridgeResponse(ok: true, keys: ["users/1", "users/2"], next: "users/2"),
        ])
        let profile = ConnectionProfile(
            id: UUID(uuid: (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3)),
            name: "Local", host: "127.0.0.1", port: "7443", serverName: "localhost",
            caFile: readableFilePath(), project: "app", credential: "operator")
        let store = ProfileStore(fileURL: nil, blank: profile)
        let session = SessionModel(bridge: bridge)
        let theme = ThemeController(fixed: .dark)
        session.token = token
        session.connect(profile)
        await session.settle()

        // Connected RootView -> WorkspaceView + Keys workspace.
        let workspaceHost = mount(RootView(store: store, session: session, theme: theme))
        let workspaceNodes = collectNodes(workspaceHost.view)
        requireAnyText(workspaceNodes, substring: "Connected", context: "connected status pill", into: &failures)
        requireNode(workspaceNodes, role: "AXButton", text: "Disconnect", context: "workspace header", into: &failures)
        requireValueContaining(workspaceNodes, label: "Endpoint", substring: "127.0.0.1:7443", context: "workspace header", into: &failures)
        requireValueContaining(workspaceNodes, label: "Project", substring: "app", context: "workspace header", into: &failures)
        requireValueContaining(workspaceNodes, label: "Credential", substring: "operator", context: "workspace header", into: &failures)
        requireAnyText(workspaceNodes, substring: "Workspace", context: "workspace picker", into: &failures)
        requireLabel(workspaceNodes, label: "Key", context: "keys workspace", into: &failures)
        requireNode(workspaceNodes, role: "AXButton", text: "Inspect", context: "keys workspace", into: &failures)
        requireNode(workspaceNodes, role: "AXButton", text: "Browse", context: "keys workspace", into: &failures)

        // Inspect a found key -> ValueView controls & read-only CodeTextView.
        session.inspect("users/1")
        await session.settle()
        tick()
        let foundNodes = collectNodes(workspaceHost.view)
        requireNode(foundNodes, role: "AXButton", text: "Refresh", context: "key value view", into: &failures)
        requireNode(foundNodes, role: "AXButton", text: "Copy value", context: "key value view", into: &failures)
        requireNode(foundNodes, role: "AXButton", text: "Edit", context: "key value view", into: &failures)
        requireNode(foundNodes, role: "AXButton", text: "Delete", context: "key value view", into: &failures)
        requireNode(foundNodes, role: "AXTextArea", text: "Value", context: "key value text view", into: &failures)

        // Missing key state -> Create this key action exposed.
        let missingBridge = StubBridge(responses: [
            .connect: BridgeResponse(ok: true),
            .get: BridgeResponse(ok: true, value: nil),
        ])
        let missingSession = SessionModel(bridge: missingBridge)
        missingSession.token = token
        missingSession.connect(profile)
        await missingSession.settle()
        let missingHost = mount(RootView(store: store, session: missingSession, theme: theme))
        missingSession.inspect("users/missing")
        await missingSession.settle()
        tick()
        let missingNodes = collectNodes(missingHost.view)
        requireNode(missingNodes, role: "AXButton", text: "Create this key", context: "missing key panel", into: &failures)

        // Uncertain write state -> Re-read action exposed.
        session.markUncertain(key: "users/1", message: "The change may or may not have applied. Re-read the key before editing it again.")
        tick()
        let uncertainNodes = collectNodes(workspaceHost.view)
        requireNode(uncertainNodes, role: "AXButton", text: "Re-read this key", context: "uncertain key panel", into: &failures)

        // KeyBrowser sheet view.
        let browserHost = mount(KeyBrowser(session: session) { _ in }, size: NSSize(width: 540, height: 490))
        await settleUI(browserHost.view)
        let browserNodes = collectNodes(browserHost.view)
        requireNode(browserNodes, role: "AXHeading", text: "Browse keys", context: "key browser", into: &failures)
        requireNode(browserNodes, role: "AXButton", text: "Close", context: "key browser", into: &failures)
        requireNode(browserNodes, role: "AXButton", text: "Previous", context: "key browser", into: &failures)
        requireNode(browserNodes, role: "AXButton", text: "Next", context: "key browser", into: &failures)
        requireNode(browserNodes, role: "AXButton", text: "users/1", context: "key browser row", into: &failures)
        requireHelpContaining(
            browserNodes, label: "users/1", substring: "Inspects this key and closes the browser.",
            context: "key browser row", into: &failures)

        // Documents workspace locator + disambiguated displayed document actions.
        let docsHost = mount(DocumentsPane(session: session, profile: profile))
        let docsNodes = collectNodes(docsHost.view)
        requireLabel(docsNodes, label: "Collection", context: "documents locator", into: &failures)
        requireLabel(docsNodes, label: "Document ID", context: "documents locator", into: &failures)
        requireNode(docsNodes, role: "AXButton", text: "Replace document at entered collection and ID", context: "documents locator", into: &failures)
        requireNode(docsNodes, role: "AXButton", text: "Delete document at entered collection and ID", context: "documents locator", into: &failures)
        requireNode(docsNodes, role: "AXButton", text: "New collection…", context: "documents locator", into: &failures)

        let docViewHost = mount(DocumentView(
            collection: "items", id: "42", document: "{\n  \"name\": \"İzmir\"\n}", date: Date(),
            refresh: {}, replace: {}, delete: {}, busy: false))
        let docViewNodes = collectNodes(docViewHost.view)
        requireNode(docViewNodes, role: "AXButton", text: "Copy document", context: "displayed document", into: &failures)
        requireNode(docViewNodes, role: "AXButton", text: "Replace displayed document", context: "displayed document", into: &failures)
        requireNode(docViewNodes, role: "AXButton", text: "Delete displayed document", context: "displayed document", into: &failures)
        requireNode(docViewNodes, role: "AXTextArea", text: "Document", context: "displayed document body", into: &failures)

        // SQL workspace + ResultTable headers and cell coordinates.
        let sqlHost = mount(SQLPane(session: session, profile: profile))
        let sqlNodes = collectNodes(sqlHost.view)
        requireNode(sqlNodes, role: "AXTextArea", text: "SQL statement", context: "SQL workspace", into: &failures)
        requireLabel(sqlNodes, label: "Parameters (JSON array)", context: "SQL workspace", into: &failures)
        requireNode(sqlNodes, role: "AXButton", text: "Run", context: "SQL workspace", into: &failures)
        requireNode(sqlNodes, role: "AXButton", text: "Run as write…", context: "SQL workspace", into: &failures)

        let tableHost = mount(ResultTable(
            columns: ["id", "note"],
            rows: [[.int("9223372036854775807"), .null]],
            date: Date()))
        let tableNodes = collectNodes(tableHost.view)
        requireNode(tableNodes, role: "AXHeading", text: "id", context: "SQL result header", into: &failures)
        requireNode(tableNodes, role: "AXHeading", text: "note", context: "SQL result header", into: &failures)
        requireValueContaining(tableNodes, label: "Row 1, id", substring: "9223372036854775807", context: "SQL result int64 cell", into: &failures)
        requireValueContaining(tableNodes, label: "Row 1, note", substring: "NULL", context: "SQL result null cell", into: &failures)
        requireNode(tableNodes, role: "AXButton", text: "Copy results", context: "SQL result table", into: &failures)
    }

    // MARK: - Multiline Editor Tab Navigation

    private static func checkEditableCodeTabNavigation(_ failures: inout [String]) {
        var draft = "SELECT 1"
        let binding = Binding(get: { draft }, set: { draft = $0 })
        let coordinator = EditableCodeTextView.Coordinator(text: binding)

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 400, height: 240), styleMask: [.titled],
            backing: .buffered, defer: false)
        let container = NSView(frame: NSRect(x: 0, y: 0, width: 400, height: 240))
        let previous = NSTextField(frame: NSRect(x: 10, y: 180, width: 120, height: 24))
        let scroll = NSTextView.scrollableTextView()
        scroll.frame = NSRect(x: 10, y: 60, width: 360, height: 100)
        let next = NSTextField(frame: NSRect(x: 10, y: 10, width: 120, height: 24))
        container.addSubview(previous)
        container.addSubview(scroll)
        container.addSubview(next)
        window.contentView = container

        guard let textView = scroll.documentView as? NSTextView else {
            failures.append("EditableCodeTextView did not create an NSTextView")
            return
        }
        textView.delegate = coordinator
        textView.string = draft
        textView.setAccessibilityLabel("SQL statement")
        previous.nextKeyView = textView
        textView.nextKeyView = next
        next.nextKeyView = previous

        _ = window.makeFirstResponder(textView)
        let handledTab = coordinator.textView(textView, doCommandBy: #selector(NSResponder.insertTab(_:)))
        if !handledTab {
            failures.append("EditableCodeTextView did not intercept Tab for keyboard navigation")
        }
        if draft != "SELECT 1" || textView.string != "SELECT 1" {
            failures.append("Tab modified the multiline editor draft")
        }
        if window.firstResponder === textView {
            failures.append("Tab did not move focus out of EditableCodeTextView")
        }

        _ = window.makeFirstResponder(textView)
        let handledBacktab = coordinator.textView(textView, doCommandBy: #selector(NSResponder.insertBacktab(_:)))
        if !handledBacktab {
            failures.append("EditableCodeTextView did not intercept Shift-Tab for keyboard navigation")
        }
        if draft != "SELECT 1" || textView.string != "SELECT 1" {
            failures.append("Shift-Tab modified the multiline editor draft")
        }
        if window.firstResponder === textView {
            failures.append("Shift-Tab did not move focus out of EditableCodeTextView")
        }
    }

    // MARK: - Theme & High-Contrast Verification

    private static func checkThemeContrast(_ failures: inout [String]) {
        let appearances: [(String, NSAppearance.Name)] = [
            ("light", .aqua),
            ("dark", .darkAqua),
        ]
        let pairs: [(String, Color, Color, Double)] = [
            ("text/surface", Theme.text, Theme.surface, 4.5),
            ("text/window", Theme.text, Theme.window, 4.5),
            ("text/sidebar", Theme.text, Theme.sidebar, 4.5),
            ("secondary/surface", Theme.secondary, Theme.surface, 4.5),
            ("secondary/sidebar", Theme.secondary, Theme.sidebar, 4.5),
            ("tertiary/surface", Theme.tertiary, Theme.surface, 4.5),
            ("tertiary/field", Theme.tertiary, Theme.field, 4.5),
            ("accent/surface", Theme.accent, Theme.surface, 4.5),
            ("onAccent/accentFill", Theme.onAccent, Theme.accentFill, 4.5),
            ("danger/surface", Theme.danger, Theme.surface, 4.5),
            ("danger/dangerSoft", Theme.danger, Theme.dangerSoft, 4.5),
        ]
        for (modeName, appearanceName) in appearances {
            guard let appearance = NSAppearance(named: appearanceName) else {
                failures.append("could not resolve appearance \(modeName)")
                continue
            }
            for (pairName, fg, bg, minimum) in pairs {
                let ratio = contrastRatio(fg, bg, in: appearance)
                if ratio < minimum {
                    failures.append("\(modeName) \(pairName) contrast \(String(format: "%.2f", ratio)):1 is below \(minimum):1")
                }
            }
        }
        // Verify light and dark themes resolve to distinct surfaces.
        if let light = NSAppearance(named: .aqua), let dark = NSAppearance(named: .darkAqua) {
            if relativeLuminance(Theme.surface, in: light) <= relativeLuminance(Theme.surface, in: dark) {
                failures.append("light surface is not brighter than dark surface")
            }
        }
        // High-contrast swatches must strictly strengthen tertiary text and borders against surface.
        let highContrastChecks: [(String, NSAppearance.Name, NSAppearance.Name, Color)] = [
            ("light", .aqua, .accessibilityHighContrastAqua, Theme.surface),
            ("dark", .darkAqua, .accessibilityHighContrastDarkAqua, Theme.surface),
        ]
        for (label, normal, high, background) in highContrastChecks {
            guard let normalAppearance = NSAppearance(named: normal) else { continue }
            let bgLum = relativeLuminance(background, in: normalAppearance)
            for (swatchName, swatch) in [("tertiary", Theme.tertiarySwatch), ("line", Theme.lineSwatch)] {
                let normalRatio = contrastRatio(luminance(hex: swatch.hex(for: normal)), bgLum)
                let highRatio = contrastRatio(luminance(hex: swatch.hex(for: high)), bgLum)
                if highRatio <= normalRatio {
                    failures.append("\(label) high-contrast \(swatchName) did not increase contrast over standard \(label)")
                }
            }
            let highTertiaryRatio = contrastRatio(luminance(hex: Theme.tertiarySwatch.hex(for: high)), bgLum)
            if highTertiaryRatio < 7.0 {
                failures.append("\(label) high-contrast tertiary/surface \(String(format: "%.2f", highTertiaryRatio)):1 is below 7.0:1")
            }
        }
    }

    private static func contrastRatio(_ a: Color, _ b: Color, in appearance: NSAppearance) -> Double {
        contrastRatio(relativeLuminance(a, in: appearance), relativeLuminance(b, in: appearance))
    }

    private static func contrastRatio(_ la: Double, _ lb: Double) -> Double {
        (max(la, lb) + 0.05) / (min(la, lb) + 0.05)
    }

    private static func luminance(hex: UInt32) -> Double {
        luminance(
            r: Double((hex >> 16) & 0xFF) / 255,
            g: Double((hex >> 8) & 0xFF) / 255,
            b: Double(hex & 0xFF) / 255)
    }

    private static func relativeLuminance(_ color: Color, in appearance: NSAppearance) -> Double {
        var resolved: NSColor?
        appearance.performAsCurrentDrawingAppearance {
            resolved = NSColor(color).usingColorSpace(.sRGB)
        }
        guard let c = resolved else { return 0 }
        return luminance(r: Double(c.redComponent), g: Double(c.greenComponent), b: Double(c.blueComponent))
    }

    private static func luminance(r: Double, g: Double, b: Double) -> Double {
        func linear(_ v: Double) -> Double {
            v <= 0.03928 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)
    }

    // MARK: - Offscreen Hosting & AX Tree Traversal

    private final class HostedWindow {
        let window: NSWindow
        let view: NSView
        init(window: NSWindow, view: NSView) {
            self.window = window
            self.view = view
        }
    }

    private struct AXNode {
        let role: String
        let label: String
        let title: String
        let value: String
        let help: String

        var primaryText: String { !label.isEmpty ? label : !title.isEmpty ? title : value }

        func matchesText(_ expected: String) -> Bool {
            label == expected || title == expected || value == expected
        }

        func contains(_ substring: String) -> Bool {
            label.contains(substring) || title.contains(substring)
                || value.contains(substring) || help.contains(substring)
        }
    }

    private static func mount<V: View>(_ root: V, size: NSSize = NSSize(width: 1080, height: 820)) -> HostedWindow {
        let window = NSWindow(
            contentRect: NSRect(origin: .zero, size: size), styleMask: [.titled, .fullSizeContentView],
            backing: .buffered, defer: false)
        let hosting = NSHostingView(rootView: root)
        hosting.frame = NSRect(origin: .zero, size: size)
        window.contentView = hosting
        hosting.layoutSubtreeIfNeeded()
        tick(0.35)
        hosting.layoutSubtreeIfNeeded()
        return HostedWindow(window: window, view: hosting)
    }

    private static func tick(_ seconds: TimeInterval = 0.25) {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: seconds))
    }

    private static func settleUI(_ view: NSView) async {
        for _ in 0..<3 {
            try? await Task.sleep(for: .milliseconds(100))
            view.layoutSubtreeIfNeeded()
            if let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                view.cacheDisplay(in: view.bounds, to: rep)
            }
        }
    }

    private static func collectNodes(_ root: NSObject) -> [AXNode] {
        var result: [AXNode] = []
        var visited = Set<ObjectIdentifier>()

        func objectProperty(_ obj: NSObject, _ selectorName: String) -> AnyObject? {
            let selector = Selector(selectorName)
            guard obj.responds(to: selector) else { return nil }
            return obj.perform(selector)?.takeUnretainedValue()
        }

        func walk(_ element: Any) {
            guard let obj = element as? NSObject else { return }
            let id = ObjectIdentifier(obj)
            guard visited.insert(id).inserted else { return }

            let role = objectProperty(obj, "accessibilityRole") as? String ?? ""
            let label = objectProperty(obj, "accessibilityLabel") as? String ?? ""
            let title = objectProperty(obj, "accessibilityTitle") as? String ?? ""
            let help = objectProperty(obj, "accessibilityHelp") as? String ?? ""
            let valueDesc = objectProperty(obj, "accessibilityValueDescription") as? String ?? ""
            let rawValue = objectProperty(obj, "accessibilityValue")
            let value: String
            if !valueDesc.isEmpty {
                value = valueDesc
            } else if let s = rawValue as? String {
                value = s
            } else if let n = rawValue as? NSNumber {
                value = n.stringValue
            } else {
                value = ""
            }
            result.append(AXNode(role: role, label: label, title: title, value: value, help: help))

            if let children = objectProperty(obj, "accessibilityChildren") as? [Any] {
                for child in children { walk(child) }
            }
        }

        walk(root)
        return result
    }

    private static func requireNode(
        _ nodes: [AXNode], role: String, text: String, context: String, into failures: inout [String]
    ) {
        if !nodes.contains(where: { $0.role == role && $0.matchesText(text) }) {
            failures.append("\(context): missing \(role) \"\(text)\"")
        }
    }

    private static func requireLabel(
        _ nodes: [AXNode], label: String, context: String, into failures: inout [String]
    ) {
        if !nodes.contains(where: { $0.label == label || $0.title == label }) {
            failures.append("\(context): missing accessibility label \"\(label)\"")
        }
    }

    private static func requireValueContaining(
        _ nodes: [AXNode], label: String, substring: String, context: String, into failures: inout [String]
    ) {
        if !nodes.contains(where: { ($0.label == label || $0.title == label) && $0.value.contains(substring) }) {
            failures.append("\(context): missing value containing \"\(substring)\" for \"\(label)\"")
        }
    }

    private static func requireHelpContaining(
        _ nodes: [AXNode], label: String, substring: String, context: String, into failures: inout [String]
    ) {
        if !nodes.contains(where: { ($0.label == label || $0.title == label) && $0.help.contains(substring) }) {
            failures.append("\(context): missing help/hint containing \"\(substring)\" for \"\(label)\"")
        }
    }

    private static func requireAnyText(
        _ nodes: [AXNode], substring: String, context: String, into failures: inout [String]
    ) {
        if !nodes.contains(where: { $0.contains(substring) }) {
            failures.append("\(context): missing accessibility text containing \"\(substring)\"")
        }
    }

    private static func readableFilePath() -> String {
        Bundle.main.executableURL?.path ?? "/etc/ssl/cert.pem"
    }

    private struct StubBridge: BridgeClient {
        let responses: [BridgeRequest.Operation: BridgeResponse]

        func send(_ request: BridgeRequest) async throws -> BridgeResponse {
            responses[request.op] ?? BridgeResponse(ok: true)
        }
    }
}
