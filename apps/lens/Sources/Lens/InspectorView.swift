import AppKit
import LensCore
import SwiftUI

struct InspectorView: View {
    @ObservedObject var session: SessionModel
    let profile: ConnectionProfile
    @StateObject private var draft = Local("")
    /// Keeps the shown value on screen while it is refreshed. Gone with this view on disconnect.
    @StateObject private var shown = Local<Reading?>(nil)
    @StateObject private var browsing = Local(false)
    @FocusState private var keyFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            header
            search
            result
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .card()
        }
        .padding(.horizontal, 32)
        .padding(.top, 8)
        .padding(.bottom, 28)
        .background(
            Button("Focus Key") { keyFocused = true }
                .keyboardShortcut("k")
                .opacity(0)
                .accessibilityHidden(true))
        .sheet(isPresented: $browsing.value) {
            KeyBrowser(session: session) { key in
                draft.value = key
                session.inspect(key)
            }
        }
        .onAppear { keyFocused = true }
        .onChange(of: session.lookup) {
            switch session.lookup {
            case .found(let key, let value, let date): shown.value = Reading(key: key, value: value, date: date)
            case .loading: break
            case .idle, .missing, .failed: shown.value = nil
            }
        }
    }

    // MARK: Header

    private var header: some View {
        HStack(alignment: .top, spacing: 16) {
            VStack(alignment: .leading, spacing: 7) {
                Text(profile.displayName).font(.system(size: 24, weight: .semibold)).lineLimit(1)
                HStack(spacing: 14) {
                    fact("lock.fill", profile.endpoint ?? "", "Endpoint", help: "TLS name: \(profile.serverName)")
                    fact("cylinder.split.1x2", profile.project, "Project")
                    fact("person.fill", profile.credential, "Credential")
                }
            }
            Spacer(minLength: 0)
            Button { browsing.value = true } label: {
                Label("Browse", systemImage: "list.bullet")
            }
            .buttonStyle(SecondaryButtonStyle())
            .keyboardShortcut("b")
            Button("Disconnect") { session.disconnect() }
                .buttonStyle(SecondaryButtonStyle())
                .help("Disconnect and forget the token (⇧⌘D)")
        }
    }

    private func fact(_ symbol: String, _ value: String, _ title: String, help: String? = nil) -> some View {
        HStack(spacing: 5) {
            Image(systemName: symbol).font(.system(size: 10)).foregroundStyle(Theme.accent)
            Text(value)
                .font(.system(size: 12))
                .monospacedDigit()
                .foregroundStyle(Theme.secondary)
                .lineLimit(1)
                .truncationMode(.middle)
        }
        .help(["\(title): \(value)", help].compactMap { $0 }.joined(separator: "\n"))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(title)
        .accessibilityValue(value)
    }

    // MARK: Search

    private var search: some View {
        HStack(spacing: 10) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(keyFocused ? Theme.accent : Theme.tertiary)
            TextField("", text: $draft.value, prompt: Theme.prompt("Exact key, for example users/42"))
                .textFieldStyle(.plain)
                .font(.system(size: 14, design: .monospaced))
                .autocorrectionDisabled()
                .focused($keyFocused)
                .onSubmit { session.inspect(draft.value) }
                .accessibilityLabel("Key")
            if !keyFocused {
                Text("⌘K")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Theme.tertiary)
                    .padding(.horizontal, 6)
                    .frame(height: 20)
                    .overlay(RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(Theme.line))
                    .transition(.opacity)
                    .accessibilityHidden(true)
            }
            Button("Inspect") { session.inspect(draft.value) }
                .buttonStyle(PrimaryButtonStyle(height: 32))
                .disabled(draft.value.isEmpty)
                .padding(.trailing, -3)
        }
        .inputChrome(focused: keyFocused, height: 46, radius: 12, fill: Theme.surface)
    }

    // MARK: Result

    /// Which panel is showing. Refreshing the visible key does not count as a change.
    private var panel: String {
        switch session.lookup {
        case .idle: "idle"
        case .loading(let key): refreshing(key) ? "value:\(key)" : "loading:\(key)"
        case .found(let key, _, _): "value:\(key)"
        case .missing(let key): "missing:\(key)"
        case .failed(let key, _): "failed:\(key)"
        }
    }

    private func refreshing(_ key: String) -> Bool {
        shown.value?.key.utf8.elementsEqual(key.utf8) == true
    }

    private var result: some View {
        ZStack {
            panelContent
                .id(panel)
                .transition(.rise)
        }
        .motion(Motion.smooth, value: panel)
    }

    @ViewBuilder
    private var panelContent: some View {
        switch session.lookup {
        case .idle:
            message("Look up a key", "Type an exact key and press Return. The value opens here.") { LensScan() }
        case .loading(let key):
            if refreshing(key), let reading = shown.value {
                ValueView(reading: reading, refreshing: true) {}
            } else {
                message("Reading…", key) { LensScan(active: true) }
            }
        case .missing(let key):
            message("No value for this key", "“\(key)” is not set in this project. Keys must match exactly.") {
                LensScan(content: .nothing)
            }
        case .failed(let key, let text):
            VStack(spacing: 14) {
                ErrorBanner(message: text)
                Button("Try Again") { session.inspect(key) }
                    .buttonStyle(SecondaryButtonStyle())
            }
            .frame(maxWidth: 460)
            .padding(24)
        case .found(let key, let value, let date):
            ValueView(reading: Reading(key: key, value: value, date: date), refreshing: false) {
                session.inspect(key)
            }
        }
    }

    private func message<Art: View>(_ title: String, _ text: String, @ViewBuilder art: () -> Art) -> some View {
        VStack(spacing: 6) {
            art().padding(.bottom, 10)
            Text(title).font(.system(size: 15, weight: .semibold))
            Text(text)
                .font(.system(size: 12.5))
                .foregroundStyle(Theme.secondary)
                .multilineTextAlignment(.center)
                .lineLimit(3)
                .truncationMode(.middle)
                .frame(maxWidth: 380)
        }
        .padding(32)
        .accessibilityElement(children: .combine)
    }
}

private struct Reading: Equatable {
    let key: String
    let value: String
    let date: Date
}

private struct ValueView: View {
    let reading: Reading
    let refreshing: Bool
    let refresh: () -> Void
    @StateObject private var copied = Local(false)
    @StateObject private var copies = Local(0)

    private var summary: String {
        let bytes = reading.value.utf8.count
        let time = reading.date.formatted(date: .omitted, time: .standard)
        return "\(bytes.formatted()) \(bytes == 1 ? "byte" : "bytes") of UTF-8, read at \(time)"
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(reading.key)
                        .font(.system(size: 13, weight: .semibold, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                    Text(summary)
                        .font(.system(size: 11))
                        .monospacedDigit()
                        .foregroundStyle(Theme.tertiary)
                }
                Spacer(minLength: 12)
                Button(action: refresh) {
                    HStack(spacing: 6) {
                        ZStack {
                            if refreshing { Spinner() } else { Image(systemName: "arrow.clockwise") }
                        }
                        .frame(width: 14)
                        Text("Refresh")
                    }
                }
                .buttonStyle(SecondaryButtonStyle(height: 30))
                .keyboardShortcut("r")
                .disabled(refreshing)
                .help("Read this key again (⌘R)")
                copyButton
            }
            .padding(.leading, 16)
            .padding(.trailing, 12)
            .padding(.vertical, 12)
            Rectangle().fill(Theme.line).frame(height: 1)
            if reading.value.isEmpty {
                Text("The value is set, but empty.")
                    .font(.system(size: 12.5))
                    .foregroundStyle(Theme.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ValueTextView(text: reading.value).padding(6)
            }
        }
    }

    private var copyButton: some View {
        Button(action: copy) {
            HStack(spacing: 6) {
                Image(systemName: copied.value ? "checkmark" : "doc.on.doc")
                    .contentTransition(.symbolEffect(.replace))
                    .frame(width: 14)
                // Both labels reserve space, so the button never changes width.
                ZStack(alignment: .leading) {
                    Text("Copy").opacity(copied.value ? 0 : 1)
                    Text("Copied").opacity(copied.value ? 1 : 0)
                }
            }
            .foregroundStyle(copied.value ? Theme.accent : Theme.text)
        }
        .buttonStyle(SecondaryButtonStyle(height: 30))
        .keyboardShortcut("c", modifiers: [.command, .shift])
        .help("Copy the value (⇧⌘C)")
        .accessibilityLabel(copied.value ? "Copied" : "Copy value")
        .motion(Motion.smooth, value: copied.value)
        .task(id: copies.value) {
            guard copied.value, (try? await Task.sleep(for: .seconds(1.6))) != nil else { return }
            copied.value = false
        }
    }

    private func copy() {
        NSPasteboard.general.clearContents()
        guard NSPasteboard.general.setString(reading.value, forType: .string) else { return }
        copied.value = true
        copies.value += 1
        AccessibilityNotification.Announcement("Value copied").post()
    }
}

/// An AppKit text view, so large values stay responsive and selectable.
private struct ValueTextView: NSViewRepresentable {
    let text: String

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        scroll.drawsBackground = false
        scroll.autohidesScrollers = true
        scroll.scrollerStyle = .overlay
        if let view = scroll.documentView as? NSTextView {
            view.isEditable = false
            view.isRichText = false
            view.drawsBackground = false
            view.font = .monospacedSystemFont(ofSize: 12.5, weight: .regular)
            view.textColor = Theme.nsText
            view.textContainerInset = NSSize(width: 8, height: 10)
            view.setAccessibilityLabel("Value")
        }
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let view = scroll.documentView as? NSTextView, !view.string.utf8.elementsEqual(text.utf8) else { return }
        view.string = text
        view.scrollToBeginningOfDocument(nil)
    }
}
