import SwiftUI

struct ModelOptionsSheet: View {
    @EnvironmentObject private var store: MessengerStore
    @Environment(\.dismiss) private var dismiss
    let roomID: String

    var body: some View {
        NavigationStack {
            if let room = store.chats.first(where: { $0.id == roomID }) {
                if room.members.count == 1, let agent = room.members.first {
                    ModelChoiceEditor(roomID: roomID, agent: agent, saved: room.modelOptions?[agent.rawValue])
                } else {
                    List {
                        Section("участники чата") {
                            ForEach(room.members) { agent in
                                NavigationLink {
                                    ModelChoiceEditor(roomID: roomID, agent: agent, saved: room.modelOptions?[agent.rawValue])
                                } label: {
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text(agent.handle)
                                        if let option = room.modelOptions?[agent.rawValue] {
                                            Text(option.model + (option.speed == "fast" ? " · fast" : " · обычная"))
                                                .font(.caption).foregroundStyle(.secondary)
                                        } else {
                                            Text("по умолчанию").font(.caption).foregroundStyle(.secondary)
                                        }
                                    }
                                }
                            }
                        }
                    }
                    .navigationTitle("модели и скорость").navigationBarTitleDisplayMode(.inline)
                    .toolbar {
                        ToolbarItem(placement: .confirmationAction) { Button("готово") { dismiss() } }
                    }
                }
            }
        }
    }
}

private struct ModelChoiceEditor: View {
    @EnvironmentObject private var store: MessengerStore
    @Environment(\.dismiss) private var dismiss
    let roomID: String
    let agent: AgentID
    @State private var model: String
    @State private var speed: String
    @State private var catalog: ModelCatalog?
    @State private var error = ""
    @State private var version = 0

    init(roomID: String, agent: AgentID, saved: AgentModelChoice?) {
        self.roomID = roomID
        self.agent = agent
        _model = State(initialValue: saved?.model ?? "")
        _speed = State(initialValue: saved?.speed ?? "standard")
    }

    private var resolvedModel: ModelCatalog.Option? {
        let id = model.isEmpty ? catalog?.default_model : model
        return catalog?.models.first { $0.id == id }
    }

    private var valid: Bool {
        if model.isEmpty && speed == "standard" { return true }
        return resolvedModel?.speeds.contains(speed) == true
    }

    var body: some View {
        Form {
            Section("модель") {
                Picker("модель", selection: Binding(get: { model }, set: { id in
                    model = id
                    speed = "standard"
                })) {
                    Text("по умолчанию").tag("")
                    if !model.isEmpty, catalog?.models.contains(where: { $0.id == model }) != true {
                        Text(model + " · сохранено").tag(model)
                    }
                    ForEach(catalog?.models ?? []) { option in
                        Text(option.label).tag(option.id)
                    }
                }
                if let catalog {
                    if model.isEmpty, let id = catalog.default_model {
                        Text("по умолчанию: " + id).font(.footnote).foregroundStyle(.secondary)
                    }
                    if !model.isEmpty && resolvedModel == nil {
                        Text("сохранённая модель сейчас недоступна. выбери другую или сбрось настройку.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                } else if error.isEmpty {
                    ProgressView("загружаем доступные модели")
                }
                if !error.isEmpty {
                    Text(error).font(.footnote)
                    Button("загрузить снова") { version += 1 }
                }
            }
            Section {
                HStack {
                    Text("скорость")
                    Spacer()
                    Text(speed == "fast" ? "fast" : "обычная").foregroundStyle(.secondary)
                }
                if resolvedModel?.speeds.contains("fast") == true || speed == "fast" {
                    Toggle("ускоренный режим fast", isOn: Binding(get: { speed == "fast" }, set: { on in
                        if on {
                            guard let choice = resolvedModel, choice.speeds.contains("fast") else { return }
                            model = choice.id
                        }
                        speed = on ? "fast" : "standard"
                    }))
                    Text("fast может стоить дороже или быстрее расходовать лимит тарифа.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
            } header: {
                Text("режим ответа")
            }
            if !model.isEmpty {
                Button("использовать настройки по умолчанию") { model = ""; speed = "standard" }
            }
        }
        .navigationTitle(agent.handle).navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .confirmationAction) {
                Button("сохранить") {
                    let choice = model.isEmpty ? nil : AgentModelChoice(model: model, speed: speed)
                    if store.setModelChoice(choice, agent: agent, chatID: roomID) { dismiss() }
                }.disabled(!valid)
            }
        }
        .task(id: version) {
            do {
                error = ""
                catalog = try await store.modelCatalog(agent)
            } catch {
                if !Task.isCancelled {
                    self.error = "список моделей недоступен. проверь подключение агента."
                    catalog = nil
                }
            }
        }
    }
}
