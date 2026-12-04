import Foundation

struct ComputerAuthorization: Decodable {
    let authorizationURL: String
    let state: String

    enum CodingKeys: String, CodingKey {
        case authorizationURL = "authorization_url", state
    }

    /// The app will only present the documented provider consent page for this attempt.
    func browserURL(redirect: URL) -> URL? {
        guard ComputerCallback.validState(state),
              let parts = URLComponents(string: authorizationURL), parts.scheme == "https",
              parts.host?.lowercased() == "www.perplexity.ai", parts.port == nil,
              parts.user == nil, parts.password == nil, parts.fragment == nil,
              parts.percentEncodedPath == "/rest/computer/mcp/authorize", let fields = parts.queryItems,
              ComputerCallback.only("state", in: fields) == state,
              ComputerCallback.only("redirect_uri", in: fields) == redirect.absoluteString,
              ComputerCallback.only("response_type", in: fields) == "code",
              ComputerCallback.only("resource", in: fields) == ComputerCallback.issuer,
              ComputerCallback.only("scope", in: fields) == "asi:query",
              ComputerCallback.only("code_challenge_method", in: fields) == "S256",
              let challenge = ComputerCallback.only("code_challenge", in: fields),
              ComputerCallback.validState(challenge) else { return nil }
        return parts.url
    }
}

enum ComputerCallback: Equatable {
    case accepted(String)
    case denied
    case invalid

    static let path = "/perplexity/callback"
    static let issuer = "https://www.perplexity.ai/rest/computer/mcp"
    static let maximumRequest = 16_384

    static func validState(_ value: String) -> Bool {
        value.utf8.count == 43 && value.utf8.allSatisfy {
            (65...90).contains($0) || (97...122).contains($0) || (48...57).contains($0) || $0 == 45 || $0 == 95
        }
    }

    static func only(_ key: String, in fields: [URLQueryItem]) -> String? {
        let matches = fields.filter { $0.name == key }
        return matches.count == 1 ? matches.first?.value : nil
    }

    static func parse(_ data: Data, port: UInt16, expectedState: String) -> Self {
        guard let fields = LoopbackFields.read(data, port: port, path: path, issuer: issuer, state: expectedState) else {
            return .invalid
        }
        if fields.contains(where: { $0.name == "error" }) {
            return only("error", in: fields) != nil && !fields.contains { $0.name == "code" } ? .denied : .invalid
        }
        guard let code = only("code", in: fields), !code.isEmpty, code.utf8.count <= 4096,
              code.utf8.allSatisfy({ (33...126).contains($0) }) else { return .invalid }
        return .accepted(code)
    }
}


enum LoopbackFields {
    /// Only accept a single HTTP/1.1 GET addressed to this listener and authorization attempt.
    static func read(_ data: Data, port: UInt16, path: String, issuer: String, state expectedState: String) -> [URLQueryItem]? {
        guard port >= 1024, ComputerCallback.validState(expectedState), data.count <= ComputerCallback.maximumRequest,
              data.suffix(4).elementsEqual([13, 10, 13, 10]),
              let text = String(data: data.dropLast(4), encoding: .utf8) else { return nil }
        let lines = text.components(separatedBy: "\r\n")
        guard let first = lines.first else { return nil }
        let tokens = first.components(separatedBy: " ")
        guard tokens.count == 3, tokens[0] == "GET", tokens[2] == "HTTP/1.1",
              tokens[1].hasPrefix(path + "?"),
              let url = URLComponents(string: tokens[1]), url.percentEncodedPath == path,
              url.host == nil, url.scheme == nil, url.fragment == nil, let fields = url.queryItems else { return nil }
        var hosts: [String] = []
        for line in lines.dropFirst() {
            guard let colon = line.firstIndex(of: ":"), line.first != " ", line.first != "\t" else { return nil }
            let name = line[..<colon].lowercased()
            let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            if name == "host" { hosts.append(value) }
            if name == "transfer-encoding" || (name == "content-length" && value != "0") { return nil }
        }
        guard hosts == ["127.0.0.1:\(port)"], ComputerCallback.only("state", in: fields) == expectedState else { return nil }
        if fields.contains(where: { $0.name == "iss" }) && ComputerCallback.only("iss", in: fields) != issuer { return nil }
        return fields
    }
}
