import Combine
import Foundation

/// The one live connection and its current key lookup.
///
/// Every request carries a generation number. A response is applied only while its
/// generation is current, so cancelled or superseded work can never change the UI.
@MainActor
public final class SessionModel: ObservableObject {
    public struct Connection: Equatable {
        public let profile: ConnectionProfile
        fileprivate let request: BridgeRequest
    }

    public enum Phase: Equatable {
        case disconnected
        case connecting
        case connected(Connection)
    }

    public enum Lookup: Equatable {
        case idle
        case loading(key: String)
        case found(key: String, value: String, at: Date)
        case missing(key: String)
        case failed(key: String, message: String)
        /// A write to this key could not be confirmed. The stored value is unknown
        /// until the key is read again, so editing is blocked until then.
        case uncertain(key: String, message: String)
    }

    /// The kind of change a write makes. `create` and `update` both store a value;
    /// they differ only in what the person was shown beforehand.
    public enum WriteKind: Equatable, Sendable { case create, update, delete }

    public enum WriteOutcome: Equatable, Sendable {
        /// The server confirmed the change.
        case applied
        /// The change was declined and definitely did not happen.
        case refused(String)
        /// The change may or may not have happened. The key must be re-read.
        case indeterminate(String)
    }

    @Published public private(set) var phase: Phase = .disconnected
    @Published public private(set) var lookup: Lookup = .idle
    @Published public private(set) var problems: [ProfileField: String] = [:]
    @Published public private(set) var connectionError: String?
    /// Held in memory only. Cleared on disconnect and when another profile is selected.
    @Published public var token = ""
    @Published public var readPrefix = ""

    private let bridge: any BridgeClient
    private var connectionGeneration = 0
    public private(set) var lookupGeneration = 0
    private var connectionTask: Task<Void, Never>?
    private var lookupTask: Task<Void, Never>?

    public init(bridge: any BridgeClient) {
        self.bridge = bridge
    }

    public var connectedProfileID: UUID? {
        if case .connected(let connection) = phase { connection.profile.id } else { nil }
    }

    /// Drops the connection, the token and any errors.
    public func reset() {
        disconnect()
        problems = [:]
    }

    public func disconnect() {
        stopWork()
        phase = .disconnected
        token = ""
        readPrefix = ""
        connectionError = nil
    }

    /// Abandons an in-progress connection but keeps the typed token.
    public func cancelConnecting() {
        guard phase == .connecting else { return }
        stopWork()
        phase = .disconnected
    }

    public func connect(_ profile: ConnectionProfile) {
        guard phase == .disconnected else { return }
        problems = Validation.problems(in: profile, token: token)
        connectionError = nil
        if readPrefix.utf8.count > Validation.maximumKeyBytes {
            problems[.prefix] = "A prefix is at most 1,023 UTF-8 bytes."
        }
        guard problems.isEmpty, let port = Validation.portNumber(profile.port) else { return }

        var request = BridgeRequest(
            op: .connect, host: profile.host.trimmed, port: port,
            serverName: profile.serverName.trimmed,
            caFile: (profile.caFile.trimmed as NSString).expandingTildeInPath,
            project: profile.project.trimmed, credential: profile.credential.trimmed,
            apiKey: token.trimmed)
        request.prefix = readPrefix.isEmpty ? nil : readPrefix
        phase = .connecting
        connectionGeneration += 1
        let generation = connectionGeneration
        connectionTask = Task { [bridge] in
            let outcome = await Self.perform(request, with: bridge)
            guard generation == connectionGeneration else { return }
            switch outcome {
            case .success:
                phase = .connected(Connection(profile: profile, request: request))
                token = ""
            case .failure(let failure):
                phase = .disconnected
                connectionError = failure.message
            }
        }
    }

    public func clearProblems() {
        if !problems.isEmpty { problems = [:] }
    }

    public struct KeyPage: Sendable {
        public let keys: [String]
        public let next: String?
    }

    public func browse(prefix: String, after: String?) async throws -> KeyPage {
        guard case .connected(let connection) = phase else { throw CancellationError() }
        guard prefix.utf8.count <= Validation.maximumKeyBytes else {
            throw BridgeFailure("A prefix is at most 1,023 UTF-8 bytes.")
        }
        let generation = connectionGeneration
        var request = connection.request
        request.op = .keys
        request.prefix = prefix
        request.after = after
        let outcome = await Self.perform(request, with: bridge)
        try Task.checkCancellation()
        guard generation == connectionGeneration else { throw CancellationError() }
        let response = try outcome.get()
        guard let keys = response.keys, keys.count <= 40 else {
            throw BridgeFailure("Invalid key page.")
        }
        return KeyPage(keys: keys, next: response.next)
    }

    public func inspect(_ key: String) {
        guard case .connected(let connection) = phase, !key.isEmpty else { return }
        lookupTask?.cancel()
        lookupGeneration += 1
        guard key.utf8.count <= Validation.maximumKeyBytes else {
            lookup = .failed(key: key, message: "A key is at most \(Validation.maximumKeyBytes) UTF-8 bytes.")
            return
        }
        var request = connection.request
        request.op = .get
        request.key = key
        lookup = .loading(key: key)
        let generation = lookupGeneration
        lookupTask = Task { [bridge] in
            let outcome = await Self.perform(request, with: bridge)
            guard generation == lookupGeneration else { return }
            switch outcome {
            case .success(let response):
                lookup = if let value = response.value {
                    .found(key: key, value: value, at: Date())
                } else {
                    .missing(key: key)
                }
            case .failure(let failure):
                lookup = .failed(key: key, message: failure.message)
            }
        }
    }

    /// A lookup may have changed while a confirmation or a request was pending.
    /// A disconnect also advances the generation, even if the same profile reconnects.
    public func writeForLookup(
        _ generation: Int, kind: WriteKind, key: String, value: String?, expected: String?
    ) async -> WriteOutcome? {
        guard generation == lookupGeneration else { return nil }
        let result = await write(kind, key: key, value: value, expected: expected)
        guard generation == lookupGeneration else { return nil }
        return result
    }

    /// Performs one KV write. Attempted at most once: the caller must never call
    /// this again automatically on failure. A result of `.indeterminate` means the
    /// change may already be stored, so the key must be re-read before any further edit.
    ///
    /// Secrets never escape: the token is scrubbed from any message, and neither the
    /// submitted value nor the token appears in `.indeterminate`.
    public func write(_ kind: WriteKind, key: String, value: String?, expected: String?) async -> WriteOutcome {
        guard case .connected(let connection) = phase else {
            return .indeterminate("The connection is no longer active. Re-read the key before editing it again.")
        }
        guard key.utf8.count >= 1, key.utf8.count <= Validation.maximumKeyBytes else {
            return .refused("A key is 1 to \(Validation.maximumKeyBytes) UTF-8 bytes.")
        }
        var request = connection.request
        request.after = nil
        request.prefix = nil
        guard (kind == .create) == (expected == nil) else {
            return .refused("Read the key again before editing.")
        }
        request.expected = expected
        switch kind {
        case .create, .update:
            request.op = .put
            request.key = key
            request.value = value ?? ""
        case .delete:
            request.op = .delete
            request.key = key
            request.value = nil
        }
        do {
            let response = try await bridge.send(request)
            if response.indeterminate == true { return .indeterminate(Self.uncertainMessage) }
            if response.ok { return .applied }
            return .refused(Self.clean(response.error, hiding: request.apiKey))
        } catch is CancellationError {
            // Cancelled after dispatch: the child was killed, but the write may have been sent.
            return .indeterminate(Self.uncertainMessage)
        } catch {
            // A timeout or any bridge-level failure may still have reached the server.
            return .indeterminate(Self.uncertainMessage)
        }
    }

    static let uncertainMessage =
        "The change may or may not have applied. Re-read the key before editing it again."

    /// Records that a key's stored value is unknown after an unconfirmed write.
    public func markUncertain(key: String, message: String) {
        guard case .connected = phase else { return }
        lookupTask?.cancel()
        lookupGeneration += 1
        lookup = .uncertain(key: key, message: message)
    }

    /// Waits for in-flight work. Used by tests.
    public func settle() async {
        await connectionTask?.value
        await lookupTask?.value
    }

    private func stopWork() {
        connectionGeneration += 1
        lookupGeneration += 1
        connectionTask?.cancel()
        lookupTask?.cancel()
        lookup = .idle
    }

    private nonisolated static func perform(
        _ request: BridgeRequest, with bridge: any BridgeClient
    ) async -> Result<BridgeResponse, BridgeFailure> {
        do {
            let response = try await bridge.send(request)
            if response.ok { return .success(response) }
            return .failure(BridgeFailure(clean(response.error, hiding: request.apiKey)))
        } catch let failure as BridgeFailure {
            return .failure(failure)
        } catch {
            return .failure(BridgeFailure("The request did not complete."))
        }
    }

    /// Bounds a bridge message and removes the token should it ever be echoed.
    private nonisolated static func clean(_ message: String?, hiding token: String) -> String {
        guard var message = message?.trimmed, !message.isEmpty else { return "The request failed." }
        if !token.isEmpty { message = message.replacingOccurrences(of: token, with: "••••") }
        return String(message.prefix(400))
    }
}

// MARK: - Documents

extension SessionModel {
    static let uncertainDocumentMessage =
        "The change may or may not have applied. Re-read the document before changing it again."
    static let uncertainCollectionMessage =
        "The collection may already exist. Check the project before trying again."

    public enum DocumentReadOutcome: Equatable, Sendable {
        case found(String)
        case missing
        case failed(String)
    }

    public enum DeleteOutcome: Equatable, Sendable {
        case deleted
        /// The ID was not present, so nothing changed. Definite, not a failure.
        case absent
        case refused(String)
        case indeterminate(String)
    }

    /// Reads one document by exact collection and ID. A read never changes anything.
    public func documentRead(collection: String, id: String) async -> DocumentReadOutcome {
        guard case .connected(let connection) = phase else {
            return .failed("The connection is no longer active.")
        }
        var request = connection.request
        request.prefix = nil
        request.after = nil
        request.op = .documentGet
        request.collection = collection
        request.id = id
        do {
            let response = try await bridge.send(request)
            if response.ok {
                if response.found == true, let document = response.document { return .found(document) }
                return response.found == false ? .missing : .failed("Incomplete document response.")
            }
            return .failed(Self.clean(response.error, hiding: request.apiKey))
        } catch {
            return .failed("The request did not complete.")
        }
    }

    /// Creates a collection. Attempted once; an unconfirmed outcome is reported, never retried.
    public func createCollection(_ name: String) async -> WriteOutcome {
        await documentWriteRequest { request in
            request.op = .documentCreate
            request.collection = name
        }
    }

    /// Inserts a new document or replaces an existing one. The body is JSON text validated by
    /// the bridge (no duplicate keys, no number rounding). Attempted at most once.
    public func documentWrite(
        insert: Bool, collection: String, id: String, document: String
    ) async -> WriteOutcome {
        await documentWriteRequest { request in
            request.op = insert ? .documentInsert : .documentReplace
            request.collection = collection
            request.id = id
            request.document = document
        }
    }

    /// Deletes one document by exact ID. Reports whether anything was removed. Attempted once.
    public func documentDelete(collection: String, id: String) async -> DeleteOutcome {
        guard case .connected(let connection) = phase else {
            return .indeterminate("The connection is no longer active. Re-read it before changing it again.")
        }
        var request = connection.request
        request.prefix = nil
        request.after = nil
        request.op = .documentDelete
        request.collection = collection
        request.id = id
        do {
            let response = try await bridge.send(request)
            if response.indeterminate == true { return .indeterminate(Self.uncertainDocumentMessage) }
            if response.ok {
                guard let deleted = response.deleted else { return .indeterminate(Self.uncertainDocumentMessage) }
                return deleted ? .deleted : .absent
            }
            return .refused(Self.clean(response.error, hiding: request.apiKey))
        } catch {
            return .indeterminate(Self.uncertainDocumentMessage)
        }
    }

    private func documentWriteRequest(
        _ build: (inout BridgeRequest) -> Void
    ) async -> WriteOutcome {
        guard case .connected(let connection) = phase else {
            return .indeterminate("The connection is no longer active. Re-read it before changing it again.")
        }
        var request = connection.request
        request.prefix = nil
        request.after = nil
        build(&request)
        let uncertain = request.op == .documentCreate ? Self.uncertainCollectionMessage : Self.uncertainDocumentMessage
        do {
            let response = try await bridge.send(request)
            if response.indeterminate == true { return .indeterminate(uncertain) }
            if response.ok { return .applied }
            return .refused(Self.clean(response.error, hiding: request.apiKey))
        } catch {
            return .indeterminate(uncertain)
        }
    }
}

// MARK: - SQL

extension SessionModel {
    static let uncertainSQLMessage =
        "The SQL write may or may not have applied. Check the affected data with a read-only query before trying again."

    /// The exact text submitted. Swift String equality normalizes distinct UTF-8 inputs.
    public struct SQLSubmission: Sendable {
        public let statement: String
        public let params: String

        public init(statement: String, params: String) {
            self.statement = statement
            self.params = params
        }

        public func matches(statement: String, params: String) -> Bool {
            self.statement.utf8.elementsEqual(statement.utf8) && self.params.utf8.elementsEqual(params.utf8)
        }
    }

    public enum SQLOutcome: Equatable, Sendable {
        /// A read result: column names and rows of exact cells.
        case rows(columns: [String], rows: [[SqlCell]])
        /// A write result: rows changed, and the server's one-word status when it gave one.
        case changed(Int, status: String?)
        /// A definite rejection, with a safe message.
        case refused(String)
        /// Only from the write path: the change may or may not have applied.
        case indeterminate(String)
    }

    /// Runs one SQL statement. `write: false` uses the server-enforced read-only path, which
    /// cannot change data; `write: true` uses the explicit, confirmed write path. A write is
    /// attempted at most once and an unconfirmed outcome is reported, never retried.
    public func runSQL(_ statement: String, params: String, write: Bool) async -> SQLOutcome {
        guard case .connected(let connection) = phase else {
            return write
                ? .indeterminate("The connection is no longer active. Check the affected data before trying again.")
                : .refused("The connection is no longer active.")
        }
        var request = connection.request
        request.prefix = nil
        request.after = nil
        request.op = write ? .sql : .sqlRead
        request.statement = statement
        request.params = params.trimmed.isEmpty ? nil : params
        do {
            let response = try await bridge.send(request)
            if response.indeterminate == true {
                return write ? .indeterminate(Self.uncertainSQLMessage) : .refused("Incomplete query response.")
            }
            if response.ok {
                if let columns = response.columns, let table = response.table {
                    return .rows(columns: columns, rows: table)
                }
                if write, let changed = response.changed { return .changed(changed, status: response.status) }
                return write ? .indeterminate(Self.uncertainSQLMessage) : .refused("Incomplete query response.")
            }
            return .refused(Self.clean(response.error, hiding: request.apiKey))
        } catch is CancellationError {
            return write ? .indeterminate(Self.uncertainSQLMessage) : .refused("The request was cancelled.")
        } catch {
            return write ? .indeterminate(Self.uncertainSQLMessage) : .refused("The request did not complete.")
        }
    }
}
