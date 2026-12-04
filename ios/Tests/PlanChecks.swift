import Foundation

// Generated offline for this test with a throwaway RSA key. No account credentials.
@main
struct PlanChecks {
    static func main() throws {
        let keys = Data(#"{"keys":[{"kty":"RSA","alg":"RS256","kid":"fixture","use":"sig","n":"0uI2-4OEtv0n9kM3eeFyUqb2z3jNDcyvZjANAGmskUv11-MrBoBnLa9AJzJL_QoQ5bGOO1pN_4-PBu0Znd7Gv-JnjyY7ZJCY4gmTfOTnlrEBHcN74KNBgWGrASpBjP64Cb3DN5WkHA5Raiwm2Wt021pcND3MCoW3WPKyEJtoyUfS4jIgSNaENN-rLXIUDyJRkoANCy9zBl3_1YcBVlC4CCPgiEUxpEFAdfnFHNb5jFWnBFUV23-SWuFoGnu2prDFLR-vN7U_MiXu9MJXqPgHFFIH6x7WhzR4_afLaYQrke--Y9j9qlAGJt1edKEvuXBrAgEAlkBWrRLaqsqL3wpQkw","e":"AQAB"}]}"#.utf8)
        let token = "eyJhbGciOiJSUzI1NiIsImtpZCI6ImZpeHR1cmUifQ.eyJhdWQiOiJ0ZXN0LWNsaWVudCIsImV4cCI6MTgwMDAwMzYwMCwiaWF0IjoxODAwMDAwMDAwLCJpc3MiOiJodHRwczovL2F1dGgub3BlbmFpLmNvbSIsIm5vbmNlIjoiZml4dHVyZS1ub25jZSIsInN1YiI6InRlc3QtdXNlciJ9.0g4Cotf8jZMikgvFkDIdkcw9j37nau-PAk0m4iVZGa47YhOUX-l8HkXI92TMwqy0KVHa_8lWczVvk5kGXC4M3AU8QssZSezJPsgHol1vItiUA2Z58WMvM8Y3v07pjwgvCy74kAe94nr-54Vt0HWF8_kjQc63CdjBXptIy8KHb5dMPnO7vim6-T_AO-E9StycFJ1rlM_mFhXuelkeyENyE5evSihfKNBeTQM4D93pLmilNv0QlbBJh-j2u_uOx7fP2SJWxCshz-hjfV10VGy42UgXN10wuz311NBDKTOnusVCGrUPARnLj2JnvQ-jHKSj2zizuMVkymv8ppWDL25loA"
        let now = Date(timeIntervalSince1970: 1_800_000_100)
        let claims = try PlanIDToken.verify(token, keys: keys, clientID: "test-client", nonce: "fixture-nonce", now: now)
        precondition(claims.subject == "test-user")
        let wrongAudience = try? PlanIDToken.verify(token, keys: keys, clientID: "wrong", nonce: "fixture-nonce", now: now)
        precondition(wrongAudience == nil)
        let wrongNonce = try? PlanIDToken.verify(token, keys: keys, clientID: "test-client", nonce: "wrong", now: now)
        precondition(wrongNonce == nil)
        let expired = try? PlanIDToken.verify(token, keys: keys, clientID: "test-client", nonce: "fixture-nonce",
                                               now: now.addingTimeInterval(4000))
        precondition(expired == nil)
        let forged = token.split(separator: ".").dropLast().joined(separator: ".") + "." + String(repeating: "A", count: 342)
        let wrongSignature = try? PlanIDToken.verify(forged, keys: keys, clientID: "test-client", nonce: "fixture-nonce", now: now)
        precondition(wrongSignature == nil)

        let state = String(repeating: "s", count: 43)
        func parse(_ query: String, path: String = "/auth/callback", saved: String? = nil, host: String = "127.0.0.1:56000") -> PlanCallback {
            let req = "GET " + path + "?state=" + state + "&" + query + " HTTP/1.1\r\nHost: " + host + "\r\n\r\n"
            return PlanAuthorizationAttempt.parse(Data(req.utf8), port: 56000, state: state, savedClient: saved)
        }
        precondition(parse("code=abc&client_id=oaiapp_1") == .accepted("abc","oaiapp_1"))
        precondition(parse("code=abc", saved: "oaiapp_saved") == .accepted("abc","oaiapp_saved"))
        precondition(parse("code=abc") == .invalid)
        precondition(parse("code=abc&client_id=dynamic_agent_client") == .invalid)
        precondition(parse("code=abc&client_id=oaiapp_2", saved:"oaiapp_1") == .invalid)
        precondition(parse("code=abc&client_id=oaiapp_1&client_id=oaiapp_1") == .invalid)
        precondition(parse("code=abc&client_id=oaiapp_1&iss=https://wrong.example") == .invalid)
        precondition(parse("code=abc&client_id=oaiapp_1", host:"localhost:56000") == .invalid)
        precondition(parse("code=abc&client_id=oaiapp_1", path:"/callback") == .invalid)
        precondition(parse("error=access_denied") == .denied)
        print("verified SIWC local callback, issued client ID checks, signed ID-token validation, expiry, nonce and audience")
    }
}
