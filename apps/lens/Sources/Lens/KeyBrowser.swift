import LensCore
import SwiftUI

/// Each sheet owns its prefix and cursor history. Closing it cancels the active request.
struct KeyBrowser: View {
    @ObservedObject var session: SessionModel
    let select: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @StateObject private var model: BrowseState

    init(session: SessionModel, select: @escaping (String) -> Void) {
        self.session = session
        self.select = select
        _model = StateObject(wrappedValue: BrowseState(prefix: session.readPrefix))
    }
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Label("Browse keys", systemImage: "list.bullet")
                    .font(.title2.weight(.semibold))
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                Button("Close") { dismiss() }
                    .buttonStyle(SecondaryButtonStyle())
                    .keyboardShortcut(.cancelAction)
            }
            HStack(spacing: 10) {
                Image(systemName: "line.3.horizontal.decrease").foregroundStyle(Theme.accent)
                    .accessibilityHidden(true)
                TextField("Prefix", text: $model.prefix, prompt: Theme.prompt("All keys or a prefix, e.g. users/"))
                    .textFieldStyle(.plain)
                    .font(.system(.body, design: .monospaced))
                    .focused($focused)
                    .onSubmit { model.search() }
                Button("Search") { model.search() }.buttonStyle(PrimaryButtonStyle())
            }
            .inputChrome(focused: focused, height: 46, radius: 12, fill: Theme.surface)
            ZStack {
                if let error = model.error {
                    VStack(spacing: 14) {
                        Text(error).multilineTextAlignment(.center).foregroundStyle(Theme.secondary)
                        Button("Retry") { model.reload() }.buttonStyle(SecondaryButtonStyle())
                    }.padding(24)
                } else if let page = model.page {
                    if page.keys.isEmpty {
                        Text("No matching keys").foregroundStyle(Theme.secondary)
                    } else {
                        ScrollView {
                            LazyVStack(spacing: 0) {
                                ForEach(page.keys.indices, id: \.self) { index in
                                    keyButton(page.keys[index])
                                    Divider()
                                }
                            }
                        }.id(model.request)
                    }
                } else {
                    HStack {
                        Spinner()
                        Text("Reading keys…")
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .card()
            HStack {
                Text("Page \(model.history.count + 1)").monospacedDigit()
                if let count = model.page?.keys.count {
                    Text("·  \(count) \(count == 1 ? "key" : "keys")")
                }
                Spacer()
                Button("Previous") { model.previous() }
                    .keyboardShortcut("[")
                    .disabled(model.history.isEmpty)
                Button("Next") { model.next() }
                    .keyboardShortcut("]")
                    .disabled(model.page?.next == nil)
            }.foregroundStyle(Theme.secondary)
        }
        .padding(24)
        .frame(width: 540, height: 490)
        .background(Theme.window)
        .foregroundStyle(Theme.text)
        .onAppear { focused = true }
        .task(id: model.request) { await model.load(session) }
    }

    private func keyButton(_ key: String) -> some View {
        let displayKey = key.debugDescription.dropFirst().dropLast().description
        return Button {
            select(key)
            dismiss()
        } label: {
            HStack(spacing: 12) {
                Image(systemName: "key").foregroundStyle(Theme.accent)
                Text(verbatim: displayKey)
                    .font(.system(.body, design: .monospaced)).lineLimit(1).truncationMode(.middle)
                Spacer()
                Image(systemName: "chevron.right").foregroundStyle(Theme.tertiary)
            }
            .padding(.horizontal, 16).frame(height: 38).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(key.debugDescription)
        .accessibilityLabel(displayKey)
        .accessibilityHint("Inspects this key and closes the browser.")
    }
}

@MainActor
private final class BrowseState: ObservableObject {
    @Published var prefix = ""
    @Published private(set) var page: SessionModel.KeyPage?
    @Published private(set) var error: String?
    @Published private(set) var request = 0
    private(set) var history: [String] = []
    private var query = ""

    init(prefix: String) {
        self.prefix = prefix
        query = prefix
    }

    func search() {
        query = prefix
        history.removeAll()
        reload()
    }

    func previous() {
        guard !history.isEmpty else { return }
        history.removeLast()
        reload()
    }

    func next() {
        guard let cursor = page?.next else { return }
        history.append(cursor)
        reload()
    }

    func reload() {
        prefix = query
        page = nil
        error = nil
        request += 1
    }

    func load(_ session: SessionModel) async {
        let version = request
        do {
            let result = try await session.browse(prefix: query, after: history.last)
            guard request == version, !Task.isCancelled else { return }
            page = result
        } catch is CancellationError {
            return
        } catch {
            guard request == version, !Task.isCancelled else { return }
            self.error = error.localizedDescription
        }
    }
}
