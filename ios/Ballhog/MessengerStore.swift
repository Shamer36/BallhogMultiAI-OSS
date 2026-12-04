import Foundation
import Combine

@MainActor
final class MessengerStore: ObservableObject {
    @Published private(set) var phase: SessionPhase = .loading
    @Published private(set) var user: AccountUser?
    @Published private(set) var chats: [Chat] = []
    @Published private(set) var availableAgents: Set<AgentID> = []
    @Published private(set) var canLinkPlan = false
    @Published private(set) var planProfiles: [PlanProfile] = []
    @Published private(set) var canLinkPerplexity = false
    @Published private(set) var linkedPerplexity = false
    @Published var errorMessage: String?

    private let api = MessengerAPI()
    private var archive: ChatArchive?
    private var csrf = ""
    private var generation = UUID()
    private var authenticating = false
    private var sending = Set<String>()

    func restore() async {
        guard !authenticating else { return }
        authenticating = true
        defer { authenticating = false }
        if phase != .signedIn { reset(.loading) }
        do {
            let session = try await api.session()
            if phase == .signedIn, session.mode == "accounts", session.authenticated,
               session.user?.id == user?.id, session.csrfToken == csrf {
                // A foreground check may overlap a model reply in this session.
                errorMessage = nil
            } else {
                reset(.loading)
                try open(session)
            }
        } catch {
            reset(.unavailable)
            errorMessage = error.localizedDescription
        }
        if phase == .signedIn { await refreshAgents() }
    }

    func login(email: String, password: String) async {
        await authenticate { try await self.api.login(email: email, password: password) }
    }

    func register(email: String, password: String, invite: String) async {
        await authenticate { try await self.api.register(email: email, password: password, invite: invite) }
    }

    private func authenticate(_ request: () async throws -> AccountSession) async {
        guard !authenticating, phase != .signedIn else { return }
        authenticating = true
        defer { authenticating = false }
        reset(.loading)
        do {
            let session = try await request()
            do {
                try open(session)
            } catch {
                reset(.unavailable)
                errorMessage = error.localizedDescription
            }
        } catch {
            reset(.signedOut)
            errorMessage = error.localizedDescription
        }
        if phase == .signedIn { await refreshAgents() }
    }

    func logout() async {
        guard !authenticating else { return }
        authenticating = true
        defer { authenticating = false }
        let token = csrf
        reset(.loading)
        do {
            try await api.logout(csrf: token)
            phase = .signedOut
        } catch {
            phase = .unavailable
            errorMessage = error.localizedDescription
        }
    }

    private func reset(_ next: SessionPhase) {
        generation = UUID()
        phase = next
        chats = []
        user = nil
        archive = nil
        csrf = ""
        sending.removeAll()
        availableAgents = []
        canLinkPlan = false
        planProfiles = []
        canLinkPerplexity = false
        linkedPerplexity = false
        errorMessage = nil
    }

    private func open(_ session: AccountSession) throws {
        guard session.mode == "accounts" else { throw ClientError("сервер работает в режиме просмотра") }
        guard session.authenticated else { reset(.signedOut); return }
        guard let owner = session.user, let key = session.storageKey, let token = session.csrfToken,
              !token.isEmpty else { throw ClientError("сервер не подтвердил аккаунт") }
        let store = try ChatArchive(user: owner, storageKey: key)
        var saved = try store.read()
        var interrupted = false
        for i in saved.indices {
            for j in saved[i].messages.indices where saved[i].messages[j].status == .sending {
                saved[i].messages[j].status = .unconfirmed
                saved[i].messages[j].failure = "ответ сервера ещё не подтверждён"
                interrupted = true
            }
        }
        if interrupted { try store.write(saved) }
        chats = saved
        archive = store
        user = owner
        csrf = token
        phase = .signedIn
    }

    func refreshAgents() async {
        guard phase == .signedIn else { return }
        let revision = generation
        do {
            let status = try await api.agents()
            if revision == generation {
                availableAgents = Set(status.agents.compactMap(AgentID.init(rawValue:)))
                canLinkPlan = status.personalConnectable?.contains("gpt") == true
                planProfiles = status.chatgptProfiles ?? []
                canLinkPerplexity = status.personalConnectable?.contains("perplexity") == true
                linkedPerplexity = status.personalConnected?.contains("perplexity") == true
            }
        } catch {
            guard revision == generation else { return }
            if (error as? APIError)?.unauthorized == true { reset(.signedOut) }
            else { availableAgents = []; canLinkPerplexity = false; canLinkPlan = false }
            errorMessage = error.localizedDescription
        }
    }

    func preparePlan() async throws -> PlanImportOffer {
        guard phase == .signedIn, canLinkPlan else { throw ClientError("подключение недоступно") }
        let revision = generation
        let data = try await api.planPost("prepare", [String:String](), csrf: csrf)
        guard generation == revision else { throw CancellationError() }
        return try JSONDecoder().decode(PlanImportOffer.self, from: data)
    }

    func transferPlan(_ payload: PlanImport, owner: String) async throws {
        guard phase == .signedIn, owner == user?.id, canLinkPlan else { throw CancellationError() }
        let revision = generation
        let data = try await api.planPost("import", payload, csrf: csrf)
        struct Acknowledgment: Decodable { let connected: Bool }
        guard try JSONDecoder().decode(Acknowledgment.self, from: data).connected, generation == revision else {
            throw PlanError.invalid
        }
        await refreshAgents()
    }

    func selectPlan(_ id: String) async {
        guard phase == .signedIn, canLinkPlan, planProfiles.contains(where: { $0.client_id == id }) else { return }
        let revision = generation
        do {
            _ = try await api.planPost("select", ["client_id":id], csrf: csrf)
            if revision == generation { await refreshAgents() }
        } catch { if revision == generation { errorMessage = "не удалось выбрать аккаунт" } }
    }

    func startPerplexity(redirect: URL) async throws -> ComputerAuthorization {
        guard phase == .signedIn, canLinkPerplexity else {
            throw ClientError("для этого аккаунта подключение недоступно")
        }
        let revision = generation
        let authorization = try await api.beginPerplexity(redirect: redirect, csrf: csrf)
        guard generation == revision else { throw CancellationError() }
        return authorization
    }

    func finishPerplexity(code: String, state: String, ownerID: String) async throws {
        guard phase == .signedIn, user?.id == ownerID else { throw CancellationError() }
        let revision = generation
        try await api.finishPerplexity(code: code, state: state, csrf: csrf)
        guard generation == revision else { throw CancellationError() }
        linkedPerplexity = true
        await refreshAgents()
    }

    @discardableResult
    private func save() -> Bool {
        guard let archive else { return false }
        do {
            try archive.write(chats)
            return true
        } catch {
            errorMessage = "не удалось сохранить чаты на устройстве. повтори после разблокировки."
            return false
        }
    }

    private func index(_ chatID: String) -> Int? { chats.firstIndex { $0.id == chatID } }

    func directChat(_ agent: AgentID) -> String {
        if let room = chats.first(where: { !$0.isGroup && $0.members == [agent] }) { return room.id }
        guard phase == .signedIn else { return "" }
        let room = Chat(id: UUID().uuidString, title: agent.title, members: [agent], isGroup: false)
        chats.insert(room, at: 0)
        save()
        return room.id
    }

    private func validateGroup(_ title: String, _ members: [AgentID]) -> (String, [AgentID])? {
        guard phase == .signedIn else { return nil }
        let name = title.trimmingCharacters(in: .whitespacesAndNewlines)
        let valid = AgentID.allCases.filter { members.contains($0) }
        guard !name.isEmpty, name.count <= 100, !valid.isEmpty else {
            errorMessage = "введи название до 100 символов и выбери участников"
            return nil
        }
        return (name, valid)
    }

    func createGroup(title: String, members: [AgentID]) -> String? {
        guard let (title, members) = validateGroup(title, members) else { return nil }
        let room = Chat(id: UUID().uuidString, title: title, members: members, isGroup: true)
        chats.insert(room, at: 0)
        save()
        return room.id
    }

    func updateGroup(chatID: String, title: String, members: [AgentID]) -> Bool {
        guard let i = index(chatID), chats[i].isGroup,
              let (title, members) = validateGroup(title, members) else { return false }
        guard !sending.contains(chatID) else { errorMessage = "дождись ответа агентов"; return false }
        chats[i].title = title
        chats[i].members = members
        chats[i].modelOptions = chats[i].choices(for: members)
        return save()
    }

    func modelCatalog(_ agent: AgentID) async throws -> ModelCatalog {
        let revision = generation
        let catalog = try await api.modelCatalog(agent)
        guard revision == generation, phase == .signedIn else { throw CancellationError() }
        return catalog
    }

    func setModelChoice(_ choice: AgentModelChoice?, agent: AgentID, chatID: String) -> Bool {
        guard phase == .signedIn, let i = index(chatID), chats[i].members.contains(agent) else { return false }
        let prior = chats[i].modelOptions
        var options = prior ?? [:]
        options[agent.rawValue] = choice
        chats[i].modelOptions = options.isEmpty ? nil : options
        if save() { return true }
        chats[i].modelOptions = prior
        return false
    }

    func updateDraft(chatID: String, text: String) {
        guard let i = index(chatID), chats[i].draft != text else { return }
        chats[i].draft = text
        save()
    }

    private func targets(text: String, replyTo: String?, selected: [AgentID], room: Chat) throws -> [AgentID] {
        if let replyTo {
            guard let msg = room.messages.first(where: { $0.id == replyTo }),
                  let author = AgentID(rawValue: msg.author), room.members.contains(author) else {
                throw ClientError("автор выбранного сообщения отсутствует в чате")
            }
            return [author]
        }
        let pattern = #"(?<![\p{L}\p{N}_.+\-])@(chatgpt|gpt|perplexity|gemini|claude)(?![\p{L}\p{N}_])"#
        let regex = try NSRegularExpression(pattern: pattern, options: [.caseInsensitive])
        let mentions = regex.matches(in: text, range: NSRange(text.startIndex..., in: text)).compactMap { match -> AgentID? in
            guard let range = Range(match.range(at: 1), in: text) else { return nil }
            return AgentID(mention: String(text[range]))
        }
        let chosen = mentions.isEmpty ? selected : mentions
        guard !chosen.isEmpty, Set(chosen).isSubset(of: Set(room.members)) else {
            throw ClientError("выбери адресатов из участников чата")
        }
        return room.members.filter { chosen.contains($0) }
    }

    private func history(in room: Chat, replyTo: String?) throws -> [HistoryEntry] {
        let eligible = room.messages.filter { message in
            message.status == .sent && (message.author == "user" || room.members.contains { $0.rawValue == message.author })
        }
        let recent = eligible.filter { $0.id != replyTo }.suffix(38).reversed()
        let quoted = eligible.first { $0.id == replyTo }
        var entries: [String: HistoryEntry] = [:]
        var budget = 120_000
        for msg in (quoted.map { [$0] } ?? []) + Array(recent) {
            let entry = HistoryEntry(id: msg.id, author: msg.author, text: String(msg.text.unicodeScalars.prefix(16000)))
            let bytes = try JSONEncoder().encode(entry).count
            guard bytes <= budget else { break }
            entries[msg.id] = entry
            budget -= bytes
        }
        if let replyTo, entries[replyTo] == nil { throw ClientError("не удалось приложить цитату") }
        return eligible.compactMap { entries[$0.id] }
    }

    func send(chatID: String, text: String, recipients: [AgentID], replyTo: String?) async {
        guard let i = index(chatID), phase == .signedIn else { return }
        guard !sending.contains(chatID) else { errorMessage = "дождись ответа агентов"; return }
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.unicodeScalars.count <= 16000 else {
            errorMessage = "сообщение должно содержать от 1 до 16000 символов"
            return
        }
        do {
            let room = chats[i]
            let chosen = try targets(text: text, replyTo: replyTo, selected: recipients, room: room)
            let id = UUID().uuidString
            let allowDelegation = room.isGroup && room.members.count > 1 && replyTo == nil
            let turn = TurnRequest(chatID: chatID, messageID: id, text: text, members: room.members,
                                   recipients: chosen, replyTo: replyTo, target: "chat",
                                   allowDelegation: allowDelegation, history: try history(in: room, replyTo: replyTo),
                                   modelOptions: room.choices(for: allowDelegation ? room.members : chosen))
            let msg = ChatMessage(id: id, author: "user", text: text, date: Date(), status: .draft,
                                  replyTo: replyTo, recipients: chosen, failure: nil, pending: turn)
            chats[i].messages.append(msg)
            chats[i].draft = ""
            guard save() else {
                chats[i].messages.removeLast()
                chats[i].draft = room.draft
                return
            }
            await deliver(turn)
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func retry(chatID: String, messageID: String) async {
        guard let i = index(chatID),
              let message = chats[i].messages.first(where: { $0.id == messageID }),
              let turn = message.pending, message.status != .sent && message.status != .sending else { return }
        guard Set(turn.members) == Set(chats[i].members) else {
            errorMessage = "состав группы изменился. отправь новое сообщение"
            return
        }
        await deliver(turn)
    }

    private func deliver(_ turn: TurnRequest) async {
        guard phase == .signedIn, !sending.contains(turn.chatID), let idx = index(turn.chatID),
              let m = chats[idx].messages.firstIndex(where: { $0.id == turn.messageID }) else { return }
        guard Set(turn.recipients).isSubset(of: availableAgents) else {
            errorMessage = "проверь подключение агентов. сообщение осталось в чате"
            return
        }
        chats[idx].messages[m].status = .sending
        chats[idx].messages[m].failure = nil
        guard save() else { chats[idx].messages[m].status = .draft; return }
        sending.insert(turn.chatID)
        let revision = generation
        defer {
            if revision == generation {
                sending.remove(turn.chatID)
                save()
            }
        }
        do {
            let response = try await api.send(turn, csrf: csrf)
            guard revision == generation, let i = index(turn.chatID),
                  let j = chats[i].messages.firstIndex(where: { $0.id == turn.messageID }) else { return }
            let allowed = Set(turn.allowDelegation ? turn.members : turn.recipients)
            let authors = Set(response.map(\.author))
            let ids = Set(response.map(\.id))
            guard !response.isEmpty, authors.isSubset(of: allowed), Set(turn.recipients).isSubset(of: authors),
                  ids.count == response.count, authors.count == response.count,
                  response.allSatisfy({ !$0.id.isEmpty && !$0.text.isEmpty }),
                  ids.isDisjoint(with: Set(chats[i].messages.map(\.id))) else {
                throw ClientError("сервер вернул неполный ответ. статус отправки не подтверждён")
            }
            chats[i].messages[j].status = .sent
            chats[i].messages[j].pending = nil
            let replies = response.map {
                ChatMessage(id: $0.id, author: $0.author.rawValue, text: $0.text, date: Date(), status: .sent,
                            replyTo: $0.replyTo ?? turn.messageID, recipients: [], failure: nil, pending: nil)
            }
            chats[i].messages.append(contentsOf: replies)
        } catch {
            guard revision == generation, let i = index(turn.chatID),
                  let j = chats[i].messages.firstIndex(where: { $0.id == turn.messageID }) else { return }
            let failure = error as? APIError
            let rejected = failure?.isRejected == true
            chats[i].messages[j].status = rejected ? .failed : .unconfirmed
            chats[i].messages[j].failure = error.localizedDescription
            if failure?.unauthorized == true {
                save()
                reset(.signedOut)
                errorMessage = "войди в аккаунт для продолжения"
            }
        }
    }
}
