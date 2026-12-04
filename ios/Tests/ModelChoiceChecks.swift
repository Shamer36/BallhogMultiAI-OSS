import Foundation

@main
struct ModelChoiceChecks {
    static func main() throws {
        let oldJSON = #"{"id":"chat","title":"группа","members":["gpt","claude"],"isGroup":true,"messages":[],"draft":"draft"}"#
        var room = try JSONDecoder().decode(Chat.self, from: Data(oldJSON.utf8))
        precondition(room.modelOptions == nil)
        let fast = AgentModelChoice(model: "first", speed: "fast")
        room.modelOptions = ["gpt": fast, "claude": AgentModelChoice(model:"other", speed:"standard")]
        let turn = TurnRequest(chatID:"chat",messageID:"message",text:"hello",members:room.members,recipients:[.gpt],
                               replyTo:"parent",target:"chat",allowDelegation:false,history:[],
                               modelOptions:room.choices(for:[.gpt]))
        room.modelOptions = ["gpt": AgentModelChoice(model:"new", speed:"standard")]
        let encoded = try JSONEncoder().encode(turn)
        let payload = try JSONSerialization.jsonObject(with: encoded) as! [String:Any]
        let options = payload["model_options"] as! [String:[String:String]]
        precondition(options == ["gpt":["model":"first","speed":"fast"]])
        let retry = try JSONDecoder().decode(TurnRequest.self, from: encoded)
        precondition(retry.modelOptions == ["gpt":fast])
        var legacy = payload
        legacy.removeValue(forKey: "model_options")
        let old = try JSONDecoder().decode(TurnRequest.self, from: JSONSerialization.data(withJSONObject: legacy))
        let untouched = try JSONSerialization.jsonObject(with: JSONEncoder().encode(old)) as! [String:Any]
        precondition(untouched["model_options"] == nil)
        precondition(room.choices(for:[.claude]) == nil)
        print("verified account archive compatibility, provider model/speed snapshots, exclusive replies and exact retries")
    }
}
