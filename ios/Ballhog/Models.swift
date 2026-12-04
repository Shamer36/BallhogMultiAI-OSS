import Foundation

enum AgentID: String, Codable, CaseIterable, Identifiable {
    case gpt, perplexity, gemini, claude
    var id: String { rawValue }
    var title: String { self == .gpt ? "chatgpt" : rawValue }
    var handle: String { "@" + title }

    init?(mention: String) {
        self.init(rawValue: mention.lowercased() == "chatgpt" ? "gpt" : mention.lowercased())
    }
}

enum SessionPhase { case loading, signedOut, signedIn, unavailable }
enum MessageState: String, Codable { case draft, sending, sent, failed, unconfirmed }

struct AccountUser: Codable {
    let id: String
    let email: String
}

struct AccountSession: Decodable {
    let mode: String
    let authenticated: Bool
    let user: AccountUser?
    let csrfToken: String?
    let storageKey: String?
    enum CodingKeys: String, CodingKey {
        case mode, authenticated, user
        case csrfToken = "csrf_token", storageKey = "storage_key"
    }
}

struct HistoryEntry: Codable {
    let id: String
    let author: String
    let text: String
}

struct TurnRequest: Codable {
    let chatID: String
    let messageID: String
    let text: String
    let members: [AgentID]
    let recipients: [AgentID]
    let replyTo: String?
    let target: String
    let allowDelegation: Bool
    let history: [HistoryEntry]
    enum CodingKeys: String, CodingKey {
        case chatID = "chat_id", messageID = "message_id", replyTo = "reply_to"
        case allowDelegation = "allow_delegation", members, recipients, text, history, target
    }
}

struct AgentReply: Decodable {
    let id: String
    let author: AgentID
    let text: String
    let replyTo: String?
    enum CodingKeys: String, CodingKey { case id, author, text, replyTo = "reply_to" }
}

struct ChatMessage: Codable, Identifiable {
    let id: String
    let author: String
    var authorLabel: String { author == "user" ? "ты" : (AgentID(rawValue: author)?.title ?? author) }
    let text: String
    let date: Date
    var status: MessageState
    let replyTo: String?
    let recipients: [AgentID]
    var failure: String?
    // Keep the exact server payload through a retry, including its original history.
    var pending: TurnRequest?
}

struct Chat: Codable, Identifiable {
    let id: String
    var title: String
    var members: [AgentID]
    let isGroup: Bool
    var messages: [ChatMessage] = []
    var draft = ""
}
