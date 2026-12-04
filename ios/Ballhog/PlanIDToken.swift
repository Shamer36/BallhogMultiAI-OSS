import Foundation
import Security

enum PlanIDToken {
    private struct Header: Decodable {
        let alg: String
        let kid: String
        let crit: [String]?
    }
    private struct KeySet: Decodable {
        struct Key: Decodable {
            let kid: String?
            let kty: String
            let alg: String?
            let use: String?
            let n: String?
            let e: String?
        }
        let keys: [Key]
    }
    private struct Audience: Decodable {
        let values: [String]
        init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            if let single = try? c.decode(String.self) { values = [single] }
            else { values = try c.decode([String].self) }
        }
    }
    private struct Claims: Decodable {
        let iss: String
        let aud: Audience
        let azp: String?
        let sub: String
        let nonce: String
        let exp: Double
        let iat: Double
        let nbf: Double?
        let email: String?
    }

    /// The caller loads JWKS only from OpenAI's pinned HTTPS endpoint.
    static func verify(_ jwt: String, keys: Data, clientID: String, nonce: String,
                       now: Date = Date()) throws -> (subject: String, email: String?) {
        guard jwt.utf8.count <= 64_000 else { throw PlanError.invalid }
        let parts = jwt.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 3 else { throw PlanError.invalid }
        let decoder = JSONDecoder()
        let header = try decoder.decode(Header.self, from: base64(String(parts[0])))
        guard header.alg == "RS256", !header.kid.isEmpty, header.crit?.isEmpty != false else {
            throw PlanError.invalid
        }
        let keys = try decoder.decode(KeySet.self, from: keys).keys.filter {
            $0.kid == header.kid && $0.kty == "RSA" && ($0.alg == nil || $0.alg == "RS256")
                && ($0.use == nil || $0.use == "sig")
        }
        guard keys.count == 1, let nText = keys[0].n, let eText = keys[0].e else { throw PlanError.invalid }
        let n = try base64(nText), e = try base64(eText)
        guard (256...1024).contains(n.count), (1...8).contains(e.count),
              n.first != 0, e.first != 0 else { throw PlanError.invalid }
        let publicDER = der(0x30, integer(n) + integer(e))
        let attributes: [String: Any] = [kSecAttrKeyType as String: kSecAttrKeyTypeRSA,
                                          kSecAttrKeyClass as String: kSecAttrKeyClassPublic]
        guard let key = SecKeyCreateWithData(publicDER as CFData, attributes as CFDictionary, nil),
              SecKeyIsAlgorithmSupported(key, .verify, .rsaSignatureMessagePKCS1v15SHA256),
              SecKeyVerifySignature(key, .rsaSignatureMessagePKCS1v15SHA256,
                                    Data((parts[0] + "." + parts[1]).utf8) as CFData,
                                    try base64(String(parts[2])) as CFData, nil) else { throw PlanError.invalid }
        let c = try decoder.decode(Claims.self, from: base64(String(parts[1])))
        let timestamp = now.timeIntervalSince1970
        guard c.iss == PlanAuthorizationAttempt.issuer, c.aud.values.contains(clientID),
              c.azp == nil || c.azp == clientID, c.aud.values.count == 1 || c.azp == clientID,
              c.nonce == nonce, !c.sub.isEmpty, c.sub.utf8.count <= 255,
              c.exp > timestamp, c.iat <= timestamp + 60,
              (c.nbf ?? 0) <= timestamp + 60 else { throw PlanError.invalid }
        return (c.sub, c.email)
    }

    private static func base64(_ string: String) throws -> Data {
        guard !string.isEmpty, string.utf8.allSatisfy({
            (65...90).contains($0) || (97...122).contains($0) || (48...57).contains($0) || $0 == 45 || $0 == 95
        }) else { throw PlanError.invalid }
        var regular = string.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        regular += String(repeating: "=", count: (4 - regular.count % 4) % 4)
        guard let data = Data(base64Encoded: regular) else { throw PlanError.invalid }
        return data
    }

    // Security imports a PKCS#1 RSA public key (a sequence of two unsigned integers).
    private static func integer(_ bytes: Data) -> Data {
        let positive = (bytes.first ?? 0) >= 128 ? Data([0]) + bytes : bytes
        return der(0x02, positive)
    }
    private static func der(_ tag: UInt8, _ content: Data) -> Data {
        var result = Data([tag])
        if content.count < 128 { result.append(UInt8(content.count)) }
        else {
            var n = content.count
            var length: [UInt8] = []
            while n != 0 { length.insert(UInt8(n & 255), at: 0); n >>= 8 }
            result.append(0x80 | UInt8(length.count))
            result.append(contentsOf: length)
        }
        return result + content
    }
}
