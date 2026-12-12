import Foundation
import Testing

@testable import LensCore

private let token = String(repeating: "ab", count: 32)

/// A profile that passes validation; the test source file stands in for a CA file.
private func validProfile() -> ConnectionProfile {
    ConnectionProfile(
        name: "Local", host: "127.0.0.1", serverName: "localhost", caFile: #filePath, project: "app")
}

/// Holds each request until the test answers it, in any order.
private actor ManualBridge: BridgeClient {
    private(set) var requests: [BridgeRequest] = []
    private var waiting: [Int: CheckedContinuation<BridgeResponse, Never>] = [:]

    func send(_ request: BridgeRequest) async throws -> BridgeResponse {
        requests.append(request)
        let index = requests.count - 1
        return await withCheckedContinuation { waiting[index] = $0 }
    }

    func answer(_ index: Int, _ response: BridgeResponse) async {
        while waiting[index] == nil { await Task.yield() }
        waiting.removeValue(forKey: index)?.resume(returning: response)
    }

    func waitForRequests(_ count: Int) async {
        while requests.count < count { await Task.yield() }
    }
}

@MainActor
private func connectedSession(_ bridge: ManualBridge) async -> SessionModel {
    let session = SessionModel(bridge: bridge)
    session.token = token
    session.connect(validProfile())
    await bridge.answer(0, BridgeResponse(ok: true))
    await session.settle()
    return session
}

@Suite struct ValidationTests {
    @Test func acceptsACompleteProfile() {
        #expect(Validation.problems(in: validProfile(), token: token).isEmpty)
    }

    @Test func reportsEveryInvalidField() {
        let problems = Validation.problems(
            in: ConnectionProfile(host: "db.example", port: "70000", credential: " "), token: "abc")
        #expect(Set(problems.keys) == [.host, .port, .serverName, .caFile, .project, .credential, .token])
    }

    @Test func requestUsesTheBridgeNames() throws {
        let request = BridgeRequest(
            op: .get, host: "::1", port: 7443, serverName: "localhost", caFile: "/ca", project: "app",
            credential: "operator", apiKey: token, key: "k")
        let object = try #require(
            JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        #expect(Set(object.keys) == ["op", "host", "port", "server_name", "ca_file", "project",
                                     "credential", "api_key", "key"])
        #expect(object["port"] as? Int == 7443)
    }

    @Test func pythonResolution() {
        let override = BridgeCommand.resolve(
            environment: ["EMDA_LENS_PYTHON": "/custom/python"], script: "/b.py", isExecutable: { _ in true })
        #expect(override == BridgeCommand(executable: "/custom/python", arguments: ["-I", "/b.py"]))
        let homebrew = BridgeCommand.resolve(environment: [:], script: "/b.py", isExecutable: { _ in true })
        #expect(homebrew.executable == "/opt/homebrew/bin/python3.15")
        let path = BridgeCommand.resolve(environment: [:], script: "/b.py", isExecutable: { _ in false })
        #expect(path == BridgeCommand(executable: "/usr/bin/env", arguments: ["python3", "-I", "/b.py"]))
        let pythonOrg = BridgeCommand.resolve(
            environment: [:], script: "/b.py", isExecutable: { $0.hasPrefix("/Library/") })
        #expect(pythonOrg.executable == BridgeCommand.installedPythons[2])
    }

    @Test func anAppUsesOnlyItsOwnBridge() {
        let app = URL(fileURLWithPath: "/x/.build/Lens.app")
        let executable = app.appendingPathComponent("Contents/MacOS/Lens")
        #expect(BridgeCommand.script(bundle: app, executable: executable, fileExists: { _ in true })
            == "/x/.build/Lens.app/Contents/Resources/bridge.py")
        #expect(BridgeCommand.script(
            bundle: app, executable: executable, fileExists: { $0 == "/x/bridge.py" }) == nil)
    }

    @Test func aSwiftPMBuildFindsTheBridgeBesideItsBuildDirectory() {
        let executable = URL(fileURLWithPath: "/repo/lens/.build/out/Products/Debug/Lens")
        let directory = executable.deletingLastPathComponent()
        #expect(BridgeCommand.script(bundle: directory, executable: executable, fileExists: { _ in true })
            == "/repo/lens/bridge.py")
        #expect(BridgeCommand.script(bundle: directory, executable: executable, fileExists: { _ in false }) == nil)
        let elsewhere = URL(fileURLWithPath: "/usr/local/bin/Lens")
        #expect(BridgeCommand.script(
            bundle: elsewhere.deletingLastPathComponent(), executable: elsewhere,
            fileExists: { _ in true }) == nil)
    }
}

@MainActor
@Suite struct ProfileStoreTests {
    @Test func savesProfilesWithoutSecretsAndReloads() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let file = directory.appendingPathComponent("profiles.json")

        let store = ProfileStore(fileURL: file)
        var profile = store.selected
        profile.name = "Staging"
        store.update(profile)
        store.duplicateSelected()

        let text = try String(contentsOf: file, encoding: .utf8)
        #expect(!text.contains("token") && !text.contains("api_key"))
        #expect(ProfileStore(fileURL: file).profiles.map(\.name) == ["Staging", "Staging copy"])
        let mode = try FileManager.default.attributesOfItem(atPath: file.path)[.posixPermissions] as? Int
        #expect(mode == 0o600)
    }

    @Test func keepsAnUnreadableFileAndAlwaysHasAProfile() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let file = directory.appendingPathComponent("profiles.json")
        try Data("not json".utf8).write(to: file)

        let store = ProfileStore(fileURL: file)
        #expect(store.storageError != nil)
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path).count == 1)
        store.deleteSelected()
        #expect(store.profiles.count == 1)
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct SessionTests {
    @Test func connectsAndForgetsTheTypedToken() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        #expect(session.connectedProfileID != nil)
        #expect(session.token.isEmpty)
    }

    @Test func showsAFailureWithoutEchoingTheToken() async {
        let bridge = ManualBridge()
        let session = SessionModel(bridge: bridge)
        session.token = token
        session.connect(validProfile())
        await bridge.answer(0, BridgeResponse(ok: false, error: "bad \(token)"))
        await session.settle()
        #expect(session.phase == .disconnected)
        #expect(session.connectionError == "bad ••••")
    }

    @Test func ignoresAConnectionThatWasCancelled() async {
        let bridge = ManualBridge()
        let session = SessionModel(bridge: bridge)
        session.token = token
        session.connect(validProfile())
        await bridge.waitForRequests(1)
        session.cancelConnecting()
        await bridge.answer(0, BridgeResponse(ok: true))
        await session.settle()
        #expect(session.phase == .disconnected)
    }

    @Test func aNewerLookupWinsOverAStaleOne() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        session.inspect("first")
        await bridge.waitForRequests(2)
        session.inspect("second")
        await bridge.waitForRequests(3)
        await bridge.answer(2, BridgeResponse(ok: true, value: "new"))
        await session.settle()
        await bridge.answer(1, BridgeResponse(ok: true, value: "stale"))
        for _ in 0..<50 { await Task.yield() }
        guard case .found(let key, let value, _) = session.lookup else {
            Issue.record("expected a value, got \(session.lookup)")
            return
        }
        #expect(key == "second" && value == "new")
    }

    @Test func distinguishesMissingAndIgnoresRepliesAfterDisconnect() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        session.inspect("absent")
        await bridge.answer(1, BridgeResponse(ok: true))
        await session.settle()
        #expect(session.lookup == .missing(key: "absent"))

        session.inspect("late")
        await bridge.waitForRequests(3)
        session.disconnect()
        await bridge.answer(2, BridgeResponse(ok: true, value: "late"))
        await session.settle()
        #expect(session.lookup == .idle && session.phase == .disconnected)
    }
}

/// Connects cleanly but throws on any write, standing in for a timeout or a killed child.
private struct WriteFailsBridge: BridgeClient {
    func send(_ request: BridgeRequest) async throws -> BridgeResponse {
        if request.op == .put || request.op == .delete { throw BridgeFailure("The request timed out.") }
        return BridgeResponse(ok: true)
    }
}

/// A bridge that honors cancellation, so a write cancelled after dispatch can be tested.
private struct CancellableBridge: BridgeClient {
    func send(_ request: BridgeRequest) async throws -> BridgeResponse {
        try Task.checkCancellation()
        return BridgeResponse(ok: true)
    }
}

@MainActor
@Suite(.timeLimit(.minutes(1))) struct WriteTests {
    @Test func lateDeleteCannotReplaceANewerLookup() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        session.inspect("old")
        await bridge.answer(1, BridgeResponse(ok: true, value: "v"))
        await session.settle()
        let generation = session.lookupGeneration
        let deletion = Task {
            await session.writeForLookup(generation, kind: .delete, key: "old", value: nil, expected: "v")
        }
        await bridge.waitForRequests(3)
        session.inspect("new")
        await bridge.answer(3, BridgeResponse(ok: true, value: "new value"))
        await session.settle()
        await bridge.answer(2, BridgeResponse(ok: true))
        #expect(await deletion.value == nil)
        guard case .found("new", "new value", _) = session.lookup else {
            Issue.record("A stale delete replaced the current lookup")
            return
        }
        #expect(await bridge.requests.count == 4)
    }

    @Test func staleConfirmationAndLateFailureCannotAffectReconnectedSession() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        let generation = session.lookupGeneration
        let deletion = Task {
            await session.writeForLookup(generation, kind: .delete, key: "old", value: nil, expected: "v")
        }
        await bridge.waitForRequests(2)
        session.disconnect()
        session.token = token
        session.connect(validProfile())
        await bridge.answer(2, BridgeResponse(ok: true))
        await session.settle()
        await bridge.answer(1, BridgeResponse(ok: false, indeterminate: true))
        #expect(await deletion.value == nil)
        #expect(await session.writeForLookup(generation, kind: .delete, key: "old", value: nil, expected: "v") == nil)
        #expect(session.lookup == .idle)
        #expect(await bridge.requests.count == 3)
    }

    @Test func appliedWriteSendsPutWithTheValue() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        async let outcome = session.write(.update, key: "k", value: "hello", expected: "old")
        await bridge.waitForRequests(2)
        let request = await bridge.requests[1]
        #expect(request.op == .put)
        #expect(request.key == "k")
        #expect(request.value == "hello")
        #expect(request.expected == "old")
        // A write must not carry stale browse cursors from the connection request.
        #expect(request.prefix == nil && request.after == nil)
        await bridge.answer(1, BridgeResponse(ok: true))
        #expect(await outcome == .applied)
    }

    @Test func deleteSendsNoValue() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        async let outcome = session.write(.delete, key: "k", value: nil, expected: "old")
        await bridge.waitForRequests(2)
        let request = await bridge.requests[1]
        #expect(request.op == .delete && request.value == nil)
        await bridge.answer(1, BridgeResponse(ok: true))
        #expect(await outcome == .applied)
    }

    @Test func refusalIsDefiniteAndHidesTheToken() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        async let outcome = session.write(.update, key: "k", value: "v", expected: "old")
        await bridge.waitForRequests(2)
        await bridge.answer(1, BridgeResponse(ok: false, error: "denied \(token)"))
        #expect(await outcome == .refused("denied ••••"))
    }

    @Test func serverIndeterminateFlagIsReportedWithoutLeakingTheValue() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        async let outcome = session.write(.update, key: "k", value: "secret-value", expected: "old")
        await bridge.waitForRequests(2)
        await bridge.answer(1, BridgeResponse(ok: false, indeterminate: true))
        let result = await outcome
        #expect(result == .indeterminate(SessionModel.uncertainMessage))
        if case .indeterminate(let message) = result {
            #expect(!message.contains("secret-value") && !message.contains(token))
        }
    }

    @Test func aThrownFailureMeansTheOutcomeIsUnknown() async {
        let session = SessionModel(bridge: WriteFailsBridge())
        session.token = token
        session.connect(validProfile())
        await session.settle()
        #expect(session.connectedProfileID != nil)
        // The bridge threw (as a timeout would), so the write may already have reached the server.
        #expect(await session.write(.update, key: "k", value: "v", expected: "old") == .indeterminate(SessionModel.uncertainMessage))
        #expect(await session.write(.delete, key: "k", value: nil, expected: "old") == .indeterminate(SessionModel.uncertainMessage))
    }

    @Test func cancellationAfterDispatchIsIndeterminate() async {
        let session = SessionModel(bridge: CancellableBridge())
        session.token = token
        session.connect(validProfile())
        await session.settle()
        #expect(session.connectedProfileID != nil)
        let task = Task { await session.write(.update, key: "k", value: "v", expected: "old") }
        task.cancel()
        #expect(await task.value == .indeterminate(SessionModel.uncertainMessage))
    }

    @Test func markUncertainDropsALateReadReply() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        session.inspect("k")
        await bridge.waitForRequests(2)
        // The write came back unconfirmed, so the key's value is now unknown.
        session.markUncertain(key: "k", message: SessionModel.uncertainMessage)
        #expect(session.lookup == .uncertain(key: "k", message: SessionModel.uncertainMessage))
        // A read dispatched before the write must not revive a concrete value.
        await bridge.answer(1, BridgeResponse(ok: true, value: "stale"))
        for _ in 0..<50 { await Task.yield() }
        #expect(session.lookup == .uncertain(key: "k", message: SessionModel.uncertainMessage))
    }

    @Test func writingWhileDisconnectedIsIndeterminate() async {
        let bridge = ManualBridge()
        let session = SessionModel(bridge: bridge)
        let outcome = await session.write(.update, key: "k", value: "v", expected: "old")
        guard case .indeterminate = outcome else {
            Issue.record("expected indeterminate, got \(outcome)")
            return
        }
    }
}

/// Exercises the real process plumbing with a shell stub standing in for Python.
@Suite struct ProcessBridgeTests {
    private let request = BridgeRequest(
        op: .connect, host: "127.0.0.1", port: 1, serverName: "s", caFile: "/c", project: "p",
        credential: "c", apiKey: token)

    private func stub(_ script: String, timeout: TimeInterval = 10) -> ProcessBridge {
        ProcessBridge(command: BridgeCommand(executable: "/bin/sh", arguments: ["-c", script]), timeout: timeout)
    }

    @Test func sendsTheRequestOnStdin() async throws {
        let response = try await stub(#"grep -q '"api_key"' && echo '{"ok":true,"value":"x"}'"#).send(request)
        #expect(response == BridgeResponse(ok: true, value: "x"))
    }

    @Test func reportsAMissingBridge() async {
        await #expect(throws: BridgeFailure.self) { try await ProcessBridge(command: nil).send(request) }
    }

    @Test func reportsGarbageEarlyExitAndTimeout() async {
        await #expect(throws: BridgeFailure.self) { try await stub("exit 3").send(request) }
        await #expect(throws: BridgeFailure("The request timed out.")) {
            try await stub("exec sleep 30", timeout: 0.3).send(request)
        }
    }

    @Test func cancellationStopsTheChild() async {
        let bridge = stub("exec sleep 30")
        let started = Date()
        let task = Task { try await bridge.send(request) }
        try? await Task.sleep(for: .milliseconds(200))
        task.cancel()
        await #expect(throws: CancellationError.self) { try await task.value }
        #expect(Date().timeIntervalSince(started) < 10)
    }
}

@Test @MainActor func browsingDropsRepliesFromDisconnectedProfiles() async throws {
    let bridge = ManualBridge()
    let session = await connectedSession(bridge)
    let task = Task { try await session.browse(prefix: "team/", after: "team/a") }
    await bridge.waitForRequests(2)
    let request = await bridge.requests[1]
    #expect(request.op == .keys)
    #expect(request.prefix == "team/")
    #expect(request.after == "team/a")
    session.disconnect()
    await bridge.answer(1, BridgeResponse(ok: true, keys: ["team/b"]))
    await #expect(throws: CancellationError.self) { try await task.value }
}

@Suite @MainActor
struct WorkspaceTests {
    @Test func sqlResultsBelongToTheExactSubmittedInputs() {
        let query = SessionModel.SQLSubmission(statement: "SELECT 'é'", params: "[1]")
        #expect(query.matches(statement: "SELECT 'é'", params: "[1]"))
        #expect(!query.matches(statement: "SELECT 'é'", params: "[2]"))
        #expect(!query.matches(statement: "SELECT 'e\u{301}'", params: "[1]"))
    }

    @Test func conflictKeepsTheRefusalDistinctFromAnUnconfirmedWrite() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        let conflict = "The key changed. Close this dialog and re-read the key before editing."
        let update = Task {
            await session.writeForLookup(session.lookupGeneration, kind: .update, key: "k", value: "new", expected: "old")
        }
        await bridge.answer(1, BridgeResponse(ok: false, error: conflict))
        #expect(await update.value == .refused(conflict))
        #expect(await bridge.requests.count == 2)
    }

    @Test func contradictoryRepliesNeverAnnounceSuccessAndGiveSpecificRecoverySteps() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        let key = Task { await session.write(.create, key: "k", value: "secret", expected: nil) }
        await bridge.answer(1, BridgeResponse(ok: true, indeterminate: true))
        #expect(await key.value == .indeterminate(SessionModel.uncertainMessage))
        let deletion = Task { await session.documentDelete(collection: "items", id: "1") }
        await bridge.answer(2, BridgeResponse(ok: true, indeterminate: true, deleted: true))
        #expect(await deletion.value == .indeterminate(SessionModel.uncertainDocumentMessage))
        let sql = Task { await session.runSQL("DELETE FROM items", params: "", write: true) }
        await bridge.answer(3, BridgeResponse(ok: true, indeterminate: true, changed: 1))
        #expect(await sql.value == .indeterminate(SessionModel.uncertainSQLMessage))
        #expect(SessionModel.uncertainDocumentMessage.contains("Re-read the document"))
        #expect(SessionModel.uncertainSQLMessage.contains("read-only query"))
        #expect(await bridge.requests.count == 4)
    }

    @Test func collectionCreationDoesNotRetryAnUnknownOutcome() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        let creation = Task { await session.createCollection("items") }
        await bridge.answer(1, BridgeResponse(ok: false, indeterminate: true))
        #expect(await creation.value == .indeterminate(SessionModel.uncertainCollectionMessage))
        #expect(await bridge.requests.count == 2)
    }

    @Test func exactNumbersAndParameterOrder() async throws {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        let result = Task { await session.runSQL("SELECT n FROM t WHERE id = ?", params: "[5]", write: false) }
        let reply = try JSONDecoder().decode(BridgeResponse.self, from: Data(
            #"{"ok":true,"columns":["n"],"table":[[{"k":"int","v":"9223372036854775807"}],[{"k":"null"}]]}"#.utf8))
        await bridge.answer(1, reply)
        #expect(await result.value == .rows(columns: ["n"], rows: [[.int("9223372036854775807")], [.null]]))
        let request = await bridge.requests[1]
        #expect(request.op == .sqlRead)
        #expect(request.params == "[5]")
    }

    @Test func malformedSuccessCannotReportAConfirmedDeleteOrSQLWrite() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        let deletion = Task { await session.documentDelete(collection: "users", id: "42") }
        await bridge.answer(1, BridgeResponse(ok: true))
        guard case .indeterminate = await deletion.value else { Issue.record("Unexpected confirmed delete"); return }
        let write = Task { await session.runSQL("DELETE FROM t", params: "", write: true) }
        await bridge.answer(2, BridgeResponse(ok: true))
        guard case .indeterminate = await write.value else { Issue.record("Unexpected confirmed write"); return }
        #expect(await bridge.requests.count == 3)
    }

    @Test func documentWriteNeverRetriesAmbiguousReply() async {
        let bridge = ManualBridge()
        let session = await connectedSession(bridge)
        let write = Task { await session.documentWrite(insert: false, collection: "users", id: "42", document: "{}") }
        await bridge.answer(1, BridgeResponse(ok: false, error: token, indeterminate: true))
        guard case .indeterminate(let note) = await write.value else { Issue.record("Expected uncertain outcome"); return }
        #expect(!note.contains(token))
        let requests = await bridge.requests
        #expect(requests.count == 2)
        #expect(requests[1].op == .documentReplace)
        #expect(requests[1].id == "42")
    }
}
