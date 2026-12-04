import Foundation

enum GatewayConfiguration {
    static let origin: URL = {
        guard let setting = Bundle.main.object(forInfoDictionaryKey: "BallhogGatewayOrigin") as? String,
              let origin = parseOrigin(setting)
        else { preconditionFailure("Set MESSENGER_ORIGIN to an HTTPS origin in Xcode.") }
        return origin
    }()

    static func parseOrigin(_ setting: String) -> URL? {
        guard var url = URLComponents(string: setting),
              url.scheme?.lowercased() == "https", let host = url.host, !host.isEmpty,
              url.port.map({ (1...65535).contains($0) }) ?? true,
              url.user == nil, url.password == nil, url.query == nil, url.fragment == nil,
              url.percentEncodedPath.isEmpty || url.percentEncodedPath == "/"
        else { return nil }
        url.scheme = "https"
        url.host = host.lowercased()
        url.percentEncodedPath = ""
        if url.port == 443 { url.port = nil }
        return url.url
    }

    static func matchesOrigin(_ url: URLComponents, origin: URL = GatewayConfiguration.origin) -> Bool {
        url.scheme?.lowercased() == "https" && url.host?.lowercased() == origin.host?.lowercased()
            && (url.port ?? 443) == (origin.port ?? 443) && url.user == nil && url.password == nil
    }
}
