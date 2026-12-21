import AppKit
import LensCore
import SwiftUI

/// The Documents workspace: create a collection, then read, insert, replace or delete one
/// document by its exact collection and ID. Bodies are strict JSON; every change is confirmed.
struct DocumentsPane: View {
    @ObservedObject var session: SessionModel
    let profile: ConnectionProfile

    @StateObject private var collection = Local("")
    @StateObject private var docID = Local("")
    @StateObject private var state = Local(DocState.idle)
    @StateObject private var busy = Local(false)
    /// A composing session for an insert or replace. Nil unless the person asked to edit.
    @StateObject private var editing = Local<DocTarget?>(nil)
    @StateObject private var creatingCollection = Local(false)
    @StateObject private var newCollectionName = Local("")
    @StateObject private var deleting = Local<DocRef?>(nil)
    @StateObject private var actionError = Local<String?>(nil)
    @StateObject private var unconfirmedCollection = Local<String?>(nil)
    @StateObject private var notice = Local<String?>(nil)
    @FocusState private var focus: Field?

    private enum Field: Hashable { case collection, id }

    private var ref: DocRef? {
        let c = collection.value.trimmed, i = docID.value.trimmed
        guard !c.isEmpty, !i.isEmpty else { return nil }
        return DocRef(collection: c, id: i)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            locator
            result
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .card()
        }
        .sheet(item: $editing.value) { target in
            DocumentEditor(
                session: session, profile: profile, target: target,
                onApplied: { reread($0) },
                onUncertain: { note in
                    notice.value = nil
                    state.value = .uncertain(target: DocRef(collection: target.collection, id: target.docID), message: note)
                })
        }
        .alert("New collection", isPresented: $creatingCollection.value) {
            TextField("Collection name", text: $newCollectionName.value)
            Button("Create") { createCollection() }
            Button("Cancel", role: .cancel) { newCollectionName.value = "" }
        } message: {
            Text("""
            This creates an empty collection in this project:

            Project: \(profile.project)
            Server: \(profile.serverName) (\(profile.endpoint ?? "no address"))

            Documents you add later go in this collection. The server refuses a name that already exists.
            """)
        }
        .alert("Delete this document?", isPresented: deletingBinding, presenting: deleting.value) { target in
            Button("Delete", role: .destructive) { performDelete(target) }
            Button("Cancel", role: .cancel) {}
        } message: { target in
            Text("""
            This permanently removes one document:

            Collection: \(target.collection)
            Document ID: \(target.id)
            Project: \(profile.project)
            Server: \(profile.serverName) (\(profile.endpoint ?? "no address"))

            Lens does not check versions, so any change made since you last read it is removed too.
            """)
        }
        .alert("The change was declined", isPresented: actionErrorBinding, presenting: actionError.value) { _ in
            Button("OK", role: .cancel) {}
        } message: { message in
            Text(message)
        }
        .alert("Collection creation was not confirmed", isPresented: Binding(
            get: { unconfirmedCollection.value != nil },
            set: { if !$0 { unconfirmedCollection.value = nil } }
        ), presenting: unconfirmedCollection.value) { _ in
            Button("OK", role: .cancel) {}
        } message: { name in
            Text("The collection “\(name)” may already exist. Check the project before trying again.")
        }
        .onAppear { if focus == nil { focus = .collection } }
    }

    private var deletingBinding: Binding<Bool> {
        Binding(get: { deleting.value != nil }, set: { if !$0 { deleting.value = nil } })
    }

    private var actionErrorBinding: Binding<Bool> {
        Binding(get: { actionError.value != nil }, set: { if !$0 { actionError.value = nil } })
    }

    // MARK: Locator

    private var locator: some View {
        VStack(spacing: 10) {
            HStack(spacing: 10) {
                field("Collection", symbol: "folder", text: $collection.value, field: .collection,
                      prompt: "items")
                field("Document ID", symbol: "number", text: $docID.value, field: .id,
                      prompt: "42")
                Button("Read") { read() }
                    .buttonStyle(PrimaryButtonStyle(busy: busy.value, height: 46))
                    .keyboardShortcut(.return, modifiers: [])
                    .disabled(ref == nil || busy.value)
                    .help("Read this document by its exact collection and ID (Return)")
            }
            HStack(spacing: 10) {
                Button { startEditing(insert: true) } label: { Label("Insert…", systemImage: "plus") }
                    .buttonStyle(SecondaryButtonStyle())
                    .keyboardShortcut("i")
                    .disabled(ref == nil || busy.value)
                    .help("Add a new document with this ID (⌘I)")
                Button { startEditing(insert: false) } label: { Label("Replace…", systemImage: "arrow.triangle.2.circlepath") }
                    .buttonStyle(SecondaryButtonStyle())
                    .disabled(ref == nil || busy.value)
                    .accessibilityLabel("Replace document at entered collection and ID")
                    .help("Overwrite the document with this ID")
                Button { deleting.value = ref } label: { Label("Delete…", systemImage: "trash") }
                    .buttonStyle(SecondaryButtonStyle())
                    .disabled(ref == nil || busy.value)
                    .accessibilityLabel("Delete document at entered collection and ID")
                    .help("Delete the document with this ID")
                Spacer(minLength: 0)
                Button { creatingCollection.value = true } label: { Label("New collection…", systemImage: "folder.badge.plus") }
                    .buttonStyle(SecondaryButtonStyle())
                    .keyboardShortcut("n", modifiers: [.command, .shift])
                    .disabled(busy.value)
                    .help("Create an empty collection (⇧⌘N)")
            }
            if let notice = notice.value {
                HStack(spacing: 6) {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(Theme.accent)
                    Text(notice).foregroundStyle(Theme.secondary)
                    Spacer(minLength: 0)
                }
                .font(.system(size: 11.5))
                .transition(.opacity)
            }
        }
        .motion(Motion.smooth, value: notice.value)
    }

    private func field(
        _ label: String, symbol: String, text: Binding<String>, field: Field, prompt: String
    ) -> some View {
        HStack(spacing: 8) {
            Image(systemName: symbol)
                .font(.system(size: 12))
                .foregroundStyle(focus == field ? Theme.accent : Theme.tertiary)
            TextField("", text: text, prompt: Theme.prompt(prompt))
                .textFieldStyle(.plain)
                .font(.system(size: 13, design: .monospaced))
                .autocorrectionDisabled()
                .focused($focus, equals: field)
                .onSubmit { read() }
                .accessibilityLabel(label)
        }
        .inputChrome(focused: focus == field, height: 46, radius: 12, fill: Theme.surface)
    }

    // MARK: Result

    private var panelKey: String {
        switch state.value {
        case .idle: "idle"
        case .loading(let c, let i): "loading:\(c)/\(i)"
        case .found(let c, let i, _, _): "found:\(c)/\(i)"
        case .missing(let c, let i): "missing:\(c)/\(i)"
        case .failed: "failed"
        case .uncertain: "uncertain"
        }
    }

    private var result: some View {
        ZStack { panel.id(panelKey).transition(.rise) }
            .motion(Motion.smooth, value: panelKey)
    }

    @ViewBuilder
    private var panel: some View {
        switch state.value {
        case .idle:
            message("Read a document", "Enter a collection and an exact document ID, then press Return.") {
                LensScan()
            }
        case .loading(let c, let i):
            message("Reading…", "\(c) / \(i)") { LensScan(active: true) }
        case .missing(let c, let i):
            VStack(spacing: 14) {
                message("No such document", "“\(i)” is not in “\(c)”. IDs must match exactly.") {
                    LensScan(content: .nothing)
                }
                Button { startEditing(insert: true, target: DocRef(collection: c, id: i)) } label: {
                    Label("Insert this document", systemImage: "plus")
                }
                .buttonStyle(SecondaryButtonStyle())
                .disabled(busy.value)
            }
            .padding(.bottom, 8)
        case .failed(let target, let text):
            VStack(spacing: 14) {
                ErrorBanner(message: text)
                Button("Try Again") { reread(target) }.buttonStyle(SecondaryButtonStyle()).disabled(busy.value)
            }
            .frame(maxWidth: 460)
            .padding(24)
        case .uncertain(let target, let text):
            VStack(spacing: 14) {
                message("The change was not confirmed", text) { LensScan(content: .nothing) }
                    .onAppear { AccessibilityNotification.Announcement(text).post() }
                Button { reread(target) } label: { Label("Re-read this document", systemImage: "arrow.clockwise") }
                    .buttonStyle(PrimaryButtonStyle())
                    .keyboardShortcut("r")
                    .disabled(busy.value)
            }
            .frame(maxWidth: 460)
            .padding(24)
        case .found(let c, let i, let body, let date):
            let target = DocRef(collection: c, id: i)
            DocumentView(
                collection: c, id: i, document: body, date: date,
                refresh: { reread(target) },
                replace: { startEditing(insert: false, target: target) },
                delete: { deleting.value = target },
                busy: busy.value)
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

    // MARK: Actions

    private func read() {
        guard let ref, !busy.value else { return }
        notice.value = nil
        busy.value = true
        state.value = .loading(collection: ref.collection, id: ref.id)
        Task {
            let outcome = await session.documentRead(collection: ref.collection, id: ref.id)
            busy.value = false
            switch outcome {
            case .found(let body): state.value = .found(collection: ref.collection, id: ref.id, body: body, at: Date())
            case .missing: state.value = .missing(collection: ref.collection, id: ref.id)
            case .failed(let message): state.value = .failed(target: ref, message: message)
            }
        }
    }

    /// Re-reads after a confirmed write so the stored document is what is shown.
    private func reread(_ ref: DocRef) {
        collection.value = ref.collection
        docID.value = ref.id
        read()
    }

    private func startEditing(insert: Bool, target: DocRef? = nil) {
        guard let ref = target ?? ref, !busy.value else { return }
        let initial: String
        if case .found(let c, let i, let body, _) = state.value,
            c.utf8.elementsEqual(ref.collection.utf8), i.utf8.elementsEqual(ref.id.utf8), !insert {
            initial = body
        } else {
            initial = "{\n  \n}"
        }
        editing.value = DocTarget(insert: insert, collection: ref.collection, docID: ref.id, initial: initial)
    }

    private func createCollection() {
        let name = newCollectionName.value.trimmed
        newCollectionName.value = ""
        guard !name.isEmpty, !busy.value else { return }
        notice.value = nil
        busy.value = true
        Task {
            let outcome = await session.createCollection(name)
            busy.value = false
            switch outcome {
            case .applied:
                state.value = .idle
                collection.value = name
                docID.value = ""
                focus = .id
                announceMutation("Collection created.")
                notice.value = "Created the collection “\(name)”."
            case .refused(let message): actionError.value = message
            case .indeterminate: unconfirmedCollection.value = name
            }
        }
    }

    private func performDelete(_ target: DocRef) {
        busy.value = true
        notice.value = nil
        Task {
            let outcome = await session.documentDelete(collection: target.collection, id: target.id)
            busy.value = false
            switch outcome {
            case .deleted:
                state.value = .missing(collection: target.collection, id: target.id)
                announceMutation("Document deleted.")
                notice.value = "Deleted “\(target.id)” from “\(target.collection)”."
            case .absent:
                state.value = .missing(collection: target.collection, id: target.id)
                let message = "Document not found. Nothing was deleted."
                notice.value = message
                announceMutation(message)
            case .refused(let message): actionError.value = message
            case .indeterminate(let message): state.value = .uncertain(target: target, message: message)
            }
        }
    }
}

/// One document's address. `id` doubles as the Identifiable key for a transient alert item.
private struct DocRef: Identifiable, Equatable {
    let collection: String
    let id: String
}

private enum DocState: Equatable {
    case idle
    case loading(collection: String, id: String)
    case found(collection: String, id: String, body: String, at: Date)
    case missing(collection: String, id: String)
    case failed(target: DocRef, message: String)
    case uncertain(target: DocRef, message: String)
}

/// The document body on screen, with contextual Replace and Delete.
struct DocumentView: View {
    let collection: String
    let id: String
    let document: String
    let date: Date
    let refresh: () -> Void
    let replace: () -> Void
    let delete: () -> Void
    let busy: Bool
    @StateObject private var copied = Local(false)
    @StateObject private var copies = Local(0)

    private var summary: String {
        let bytes = document.utf8.count
        let time = date.formatted(date: .omitted, time: .standard)
        return "\(bytes.formatted()) \(bytes == 1 ? "byte" : "bytes") of JSON, read at \(time)"
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("\(collection) / \(id)")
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
                        ZStack { if busy { Spinner() } else { Image(systemName: "arrow.clockwise") } }.frame(width: 14)
                        Text("Refresh")
                    }
                }
                .buttonStyle(SecondaryButtonStyle(height: 30))
                .keyboardShortcut("r")
                .disabled(busy)
                .help("Read this document again (⌘R)")
                copyButton
                Button(action: replace) { Label("Replace", systemImage: "arrow.triangle.2.circlepath").labelStyle(.titleAndIcon) }
                    .buttonStyle(SecondaryButtonStyle(height: 30))
                    .keyboardShortcut("e")
                    .disabled(busy)
                    .accessibilityLabel("Replace displayed document")
                    .help("Overwrite this document, with a confirmation (⌘E)")
                Button(action: delete) { Label("Delete", systemImage: "trash").labelStyle(.titleAndIcon) }
                    .buttonStyle(SecondaryButtonStyle(height: 30))
                    .disabled(busy)
                    .accessibilityLabel("Delete displayed document")
                    .help("Delete this document, with a confirmation")
            }
            .padding(.leading, 16)
            .padding(.trailing, 12)
            .padding(.vertical, 12)
            Rectangle().fill(Theme.line).frame(height: 1)
            CodeTextView(text: document, accessibilityLabel: "Document").padding(6)
        }
    }

    private var copyButton: some View {
        Button(action: copy) {
            HStack(spacing: 6) {
                Image(systemName: copied.value ? "checkmark" : "doc.on.doc")
                    .id(copied.value)
                    .frame(width: 14)
                ZStack(alignment: .leading) {
                    Text("Copy").opacity(copied.value ? 0 : 1)
                    Text("Copied").opacity(copied.value ? 1 : 0)
                }
            }
            .foregroundStyle(copied.value ? Theme.accent : Theme.text)
        }
        .buttonStyle(SecondaryButtonStyle(height: 30))
        .keyboardShortcut("c", modifiers: [.command, .shift])
        .help("Copy the document (⇧⌘C)")
        .accessibilityLabel(copied.value ? "Copied" : "Copy document")
        .motion(Motion.smooth, value: copied.value)
        .task(id: copies.value) {
            guard copied.value, (try? await Task.sleep(for: .seconds(1.6))) != nil else { return }
            copied.value = false
        }
    }

    private func copy() {
        NSPasteboard.general.clearContents()
        guard NSPasteboard.general.setString(document, forType: .string) else { return }
        copied.value = true
        copies.value += 1
        AccessibilityNotification.Announcement("Document copied").post()
    }
}

// MARK: - Editing

private struct DocTarget: Identifiable {
    let id = UUID()
    let insert: Bool
    let collection: String
    let docID: String
    let initial: String
}

/// Composes one JSON document and writes it once, after an explicit confirmation that names
/// the exact collection, ID, project and server. A refusal keeps the draft; an applied or
/// unconfirmed write closes the editor.
private struct DocumentEditor: View {
    @ObservedObject var session: SessionModel
    let profile: ConnectionProfile
    let target: DocTarget
    let onApplied: (DocRef) -> Void
    let onUncertain: (String) -> Void

    @Environment(\.dismiss) private var dismiss
    @StateObject private var text: Local<String>
    @StateObject private var working = Local(false)
    @StateObject private var confirming = Local(false)
    @StateObject private var error = Local<String?>(nil)
    @StateObject private var task = Local<Task<Void, Never>?>(nil)
    @FocusState private var editorFocused: Bool

    private static let maxBytes = 256 * 1024

    init(
        session: SessionModel, profile: ConnectionProfile, target: DocTarget,
        onApplied: @escaping (DocRef) -> Void, onUncertain: @escaping (String) -> Void
    ) {
        self.session = session
        self.profile = profile
        self.target = target
        self.onApplied = onApplied
        self.onUncertain = onUncertain
        _text = StateObject(wrappedValue: Local(target.initial))
    }

    private var byteCount: Int { text.value.utf8.count }
    private var overLimit: Bool { byteCount > Self.maxBytes }
    /// A convenience hint only; the bridge is authoritative on duplicate keys and number precision.
    private var looksValid: Bool {
        guard let data = text.value.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) else { return false }
        return object is [String: Any]
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label(target.insert ? "Insert document" : "Replace document",
                      systemImage: target.insert ? "plus" : "arrow.triangle.2.circlepath")
                    .font(.title2.weight(.semibold))
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(SecondaryButtonStyle())
                    .keyboardShortcut(.cancelAction)
            }

            HStack(spacing: 18) {
                labeled("Collection", target.collection)
                labeled("Document ID", target.docID)
            }

            if let message = error.value {
                ErrorBanner(message: message).transition(.rise)
            }

            VStack(alignment: .leading, spacing: 0) {
                EditableCodeTextView(text: $text.value, accessibilityLabel: "Document JSON")
                    .focused($editorFocused)
                    .padding(6)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .card()

            HStack(spacing: 10) {
                Label(looksValid ? "Looks like a JSON object" : "Not a JSON object yet",
                      systemImage: looksValid ? "checkmark.seal" : "exclamationmark.triangle")
                    .id(looksValid)
                    .font(.system(size: 11))
                    .foregroundStyle(looksValid ? Theme.accent : Theme.tertiary)
                Text("\(byteCount.formatted()) / \(Self.maxBytes.formatted()) bytes")
                    .font(.system(size: 11))
                    .monospacedDigit()
                    .foregroundStyle(overLimit ? Theme.danger : Theme.tertiary)
                    .accessibilityLabel("\(byteCount) of \(Self.maxBytes) bytes")
                Spacer()
                if working.value { Spinner() }
                Button(action: { confirming.value = true }) {
                    Text(target.insert ? "Insert…" : "Replace…").frame(minWidth: 68)
                }
                .buttonStyle(PrimaryButtonStyle(busy: working.value))
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(working.value || overLimit)
                .help("Confirm and send (⌘Return)")
            }
        }
        .padding(24)
        .frame(width: 580, height: 540)
        .background(Theme.window)
        .foregroundStyle(Theme.text)
        .motion(Motion.smooth, value: error.value)
        .onAppear { editorFocused = true }
        .onDisappear { task.value?.cancel() }
        .alert(target.insert ? "Insert this document?" : "Replace this document?", isPresented: $confirming.value) {
            Button(target.insert ? "Insert" : "Replace", role: target.insert ? nil : .destructive) { submit() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(confirmationDetail)
        }
    }

    private func labeled(_ title: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.tertiary)
            Text(value)
                .font(.system(size: 13, weight: .semibold, design: .monospaced))
                .textSelection(.enabled)
                .lineLimit(1)
                .truncationMode(.middle)
                .accessibilityLabel(title)
                .accessibilityValue(value)
        }
    }

    private var confirmationDetail: String {
        let action = target.insert
            ? "This adds a new document. If a document with this ID already exists, the server refuses the insert"
            : "This overwrites the document with this ID. Lens does not check versions, so any change made since you last read it is lost"
        return """
        \(action):

        Collection: \(target.collection)
        Document ID: \(target.docID)
        Project: \(profile.project)
        Server: \(profile.serverName) (\(profile.endpoint ?? "no address"))
        """
    }

    private func submit() {
        guard !working.value else { return }
        working.value = true
        error.value = nil
        let body = text.value
        task.value = Task {
            let outcome = await session.documentWrite(
                insert: target.insert, collection: target.collection, id: target.docID, document: body)
            working.value = false
            switch outcome {
            case .applied:
                onApplied(DocRef(collection: target.collection, id: target.docID))
                dismiss()
                announceMutation(target.insert ? "Document inserted." : "Document replaced.")
            case .indeterminate(let message):
                onUncertain(message)
                dismiss()
            case .refused(let message):
                error.value = message
            }
        }
    }
}
