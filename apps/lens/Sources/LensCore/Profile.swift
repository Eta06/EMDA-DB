import Foundation

/// A saved connection. Deliberately has no field for the access token.
public struct ConnectionProfile: Codable, Identifiable, Equatable, Sendable {
    public var id: UUID
    public var name: String
    public var host: String
    public var port: String
    public var serverName: String
    public var caFile: String
    public var project: String
    public var credential: String

    public init(
        id: UUID = UUID(), name: String = "New connection", host: String = "", port: String = "7443",
        serverName: String = "", caFile: String = "", project: String = "", credential: String = "operator"
    ) {
        self.id = id
        self.name = name
        self.host = host
        self.port = port
        self.serverName = serverName
        self.caFile = caFile
        self.project = project
        self.credential = credential
    }

    public var displayName: String {
        let trimmed = name.trimmed
        return trimmed.isEmpty ? "Untitled" : trimmed
    }

    /// `host:port`, or nil while either half is missing.
    public var endpoint: String? {
        let host = host.trimmed, port = port.trimmed
        guard !host.isEmpty, !port.isEmpty else { return nil }
        return host.contains(":") ? "[\(host)]:\(port)" : "\(host):\(port)"
    }
}

public enum ProfileField: Hashable, Sendable {
    case name, host, port, serverName, caFile, project, credential, prefix, token
}

public enum Validation {
    public static func problems(in profile: ConnectionProfile, token: String) -> [ProfileField: String] {
        var problems: [ProfileField: String] = [:]
        if !isIPAddress(profile.host.trimmed) {
            problems[.host] = "Enter an IPv4 or IPv6 address."
        }
        if portNumber(profile.port) == nil {
            problems[.port] = "1–65535"
        }
        if profile.serverName.trimmed.isEmpty {
            problems[.serverName] = "Enter the name on the server certificate."
        }
        if !isRegularFile(profile.caFile.trimmed) {
            problems[.caFile] = "Choose a readable CA certificate file."
        }
        if profile.project.trimmed.isEmpty {
            problems[.project] = "Enter a project ID."
        }
        if profile.credential.trimmed.isEmpty {
            problems[.credential] = "Enter a credential ID."
        }
        if !isToken(token.trimmed) {
            problems[.token] = "The token is 64 hexadecimal characters."
        }
        return problems
    }

    public static func portNumber(_ text: String) -> Int? {
        let text = text.trimmed
        guard !text.isEmpty, text.allSatisfy({ $0.isASCII && $0.isNumber }),
              let port = Int(text), (1...65535).contains(port) else { return nil }
        return port
    }

    public static func isIPAddress(_ text: String) -> Bool {
        var v4 = in_addr()
        var v6 = in6_addr()
        return inet_pton(AF_INET, text, &v4) == 1 || inet_pton(AF_INET6, text, &v6) == 1
    }

    public static func isToken(_ text: String) -> Bool {
        text.utf8.count == 64 && text.allSatisfy { $0.isASCII && $0.isHexDigit }
    }

    /// The server limit on a KV key, in UTF-8 bytes.
    public static let maximumKeyBytes = 1023

    static func isRegularFile(_ path: String) -> Bool {
        let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
        guard !path.isEmpty, let values = try? url.resourceValues(forKeys: [.isRegularFileKey]) else {
            return false
        }
        return values.isRegularFile == true && FileManager.default.isReadableFile(atPath: url.path)
    }
}

extension String {
    public var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}
