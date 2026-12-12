import Foundation
import LensCore

/// `Lens --check-runtime`: prints the Python and bridge that Lens would use, then starts them
/// once to build the SDK's TLS setup. No network, no saved profiles.
@MainActor
enum RuntimeCheck {
    static func run() -> Never {
        guard let script = BridgeCommand.runtimeScript else { finish("bridge.py not found", status: 1) }
        let command = BridgeCommand.resolve(script: script)
        print(([command.executable] + command.arguments).joined(separator: " "))
        let request = BridgeRequest(
            op: .check, host: "", port: 0, serverName: "", caFile: "",
            project: "", credential: "", apiKey: "")
        Task {
            do {
                let reply = try await ProcessBridge(command: command).send(request)
                // Success proves Python 3.15, the SDK and its TLS setup all loaded.
                if reply.ok { finish("runtime ok", status: 0) }
                finish(reply.error ?? "unexpected reply", status: 1)
            } catch {
                finish(error.localizedDescription, status: 1)
            }
        }
        dispatchMain()
    }

    private nonisolated static func finish(_ message: String, status: Int32) -> Never {
        print(message)
        exit(status)
    }
}
