import Combine
import Foundation

/// Named connection profiles, saved as JSON. Always holds at least one profile.
@MainActor
public final class ProfileStore: ObservableObject {
    @Published public private(set) var profiles: [ConnectionProfile]
    @Published public var selectedID: UUID
    /// Set when the file could not be read or written.
    @Published public var storageError: String?

    private let fileURL: URL?

    public static var defaultFileURL: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("EMDA Lens", isDirectory: true)
            .appendingPathComponent("profiles.json")
    }

    /// Pass `fileURL: nil` for an in-memory store that never touches the disk.
    public init(fileURL: URL?, blank: ConnectionProfile = ConnectionProfile()) {
        self.fileURL = fileURL
        var loaded: [ConnectionProfile] = []
        var failure: String?
        if let fileURL, FileManager.default.fileExists(atPath: fileURL.path) {
            do {
                loaded = try JSONDecoder().decode([ConnectionProfile].self, from: Data(contentsOf: fileURL))
            } catch {
                // Keep the unreadable file so a later save cannot destroy it.
                let backup = fileURL.appendingPathExtension("unreadable-\(UUID().uuidString.prefix(8))")
                do {
                    try FileManager.default.moveItem(at: fileURL, to: backup)
                    failure = "Saved connections could not be read. The file was kept as \(backup.lastPathComponent)."
                } catch {
                    failure = "Saved connections could not be read."
                }
            }
        }
        if loaded.isEmpty { loaded = [blank] }
        profiles = loaded
        selectedID = loaded[0].id
        storageError = failure
    }

    public var selected: ConnectionProfile {
        profiles.first { $0.id == selectedID } ?? profiles[0]
    }

    public func update(_ profile: ConnectionProfile) {
        guard let index = profiles.firstIndex(where: { $0.id == profile.id }), profiles[index] != profile
        else { return }
        profiles[index] = profile
        save()
    }

    public func add() {
        insert(ConnectionProfile())
    }

    public func duplicateSelected() {
        var copy = selected
        copy.id = UUID()
        copy.name = copy.displayName + " copy"
        insert(copy)
    }

    public func deleteSelected() {
        delete(selectedID)
    }

    public func delete(_ id: UUID) {
        guard let index = profiles.firstIndex(where: { $0.id == id }) else { return }
        let deletedSelection = selectedID == id
        profiles.remove(at: index)
        if profiles.isEmpty { profiles = [ConnectionProfile()] }
        if deletedSelection || !profiles.contains(where: { $0.id == selectedID }) {
            selectedID = profiles[min(index, profiles.count - 1)].id
        }
        save()
    }

    private func insert(_ profile: ConnectionProfile) {
        profiles.append(profile)
        selectedID = profile.id
        save()
    }

    private func save() {
        guard let fileURL else { return }
        do {
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            try FileManager.default.createDirectory(
                at: fileURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            try encoder.encode(profiles).write(to: fileURL, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: fileURL.path)
            storageError = nil
        } catch {
            storageError = "Connections could not be saved: \(error.localizedDescription)"
        }
    }
}
