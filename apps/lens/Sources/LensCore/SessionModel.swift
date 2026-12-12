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
    private var lookupGeneration = 0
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
