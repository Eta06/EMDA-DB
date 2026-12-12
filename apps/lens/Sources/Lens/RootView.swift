import LensCore
import SwiftUI

struct RootView: View {
    @ObservedObject var store: ProfileStore
    @ObservedObject var session: SessionModel
    @ObservedObject var theme: ThemeController
    /// While the profile list has the keyboard, a new form must not take it away.
    @StateObject private var listHasFocus = Local(false)

    var body: some View {
        HStack(spacing: 0) {
            SidebarView(store: store, session: session, theme: theme, hasFocus: listHasFocus)
                .frame(width: 240)
            Rectangle().fill(Theme.line).frame(width: 1)
            VStack(spacing: 0) {
                StatusBar(phase: session.phase)
                if let message = store.storageError {
                    ErrorBanner(message: message)
                        .padding(.horizontal, 32)
                        .padding(.bottom, 12)
                        .transition(.rise)
                }
                content
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Theme.window)
        }
        .background(Theme.window)
        .frame(minWidth: 860, minHeight: 620)
        .ignoresSafeArea()
        .foregroundStyle(Theme.text)
        .tint(Theme.accent)
        .motion(Motion.smooth, value: store.storageError)
        // A connection and its token belong to one profile.
        .onChange(of: store.selectedID) { session.reset() }
    }

    private var content: some View {
        ZStack {
            if case .connected(let connection) = session.phase {
                InspectorView(session: session, profile: connection.profile)
                    .transition(.rise)
            } else {
                ConnectionView(
                    store: store, session: session, profileID: store.selectedID, takesFocus: !listHasFocus.value)
                    .id(store.selectedID)
                    .transition(.rise)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .motion(Motion.phase, value: session.connectedProfileID)
        .motion(Motion.smooth, value: store.selectedID)
    }
}

/// Connection state on the left, the standing read-only promise on the right.
private struct StatusBar: View {
    let phase: SessionModel.Phase

    var body: some View {
        HStack {
            StatusPill(phase: phase)
            Spacer()
            Label("Reads unless you confirm a change", systemImage: "eye")
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(Theme.secondary)
                .help("Lens only reads values. Creating, updating or deleting a key always takes an explicit, confirmed action.")
        }
        .padding(.horizontal, 32)
        .frame(height: 56)
    }
}

private struct StatusPill: View {
    let phase: SessionModel.Phase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var connected: Bool {
        if case .connected = phase { true } else { false }
    }

    private var label: String {
        switch phase {
        case .disconnected: "Not connected"
        case .connecting: "Connecting"
        case .connected: "Connected"
        }
    }

    var body: some View {
        let idle = phase == .disconnected
        HStack(spacing: 7) {
            dot
            Text(label).font(.system(size: 11, weight: .semibold)).contentTransition(.opacity)
        }
        .foregroundStyle(idle ? Theme.secondary : Theme.accent)
        .padding(.horizontal, 10)
        .frame(height: 24)
        .background(idle ? Theme.line.opacity(0.55) : Theme.accentSoft, in: Capsule())
        .motion(Motion.smooth, value: label)
        .accessibilityElement(children: .combine)
    }

    private var dot: some View {
        let pulsing = phase == .connecting && !reduceMotion
        return TimelineView(.animation(minimumInterval: nil, paused: !pulsing)) { timeline in
            dotShape(wave: pulsing ? timeline.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 1.2) / 1.2 : nil)
        }
        .frame(width: 7, height: 7)
    }

    private func dotShape(wave: Double?) -> some View {
        Circle()
            .strokeBorder(.foreground, lineWidth: 1.5)
            .background(Circle().fill(.foreground.opacity(connected ? 1 : 0)))
            .background {
                if let wave {
                    Circle().fill(.foreground.opacity(0.45 * (1 - wave))).scaleEffect(1 + 1.6 * wave)
                }
            }
            .frame(width: 7, height: 7)
    }
}
