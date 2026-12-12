import LensCore
import SwiftUI

struct SidebarView: View {
    @ObservedObject var store: ProfileStore
    @ObservedObject var session: SessionModel
    @ObservedObject var theme: ThemeController
    @ObservedObject var hasFocus: Local<Bool>
    @StateObject private var deleting = Local<UUID?>(nil)
    @FocusState private var listFocused: Bool
    @Namespace private var selection

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                LensMark(size: 34)
                VStack(alignment: .leading, spacing: 1) {
                    Text("Lens").font(.system(size: 16, weight: .semibold))
                    Text("for EMDA-DB").font(.system(size: 11)).foregroundStyle(Theme.secondary)
                }
            }
            .accessibilityElement(children: .combine)
            .padding(.horizontal, 16)
            // Clear the window controls under the hidden title bar.
            .padding(.top, 48)
            .padding(.bottom, 26)

            HStack {
                Text("Connections")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Theme.secondary)
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                Button {
                    listFocused = false
                    hasFocus.value = false
                    store.add()
                } label: {
                    Image(systemName: "plus")
                }
                .buttonStyle(IconButtonStyle())
                .help("New connection (⌘N)")
                .accessibilityLabel("New connection")
            }
            .padding(.leading, 18)
            .padding(.trailing, 12)
            .padding(.bottom, 6)

            list
            ThemeSwitch(theme: theme).padding(12)
        }
        .background(Theme.sidebar)
        .onChange(of: listFocused) { hasFocus.value = listFocused }
        .confirmationDialog("Delete “\(deletingProfile?.displayName ?? "connection")”?", isPresented: deletionIsPresented,
                            titleVisibility: .visible, presenting: deletingProfile) { profile in
            Button("Delete", role: .destructive) {
                store.delete(profile.id)
            }
        } message: { _ in
            Text("This removes the saved connection from this Mac. Nothing on the server changes.")
        }
    }

    private var deletingProfile: ConnectionProfile? {
        guard let id = deleting.value else { return nil }
        return store.profiles.first { $0.id == id }
    }

    private var deletionIsPresented: Binding<Bool> {
        Binding(
            get: { deletingProfile != nil },
            set: { if !$0 { deleting.value = nil } }
        )
    }

    private func requestDeletion(_ id: UUID) {
        deleting.value = store.profiles.contains { $0.id == id } ? id : nil
    }

    private var list: some View {
        ScrollViewReader { scroll in
            ScrollView {
                VStack(spacing: 2) {
                    ForEach(store.profiles) { profile in
                        row(profile).transition(.opacity.combined(with: .scale(scale: 0.96)))
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 2)
                .motion(Motion.smooth, value: store.profiles.map(\.id))
                .motion(Motion.smooth, value: store.selectedID)
            }
            .focusable()
            .focused($listFocused)
            .focusEffectDisabled()
            .onMoveCommand { direction in
                if direction == .up { store.step(-1) }
                if direction == .down { store.step(1) }
            }
            .onDeleteCommand { requestDeletion(store.selectedID) }
            .onChange(of: store.selectedID) { scroll.scrollTo(store.selectedID) }
            .accessibilityLabel("Connections")
        }
    }

    private func row(_ profile: ConnectionProfile) -> some View {
        let selected = profile.id == store.selectedID
        return ProfileRow(
            profile: profile, connected: session.connectedProfileID == profile.id, selected: selected,
            focused: selected && listFocused, namespace: selection
        ) {
            actions(for: profile)
        }
        .onTapGesture {
            store.selectedID = profile.id
            listFocused = true
        }
        .contextMenu { actions(for: profile) }
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
        .accessibilityAction { store.selectedID = profile.id }
        .id(profile.id)
    }

    @ViewBuilder
    private func actions(for profile: ConnectionProfile) -> some View {
        Button("Duplicate") {
            store.selectedID = profile.id
            store.duplicateSelected()
        }
        Button("Delete…", role: .destructive) {
            requestDeletion(profile.id)
        }
    }
}

private struct ProfileRow<Actions: View>: View {
    let profile: ConnectionProfile
    let connected: Bool
    let selected: Bool
    let focused: Bool
    let namespace: Namespace.ID
    @ViewBuilder let actions: Actions
    @StateObject private var hover = Local(false)

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 9, style: .continuous)
        HStack(spacing: 10) {
            Image(systemName: connected ? "checkmark.circle.fill" : "server.rack")
                .contentTransition(.symbolEffect(.replace))
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(selected || connected ? Theme.accent : Theme.secondary)
                .frame(width: 18)
            VStack(alignment: .leading, spacing: 2) {
                Text(profile.displayName)
                    .font(.system(size: 13, weight: selected ? .semibold : .medium))
                    .lineLimit(1)
                Text(connected ? "Connected" : profile.endpoint ?? "Not set up")
                    .font(.system(size: 11))
                    .monospacedDigit()
                    .foregroundStyle(connected ? Theme.accent : Theme.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer(minLength: 0)
            if selected || hover.value {
                Menu { actions } label: {
                    Image(systemName: "ellipsis").font(.system(size: 12, weight: .semibold))
                }
                .menuStyle(.button)
                .buttonStyle(IconButtonStyle())
                .menuIndicator(.hidden)
                .fixedSize()
                .help("Duplicate or delete")
                .accessibilityLabel("Actions for \(profile.displayName)")
            }
        }
        .padding(.leading, 8)
        .padding(.trailing, 6)
        .frame(height: 46)
        .background {
            if selected {
                shape.fill(Theme.surface)
                    .overlay(shape.strokeBorder(focused ? Theme.accent : Theme.line, lineWidth: focused ? 1.5 : 1))
                    .matchedGeometryEffect(id: "selection", in: namespace)
            } else {
                shape.fill(Theme.surface.opacity(hover.value ? 0.55 : 0))
            }
        }
        .contentShape(Rectangle())
        .onHover { hover.value = $0 }
        .motion(Motion.quick, value: hover.value)
        .motion(Motion.smooth, value: connected)
        .accessibilityElement(children: .combine)
    }
}

/// System, light or dark. The thumb slides between the three.
private struct ThemeSwitch: View {
    @ObservedObject var theme: ThemeController
    @Namespace private var thumb

    var body: some View {
        HStack(spacing: 0) {
            ForEach(AppearanceChoice.allCases) { choice in
                let selected = theme.choice == choice
                Button { theme.choice = choice } label: {
                    HStack(spacing: 4) {
                        Image(systemName: choice.symbol).symbolVariant(selected ? .fill : .none)
                        Text(choice.title)
                    }
                    .font(.system(size: 11, weight: selected ? .semibold : .medium))
                    .foregroundStyle(selected ? Theme.accent : Theme.secondary)
                    .frame(maxWidth: .infinity)
                    .frame(height: 26)
                    .background {
                        if selected {
                            RoundedRectangle(cornerRadius: 7, style: .continuous)
                                .fill(Theme.surface)
                                .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous).strokeBorder(Theme.line))
                                .matchedGeometryEffect(id: "thumb", in: thumb)
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(choice == .system ? "Match the Mac’s appearance" : "Always use the \(choice.rawValue) theme")
            }
        }
        .padding(3)
        .background(Theme.line.opacity(0.6), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .motion(Motion.smooth, value: theme.choice)
        .accessibilityRepresentation {
            Picker("Appearance", selection: $theme.choice) {
                ForEach(AppearanceChoice.allCases) { Text($0.title).tag($0) }
            }
        }
    }
}
