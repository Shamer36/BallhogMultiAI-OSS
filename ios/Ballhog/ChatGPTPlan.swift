import Foundation
import Security
import CryptoKit

struct PlanProfile: Decodable, Identifiable {
    struct Model: Decodable { let slug: String; let display_name: String }
    let client_id: String
    let label: String
    let active: Bool
    let models: [Model]
    var id: String { client_id }
}

struct PlanImportOffer: Decodable {
    let import_ticket: String
    let vm_host_id: String
    let nonce: String
}

enum RefreshBoundary: Codable {
    case epoch(Double)
    case timestamp(String)
    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let n = try? c.decode(Double.self) { self = .epoch(n) }
        else { self = .timestamp(try c.decode(String.self)) }
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self { case .epoch(let n): try c.encode(n); case .timestamp(let s): try c.encode(s) }
    }
}

struct PlanTokens: Decodable {
    let id_token: String
    let access_token: String
    let refresh_token: String
    let token_type: String
    let scope: String
    let expires_in: Int
    let earliest_refresh_at: RefreshBoundary?
}

struct PlanRegistration: Encodable {
    let client_id: String
    let issuer: String
    let subject: String
    let id_token: String
    let access_token: String
    let refresh_token: String
    let token_type: String
    let scope: String
    let expires_in: Int
    let earliest_refresh_at: RefreshBoundary?
    let ext_agent_host_id: String
}

struct PlanImport: Encodable {
    let import_ticket: String
    let nonce: String
    let registration: PlanRegistration
}

private struct SavedPlan: Codable {
    let clientID: String
    let subject: String?
    let email: String?
}

// The phone retains the installation identity and issued client ID. After a successful
// transfer, only the user's VM owns renewable credentials. No plan bearer is stored here.
private enum DevicePlanStore {
    private static let service = "ballhog.chatgpt.plan.local.v1"
    static func read<T: Decodable>(_ account: String) throws -> T? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
            kSecAttrAccount as String: account, kSecAttrSynchronizable as String: false,
            kSecReturnData as String: true, kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var value: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &value)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let d = value as? Data,
              let record = try? JSONDecoder().decode(T.self, from: d) else { throw PlanError.storage }
        return record
    }

    static func save<T: Encodable>(_ value: T, _ account: String) throws {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
            kSecAttrAccount as String: account, kSecAttrSynchronizable as String: false
        ]
        let attrs: [String: Any] = [kSecValueData as String: try JSONEncoder().encode(value),
                                    kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly]
        let result = SecItemUpdate(query as CFDictionary, attrs as CFDictionary)
        if result == errSecItemNotFound {
            guard SecItemAdd(query.merging(attrs) { _, rhs in rhs } as CFDictionary, nil) == errSecSuccess else {
                throw PlanError.storage
            }
        } else if result != errSecSuccess { throw PlanError.storage }
    }

    static func installationID() throws -> String {
        if let id: String = try read("host-id") { return id }
        let id = "urn:uuid:" + UUID().uuidString.lowercased()
        try save(id, "host-id")
        return id
    }
}

enum PlanError: Error { case storage, invalid, denied, connection, permission }

struct PlanAuthorizationAttempt {
    static let issuer = "https://auth.openai.com"
    static let resource = "https://api.openai.com/v1"
    static let callbackPath = "/auth/callback"
    private static let entry = "dynamic_agent_client"
    let offer: PlanImportOffer
    let host: String
    let state: String
    private let newProfile: Bool
    let redirect: URL
    private let verifier: String
    private let profileKey: String
    private let existing: SavedPlan?

    init(offer: PlanImportOffer, redirect: URL, owner: String, destination: URL, selected: String?) throws {
        guard !owner.isEmpty, ComputerCallback.validState(offer.nonce),
              !offer.import_ticket.isEmpty, offer.import_ticket.utf8.count <= 256,
              offer.vm_host_id.hasPrefix("urn:uuid:"),
              UUID(uuidString: String(offer.vm_host_id.dropFirst(9))) != nil else { throw PlanError.invalid }
        let local = try DevicePlanStore.installationID()
        guard local.lowercased() != offer.vm_host_id.lowercased() else { throw PlanError.invalid }
        self.offer = offer
        self.redirect = redirect
        self.host = local
        self.state = try Self.random()
        self.verifier = try Self.random()
        self.profileKey = destination.absoluteString + "|" + owner
        newProfile = selected == nil
        if let selected {
            existing = try DevicePlanStore.read(profileKey + "|" + selected)
                ?? SavedPlan(clientID: selected, subject: nil, email: nil)
        } else {
            // Recover an issued ID if the previous code expired before import.
            let incomplete: String? = try DevicePlanStore.read(profileKey + "|incomplete")
            if let incomplete, !incomplete.isEmpty {
                existing = try DevicePlanStore.read(profileKey + "|" + incomplete)
                    ?? SavedPlan(clientID: incomplete, subject: nil, email: nil)
            } else { existing = nil }
        }
    }

    private static func random() throws -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        let result = bytes.withUnsafeMutableBytes { raw in
            SecRandomCopyBytes(kSecRandomDefault, raw.count, raw.baseAddress!)
        }
        guard result == errSecSuccess else { throw PlanError.invalid }
        return Data(bytes).base64URL
    }

    var authorizationURL: URL {
        let challenge = Data(SHA256.hash(data: Data(verifier.utf8))).base64URL
        var parts = URLComponents(string: Self.issuer + "/api/accounts/authorize")!
        var values = [
            "client_id": existing?.clientID ?? Self.entry,
            "ext_agent_host_id": host, "response_type": "code", "redirect_uri": redirect.absoluteString,
            "resource": Self.resource, "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
            "nonce": offer.nonce, "state": state, "code_challenge": challenge, "code_challenge_method": "S256"
        ]
        if existing == nil { values["agent_name_hint"] = "BallhogMultiAI" }
        parts.queryItems = values.sorted(by: { $0.key < $1.key }).map { URLQueryItem(name: $0.key, value: $0.value) }
        return parts.url!
    }

    static func parse(_ data: Data, port: UInt16, state: String, savedClient: String?) -> PlanCallback {
        guard let fields = LoopbackFields.read(data, port: port, path: callbackPath, issuer: issuer, state: state)
        else { return .invalid }
        if fields.contains(where: { $0.name == "error" }) {
            return ComputerCallback.only("error", in: fields) != nil && !fields.contains { $0.name == "code" } ? .denied : .invalid
        }
        guard let code = ComputerCallback.only("code", in: fields), !code.isEmpty, code.utf8.count <= 4096,
              code.utf8.allSatisfy({ (33...126).contains($0) }) else { return .invalid }
        let provided = fields.filter { $0.name == "client_id" }
        let client = provided.isEmpty ? savedClient : ComputerCallback.only("client_id", in: fields)
        guard let client, client != entry, client.range(of: "^[A-Za-z0-9._-]{1,256}$", options: .regularExpression) != nil,
              savedClient == nil || savedClient == client else { return .invalid }
        return .accepted(code, client)
    }

    func callback(_ data: Data, port: UInt16) -> PlanCallback {
        Self.parse(data, port: port, state: state, savedClient: existing?.clientID)
    }

    func exchange(code: String, clientID: String) async throws -> (PlanImport, String) {
        if newProfile { try DevicePlanStore.save(clientID, profileKey + "|incomplete") }
        if existing == nil {
            try DevicePlanStore.save(SavedPlan(clientID: clientID, subject: nil, email: nil), profileKey + "|" + clientID)
        }
        let fields = ["grant_type":"authorization_code", "client_id":clientID, "code":code,
                      "code_verifier":verifier, "redirect_uri":redirect.absoluteString, "resource":Self.resource]
        var body = URLComponents()
        body.queryItems = fields.map { URLQueryItem(name: $0.key, value: $0.value) }
        var req = URLRequest(url: URL(string: Self.issuer + "/api/accounts/oauth/token")!)
        req.httpMethod = "POST"
        req.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data((body.percentEncodedQuery ?? "").replacingOccurrences(of: "+", with: "%2B").utf8)
        let data = try await Self.load(req)
        let token = try JSONDecoder().decode(PlanTokens.self, from: data)
        let required = Set(["openid","offline_access","resource.invoke","chatgpt.tokens.use.direct"])
        guard required.isSubset(of: Set(token.scope.split(separator: " ").map(String.init))),
              token.token_type.lowercased() == "bearer", token.expires_in > 0,
              !token.refresh_token.isEmpty, !token.access_token.isEmpty else { throw PlanError.permission }
        let jwks = try await Self.load(URLRequest(url: URL(string: Self.issuer + "/.well-known/jwks.json")!))
        let claims = try PlanIDToken.verify(token.id_token, keys: jwks, clientID: clientID, nonce: offer.nonce)
        guard existing?.subject == nil || existing?.subject == claims.subject else { throw PlanError.invalid }
        try DevicePlanStore.save(SavedPlan(clientID: clientID, subject: claims.subject, email: claims.email), profileKey + "|" + clientID)
        let registration = PlanRegistration(
            client_id: clientID, issuer: Self.issuer, subject: claims.subject, id_token: token.id_token,
            access_token: token.access_token, refresh_token: token.refresh_token, token_type: token.token_type,
            scope: token.scope, expires_in: token.expires_in, earliest_refresh_at: token.earliest_refresh_at,
            ext_agent_host_id: host
        )
        return (PlanImport(import_ticket: offer.import_ticket, nonce: offer.nonce, registration: registration),
                claims.email ?? "твой аккаунт chatgpt")
    }

    func transferred() throws -> Bool {
        if newProfile { try DevicePlanStore.save("", profileKey + "|incomplete") }
        let welcomed: Bool? = try DevicePlanStore.read(profileKey + "|welcomed")
        if welcomed != true { try DevicePlanStore.save(true, profileKey + "|welcomed") }
        return welcomed != true
    }

    private static func load(_ req: URLRequest) async throws -> Data {
        let conf = URLSessionConfiguration.ephemeral
        conf.httpCookieStorage = nil
        conf.httpShouldSetCookies = false
        conf.urlCache = nil
        conf.urlCredentialStorage = nil
        conf.timeoutIntervalForRequest = 20
        conf.timeoutIntervalForResource = 35
        let session = URLSession(configuration: conf, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        var request = req
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, response) = try await session.data(for: request)
        guard let r = response as? HTTPURLResponse, r.url == req.url, r.statusCode == 200,
              data.count <= 512_000 else { throw PlanError.connection }
        return data
    }
}

enum PlanCallback: Equatable { case invalid, denied, accepted(String, String) }

private extension Data {
    var base64URL: String {
        base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}
