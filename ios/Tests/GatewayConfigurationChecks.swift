import Foundation

@main
struct GatewayConfigurationChecks {
    static func main() {
        let origin = GatewayConfiguration.parseOrigin("https://CHAT.example.org:443/")!
        precondition(origin.absoluteString == "https://chat.example.org")
        let custom = GatewayConfiguration.parseOrigin("https://chat.example.org:8443")!
        for invalid in ["http://chat.example.org", "https://chat.example.org/api", "https://chat.example.org?q=1", "https://user@chat.example.org"] {
            precondition(GatewayConfiguration.parseOrigin(invalid) == nil)
        }
        let invitation = URLComponents(string: "https://chat.example.org:443/#invite=example")!
        precondition(GatewayConfiguration.matchesOrigin(invitation, origin: origin))
        precondition(!GatewayConfiguration.matchesOrigin(invitation, origin: custom))
        let otherHost = URLComponents(string: "https://other.example.org/")!
        precondition(!GatewayConfiguration.matchesOrigin(otherHost, origin: origin))
    }
}
