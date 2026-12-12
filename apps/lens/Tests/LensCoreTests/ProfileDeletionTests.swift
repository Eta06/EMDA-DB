import Foundation
import Testing

@testable import LensCore

@MainActor
@Suite struct ProfileDeletionTests {
    private func makeStore() -> (
        store: ProfileStore, selected: ConnectionProfile, other: ConnectionProfile
    ) {
        let selected = ConnectionProfile(name: "A")
        let store = ProfileStore(fileURL: nil, blank: selected)
        store.duplicateSelected()
        var other = store.selected
        other.name = "B"
        store.update(other)
        store.selectedID = selected.id
        return (store, selected, other)
    }

    @Test func deletingUnselectedProfileDoesNotSelectIt() {
        let (store, selected, other) = makeStore()

        store.delete(other.id)

        #expect(store.selectedID == selected.id)
        #expect(store.profiles == [selected])
    }

    @Test func deletingSelectedProfileSelectsTheRemainingProfile() {
        let (store, selected, other) = makeStore()
        store.selectedID = other.id

        store.delete(other.id)

        #expect(store.selectedID == selected.id)
        #expect(store.profiles == [selected])
    }

    @Test func deletingFinalProfileCreatesAndSelectsAReplacement() throws {
        let original = ConnectionProfile(name: "Only connection")
        let store = ProfileStore(fileURL: nil, blank: original)

        store.delete(original.id)

        let replacement = try #require(store.profiles.first)
        #expect(store.profiles.count == 1)
        #expect(replacement.id != original.id)
        #expect(store.selectedID == replacement.id)
    }

    @Test func staleIDDoesNotDeleteOrChangeSelection() {
        let (store, selected, other) = makeStore()

        store.delete(UUID())

        #expect(store.profiles == [selected, other])
        #expect(store.selectedID == selected.id)
    }

    @Test func deleteSelectedIgnoresAStaleSelection() {
        let (store, selected, other) = makeStore()
        store.selectedID = UUID()
        let staleID = store.selectedID

        store.deleteSelected()

        #expect(store.profiles == [selected, other])
        #expect(store.selectedID == staleID)
    }
}
