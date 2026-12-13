import AppKit
import LensCore
import SwiftUI

struct ConnectionView: View {
    @ObservedObject var store: ProfileStore
    @ObservedObject var session: SessionModel
    let profileID: UUID
    let takesFocus: Bool
    @FocusState private var focus: ProfileField?
    @StateObject private var rejections = Local(0)
    @StateObject private var nameHovered = Local(false)

    private static let order: [ProfileField] = [
        .host, .port, .serverName, .caFile, .project, .credential, .prefix, .token,
    ]

    private var connecting: Bool { session.phase == .connecting }
    private var profile: ConnectionProfile {
        store.profiles.first { $0.id == profileID } ?? store.selected
    }

    var body: some View {
        // What is still missing, recomputed as the person types. Shown only as progress, never as an error.
        let missing = Validation.problems(in: profile, token: session.token)
        let serverReady = [.host, .port, .serverName, .caFile].allSatisfy { missing[$0] == nil }
        let accessReady = [.project, .credential, .token].allSatisfy { missing[$0] == nil }
        // The token leaves memory on success, but the route stays complete while this view fades out.
        let connected = session.connectedProfileID == profileID

        ScrollViewReader { scroll in
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    title
                    RouteView(
                        endpoint: profile.endpoint, project: profile.project.trimmed,
                        serverReady: serverReady, accessReady: accessReady || connected, connecting: connecting)
                        .padding(.vertical, 10)

                    Group {
                        server(ready: serverReady)
                        access(ready: accessReady || connected)
                    }
                    .disabled(connecting)
                    .opacity(connecting ? 0.6 : 1)

                    if let message = session.connectionError {
                        ErrorBanner(message: message).transition(.rise)
                    }
                    actions.id("actions")
                }
                .frame(maxWidth: 540)
                .padding(.horizontal, 32)
                .padding(.top, 8)
                .padding(.bottom, 28)
                .frame(maxWidth: .infinity)
                .motion(Motion.smooth, value: session.connectionError)
                .motion(Motion.smooth, value: session.problems)
                .motion(Motion.smooth, value: connecting)
            }
            .onChange(of: session.connectionError) {
                if session.connectionError != nil { scroll.scrollTo("actions", anchor: .bottom) }
            }
            .onChange(of: rejections.value) {
                if let field = Self.order.first(where: { session.problems[$0] != nil }) {
                    focus = field
                    scroll.scrollTo(field)
                }
            }
        }
        .onSubmit(connect)
        .onChange(of: profile) { session.clearProblems() }
        .onChange(of: session.readPrefix) { session.clearProblems() }
        .onChange(of: session.token) { session.clearProblems() }
        .onAppear {
            guard takesFocus else { return }
            focus = Self.order.first { missing[$0] != nil }
        }
    }

    private func connect() {
        session.connect(profile)
        if !session.problems.isEmpty { rejections.value += 1 }
    }

    // MARK: Title

    private var title: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 8) {
                // The hidden text sizes the field, so the pencil sits right after the name.
                Text(profile.name.isEmpty ? "Connection name" : profile.name)
                    .lineLimit(1)
                    .padding(.trailing, 6)
                    .hidden()
                    .overlay {
                        TextField("", text: binding(\.name), prompt: Text("Connection name"))
                            .textFieldStyle(.plain)
                            .autocorrectionDisabled()
                            .focused($focus, equals: .name)
                            .accessibilityLabel("Connection name")
                    }
                    .font(.system(size: 24, weight: .semibold))
                Image(systemName: "pencil")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(focus == .name || nameHovered.value ? Theme.accent : Theme.tertiary)
                    .accessibilityHidden(true)
                Spacer(minLength: 0)
            }
            .padding(.bottom, 3)
            .overlay(alignment: .bottom) {
                Rectangle()
                    .fill(focus == .name ? Theme.accent : Theme.line)
                    .frame(height: focus == .name ? 1.5 : 1)
                    .opacity(focus == .name || nameHovered.value ? 1 : 0)
            }
            .contentShape(Rectangle())
            .onTapGesture { focus = .name }
            .onHover { nameHovered.value = $0 }
            .help("Rename this connection")
            .motion(Motion.quick, value: focus == .name)
            .motion(Motion.quick, value: nameHovered.value)

            Text("Enter your server and credentials. You’ll confirm changes to keys, documents and SQL data before sending them.")
                .font(.system(size: 13))
                .foregroundStyle(Theme.secondary)
        }
        .disabled(connecting)
    }

    // MARK: Steps

    private func server(ready: Bool) -> some View {
        step("Server", "Where it runs and how to trust it", ready: ready) {
            row("Address", problems: [.host, .port]) {
                input("IP address", .host, text: binding(\.host), prompt: "127.0.0.1")
                Text(":").foregroundStyle(Theme.tertiary).accessibilityHidden(true)
                input("Port", .port, text: binding(\.port), prompt: "7443").frame(width: 76)
            }
            row("TLS name", problems: [.serverName]) {
                input(
                    "TLS server name", .serverName, text: binding(\.serverName), prompt: "localhost",
                    help: "The name on the server certificate")
            }
            row("CA certificate", problems: [.caFile]) {
                input("CA certificate", .caFile, text: binding(\.caFile), prompt: "/path/to/ca.pem")
                Button("Choose…", action: chooseCertificate).buttonStyle(SecondaryButtonStyle())
                    .accessibilityLabel("Choose CA certificate")
            }
        }
    }

    private func access(ready: Bool) -> some View {
        step("Access", "Which project, and who is reading", ready: ready) {
            row("Project", problems: [.project]) {
                input("Project", .project, text: binding(\.project), prompt: "Project ID")
            }
            row("Credential", problems: [.credential]) {
                input("Credential ID", .credential, text: binding(\.credential), prompt: "operator")
            }
            row("Key prefix", problems: [.prefix]) {
                input("Readable prefix", .prefix, text: $session.readPrefix, prompt: "Optional for scoped keys, e.g. team/")
            }
            row("Token", problems: [.token], note: "Held in memory for this session. Never saved.") {
                tokenInput
            }
        }
    }

    private var tokenInput: some View {
        let count = session.token.trimmed.count
        let valid = Validation.isToken(session.token.trimmed)
        return HStack(spacing: 8) {
            SecureField("", text: $session.token, prompt: Theme.prompt("64 hexadecimal characters"))
                .textFieldStyle(.plain)
                .font(.system(size: 13))
                .focused($focus, equals: .token)
                .accessibilityLabel("Access token")
                .accessibilityHint(session.problems[.token] ?? "64 hexadecimal characters")
            if count > 0 {
                HStack(spacing: 4) {
                    if valid { Image(systemName: "checkmark") }
                    Text("\(count)/64").monospacedDigit()
                }
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(valid ? Theme.accent : Theme.tertiary)
                .transition(.opacity)
                .accessibilityLabel("\(count) of 64 characters")
            }
        }
        .inputChrome(focused: focus == .token, invalid: session.problems[.token] != nil)
        .modifier(shake(.token))
        .motion(Motion.quick, value: valid)
        .id(ProfileField.token)
    }

    private func step<Rows: View>(
        _ title: String, _ summary: String, ready: Bool, @ViewBuilder rows: () -> Rows
    ) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(title).font(.system(size: 13, weight: .semibold)).accessibilityAddTraits(.isHeader)
                Text(summary).font(.system(size: 12)).foregroundStyle(Theme.tertiary)
                Spacer()
                Image(systemName: ready ? "checkmark.circle.fill" : "circle.dashed")
                    .contentTransition(.symbolEffect(.replace))
                    .font(.system(size: 14, weight: .medium))
                    .foregroundStyle(ready ? Theme.accent : Theme.tertiary)
                    .accessibilityLabel(ready ? "Complete" : "Incomplete")
            }
            .padding(.bottom, 2)
            rows()
        }
        .padding(16)
        .card()
        .motion(Motion.smooth, value: ready)
    }

    private func row<Content: View>(
        _ label: String, problems ids: [ProfileField], note: String? = nil, @ViewBuilder content: () -> Content
    ) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text(label)
                .font(.system(size: 12.5))
                .foregroundStyle(Theme.secondary)
                .frame(width: 92, height: 34, alignment: .leading)
                .contentShape(Rectangle())
                .onTapGesture { focus = ids.first }
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 8) { content() }
                let messages = ids.compactMap { id in
                    session.problems[id].map { id == .port ? "Port must be \($0)." : $0 }
                }
                if !messages.isEmpty {
                    Text(messages.joined(separator: " "))
                        .font(.system(size: 11))
                        .foregroundStyle(Theme.danger)
                        .transition(.opacity)
                } else if let note {
                    Text(note).font(.system(size: 11)).foregroundStyle(Theme.tertiary)
                }
            }
        }
    }

    private func input(
        _ title: String, _ id: ProfileField, text: Binding<String>, prompt: String, help: String? = nil
    ) -> some View {
        TextField("", text: text, prompt: Theme.prompt(prompt))
            .textFieldStyle(.plain)
            .font(.system(size: 13, design: .monospaced))
            .autocorrectionDisabled()
            .focused($focus, equals: id)
            .inputChrome(focused: focus == id, invalid: session.problems[id] != nil)
            .modifier(shake(id))
            .help(help ?? "")
            .accessibilityLabel(title)
            .accessibilityHint(session.problems[id] ?? help ?? "")
            .id(id)
    }

    private func shake(_ id: ProfileField) -> some ViewModifier {
        ShakeOnReject(count: rejections.value, invalid: session.problems[id] != nil)
    }

    // MARK: Actions

    private var actions: some View {
        HStack(spacing: 10) {
            Button(action: connect) {
                HStack(spacing: 8) {
                    if connecting { Spinner() }
                    Text(connecting ? "Verifying server and credentials…" : "Connect")
                        .contentTransition(.opacity)
                }
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(PrimaryButtonStyle(busy: connecting, height: 40))
            .keyboardShortcut(.defaultAction)
            .disabled(connecting)
            if connecting {
                Button("Cancel") { session.cancelConnecting() }
                    .buttonStyle(SecondaryButtonStyle(height: 40))
                    .keyboardShortcut(.cancelAction)
                    .transition(.opacity.combined(with: .move(edge: .trailing)))
            }
        }
        .padding(.top, 4)
    }

    private func binding(_ path: WritableKeyPath<ConnectionProfile, String>) -> Binding<String> {
        let id = profileID
        return Binding(
            get: { store.profiles.first { $0.id == id }?[keyPath: path] ?? "" },
            set: { value in
                guard var profile = store.profiles.first(where: { $0.id == id }) else { return }
                profile[keyPath: path] = value
                store.update(profile)
            })
    }

    private func chooseCertificate() {
        let panel = NSOpenPanel()
        panel.message = "Choose the CA certificate that issued the server certificate."
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.showsHiddenFiles = true
        guard panel.runModal() == .OK, let url = panel.url else { return }
        binding(\.caFile).wrappedValue = url.path
    }
}

private struct ShakeOnReject: ViewModifier {
    let count: Int
    let invalid: Bool

    func body(content: Content) -> some View {
        content
            .modifier(Shake(count: CGFloat(count), amplitude: invalid ? 4 : 0))
            .motion(.easeOut(duration: 0.4), value: count)
    }
}

// MARK: - Route

/// The path a read takes. Each leg is drawn in as its details become valid, and
/// pulses travel along it while Lens is verifying the connection.
private struct RouteView: View {
    let endpoint: String?
    let project: String
    let serverReady: Bool
    let accessReady: Bool
    let connecting: Bool

    var body: some View {
        let complete = serverReady && accessReady
        HStack(alignment: .top, spacing: 0) {
            node("laptopcomputer", "This Mac", "Lens", ready: true)
            RouteLink(ready: serverReady, connecting: connecting)
                .overlay { lock }
                .padding(.horizontal, Self.overlap)
            node("server.rack", "Server", endpoint ?? "No address yet", ready: serverReady)
            RouteLink(ready: complete, connecting: connecting)
                .padding(.horizontal, Self.overlap)
            node("cylinder.split.1x2", "Project", project.isEmpty ? "No project yet" : project, ready: complete)
        }
        .motion(Motion.phase, value: serverReady)
        .motion(Motion.phase, value: complete)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Connection route")
        .accessibilityValue(
            "Server details \(serverReady ? "complete" : "incomplete"), access details \(accessReady ? "complete" : "incomplete")")
    }

    private static let nodeWidth: CGFloat = 132
    private static let diameter: CGFloat = 48
    /// Extends a link from the edge of a node's text column to just short of its circle.
    private static let overlap = -(nodeWidth - diameter) / 2 + 8

    private func node(_ symbol: String, _ title: String, _ detail: String, ready: Bool) -> some View {
        VStack(spacing: 2) {
            Image(systemName: symbol)
                .font(.system(size: 18, weight: .medium))
                .foregroundStyle(ready ? Theme.accent : Theme.tertiary)
                .frame(width: Self.diameter, height: Self.diameter)
                .background(ready ? Theme.accentSoft : Theme.surface, in: Circle())
                .overlay(Circle().strokeBorder(ready ? Theme.accent : Theme.line, lineWidth: 1.5))
                .padding(.bottom, 6)
            Text(title).font(.system(size: 12, weight: .semibold))
            Text(detail)
                .font(.system(size: 11))
                .monospacedDigit()
                .foregroundStyle(Theme.secondary)
                .lineLimit(1)
                .truncationMode(.middle)
        }
        .frame(width: Self.nodeWidth)
    }

    private var lock: some View {
        Image(systemName: serverReady ? "lock.fill" : "lock.open")
            .contentTransition(.symbolEffect(.replace))
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(serverReady ? Theme.accent : Theme.tertiary)
            .frame(width: 26, height: 26)
            .background(Theme.window, in: Circle())
    }
}

private struct RouteLink: View {
    let ready: Bool
    let connecting: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ZStack {
            HorizontalLine().stroke(
                Theme.tertiary.opacity(0.45), style: StrokeStyle(lineWidth: 1.5, lineCap: .round, dash: [1, 5]))
                .opacity(ready ? 0 : 1)
            HorizontalLine()
                .trim(from: 0, to: ready ? 1 : 0)
                .stroke(Theme.accent.opacity(connecting ? 0.35 : 1), style: StrokeStyle(lineWidth: 2, lineCap: .round))
            if connecting && !reduceMotion { pulses.transition(.opacity) }
        }
        .frame(height: 48)
    }

    private var pulses: some View {
        TimelineView(.animation) { timeline in
            Canvas { context, size in
                let time = timeline.date.timeIntervalSinceReferenceDate
                for index in 0..<2 {
                    let progress = (time / 1.3 + Double(index) / 2).truncatingRemainder(dividingBy: 1)
                    let dot = CGRect(x: size.width * CGFloat(progress) - 3, y: size.height / 2 - 3, width: 6, height: 6)
                    context.fill(
                        Path(ellipseIn: dot), with: .color(Theme.accent.opacity(min(1, 4 * sin(progress * .pi)))))
                }
            }
        }
    }
}

private struct HorizontalLine: Shape {
    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: rect.minX, y: rect.midY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.midY))
        return path
    }
}
