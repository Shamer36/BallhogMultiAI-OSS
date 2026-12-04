import Network
import SafariServices
import AuthenticationServices
import SwiftUI

struct ConsentPage: Identifiable {
    let id: UUID
    let url: URL
}

/// Safari is presented inside the app so iOS keeps the phone's loopback listener running.
struct ComputerConsentBrowser: UIViewControllerRepresentable {
    let url: URL

    func makeUIViewController(context: Context) -> SFSafariViewController {
        let browser = SFSafariViewController(url: url)
        browser.dismissButtonStyle = .cancel
        browser.delegate = context.coordinator
        return browser
    }

    var onClose: () -> Void
    func makeCoordinator() -> Coordinator { Coordinator(onClose: onClose) }
    func updateUIViewController(_ controller: SFSafariViewController, context: Context) {}

    final class Coordinator: NSObject, SFSafariViewControllerDelegate {
        let onClose: () -> Void
        init(onClose: @escaping () -> Void) { self.onClose = onClose }
        func safariViewControllerDidFinish(_ controller: SFSafariViewController) { onClose() }
    }
}

@MainActor
private final class PlanBrowserAnchor: NSObject, ASWebAuthenticationPresentationContextProviding {
    let window: UIWindow
    init(_ window: UIWindow) { self.window = window }
    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor { window }
}

enum ConsentProvider {
    case perplexity
    case chatgpt(String?)
}

@MainActor
final class ComputerConsent: ObservableObject {
    @Published var browser: ConsentPage?
    @Published private(set) var busy = false
    @Published private(set) var message = ""

    @Published private(set) var planAccount: String?
    @Published private(set) var transferring = false
    @Published var welcome = false
    @Published private(set) var showingPlan = false
    private var planBrowser: ASWebAuthenticationSession?
    private var planBrowserAnchor: PlanBrowserAnchor?
    private var provider = ConsentProvider.perplexity
    private var plan: PlanAuthorizationAttempt?
    private var registration: PlanImport?
    private var listener: NWListener?
    private var clients: [ObjectIdentifier: NWConnection] = [:]
    private var attempt: UUID?
    private var expectedState: String?
    private var port: UInt16?
    private var expires = Date.distantPast
    private var job: Task<Void, Never>?
    private var timer: Task<Void, Never>?
    private weak var store: MessengerStore?
    private var owner = ""

    func start(_ store: MessengerStore, provider: ConsentProvider = .perplexity) {
        guard !busy, let ownerID = store.user?.id else { return }
        switch provider {
        case .chatgpt: guard store.canLinkPlan else { return }; showingPlan = true
        case .perplexity: guard store.canLinkPerplexity else { return }; showingPlan = false
        }
        self.provider = provider
        let params = NWParameters.tcp
        params.requiredInterfaceType = .loopback
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        do {
            let socket = try NWListener(using: params)
            let id = UUID()
            attempt = id
            listener = socket
            self.store = store
            owner = ownerID
            busy = true
            message = "готовим вход…"
            expires = Date().addingTimeInterval(480)
            socket.stateUpdateHandler = { [weak self] state in
                Task { @MainActor in
                    guard let self, self.attempt == id, self.listener != nil else { return }
                    switch state {
                    case .ready:
                        guard let port = self.listener?.port?.rawValue, port >= 1024 else {
                            self.end("не удалось открыть локальный порт"); return
                        }
                        if self.port == nil { self.prepare(port, id: id) }
                    case .failed:
                        self.end("не удалось принять ответ на этом устройстве")
                    default: break
                    }
                }
            }
            socket.newConnectionHandler = { [weak self] connection in
                Task { @MainActor in
                    guard let self, self.attempt == id, self.expectedState != nil,
                          self.clients.count < 6 else { connection.cancel(); return }
                    self.receive(connection, id: id)
                }
            }
            socket.start(queue: .main)
            timer = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 480_000_000_000)
                guard !Task.isCancelled, self?.attempt == id else { return }
                self?.end("время для входа истекло. начни подключение заново.")
            }
        } catch { end("не удалось открыть локальный порт") }
    }

    private func prepare(_ boundPort: UInt16, id: UUID) {
        port = boundPort
        let provider = self.provider
        let path: String
        switch provider {
        case .chatgpt: path = PlanAuthorizationAttempt.callbackPath
        case .perplexity: path = ComputerCallback.path
        }
        guard let redirect = URL(string: "http://127.0.0.1:\(boundPort)" + path),
              let store else { end("подключение прервано"); return }
        job = Task { [weak self] in
            do {
                let state: String
                let url: URL
                switch provider {
                case .perplexity:
                    let info = try await store.startPerplexity(redirect: redirect)
                    guard let checked = info.browserURL(redirect: redirect) else { throw PlanError.invalid }
                    url = checked
                    state = info.state
                case .chatgpt(let selected):
                    let offer = try await store.preparePlan()
                    guard let self, self.attempt == id else { return }
                    let local = try PlanAuthorizationAttempt(offer: offer, redirect: redirect, owner: self.owner,
                                                             destination: GatewayConfiguration.origin, selected: selected)
                    self.plan = local
                    state = local.state
                    url = local.authorizationURL
                }
                guard let self, self.attempt == id, self.expires > Date() else { return }
                self.expectedState = state
                self.message = "подтверди подключение в браузере."
                if case .chatgpt = provider {
                    self.openPlanBrowser(url, id: id)
                } else {
                    self.browser = ConsentPage(id: id, url: url)
                }
            } catch {
                if self?.attempt == id { self?.end("не удалось начать подключение. проверь сеть и доступ аккаунта.") }
            }
        }
    }

    private func openPlanBrowser(_ url: URL, id: UUID) {
        guard let window = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene })
            .first(where: { $0.activationState == .foregroundActive })?.windows.first(where: { $0.isKeyWindow })
        else { end("не удалось открыть системный браузер"); return }
        // The OSS flow redirects to the device's HTTP loopback listener. There is no custom URL callback.
        let session = ASWebAuthenticationSession(url: url, callbackURLScheme: nil) { [weak self] _, _ in
            Task { @MainActor in
                guard let self, self.attempt == id, self.expectedState != nil else { return }
                self.end("вход в chatgpt отменён.")
            }
        }
        let anchor = PlanBrowserAnchor(window)
        self.planBrowserAnchor = anchor
        session.presentationContextProvider = anchor
        self.planBrowser = session
        if !session.start() { end("не удалось открыть системный браузер") }
    }

    private func receive(_ connection: NWConnection, id: UUID) {
        let identity = ObjectIdentifier(connection)
        clients[identity] = connection
        connection.start(queue: .main)
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self, weak connection] in
            guard let self, let connection, self.clients[identity] === connection else { return }
            self.close(connection)
        }
        read(connection, collected: Data(), id: id)
    }

    private func read(_ connection: NWConnection, collected: Data, id: UUID) {
        let remaining = ComputerCallback.maximumRequest - collected.count
        guard remaining > 0 else { respond(connection, accepted: false); return }
        connection.receive(minimumIncompleteLength: 1, maximumLength: min(remaining, 4096)) {
            [weak self] chunk, _, complete, error in
            Task { @MainActor in
                guard let self, self.attempt == id,
                      self.clients[ObjectIdentifier(connection)] != nil,
                      let state = self.expectedState, let port = self.port else { connection.cancel(); return }
                guard self.expires > Date() else { self.end("время для входа истекло"); return }
                var header = collected
                if let chunk { header.append(chunk) }
                if header.range(of: Data("\r\n\r\n".utf8)) != nil {
                    if let plan = self.plan {
                        switch plan.callback(header, port: port) {
                        case .invalid: self.respond(connection, accepted: false)
                        case .denied:
                            self.consume(connection)
                            self.end("подключение не подтверждено.")
                        case .accepted(let code, let clientID):
                            self.consume(connection)
                            self.exchange(plan, code: code, clientID: clientID, id: id)
                        }
                    } else {
                        self.process(ComputerCallback.parse(header, port: port, expectedState: state),
                                     state: state, connection: connection, id: id)
                    }
                } else if complete || error != nil || header.count >= ComputerCallback.maximumRequest {
                    self.respond(connection, accepted: false)
                } else {
                    self.read(connection, collected: header, id: id)
                }
            }
        }
    }

    private func process(_ callback: ComputerCallback, state: String, connection: NWConnection, id: UUID) {
        if callback == .invalid { respond(connection, accepted: false); return }
        consume(connection)
        guard case .accepted(let code) = callback, let store, store.user?.id == owner else {
            end("подключение не подтверждено."); return
        }
        let accountID = owner
        message = "проверяем подключение…"
        job = Task { [weak self] in
            do {
                try await store.finishPerplexity(code: code, state: state, ownerID: accountID)
                if self?.attempt == id { self?.end("личный perplexity computer подключён.") }
            } catch {
                if self?.attempt == id { self?.end("сервер не подтвердил подключение. проверь состояние и повтори вход.") }
            }
        }
    }

    private func consume(_ connection: NWConnection) {
        // Consume before asynchronous network work, while keeping the expiry timer on transfer consent.
        expectedState = nil
        planBrowser?.cancel()
        planBrowser = nil
        planBrowserAnchor = nil
        listener?.cancel()
        listener = nil
        for other in Array(clients.values) where other !== connection { close(other) }
        respond(connection, accepted: true)
        browser = nil
    }

    private func exchange(_ local: PlanAuthorizationAttempt, code: String, clientID: String, id: UUID) {
        message = "проверяем твою учётную запись в openai…"
        job = Task { [weak self] in
            do {
                let (payload, label) = try await local.exchange(code: code, clientID: clientID)
                guard let self, self.attempt == id, self.store?.user?.id == self.owner else { return }
                self.registration = payload
                self.planAccount = label
                self.message = ""
            } catch {
                if self?.attempt == id {
                    self?.end("openai не подтвердил доступ к тарифу. проверь аккаунт, разрешения и доступность функции.")
                }
            }
        }
    }

    func transfer() {
        guard !transferring, let payload = registration, let store, let id = attempt,
              store.user?.id == owner, let plan, expires > Date() else { return }
        let accountID = owner
        transferring = true
        message = "передаём выбранное подключение на твой vps…"
        job = Task { [weak self] in
            do {
                try await store.transferPlan(payload, owner: accountID)
                guard let self, self.attempt == id else { return }
                // The VM is now the sole token refresher. Retain only nonsecret profile identity here.
                let first = (try? plan.transferred()) ?? false
                self.end("личный тариф chatgpt подключён.")
                self.welcome = first
            } catch {
                guard let self, self.attempt == id else { return }
                self.transferring = false
                self.message = "передача не подтверждена. можно повторить до истечения сеанса."
            }
        }
    }

    private func respond(_ connection: NWConnection, accepted: Bool) {
        // This document contains no authorization data and loads no additional resources.
        let text = accepted ? "можно вернуться в приложение." : "запрос отклонён."
        let body = Data(text.utf8)
        let status = accepted ? "200 OK" : "400 Bad Request"
        var data = Data(("HTTP/1.1 \(status)\r\nContent-Type: text/plain; charset=utf-8\r\n" +
            "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n" +
            "Content-Security-Policy: default-src 'none'; frame-ancestors 'none'\r\n" +
            "X-Content-Type-Options: nosniff\r\nContent-Length: \(body.count)\r\nConnection: close\r\n\r\n").utf8)
        data.append(body)
        connection.send(content: data, completion: .contentProcessed { [weak self] _ in
            Task { @MainActor in self?.close(connection) }
        })
    }

    private func close(_ connection: NWConnection) {
        clients.removeValue(forKey: ObjectIdentifier(connection))
        connection.cancel()
    }

    func browserClosed() {
        if expectedState != nil { end("подключение отменено.") }
    }

    func cancel() { if busy { end("подключение отменено.") } }

    private func end(_ status: String) {
        attempt = nil
        expectedState = nil
        planBrowser?.cancel()
        planBrowser = nil
        planBrowserAnchor = nil
        port = nil
        timer?.cancel(); timer = nil
        job?.cancel(); job = nil
        listener?.cancel(); listener = nil
        for connection in Array(clients.values) { close(connection) }
        owner = ""
        plan = nil
        registration = nil
        planAccount = nil
        transferring = false
        store = nil
        browser = nil
        busy = false
        message = status
    }

    deinit {
        timer?.cancel()
        job?.cancel()
        listener?.cancel()
        for connection in clients.values { connection.cancel() }
    }
}
