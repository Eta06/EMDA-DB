import AppKit
import LensCore
import SwiftUI

/// The Keys workspace: look up an exact key, then read, create, edit or delete its value.
/// Every change is an explicit, confirmed step; browsing and reading never change anything.
struct KeyValuePane: View {
    @ObservedObject var session: SessionModel
    let profile: ConnectionProfile
    @StateObject private var draft = Local("")
    /// Keeps the shown value on screen while it is refreshed. Gone with this view on disconnect.
    @StateObject private var shown = Local<Reading?>(nil)
    @StateObject private var browsing = Local(false)
    /// A composing session for a create or update. Nil unless the person asked to edit.
    @StateObject private var editing = Local<EditTarget?>(nil)
    /// The key a delete confirmation is asking about.
    @StateObject private var deleting = Local<Reading?>(nil)
    @StateObject private var deleteBusy = Local(false)
    /// A refused delete, shown after the fact. A refused create or update stays in the editor.
    @StateObject private var actionError = Local<String?>(nil)
    @FocusState private var keyFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            search
            result
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .card()
        }
        .background(
            Button("Focus Key") { keyFocused = true }
                .keyboardShortcut("k")
                .focusable(false)
                .allowsHitTesting(false)
                .opacity(0)
                .accessibilityHidden(true))
        .sheet(isPresented: $browsing.value) {
            KeyBrowser(session: session) { key in
                draft.value = key
                session.inspect(key)
            }
        }
        .sheet(item: $editing.value) { target in
            ValueEditor(
                session: session, profile: profile, target: target,
                onApplied: { key in
                    draft.value = key
                    session.inspect(key)
                },
                onUncertain: { key, message in
                    session.markUncertain(key: key, message: message)
                })
        }
        .alert("Delete this key?", isPresented: deletingBinding, presenting: deleting.value) { reading in
            Button("Delete", role: .destructive) { performDelete(reading) }
            Button("Cancel", role: .cancel) {}
        } message: { reading in
            Text(destructiveDetail(
                action: "This permanently removes the value",
                key: reading.key,
                caveat: "Delete only if the stored value still matches what you read."))
        }
        .alert(
            "The change was declined", isPresented: actionErrorBinding,
            presenting: actionError.value
        ) { _ in
            Button("OK", role: .cancel) {}
        } message: { message in
            Text(message)
        }
        .onAppear { keyFocused = true }
        .onChange(of: session.lookup) {
            switch session.lookup {
            case .found(let key, let value, let date): shown.value = Reading(key: key, value: value, date: date, generation: session.lookupGeneration)
            case .loading: break
            case .idle, .missing, .failed, .uncertain: shown.value = nil
            }
        }
    }

    private var deletingBinding: Binding<Bool> {
        Binding(get: { deleting.value != nil }, set: { if !$0 { deleting.value = nil } })
    }

    private var actionErrorBinding: Binding<Bool> {
        Binding(get: { actionError.value != nil }, set: { if !$0 { actionError.value = nil } })
    }

    /// Spells out exactly what is about to change: the key, where it lives, and the value check.
    private func destructiveDetail(action: String, key: String, caveat: String) -> String {
        """
        \(action) of this key:

        Key: \(key)
        Project: \(profile.project)
        Server: \(profile.serverName) (\(profile.endpoint ?? "no address"))

        \(caveat)
        """
    }

    private func performDelete(_ reading: Reading) {
        let key = reading.key
        deleteBusy.value = true
        Task {
            let outcome = await session.writeForLookup(
                reading.generation, kind: .delete, key: key, value: nil, expected: reading.value)
            deleteBusy.value = false
            guard let outcome else { return }
            switch outcome {
            case .applied:
                session.inspect(key)
                announceMutation("Key deleted.")
            case .indeterminate(let message): session.markUncertain(key: key, message: message)
            case .refused(let message): actionError.value = message
            }
        }
    }

    // MARK: Search

    private var search: some View {
        HStack(spacing: 10) {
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
            Button { browsing.value = true } label: {
                Label("Browse", systemImage: "list.bullet")
            }
            .buttonStyle(SecondaryButtonStyle(height: 46))
            .keyboardShortcut("b")
            .help("Browse keys by prefix (⌘B)")
        }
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
        case .uncertain(let key, _): "uncertain:\(key)"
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
        let generation = session.lookupGeneration
        switch session.lookup {
        case .idle:
            message("Look up a key", "Type an exact key and press Return. The value opens here.") { LensScan() }
        case .loading(let key):
            if refreshing(key), let reading = shown.value {
                ValueView(
                    reading: reading, refreshing: true, refresh: {}, edit: {}, delete: {}, busy: true)
            } else {
                message("Reading…", key) { LensScan(active: true) }
            }
        case .missing(let key):
            VStack(spacing: 14) {
                message("No value for this key", "“\(key)” is not set in this project. Keys must match exactly.") {
                    LensScan(content: .nothing)
                }
                Button {
                    editing.value = EditTarget(generation: generation, kind: .create, key: key, initialValue: "")
                } label: {
                    Label("Create this key", systemImage: "plus")
                }
                .buttonStyle(SecondaryButtonStyle())
                .keyboardShortcut("e")
                .help("Create “\(key)” with a value you confirm (⌘E)")
            }
            .padding(.bottom, 8)
        case .failed(let key, let text):
            VStack(spacing: 14) {
                ErrorBanner(message: text)
                Button("Try Again") { session.inspect(key) }
                    .buttonStyle(SecondaryButtonStyle())
            }
            .frame(maxWidth: 460)
            .padding(24)
        case .uncertain(let key, let text):
            VStack(spacing: 14) {
                message("The change was not confirmed", text) { LensScan(content: .nothing) }
                    .onAppear { AccessibilityNotification.Announcement(text).post() }
                Button {
                    draft.value = key
                    session.inspect(key)
                } label: {
                    Label("Re-read this key", systemImage: "arrow.clockwise")
                }
                .buttonStyle(PrimaryButtonStyle())
                .keyboardShortcut("r")
                .help("Read “\(key)” again to see its stored value (⌘R)")
            }
            .frame(maxWidth: 460)
            .padding(24)
        case .found(let key, let value, let date):
            let reading = Reading(key: key, value: value, date: date, generation: generation)
            ValueView(
                reading: reading, refreshing: false,
                refresh: { session.inspect(key) },
                edit: { editing.value = EditTarget(generation: generation, kind: .update, key: key, initialValue: value) },
                delete: { deleting.value = reading },
                busy: deleteBusy.value)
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
    let generation: Int
}

private struct ValueView: View {
    let reading: Reading
    let refreshing: Bool
    let refresh: () -> Void
    let edit: () -> Void
    let delete: () -> Void
    let busy: Bool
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
                .disabled(refreshing || busy)
                .help("Read this key again (⌘R)")
                copyButton
                Button(action: edit) {
                    Label("Edit", systemImage: "pencil").labelStyle(.titleAndIcon)
                }
                .buttonStyle(SecondaryButtonStyle(height: 30))
                .keyboardShortcut("e")
                .disabled(busy)
                .help("Replace this value, with a confirmation (⌘E)")
                Button(action: delete) {
                    Label("Delete", systemImage: "trash").labelStyle(.titleAndIcon)
                }
                .buttonStyle(SecondaryButtonStyle(height: 30))
                .disabled(busy)
                .help("Delete this key, with a confirmation")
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
                CodeTextView(text: reading.value).padding(6)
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

// MARK: - Editing

/// A pending create or update. Identifiable so the editor opens as a sheet.
private struct EditTarget: Identifiable {
    let id = UUID()
    let generation: Int
    let kind: SessionModel.WriteKind
    let key: String
    let initialValue: String
}

/// Composes one text value and writes it once, after an explicit confirmation that
/// names the exact key, project and server. A refusal keeps the draft; an applied or
/// unconfirmed write closes the editor and hands control back to the inspector.
private struct ValueEditor: View {
    @ObservedObject var session: SessionModel
    let profile: ConnectionProfile
    let target: EditTarget
    let onApplied: (String) -> Void
    let onUncertain: (String, String) -> Void

    @Environment(\.dismiss) private var dismiss
    @StateObject private var text: Local<String>
    @StateObject private var working = Local(false)
    @StateObject private var confirming = Local(false)
    @StateObject private var error = Local<String?>(nil)
    @StateObject private var task = Local<Task<Void, Never>?>(nil)
    @FocusState private var editorFocused: Bool

    /// The SDK refuses a larger value; Lens stops a text value at the same ceiling.
    private static let maxValueBytes = 128 * 1024

    init(
        session: SessionModel, profile: ConnectionProfile, target: EditTarget,
        onApplied: @escaping (String) -> Void, onUncertain: @escaping (String, String) -> Void
    ) {
        self.session = session
        self.profile = profile
        self.target = target
        self.onApplied = onApplied
        self.onUncertain = onUncertain
        _text = StateObject(wrappedValue: Local(target.initialValue))
    }

    private var creating: Bool { target.kind == .create }
    private var byteCount: Int { text.value.utf8.count }
    private var overLimit: Bool { byteCount > Self.maxValueBytes }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label(creating ? "Create key" : "Edit value", systemImage: creating ? "plus" : "pencil")
                    .font(.title2.weight(.semibold))
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(SecondaryButtonStyle())
                    .keyboardShortcut(.cancelAction)
            }

            VStack(alignment: .leading, spacing: 4) {
                Text("Key").font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.tertiary)
                Text(target.key)
                    .font(.system(size: 13, weight: .semibold, design: .monospaced))
                    .textSelection(.enabled)
                    .lineLimit(2)
                    .truncationMode(.middle)
                    .accessibilityLabel("Key")
                    .accessibilityValue(target.key)
            }

            if let message = error.value {
                ErrorBanner(message: message).transition(.rise)
            }

            VStack(alignment: .leading, spacing: 0) {
                EditableCodeTextView(text: $text.value, accessibilityLabel: "Value (UTF-8 text)")
                    .focused($editorFocused)
                    .padding(6)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .card()
            .overlay(alignment: .topLeading) {
                if text.value.isEmpty {
                    Text("Value (UTF-8 text)")
                        .font(.system(size: 12.5, design: .monospaced))
                        .foregroundStyle(Theme.tertiary.opacity(0.85))
                        .padding(.horizontal, 14)
                        .padding(.vertical, 16)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }

            HStack(spacing: 10) {
                Text("\(byteCount.formatted()) / \(Self.maxValueBytes.formatted()) bytes")
                    .font(.system(size: 11))
                    .monospacedDigit()
                    .foregroundStyle(overLimit ? Theme.danger : Theme.tertiary)
                    .accessibilityLabel("\(byteCount) of \(Self.maxValueBytes) bytes")
                Spacer()
                if working.value { Spinner() }
                Button(action: { confirming.value = true }) {
                    Text(creating ? "Create…" : "Save…").frame(minWidth: 64)
                }
                .buttonStyle(PrimaryButtonStyle(busy: working.value))
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(working.value || overLimit)
                .help(creating ? "Confirm and create this key (⌘Return)" : "Confirm and save (⌘Return)")
            }
        }
        .padding(24)
        .frame(width: 560, height: 520)
        .background(Theme.window)
        .foregroundStyle(Theme.text)
        .motion(Motion.smooth, value: error.value)
        .onAppear { editorFocused = true }
        .onDisappear { task.value?.cancel() }
        .alert(creating ? "Create this key?" : "Replace this value?", isPresented: $confirming.value) {
            Button(creating ? "Create" : "Replace", role: .destructive) { submit() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(confirmationDetail)
        }
    }

    private var confirmationDetail: String {
        let caveat = creating
            ? "Create only if this key is still absent."
            : "Save only if the stored value still matches what you read."
        let action = creating ? "This stores a value for this key" : "This overwrites the current value of this key"
        return """
        \(action):

        Key: \(target.key)
        Project: \(profile.project)
        Server: \(profile.serverName) (\(profile.endpoint ?? "no address"))

        \(caveat)
        """
    }

    private func submit() {
        guard !working.value else { return }
        working.value = true
        error.value = nil
        let value = text.value
        task.value = Task {
            let outcome = await session.writeForLookup(
                target.generation, kind: target.kind, key: target.key, value: value, expected: creating ? nil : target.initialValue)
            working.value = false
            guard let outcome else {
                dismiss()
                return
            }
            switch outcome {
            case .applied:
                onApplied(target.key)
                dismiss()
                announceMutation(creating ? "Key created." : "Value updated.")
            case .indeterminate(let message):
                onUncertain(target.key, message)
                dismiss()
            case .refused(let message):
                // No automatic retry: the draft stays so the person can adjust and try again.
                error.value = message
            }
        }
    }
}
