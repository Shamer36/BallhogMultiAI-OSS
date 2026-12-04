import Foundation

@main
struct ComputerOAuthCallbackChecks {
    static func main() {
        let state = String(repeating: "W", count: 43)
        let port: UInt16 = 51003
        let host = "127.0.0.1:\(port)"
        let redirect = URL(string: "http://" + host + ComputerCallback.path)!
        let target = ComputerCallback.path + "?code=abc&state=" + state
        func parse(_ path: String, hostHeader: String = "Host: " + host, method: String = "GET") -> ComputerCallback {
            let raw = "\(method) \(path) HTTP/1.1\r\n\(hostHeader)\r\n\r\n"
            return ComputerCallback.parse(Data(raw.utf8), port: port, expectedState: state)
        }
        precondition(parse(target) == .accepted("abc"))
        precondition(parse(target + "&iss=https%3A%2F%2Fwww.perplexity.ai%2Frest%2Fcomputer%2Fmcp") == .accepted("abc"))
        precondition(parse(ComputerCallback.path + "?error=access_denied&state=" + state) == .denied)
        for attack in [
            target + "&state=" + state, target + "&code=abc", target + "&%69ss=https://wrong.example",
            target + "&iss=x&iss=y", target + "&error=bad", target + "#fragment",
            target.replacingOccurrences(of: "state=" + state, with: "state=invalid"),
            target.replacingOccurrences(of: "abc", with: "%0a"), "/other" + target,
            "http://127.0.0.1:51003" + target
        ] { precondition(parse(attack) == .invalid) }
        precondition(parse(target, hostHeader: "Host: 192.0.2.1:51003") == .invalid)
        precondition(parse(target, hostHeader: "Host: " + host + "\r\nHost: " + host) == .invalid)
        precondition(parse(target, hostHeader: "Host: " + host + "\r\nContent-Length: 1") == .invalid)
        precondition(parse(target, method: "POST") == .invalid)
        let truncated = Data("GET \(target) HTTP/1.1\r\n".utf8)
        precondition(ComputerCallback.parse(truncated, port: port, expectedState: state) == .invalid)
        precondition(ComputerCallback.parse(Data(repeating: 65, count: 20000), port: port, expectedState: state) == .invalid)

        var provider = URLComponents(string: ComputerCallback.issuer + "/authorize")!
        provider.queryItems = [
            .init(name: "state", value: state), .init(name: "redirect_uri", value: redirect.absoluteString),
            .init(name: "response_type", value: "code"), .init(name: "code_challenge_method", value: "S256"),
            .init(name: "code_challenge", value: String(repeating: "a", count: 43)),
            .init(name: "scope", value: "asi:query"), .init(name: "resource", value: ComputerCallback.issuer)
        ]
        let valid = ComputerAuthorization(authorizationURL: provider.url!.absoluteString, state: state)
        precondition(valid.browserURL(redirect: redirect) == provider.url)
        let otherPort = URL(string: "http://127.0.0.1:51004" + ComputerCallback.path)!
        precondition(valid.browserURL(redirect: otherPort) == nil)
        provider.host = "not-perplexity.example"
        precondition(ComputerAuthorization(authorizationURL: provider.url!.absoluteString, state: state).browserURL(redirect: redirect) == nil)
        print("verified exact loopback callback, state, host, issuer, consent endpoint and PKCE parameters")
    }
}
