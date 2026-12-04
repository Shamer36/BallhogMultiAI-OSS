import Network
import SafariServices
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
final class ComputerConsent: ObservableObject {
    @Published var browser: ConsentPage?
    @Published private(set) var busy = false
    @Published private(set) var message = ""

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

    func start(_ store: MessengerStore) {
        guard !busy, let ownerID = store.user?.id, store.canLinkPerplexity else { return }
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
            expires = Date().addingTimeInterval(240)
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
                        self.end("не удалось принять ответ perplexity на этом устройстве")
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
                try? await Task.sleep(nanoseconds: 240_000_000_000)
                guard !Task.isCancelled, self?.attempt == id else { return }
                self?.end("время для входа истекло. начни подключение заново.")
            }
        } catch { end("не удалось открыть локальный порт") }
    }

    private func prepare(_ boundPort: UInt16, id: UUID) {
        port = boundPort
        guard let redirect = URL(string: "http://127.0.0.1:\(boundPort)" + ComputerCallback.path),
              let store else { end("подключение прервано"); return }
        job = Task { [weak self] in
            do {
                let info = try await store.startPerplexity(redirect: redirect)
                guard let self, self.attempt == id else { return }
                guard let url = info.browserURL(redirect: redirect), self.expires > Date() else {
                    self.end("не удалось проверить адрес входа perplexity"); return
                }
                self.expectedState = info.state
                self.message = "подтверди подключение на странице perplexity."
                self.browser = ConsentPage(id: id, url: url)
            } catch {
                if self?.attempt == id { self?.end("не удалось начать подключение. проверь сеть и доступ аккаунта.") }
            }
        }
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
                    self.process(ComputerCallback.parse(header, port: port, expectedState: state),
                                 state: state, connection: connection, id: id)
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
        // Consume the state before any asynchronous work. Subsequent requests cannot redeem it again.
        expectedState = nil
        timer?.cancel()
        timer = nil
        listener?.cancel()
        listener = nil
        for other in Array(clients.values) where other !== connection { close(other) }
        respond(connection, accepted: true)
        browser = nil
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
        port = nil
        timer?.cancel(); timer = nil
        job?.cancel(); job = nil
        listener?.cancel(); listener = nil
        for connection in Array(clients.values) { close(connection) }
        owner = ""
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
