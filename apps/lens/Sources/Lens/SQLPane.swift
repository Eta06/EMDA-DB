import AppKit
import LensCore
import SwiftUI

/// The SQL workspace. Running a statement uses the server-enforced read-only path by default;
/// a change goes through an explicit, confirmed write that names the statement and project.
struct SQLPane: View {
    @ObservedObject var session: SessionModel
    let profile: ConnectionProfile

    @StateObject private var statement = Local("")
    @StateObject private var params = Local("")
    @StateObject private var state = Local(SQLViewState.idle)
    @StateObject private var submitted = Local<SessionModel.SQLSubmission?>(nil)
    @StateObject private var busy = Local(false)
    @StateObject private var confirmingWrite = Local(false)
    @StateObject private var task = Local<Task<Void, Never>?>(nil)
    @FocusState private var statementFocused: Bool
    @FocusState private var paramsFocused: Bool

    private var canRun: Bool { !statement.value.trimmed.isEmpty && !busy.value }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            editor
            controls
            if let query = submitted.value, !query.matches(statement: statement.value, params: params.value) {
                Label("The request below used an earlier statement or parameters.", systemImage: "exclamationmark.triangle")
                    .font(.callout)
                    .foregroundStyle(Theme.secondary)
            }
            result
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .card()
        }
        .onDisappear { task.value?.cancel() }
        .onAppear { statementFocused = true }
        .sheet(isPresented: $confirmingWrite.value) {
            writeConfirmation
        }
    }

    // MARK: Editor

    private var editor: some View {
        VStack(alignment: .leading, spacing: 0) {
            EditableCodeTextView(text: $statement.value, accessibilityLabel: "SQL statement")
                .focused($statementFocused)
                .padding(6)
        }
        .frame(height: 150)
        .card()
        .overlay(alignment: .topLeading) {
            if statement.value.isEmpty {
                Text("SELECT id, name FROM users WHERE id = ?")
                    .font(.system(size: 12.5, design: .monospaced))
                    .foregroundStyle(Theme.tertiary.opacity(0.85))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 16)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            }
        }
    }

    private var controls: some View {
        HStack(spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "list.number").font(.system(size: 12)).foregroundStyle(Theme.tertiary)
                    .accessibilityHidden(true)
                TextField("", text: $params.value, prompt: Theme.prompt("Parameters as a JSON array, e.g. [42, \"İzmir\", true, null]"))
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5, design: .monospaced))
                    .autocorrectionDisabled()
                    .focused($paramsFocused)
                    .accessibilityLabel("Parameters (JSON array)")
            }
            .inputChrome(focused: paramsFocused, height: 38, radius: 9, fill: Theme.surface)
            Button { run(write: false) } label: {
                HStack(spacing: 6) {
                    if busy.value { Spinner() } else { Image(systemName: "play.fill").font(.system(size: 11)) }
                    Text("Run")
                }
            }
            .buttonStyle(PrimaryButtonStyle(busy: busy.value, height: 38))
            .keyboardShortcut(.return, modifiers: .command)
            .disabled(!canRun)
            .help("Run read-only, with the server enforcing that nothing changes (⌘Return)")
            Button { confirmingWrite.value = true } label: {
                Label("Run as write…", systemImage: "square.and.pencil")
            }
            .buttonStyle(SecondaryButtonStyle(height: 38))
            .disabled(!canRun)
            .help("Run on the write path, after confirming the statement and project")
        }
    }

    private var writeConfirmation: some View {
        VStack(alignment: .leading, spacing: 15) {
            Label("Review SQL write", systemImage: "square.and.pencil").font(.title2.bold())
            Text("This can change or delete data. Lens sends the statement once.")
            Text("\(profile.project)  ·  \(profile.serverName)  ·  \(profile.endpoint ?? "no address")")
                .font(.system(.body, design: .monospaced)).textSelection(.enabled)
            Text("Statement").font(.headline)
            CodeTextView(text: statement.value, accessibilityLabel: "Statement to execute")
                .padding(12).card()
            if !params.value.trimmed.isEmpty {
                Text("Parameters").font(.headline)
                CodeTextView(text: params.value, accessibilityLabel: "Parameters to send")
                    .frame(height: 64).padding(12).card()
            }
            HStack {
                Spacer()
                Button("Cancel") { confirmingWrite.value = false }
                    .keyboardShortcut(.cancelAction)
                Button("Run write", role: .destructive) {
                    confirmingWrite.value = false
                    run(write: true)
                }
                .disabled(!canRun)
            }
        }
        .padding(24).frame(width: 560, height: 450)
    }

    // MARK: Result

    private var panelKey: String {
        switch state.value {
        case .idle: "idle"
        case .loading: "loading"
        case .table(let cols, let rows, _): "table:\(cols.count):\(rows.count)"
        case .changed: "changed"
        case .refused: "refused"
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
            center {
                message("Run a query", "Write a statement and press ⌘Return. Results appear here, read-only by default.")
            }
        case .loading:
            center { message("Running…", "Waiting for the server.") }
        case .refused(let text):
            center {
                VStack(spacing: 14) {
                    ErrorBanner(message: text)
                    Button("Run current statement read-only") { run(write: false) }.buttonStyle(SecondaryButtonStyle()).disabled(!canRun)
                }
                .frame(maxWidth: 460)
            }
        case .uncertain(let text):
            center {
                VStack(spacing: 12) {
                    Image(systemName: "questionmark.circle").font(.system(size: 30)).foregroundStyle(Theme.tertiary)
                    Text("The write was not confirmed").font(.system(size: 15, weight: .semibold))
                    Text(text)
                        .font(.system(size: 12.5)).foregroundStyle(Theme.secondary)
                        .multilineTextAlignment(.center).frame(maxWidth: 420)
                        .onAppear { AccessibilityNotification.Announcement(text).post() }
                }
            }
        case .changed(let count, let status, let date):
            center {
                VStack(spacing: 10) {
                    Image(systemName: "checkmark.circle.fill").font(.system(size: 30)).foregroundStyle(Theme.accent)
                    Text(count == 1 ? "1 row changed" : "\(count.formatted()) rows changed")
                        .font(.system(size: 15, weight: .semibold)).monospacedDigit()
                    if let status {
                        Text(status.replacingOccurrences(of: "_", with: " "))
                            .font(.system(size: 12)).foregroundStyle(Theme.secondary)
                    }
                    Text("at " + date.formatted(date: .omitted, time: .standard))
                        .font(.system(size: 11)).monospacedDigit().foregroundStyle(Theme.tertiary)
                }
            }
        case .table(let cols, let rows, let date):
            ResultTable(columns: cols, rows: rows, date: date)
        }
    }

    private func center<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        content().frame(maxWidth: .infinity, maxHeight: .infinity).padding(24)
    }

    private func message(_ title: String, _ text: String) -> some View {
        VStack(spacing: 8) {
            LensScan().padding(.bottom, 6)
            Text(title).font(.system(size: 15, weight: .semibold))
            Text(text)
                .font(.system(size: 12.5)).foregroundStyle(Theme.secondary)
                .multilineTextAlignment(.center).lineLimit(3).frame(maxWidth: 380)
        }
        .accessibilityElement(children: .combine)
    }

    // MARK: Run

    private func run(write: Bool) {
        guard canRun else { return }
        busy.value = true
        state.value = .loading
        let query = SessionModel.SQLSubmission(statement: statement.value, params: params.value)
        submitted.value = query
        task.value = Task {
            let outcome = await session.runSQL(query.statement, params: query.params, write: write)
            busy.value = false
            switch outcome {
            case .rows(let columns, let rows): state.value = .table(columns: columns, rows: rows, at: Date())
            case .changed(let count, let status):
                state.value = .changed(count: count, status: status, at: Date())
                announceMutation(count == 1 ? "1 row changed." : "\(count.formatted()) rows changed.")
            case .refused(let message): state.value = .refused(message: message)
            case .indeterminate(let message): state.value = .uncertain(message: message)
            }
        }
    }
}

private enum SQLViewState: Equatable {
    case idle
    case loading
    case table(columns: [String], rows: [[SqlCell]], at: Date)
    case changed(count: Int, status: String?, at: Date)
    case refused(message: String)
    case uncertain(message: String)
}

/// A scrollable results grid. Integers keep their exact text, so a 64-bit value is never rounded.
private struct ResultTable: View {
    let columns: [String]
    let rows: [[SqlCell]]
    let date: Date
    @StateObject private var copied = Local(false)
    @StateObject private var copies = Local(0)

    private var widths: [CGFloat] {
        columns.indices.map { column in
            var longest = columns[column].count
            for row in rows where column < row.count {
                longest = max(longest, Self.display(row[column]).count)
            }
            return min(280, max(64, CGFloat(longest) * 7.5 + 24))
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text(summary).font(.system(size: 11)).monospacedDigit().foregroundStyle(Theme.tertiary)
                Spacer(minLength: 12)
                copyButton
            }
            .padding(.leading, 16).padding(.trailing, 12).padding(.vertical, 10)
            Rectangle().fill(Theme.line).frame(height: 1)
            if rows.isEmpty {
                VStack(spacing: 10) {
                    headerRow
                    Divider()
                    Text("No rows.").font(.system(size: 12.5)).foregroundStyle(Theme.secondary).padding(.top, 20)
                    Spacer(minLength: 0)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            } else {
                ScrollView([.horizontal, .vertical]) {
                    VStack(alignment: .leading, spacing: 0) {
                        headerRow
                        ForEach(rows.indices, id: \.self) { index in
                            dataRow(rows[index], index: index, shaded: index.isMultiple(of: 2))
                        }
                    }
                }
            }
        }
    }

    private var summary: String {
        let r = rows.count, c = columns.count
        return "\(r.formatted()) \(r == 1 ? "row" : "rows") × \(c) \(c == 1 ? "column" : "columns"), at "
            + date.formatted(date: .omitted, time: .standard)
    }

    private var headerRow: some View {
        HStack(spacing: 0) {
            ForEach(columns.indices, id: \.self) { column in
                Text(columns[column])
                    .accessibilityAddTraits(.isHeader)
                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(Theme.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
                    .padding(.horizontal, 10).padding(.vertical, 8)
                    .frame(width: widths[column], alignment: .leading)
            }
        }
        .background(Theme.field.opacity(0.6))
        .overlay(alignment: .bottom) { Rectangle().fill(Theme.line).frame(height: 1) }
    }

    private func dataRow(_ row: [SqlCell], index: Int, shaded: Bool) -> some View {
        HStack(spacing: 0) {
            ForEach(columns.indices, id: \.self) { column in
                let value = column < row.count ? row[column] : .null
                cell(value)
                    .accessibilityLabel("Row \(index + 1), \(columns[column])")
                    .accessibilityValue(Self.display(value))
                    .frame(width: widths[column], alignment: .leading)
            }
        }
        .background(shaded ? Theme.field.opacity(0.35) : .clear)
        .overlay(alignment: .bottom) { Rectangle().fill(Theme.line.opacity(0.5)).frame(height: 1) }
    }

    @ViewBuilder
    private func cell(_ value: SqlCell) -> some View {
        Group {
            switch value {
            case .null:
                Text("NULL").foregroundStyle(Theme.tertiary).italic()
            case .bool(let flag):
                Text(flag ? "true" : "false").foregroundStyle(Theme.accent)
            case .int(let text):
                Text(text).monospacedDigit().foregroundStyle(Theme.text)
            case .real(let number):
                Text(Self.display(.real(number))).monospacedDigit().foregroundStyle(Theme.text)
            case .text(let string):
                Text(string).foregroundStyle(Theme.text)
            }
        }
        .font(.system(size: 12, design: .monospaced))
        .lineLimit(1)
        .truncationMode(.tail)
        .textSelection(.enabled)
        .padding(.horizontal, 10).padding(.vertical, 7)
        .help(Self.display(value))
    }

    /// Exact text for a cell. An integer is its stored digits; a real is round-trippable.
    static func display(_ value: SqlCell) -> String {
        switch value {
        case .null: "NULL"
        case .bool(let flag): flag ? "true" : "false"
        case .int(let text): text
        case .real(let number): String(number)
        case .text(let string): string
        }
    }

    private var copyButton: some View {
        Button(action: copy) {
            HStack(spacing: 6) {
                Image(systemName: copied.value ? "checkmark" : "doc.on.doc")
                    .contentTransition(.symbolEffect(.replace)).frame(width: 14)
                ZStack(alignment: .leading) {
                    Text("Copy TSV").opacity(copied.value ? 0 : 1)
                    Text("Copied").opacity(copied.value ? 1 : 0)
                }
            }
            .foregroundStyle(copied.value ? Theme.accent : Theme.text)
        }
        .buttonStyle(SecondaryButtonStyle(height: 28))
        .keyboardShortcut("c", modifiers: [.command, .shift])
        .help("Copy the results as tab-separated text (⇧⌘C)")
        .accessibilityLabel(copied.value ? "Copied" : "Copy results")
        .motion(Motion.smooth, value: copied.value)
        .task(id: copies.value) {
            guard copied.value, (try? await Task.sleep(for: .seconds(1.6))) != nil else { return }
            copied.value = false
        }
    }

    private func copy() {
        var lines = [columns.joined(separator: "\t")]
        for row in rows {
            lines.append(row.map { Self.display($0) }.joined(separator: "\t"))
        }
        NSPasteboard.general.clearContents()
        guard NSPasteboard.general.setString(lines.joined(separator: "\n"), forType: .string) else { return }
        copied.value = true
        copies.value += 1
        AccessibilityNotification.Announcement("Results copied").post()
    }
}
