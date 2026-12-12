import LensCore
import SwiftUI

/// The three workspaces an open project offers. Keys is the default.
enum Workspace: String, CaseIterable, Identifiable {
    case kv, documents, sql

    var id: Self { self }

    var title: String {
        switch self {
        case .kv: "Keys"
        case .documents: "Documents"
        case .sql: "SQL"
        }
    }

    var symbol: String {
        switch self {
        case .kv: "key.fill"
        case .documents: "doc.text.fill"
        case .sql: "tablecells.fill"
        }
    }
}

/// Shown while connected. A header names the project and switches workspaces; each
/// workspace below reads on request and changes data only through an explicit, confirmed step.
struct WorkspaceView: View {
    @ObservedObject var session: SessionModel
    let profile: ConnectionProfile
    @StateObject private var workspace = Local(Workspace.kv)

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            header
            pane
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .padding(.horizontal, 32)
        .padding(.top, 8)
        .padding(.bottom, 28)
        .background(shortcuts)
    }

    /// ⌘1/⌘2/⌘3 switch workspaces without reaching for the mouse.
    private var shortcuts: some View {
        Group {
            ForEach(Array(Workspace.allCases.enumerated()), id: \.element) { index, choice in
                Button(choice.title) { workspace.value = choice }
                    .keyboardShortcut(KeyEquivalent(Character("\(index + 1)")), modifiers: .command)
            }
        }
        .opacity(0)
        .accessibilityHidden(true)
    }

    // MARK: Header

    private var header: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 16) {
                Text(profile.displayName)
                    .font(.system(size: 22, weight: .semibold))
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 8)
                Button("Disconnect") { session.disconnect() }
                    .buttonStyle(SecondaryButtonStyle())
                    .keyboardShortcut("d", modifiers: [.command, .shift])
                    .help("Disconnect and forget the token (⇧⌘D)")
            }
            HStack(spacing: 14) {
                fact("lock.fill", profile.endpoint ?? "", "Endpoint", help: "TLS name: \(profile.serverName)")
                fact("cylinder.split.1x2", profile.project, "Project")
                fact("person.fill", profile.credential, "Credential")
                Spacer(minLength: 0)
            }
            WorkspacePicker(selection: $workspace.value)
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

    // MARK: Pane

    @ViewBuilder
    private var pane: some View {
        ZStack {
            switch workspace.value {
            case .kv:
                KeyValuePane(session: session, profile: profile)
            case .documents:
                DocumentsPane(session: session, profile: profile)
            case .sql:
                SQLPane(session: session, profile: profile)
            }
        }
        .id(workspace.value)
        .transition(.rise)
        .motion(Motion.smooth, value: workspace.value)
    }
}

/// A native segmented control. The selected segment's pill slides between the three.
private struct WorkspacePicker: View {
    @Binding var selection: Workspace
    @Namespace private var pill

    var body: some View {
        HStack(spacing: 0) {
            ForEach(Array(Workspace.allCases.enumerated()), id: \.element) { index, choice in
                let selected = selection == choice
                Button { selection = choice } label: {
                    HStack(spacing: 6) {
                        Image(systemName: choice.symbol).font(.system(size: 11))
                        Text(choice.title)
                        Text("⌘\(index + 1)")
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(Theme.tertiary)
                            .opacity(selected ? 0 : 1)
                    }
                    .font(.system(size: 12.5, weight: selected ? .semibold : .medium))
                    .foregroundStyle(selected ? Theme.accent : Theme.secondary)
                    .frame(maxWidth: .infinity)
                    .frame(height: 32)
                    .background {
                        if selected {
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(Theme.surface)
                                .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(Theme.line))
                                .matchedGeometryEffect(id: "pill", in: pill)
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("Switch to the \(choice.title) workspace (⌘\(index + 1))")
            }
        }
        .padding(3)
        .background(Theme.line.opacity(0.55), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
        .motion(Motion.smooth, value: selection)
        .accessibilityRepresentation {
            Picker("Workspace", selection: $selection) {
                ForEach(Workspace.allCases) { Text($0.title).tag($0) }
            }
            .pickerStyle(.segmented)
        }
    }
}
