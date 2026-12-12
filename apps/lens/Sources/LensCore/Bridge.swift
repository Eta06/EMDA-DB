import Foundation

public struct BridgeRequest: Encodable, Equatable, Sendable {
    public enum Operation: String, Encodable, Sendable {
        case check, connect, get, keys, put, delete
        case documentCreate = "document_create"
        case documentGet = "document_get"
        case documentInsert = "document_insert"
        case documentReplace = "document_replace"
        case documentDelete = "document_delete"
        case sqlRead = "sql_read"
        case sql
    }

    public var op: Operation
    public var host: String
    public var port: Int
    public var serverName: String
    public var caFile: String
    public var project: String
    public var credential: String
    public var apiKey: String
    public var key: String?
    public var prefix: String?
    public var after: String?
    /// The UTF-8 text to store for a `put`. Never set for a read.
    public var value: String?
    public var expected: String?
    public var collection: String?
    public var id: String?
    /// A document body as JSON text, for an insert or replace. Never set for a read.
    public var document: String?
    public var statement: String?
    /// SQL parameters as a JSON array in text, bound positionally by the server.
    public var params: String?

    public init(
        op: Operation, host: String, port: Int, serverName: String, caFile: String,
        project: String, credential: String, apiKey: String, key: String? = nil
    ) {
        self.op = op
        self.host = host
        self.port = port
        self.serverName = serverName
        self.caFile = caFile
        self.project = project
        self.credential = credential
        self.apiKey = apiKey
        self.key = key
    }

    enum CodingKeys: String, CodingKey {
        case op, host, port, project, credential, key, prefix, after, value, expected
        case collection, id, document, statement, params
        case serverName = "server_name"
        case caFile = "ca_file"
        case apiKey = "api_key"
    }
}

/// One SQL result cell. An integer keeps its exact decimal text so a 64-bit value is never
/// rounded by a Double parse; a real stays a Double, which already holds an f64 exactly.
public enum SqlCell: Decodable, Equatable, Sendable {
    case null
    case int(String)
    case real(Double)
    case bool(Bool)
    case text(String)

    enum CodingKeys: String, CodingKey { case k, v, r, b }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        switch try container.decode(String.self, forKey: .k) {
        case "null": self = .null
        case "int": self = .int(try container.decode(String.self, forKey: .v))
        case "real": self = .real(try container.decode(Double.self, forKey: .r))
        case "bool": self = .bool(try container.decode(Bool.self, forKey: .b))
        case "text": self = .text(try container.decode(String.self, forKey: .v))
        default:
            throw DecodingError.dataCorruptedError(
                forKey: .k, in: container, debugDescription: "Unknown SQL cell kind")
        }
    }
}

public struct BridgeResponse: Decodable, Equatable, Sendable {
    public var ok: Bool
    public var error: String?
    public var value: String?
    public var keys: [String]?
    public var next: String?
    /// Set by the bridge when a write's outcome could not be determined.
    public var indeterminate: Bool?
    /// Whether a `document_get` found a document, and its pretty-printed JSON body when it did.
    public var found: Bool?
    public var document: String?
    /// Whether a `document_delete` removed anything.
    public var deleted: Bool?
    /// A SQL read result: column names and rows of exact cells.
    public var columns: [String]?
    public var table: [[SqlCell]]?
    /// A SQL write result: the number of rows changed, and the server's one-word status.
    public var changed: Int?
    public var status: String?

    public init(
        ok: Bool, error: String? = nil, value: String? = nil, keys: [String]? = nil,
        next: String? = nil, indeterminate: Bool? = nil, found: Bool? = nil, document: String? = nil,
        deleted: Bool? = nil, columns: [String]? = nil, table: [[SqlCell]]? = nil,
        changed: Int? = nil, status: String? = nil
    ) {
        self.ok = ok
        self.error = error
        self.value = value
        self.keys = keys
        self.next = next
        self.indeterminate = indeterminate
        self.found = found
        self.document = document
        self.deleted = deleted
        self.columns = columns
        self.table = table
        self.changed = changed
        self.status = status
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

    /// Where Homebrew and python.org install 3.15. An app opened from Finder gets a
    /// minimal PATH, so these are checked before falling back to `python3`.
    static let installedPythons = [
        "/opt/homebrew/bin/python3.15",
        "/usr/local/bin/python3.15",
        "/Library/Frameworks/Python.framework/Versions/3.15/bin/python3.15",
    ]

    /// `bridge.py` for the running program, or nil when there is none.
    public static var runtimeScript: String? {
        script(bundle: Bundle.main.bundleURL, executable: Bundle.main.executableURL)
    }

    /// Inside an `.app`, only the copy in `Contents/Resources` is used. A SwiftPM build
    /// finds `bridge.py` next to the `.build` directory that holds the executable.
    static func script(
        bundle: URL, executable: URL?,
        fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
    ) -> String? {
        if bundle.pathExtension == "app" {
            let path = bundle.appendingPathComponent("Contents/Resources/bridge.py").path
            return fileExists(path) ? path : nil
        }
        var directory = executable?.resolvingSymlinksInPath()
        while let current = directory, current.pathComponents.count > 1 {
            directory = current.deletingLastPathComponent()
            if current.lastPathComponent == ".build" {
                let path = current.deletingLastPathComponent().appendingPathComponent("bridge.py").path
                return fileExists(path) ? path : nil
            }
        }
        return nil
    }

    /// `EMDA_LENS_PYTHON`, else an installed Python 3.15, else `python3` on PATH.
    /// Always isolated (`-I`), so the environment cannot inject modules.
    public static func resolve(
        environment: [String: String] = ProcessInfo.processInfo.environment,
        script: String,
        isExecutable: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) }
    ) -> BridgeCommand {
        let override = environment["EMDA_LENS_PYTHON"].flatMap { $0.isEmpty ? nil : $0 }
        let python = override ?? installedPythons.first(where: isExecutable) ?? "python3"
        if python.hasPrefix("/") {
            return BridgeCommand(executable: python, arguments: ["-I", script])
        }
        return BridgeCommand(executable: "/usr/bin/env", arguments: [python, "-I", script])
    }
}

/// Runs one bridge process per request. The request, token included, goes only through stdin.
public struct ProcessBridge: BridgeClient {
    public var command: BridgeCommand?
    public var timeout: TimeInterval
    static let maximumResponseBytes = 4 * 1024 * 1024

    public init(command: BridgeCommand? = BridgeCommand.runtimeScript.map { .resolve(script: $0) }, timeout: TimeInterval = 15) {
        self.command = command
        self.timeout = timeout
    }

    public func send(_ request: BridgeRequest) async throws -> BridgeResponse {
        guard let command else {
            throw BridgeFailure("Lens could not find bridge.py. Rebuild the app or run it with run.sh.")
        }
        let body = try JSONEncoder().encode(request)
        let running = RunningProcess()
        return try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { continuation in
                DispatchQueue.global(qos: .userInitiated).async {
                    continuation.resume(with: Result { try run(command, body, running) })
                }
            }
        } onCancel: {
            running.stop()
        }
    }

    private func run(_ command: BridgeCommand, _ body: Data, _ running: RunningProcess) throws -> BridgeResponse {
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
