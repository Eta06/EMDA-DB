import Foundation

public struct BridgeRequest: Encodable, Equatable, Sendable {
    public enum Operation: String, Encodable, Sendable { case connect, get }

    public var op: Operation
    public var host: String
    public var port: Int
    public var serverName: String
    public var caFile: String
    public var project: String
    public var credential: String
    public var apiKey: String
    public var key: String?

    enum CodingKeys: String, CodingKey {
        case op, host, port, project, credential, key
        case serverName = "server_name"
        case caFile = "ca_file"
        case apiKey = "api_key"
    }
}

public struct BridgeResponse: Decodable, Equatable, Sendable {
    public var ok: Bool
    public var error: String?
    public var value: String?

    public init(ok: Bool, error: String? = nil, value: String? = nil) {
        self.ok = ok
        self.error = error
        self.value = value
    }
}

public struct BridgeFailure: LocalizedError, Equatable {
    public var message: String
    public init(_ message: String) { self.message = message }
    public var errorDescription: String? { message }
}

public protocol BridgeClient: Sendable {
    func send(_ request: BridgeRequest) async throws -> BridgeResponse
}

/// Interpreter and arguments used to start the local SDK bridge.
public struct BridgeCommand: Equatable, Sendable {
    public var executable: String
    public var arguments: [String]

    public init(executable: String, arguments: [String]) {
        self.executable = executable
        self.arguments = arguments
    }

    static let homebrewPython = "/opt/homebrew/bin/python3.15"

    /// `apps/lens/bridge.py`, located relative to this source file.
    public static var sourceScript: String {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent()  // LensCore
            .deletingLastPathComponent()  // Sources
            .deletingLastPathComponent()  // lens
            .appendingPathComponent("bridge.py").path
    }

    /// `EMDA_LENS_PYTHON`, else Homebrew's Python 3.15, else `python3` on PATH.
    /// Always isolated (`-I`), so the environment cannot inject modules.
    public static func resolve(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        script: String = sourceScript,
        isExecutable: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) }
    ) -> BridgeCommand {
        let override = environment["EMDA_LENS_PYTHON"].flatMap { $0.isEmpty ? nil : $0 }
        let python = override ?? (isExecutable(homebrewPython) ? homebrewPython : "python3")
        if python.hasPrefix("/") {
            return BridgeCommand(executable: python, arguments: ["-I", script])
        }
        return BridgeCommand(executable: "/usr/bin/env", arguments: [python, "-I", script])
    }
}

/// Runs one bridge process per request. The request, token included, goes only through stdin.
public struct ProcessBridge: BridgeClient {
    public var command: BridgeCommand
    public var timeout: TimeInterval
    static let maximumResponseBytes = 4 * 1024 * 1024

    public init(command: BridgeCommand = .resolve(), timeout: TimeInterval = 15) {
        self.command = command
        self.timeout = timeout
    }

    public func send(_ request: BridgeRequest) async throws -> BridgeResponse {
        let body = try JSONEncoder().encode(request)
        let running = RunningProcess()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                DispatchQueue.global(qos: .userInitiated).async {
                    continuation.resume(with: Result { try run(body, running) })
                }
            }
        } onCancel: {
            running.stop()
        }
    }

    private func run(_ body: Data, _ running: RunningProcess) throws -> BridgeResponse {
        let process = running.process
        let input = Pipe(), output = Pipe()
        process.executableURL = URL(fileURLWithPath: command.executable)
        process.arguments = command.arguments
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        // A bridge that exits early must not raise SIGPIPE in the app.
        _ = fcntl(input.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
        do {
            guard try running.start() else { throw CancellationError() }
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            throw BridgeFailure("Could not start Python. Set EMDA_LENS_PYTHON to a Python 3.15+ interpreter.")
        }
        let watchdog = DispatchWorkItem { running.expire() }
        DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: watchdog)
        defer { watchdog.cancel() }

        try? input.fileHandleForWriting.write(contentsOf: body)
        try? input.fileHandleForWriting.close()

        var data = Data()
        while let chunk = try? output.fileHandleForReading.read(upToCount: 64 * 1024), !chunk.isEmpty {
            data.append(chunk)
            if data.count > Self.maximumResponseBytes {
                running.stop()
                break
            }
        }
        process.waitUntilExit()

        if data.count > Self.maximumResponseBytes {
            throw BridgeFailure("The response was too large to display.")
        }
        if running.wasCancelled { throw CancellationError() }
        if running.didExpire { throw BridgeFailure("The request timed out.") }
        guard let response = try? JSONDecoder().decode(BridgeResponse.self, from: data) else {
            throw BridgeFailure(
                "The bridge stopped without a readable response (exit \(process.terminationStatus)). "
                    + "Check that bridge.py exists and Python is 3.15 or later.")
        }
        return response
    }
}

/// Lock-guarded handle so cancellation and the watchdog can stop the child from any thread.
private final class RunningProcess: @unchecked Sendable {
    let process = Process()
    private let lock = NSLock()
    private var cancelled = false
    private var expired = false
    private var started = false

    var wasCancelled: Bool { lock.withLock { cancelled } }
    var didExpire: Bool { lock.withLock { expired } }

    /// Returns false when cancelled before launch.
    func start() throws -> Bool {
        try lock.withLock {
            if cancelled { return false }
            try process.run()
            started = true
            return true
        }
    }

    func stop() {
        lock.withLock {
            cancelled = true
            kill()
        }
    }

    func expire() {
        lock.withLock {
            if started, process.isRunning { expired = true }
            kill()
        }
    }

    private func kill() {
        // Each process performs one read-only request, so there is nothing to shut down cleanly.
        if started, process.isRunning { Foundation.kill(process.processIdentifier, SIGKILL) }
    }
}
