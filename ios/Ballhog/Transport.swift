import Foundation
import Security

struct APIError: LocalizedError {
    let message: String
    var status: Int? = nil

    var unauthorized: Bool { status == 401 }
    var isRejected: Bool {
        guard let status else { return false }
        return (400..<500).contains(status) || (status == 503 && message == "модели ещё не подключены")
    }
    var errorDescription: String? { message }
}

private struct SessionCookies: Codable {
    var active: String?
    var pending: [String] = []

    mutating func retire(_ token: String) {
        if active == token { active = nil }
        if !pending.contains(token) { pending.append(token) }
    }
}

private struct CookieVault {
    let origin: String

    private var query: [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "ballhog.session." + origin,
            kSecAttrAccount as String: "__Host-ballhog",
            kSecAttrSynchronizable as String: false
        ]
    }
    private var keychainError: APIError {
        APIError(message: "разблокируй устройство и попробуй снова открыть связку ключей")
    }

    func read() throws -> SessionCookies {
        var match = query
        match[kSecReturnData as String] = true
        match[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(match as CFDictionary, &item)
        if status == errSecItemNotFound { return SessionCookies() }
        guard status == errSecSuccess, let data = item as? Data,
              let value = try? JSONDecoder().decode(SessionCookies.self, from: data)
        else { throw keychainError }
        return value
    }

    func save(_ cookies: SessionCookies) throws {
        if cookies.active == nil && cookies.pending.isEmpty {
            let status = SecItemDelete(query as CFDictionary)
            guard status == errSecSuccess || status == errSecItemNotFound else { throw keychainError }
            return
        }
        let attributes: [String: Any] = [
            kSecValueData as String: try JSONEncoder().encode(cookies),
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        ]
        let status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            let item = query.merging(attributes) { _, value in value }
            guard SecItemAdd(item as CFDictionary, nil) == errSecSuccess else { throw keychainError }
        } else if status != errSecSuccess {
            throw keychainError
        }
    }
}

actor MessengerAPI {
    static let origin = GatewayConfiguration.origin
    private let vault = CookieVault(origin: MessengerAPI.origin.absoluteString)
    private let client: URLSession
    private var authGeneration = UUID()
    private var clearingPending = false

    init() {
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.httpCookieAcceptPolicy = .never
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForResource = 240
        client = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
    }

    private struct Failure: Decodable { let error: String }
    struct AgentStatus: Decodable {
        let agents: [String]
        let personalConnectable: [String]?
        let personalConnected: [String]?
        let chatgptProfiles: [PlanProfile]?
        enum CodingKeys: String, CodingKey {
            case agents, personalConnectable = "personal_connectable", personalConnected = "personal_connected", chatgptProfiles = "chatgpt_profiles"
        }
    }
    private struct TurnResult: Decodable { let messages: [AgentReply] }

    private func request(
        _ path: String, cookie: String?, body: Data? = nil, csrf: String? = nil, query: [URLQueryItem] = []
    ) async throws -> (Data, HTTPURLResponse) {
        let endpoint = Self.origin.appendingPathComponent("api").appendingPathComponent(path)
        guard var parts = URLComponents(url: endpoint, resolvingAgainstBaseURL: false) else { throw APIError(message: "неизвестный адрес") }
        if !query.isEmpty { parts.queryItems = query }
        guard let url = parts.url else { throw APIError(message: "неизвестный адрес") }
        var req = URLRequest(url: url)
        req.timeoutInterval = path == "messages" ? 205 : 15
        req.httpShouldHandleCookies = false
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let cookie {
            req.setValue("__Host-ballhog=" + cookie, forHTTPHeaderField: "Cookie")
        }
        if let body {
            req.httpMethod = "POST"
            req.httpBody = body
            req.setValue(Self.origin.absoluteString, forHTTPHeaderField: "Origin")
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            if let csrf { req.setValue(csrf, forHTTPHeaderField: "X-CSRF-Token") }
        }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await client.data(for: req)
        } catch {
            if Task.isCancelled { throw CancellationError() }
            throw APIError(message: "нет ответа от сервера. проверь подключение")
        }
        guard let http = response as? HTTPURLResponse, http.url == url else {
            throw APIError(message: "не удалось проверить адрес сервера")
        }
        guard (200..<300).contains(http.statusCode) else {
            let message = (try? JSONDecoder().decode(Failure.self, from: data))?.error
            throw APIError(message: message ?? "ошибка сервера (\(http.statusCode))", status: http.statusCode)
        }
        guard http.mimeType == "application/json" else {
            throw APIError(message: "сервер вернул неизвестный формат")
        }
        return (data, http)
    }

    private func decode<T: Decodable>(_ type: T.Type, _ data: Data) throws -> T {
        guard let result = try? JSONDecoder().decode(type, from: data) else {
            throw APIError(message: "не удалось прочитать ответ сервера")
        }
        return result
    }

    // Only the host-only cookie issued by this gateway can be sent by this client.
    private func issuedCookie(_ http: HTTPURLResponse) throws -> String {
        let fields = (http.value(forHTTPHeaderField: "Set-Cookie") ?? "")
            .components(separatedBy: ";").map { $0.trimmingCharacters(in: .whitespaces) }
        let options = fields.dropFirst().map { $0.lowercased() }
        let prefix = "__Host-ballhog="
        guard let first = fields.first, first.hasPrefix(prefix), options.contains("secure"),
              options.contains("httponly"), options.contains("path=/"),
              !options.contains(where: { $0.hasPrefix("domain=") }) else {
            throw APIError(message: "сервер не выдал защищённый сеанс")
        }
        let token = String(first.dropFirst(prefix.count))
        guard token.utf8.count == 43,
              token.range(of: "^[A-Za-z0-9_-]+$", options: .regularExpression) != nil else {
            throw APIError(message: "сервер вернул некорректный сеанс")
        }
        return token
    }

    private func isCurrent(_ token: String?) throws {
        guard try vault.read().active == token else { throw CancellationError() }
    }

    func session() async throws -> AccountSession {
        let cookie = try vault.read().active
        let (data, _) = try await request("session", cookie: cookie)
        let identity = try decode(AccountSession.self, data)
        try isCurrent(cookie)
        guard identity.mode == "accounts" else {
            throw APIError(message: "сервер не подтвердил режим личных аккаунтов")
        }
        if !identity.authenticated, cookie != nil {
            var state = try vault.read()
            state.active = nil
            try vault.save(state)
        }
        Task { await flushPending() }
        return identity
    }

    func login(email: String, password: String) async throws -> AccountSession {
        try await authenticate("login", ["email": email, "password": password])
    }

    func register(email: String, password: String, invite: String) async throws -> AccountSession {
        try await authenticate("register", ["email": email, "password": password, "invite": invite])
    }

    private func authenticate(_ path: String, _ fields: [String: String]) async throws -> AccountSession {
        let generation = UUID()
        authGeneration = generation
        let (data, http) = try await request(path, cookie: nil, body: JSONEncoder().encode(fields))
        let token = try issuedCookie(http)
        var state = try vault.read()
        let identity = try? decode(AccountSession.self, data)
        guard generation == authGeneration, let identity, identity.mode == "accounts", identity.authenticated,
              identity.csrfToken != nil, identity.storageKey != nil, identity.user != nil else {
            state.retire(token)
            try vault.save(state)
            Task { await flushPending() }
            if generation != authGeneration { throw CancellationError() }
            throw APIError(message: "не удалось подтвердить вход")
        }
        if let old = state.active, old != token { state.retire(old) }
        state.active = token
        try vault.save(state)
        Task { await flushPending() }
        return identity
    }

    func logout(csrf: String) async throws {
        authGeneration = UUID()
        var state = try vault.read()
        guard let old = state.active else { return }
        // Persist revocation before any network operation, also on an offline device.
        state.retire(old)
        try vault.save(state)
        Task { await flushPending(knownCookie: old, knownCSRF: csrf) }
    }

    private func flushPending(knownCookie: String? = nil, knownCSRF: String? = nil) async {
        guard !clearingPending else { return }
        clearingPending = true
        defer { clearingPending = false }
        do {
            while let token = try vault.read().pending.first {
                var csrf = token == knownCookie ? knownCSRF : nil
                if csrf == nil || csrf?.isEmpty == true {
                    let (data, _) = try await request("session", cookie: token)
                    let identity = try decode(AccountSession.self, data)
                    if identity.authenticated {
                        guard let received = identity.csrfToken else { return }
                        csrf = received
                    } else {
                        csrf = nil
                    }
                }
                if let csrf {
                    do {
                        _ = try await request("logout", cookie: token, body: Data("{}".utf8), csrf: csrf)
                    } catch let error as APIError where error.unauthorized {
                        // The server already expired this session.
                    }
                }
                var newer = try vault.read()
                newer.pending.removeAll { $0 == token }
                try vault.save(newer)
            }
        } catch {
            // Recover on the next verified session or login, including after relaunch.
        }
    }

    func agents() async throws -> AgentStatus {
        let cookie = try vault.read().active
        guard cookie != nil else { throw APIError(message: "войди в аккаунт", status: 401) }
        let (data, _) = try await request("status", cookie: cookie)
        try isCurrent(cookie)
        return try decode(AgentStatus.self, data)
    }

    private func personalPost(_ path: String, fields: [String: String], csrf: String) async throws -> Data {
        guard let cookie = try vault.read().active else { throw APIError(message: "войди в аккаунт", status: 401) }
        let (data, _) = try await request("personal/perplexity/" + path, cookie: cookie,
                                           body: JSONEncoder().encode(fields), csrf: csrf)
        try isCurrent(cookie)
        return data
    }

    func planPost<T: Encodable>(_ path: String, _ fields: T, csrf: String) async throws -> Data {
        guard let cookie = try vault.read().active else { throw APIError(message: "войди в аккаунт", status: 401) }
        let (data, _) = try await request("personal/chatgpt/" + path, cookie: cookie,
                                           body: JSONEncoder().encode(fields), csrf: csrf)
        try isCurrent(cookie)
        return data
    }

    func beginPerplexity(redirect: URL, csrf: String) async throws -> ComputerAuthorization {
        let data = try await personalPost("start", fields: ["redirect_uri": redirect.absoluteString], csrf: csrf)
        return try decode(ComputerAuthorization.self, data)
    }

    func finishPerplexity(code: String, state: String, csrf: String) async throws {
        struct Result: Decodable { let connected: Bool }
        let data = try await personalPost("finish", fields: ["code": code, "state": state], csrf: csrf)
        guard try decode(Result.self, data).connected else {
            throw APIError(message: "сервер не подтвердил подключение perplexity")
        }
    }

    func modelCatalog(_ agent: AgentID) async throws -> ModelCatalog {
        guard let cookie = try vault.read().active else { throw APIError(message: "войди в аккаунт", status: 401) }
        let (data, _) = try await request("model-options", cookie: cookie, query: [URLQueryItem(name: "agent", value: agent.rawValue)])
        try isCurrent(cookie)
        let catalog = try decode(ModelCatalog.self, data)
        guard catalog.agent == agent, Set(catalog.models.map(\.id)).count == catalog.models.count else {
            throw APIError(message: "не удалось проверить список моделей")
        }
        return catalog
    }

    func send(_ turn: TurnRequest, csrf: String) async throws -> [AgentReply] {
        let cookie = try vault.read().active
        guard cookie != nil else { throw APIError(message: "войди в аккаунт", status: 401) }
        let (data, _) = try await request(
            "messages", cookie: cookie, body: JSONEncoder().encode(turn), csrf: csrf
        )
        try isCurrent(cookie)
        return try decode(TurnResult.self, data).messages
    }
}
