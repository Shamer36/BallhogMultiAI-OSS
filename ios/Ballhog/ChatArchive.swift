import Foundation
import CryptoKit

struct ClientError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

struct ChatArchive {
    private let file: URL
    private let key: SymmetricKey
    private let accountID: Data

    init(user: AccountUser, storageKey: String) throws {
        guard let raw = Data(base64Encoded: storageKey), raw.count == 32, !user.id.isEmpty else {
            throw ClientError("сервер не подтвердил ключ хранения")
        }
        key = SymmetricKey(data: raw)
        accountID = Data(user.id.utf8)
        let fm = FileManager.default
        var root = try fm.url(for: .applicationSupportDirectory, in: .userDomainMask,
                              appropriateFor: nil, create: true).appendingPathComponent("private-chats", isDirectory: true)
        try fm.createDirectory(at: root, withIntermediateDirectories: true,
                               attributes: [.protectionKey: FileProtectionType.complete])
        var policy = URLResourceValues()
        policy.isExcludedFromBackup = true
        try root.setResourceValues(policy)
        let digest = SHA256.hash(data: accountID).map { String(format: "%02x", $0) }.joined()
        file = root.appendingPathComponent(digest + ".bin")
    }

    func read() throws -> [Chat] {
        let data: Data
        do {
            data = try Data(contentsOf: file)
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            return []
        }
        let box = try AES.GCM.SealedBox(combined: data)
        let plain = try AES.GCM.open(box, using: key, authenticating: accountID)
        return try JSONDecoder().decode([Chat].self, from: plain)
    }

    func write(_ chats: [Chat]) throws {
        let plain = try JSONEncoder().encode(chats)
        guard let data = try AES.GCM.seal(plain, using: key, authenticating: accountID).combined else {
            throw ClientError("не удалось зашифровать черновик")
        }
        try data.write(to: file, options: [.atomic, .completeFileProtection])
    }
}
