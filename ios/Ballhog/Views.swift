import SwiftUI

enum Palette {
    static let forest = Color(red: 0.13, green: 0.38, blue: 0.27)
    static let darkForest = Color(red: 0.09, green: 0.22, blue: 0.17)
    static let lime = Color(red: 0.84, green: 0.97, blue: 0.55)
}

struct BrandMark: View {
    var body: some View {
        Label {
            Text("связь").font(.title2.bold())
        } icon: {
            Image(systemName: "link")
                .font(.headline.weight(.bold))
                .foregroundStyle(Palette.darkForest)
                .frame(width: 34, height: 34)
                .background(Palette.lime, in: RoundedRectangle(cornerRadius: 10))
        }
        .labelStyle(.titleAndIcon)
    }
}

private struct Invitation {
    let token: String
    let email: String

    init?(_ value: String) {
        let input = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if let url = URLComponents(string: input), url.scheme != nil {
            guard GatewayConfiguration.matchesOrigin(url), let fragment = url.percentEncodedFragment,
                  let fields = URLComponents(string: "?" + fragment)?.queryItems,
                  let token = fields.first(where: { $0.name == "invite" })?.value,
                  Self.valid(token) else { return nil }
            self.token = token
            email = fields.first(where: { $0.name == "email" })?.value ?? ""
        } else {
            guard Self.valid(input) else { return nil }
            token = input
            email = ""
        }
    }

    private static func valid(_ value: String) -> Bool {
        value.range(of: "^[a-zA-Z0-9_-]{43}$", options: .regularExpression) != nil
    }
}

struct AccessScreen: View {
    @EnvironmentObject private var store: MessengerStore
    @State private var registration = false
    @State private var email = ""
    @State private var password = ""
    @State private var invitationText = ""
    @State private var hint = ""
    @State private var submitting = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    BrandMark()
                    Text(registration ? "регистрация" : "вход")
                        .font(.largeTitle.bold())
                    Picker("режим входа", selection: $registration) {
                        Text("вход").tag(false)
                        Text("по приглашению").tag(true)
                    }
                    .pickerStyle(.segmented)
                    if registration {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("ссылка или код приглашения").font(.subheadline.weight(.medium))
                            SecureField("вставь приглашение", text: $invitationText)
                                .textFieldStyle(.roundedBorder)
                                .textContentType(.oneTimeCode)
                                .onChange(of: invitationText) { _, value in
                                    if let invite = Invitation(value), !invite.email.isEmpty {
                                        email = invite.email
                                    }
                                }
                        }
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("почта").font(.subheadline.weight(.medium))
                        TextField("адрес почты", text: $email)
                            .keyboardType(.emailAddress).textContentType(.username)
                            .textInputAutocapitalization(.never).autocorrectionDisabled()
                            .textFieldStyle(.roundedBorder)
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("пароль").font(.subheadline.weight(.medium))
                        SecureField(registration ? "от 16 символов" : "пароль", text: $password)
                            .textContentType(registration ? .newPassword : .password)
                            .textFieldStyle(.roundedBorder)
                            .onSubmit { submit() }
                    }
                    if !hint.isEmpty {
                        Text(hint).font(.footnote).foregroundStyle(.secondary)
                    }
                    Button(action: submit) {
                        HStack {
                            if submitting { ProgressView().tint(.white) }
                            Text(registration ? "создать аккаунт" : "войти")
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(submitting || email.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || password.isEmpty)
                }
                .padding(24)
                .frame(maxWidth: 475)
                .frame(maxWidth: .infinity)
            }
            .scrollDismissesKeyboard(.interactively)
            .onChange(of: registration) { _, _ in hint = "" }
        }
    }

    private func submit() {
        guard !submitting else { return }
        let address = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !address.isEmpty, !password.isEmpty else { return }
        let invite = Invitation(invitationText)
        if registration {
            guard let invite else {
                hint = "вставь полную ссылку или код приглашения."
                return
            }
            guard invite.email.isEmpty || address.caseInsensitiveCompare(invite.email) == .orderedSame else {
                hint = "укажи почту, для которой выдано приглашение."
                return
            }
            guard (16...256).contains(password.count) else {
                hint = "для пароля нужно от 16 до 256 символов."
                return
            }
        }
        hint = ""
        submitting = true
        Task {
            if registration, let invite {
                await store.register(email: address, password: password, invite: invite.token)
            } else {
                await store.login(email: address, password: password)
            }
            submitting = false
        }
    }
}

private struct AgentAvatar: View {
    let agent: AgentID?
    var size: CGFloat = 40

    private var symbol: String {
        switch agent {
        case .gpt: return "circle.hexagongrid"
        case .perplexity: return "network"
        case .gemini: return "sparkle"
        case .claude: return "sun.max"
        case nil: return "person.2"
        }
    }

    private var tint: Color {
        switch agent {
        case .gpt: return Palette.forest
        case .perplexity: return .teal
        case .gemini: return .indigo
        case .claude: return .orange
        case nil: return Palette.forest
        }
    }

    var body: some View {
        Image(systemName: symbol)
            .font(.system(size: size * 0.5, weight: .semibold))
            .foregroundStyle(tint)
            .frame(width: size, height: size)
            .background(tint.opacity(0.13), in: RoundedRectangle(cornerRadius: size * 0.3))
            .accessibilityHidden(true)
    }
}

private enum HomeSheet: String, Identifiable {
    case create, account
    var id: String { rawValue }
}

struct MessengerHome: View {
    @EnvironmentObject private var store: MessengerStore
    @State private var path: [String] = []
    @State private var sheet: HomeSheet?
    @State private var query = ""

    var body: some View {
        NavigationStack(path: $path) {
            List {
                let groups = store.chats.filter { $0.isGroup && matches($0.title) }
                if !groups.isEmpty {
                    Section("группы") {
                        ForEach(groups) { chat in
                            NavigationLink(value: chat.id) {
                                HStack(spacing: 12) {
                                    AgentAvatar(agent: nil)
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text(chat.title).font(.headline)
                                        Text(chat.members.map(\.title).joined(separator: " · "))
                                            .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                    }
                                }
                            }
                        }
                    }
                }
                Section("личные сообщения") {
                    ForEach(AgentID.allCases.filter { matches($0.title) }) { agent in
                        Button {
                            path.append(store.directChat(agent))
                        } label: {
                            HStack(spacing: 12) {
                                AgentAvatar(agent: agent)
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(agent.title).font(.headline).foregroundStyle(.primary)
                                    Text(store.availableAgents.contains(agent) ? "подключён" : "не подключён")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Image(systemName: "chevron.right").font(.caption).foregroundStyle(.secondary)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .navigationTitle("чаты")
            .searchable(text: $query, prompt: "название чата или агента")
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button { sheet = .account } label: { Label("аккаунт", systemImage: "person.crop.circle") }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button { sheet = .create } label: { Label("новая группа", systemImage: "plus") }
                }
            }
            .navigationDestination(for: String.self) { id in
                Conversation(roomID: id)
            }
            .sheet(item: $sheet) { item in
                Group {
                    switch item {
                    case .create:
                        RoomEditor(title: "", selection: Set(AgentID.allCases), editing: false) { title, members in
                            guard let id = store.createGroup(title: title, members: members) else { return false }
                            path.append(id)
                            return true
                        }
                    case .account:
                        AccountSheet()
                    }
                }
                .modifier(ShieldPresentedSheet())
            }
        }
    }

    private func matches(_ text: String) -> Bool {
        query.isEmpty || text.localizedCaseInsensitiveContains(query)
    }
}

private struct AccountSheet: View {
    @EnvironmentObject private var store: MessengerStore
    @Environment(\.dismiss) private var dismiss
    @State private var signingOut = false
    @StateObject private var computer = ComputerConsent()

    var body: some View {
        NavigationStack {
            List {
                Section("аккаунт") {
                    Text(store.user?.email ?? "").textSelection(.enabled)
                }
                Section("подключения") {
                    ForEach(AgentID.allCases) { agent in
                        LabeledContent(agent.title, value: store.availableAgents.contains(agent) ? "подключён" : "не подключён")
                    }
                    Button("обновить") { Task { await store.refreshAgents() } }
                }
                if store.canLinkPlan {
                    PlanAccountSection(computer: computer)
                }
                if store.canLinkPerplexity {
                    Section {
                        Button(store.linkedPerplexity ? "переподключить perplexity computer" : "подключить perplexity computer") {
                            computer.start(store)
                        }
                        .disabled(computer.busy)
                        if !computer.showingPlan && computer.busy && computer.browser == nil {
                            Button("отменить подключение", role: .cancel) { computer.cancel() }
                        }
                        if !computer.showingPlan && !computer.message.isEmpty {
                            Text(computer.message).font(.footnote).foregroundStyle(.secondary)
                        }
                    } header: {
                        Text("личный аккаунт perplexity")
                    } footer: {
                        Text("при переходе на личный perplexity computer запросы расходуют кредиты этого аккаунта.")
                    }
                }
                Section {
                    Button("выйти из аккаунта", role: .destructive) {
                        computer.cancel()
                        signingOut = true
                        Task {
                            await store.logout()
                            signingOut = false
                        }
                    }
                    .disabled(signingOut)
                } footer: {
                    Text("чаты и черновики хранятся на этом устройстве. открыть их можно после входа в свой аккаунт.")
                }
            }
            .sheet(item: $computer.browser, onDismiss: { computer.browserClosed() }) { page in
                ComputerConsentBrowser(url: page.url, onClose: { computer.browserClosed() })
                    .ignoresSafeArea()
            }
            .alert("подключён твой тариф chatgpt", isPresented: $computer.welcome) {
                Button("понятно") {}
            } message: {
                Text("запросы к chatgpt на твоём vps используют доступный лимит тарифа или кредиты. расход и доступ можно проверить в настройках chatgpt.")
            }
            .onChange(of: store.user?.id) { _, _ in computer.cancel() }
            .navigationTitle("аккаунт")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) { Button("закрыть") { dismiss() } }
            }
        }
    }
}

private struct PlanAccountSection: View {
    @EnvironmentObject private var store: MessengerStore
    @ObservedObject var computer: ComputerConsent

    var body: some View {
        Section {
            ForEach(store.planProfiles) { profile in
                Button {
                    Task { await store.selectPlan(profile.id) }
                } label: {
                    HStack {
                        VStack(alignment: .leading) {
                            Text(profile.label)
                            if profile.active { Text("используется").font(.caption).foregroundStyle(.secondary) }
                        }
                        Spacer()
                        if profile.active { Image(systemName: "checkmark") }
                    }
                }
                .disabled(computer.busy || profile.active)
            }
            Button("Continue with ChatGPT") {
                computer.start(store, provider: .chatgpt(store.planProfiles.first { $0.active }?.id))
            }
            .disabled(computer.busy)
            if !store.planProfiles.isEmpty {
                Button("подключить другой аккаунт") { computer.start(store, provider: .chatgpt(nil)) }
                    .disabled(computer.busy)
            }
            if computer.showingPlan, let identity = computer.planAccount {
                Text("аккаунт: " + identity)
                Text("передать подключение на твой vps " + GatewayConfiguration.origin.absoluteString + "? сервер получит доступ к тарифу и сможет продлевать его без телефона.")
                    .font(.subheadline)
                Button("разрешить передачу на этот сервер") { computer.transfer() }
                    .disabled(computer.transferring)
            }
            if computer.showingPlan && computer.busy && !computer.transferring && computer.browser == nil {
                Button("отменить подключение", role: .cancel) { computer.cancel() }
            }
            if computer.showingPlan && !computer.message.isEmpty {
                Text(computer.message).font(.footnote).foregroundStyle(.secondary)
            }
            Link("расход и доступ в chatgpt", destination: URL(string: "https://chatgpt.com/settings/usage")!)
        } header: {
            Text("личный тариф chatgpt")
        } footer: {
            Text("вход проходит на этом iphone. после твоего подтверждения запросы с твоего vps расходуют лимит тарифа или доступные кредиты. личные переписки из chatgpt не импортируются.")
        }
    }
}

private struct RoomEditor: View {
    @Environment(\.dismiss) private var dismiss
    @State private var title: String
    @State private var selection: Set<AgentID>
    let editing: Bool
    let save: (String, [AgentID]) -> Bool

    init(title: String, selection: Set<AgentID>, editing: Bool, save: @escaping (String, [AgentID]) -> Bool) {
        _title = State(initialValue: title)
        _selection = State(initialValue: selection)
        self.editing = editing
        self.save = save
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("название") {
                    TextField("название группы", text: $title)
                        .onChange(of: title) { _, newValue in
                            if newValue.count > 60 { title = String(newValue.prefix(60)) }
                        }
                }
                Section("участники") {
                    ForEach(AgentID.allCases) { agent in
                        AgentToggle(agent: agent, selection: $selection)
                    }
                }
            }
            .navigationTitle(editing ? "настройки группы" : "новая группа")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("отмена") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(editing ? "сохранить" : "создать") {
                        if save(trimmedTitle, AgentID.allCases.filter { selection.contains($0) }) { dismiss() }
                    }
                    .disabled(selection.isEmpty || trimmedTitle.isEmpty)
                }
            }
        }
    }

    private var trimmedTitle: String { title.trimmingCharacters(in: .whitespacesAndNewlines) }
}

private struct AgentToggle: View {
    let agent: AgentID
    @Binding var selection: Set<AgentID>
    var showHandle = false

    var body: some View {
        Toggle(isOn: Binding(get: { selection.contains(agent) }, set: { include in
            if include { selection.insert(agent) } else { selection.remove(agent) }
        })) {
            HStack(spacing: 10) {
                AgentAvatar(agent: agent, size: 32)
                Text(showHandle ? agent.handle : agent.title)
            }
        }
    }
}

private enum ThreadSheet: String, Identifiable {
    case members, recipients, models
    var id: String { rawValue }
}

private struct Conversation: View {
    @EnvironmentObject private var store: MessengerStore
    let roomID: String
    @State private var selected: Set<AgentID>?
    @State private var replyingTo: String?
    @State private var sheet: ThreadSheet?
    @State private var dispatching = false
    @FocusState private var writing: Bool

    var body: some View {
        if let room = store.chats.first(where: { $0.id == roomID }) {
            transcript(room)
                .safeAreaInset(edge: .bottom, spacing: 0) { compose(room) }
                .navigationTitle(room.isGroup ? room.title : (room.members.first?.title ?? room.title))
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button { writing = false; sheet = .models } label: {
                            Label("модели и скорость", systemImage: "slider.horizontal.3")
                        }
                    }
                    if room.isGroup {
                        ToolbarItem(placement: .topBarTrailing) {
                            Button { sheet = .members } label: {
                                Label("участники", systemImage: "person.2")
                            }
                            .disabled(dispatching || room.messages.contains { $0.status == .sending })
                        }
                    }
                }
                .sheet(item: $sheet) { item in
                    Group {
                        switch item {
                        case .members:
                            RoomEditor(title: room.title, selection: Set(room.members), editing: true) { title, members in
                                let saved = store.updateGroup(chatID: roomID, title: title, members: members)
                                if saved {
                                    selected = selected.map { $0.intersection(members) }
                                    if selected?.isEmpty == true { selected = nil }
                                    if let reply = replyMessage(room), !members.contains(where: { $0.rawValue == reply.author }) {
                                        replyingTo = nil
                                    }
                                }
                                return saved
                            }
                        case .models:
                            ModelOptionsSheet(roomID: roomID)
                        case .recipients:
                            RecipientsSheet(members: room.members, current: Set(addresses(room))) { addresses in
                                selected = addresses
                            }
                        }
                    }
                    .modifier(ShieldPresentedSheet())
                }
        } else {
            ContentUnavailableView("чат недоступен", systemImage: "bubble.left")
        }
    }

    private func transcript(_ room: Chat) -> some View {
        ScrollViewReader { reader in
            ScrollView {
                if room.messages.isEmpty {
                    ContentUnavailableView {
                        Label(room.isGroup ? "новая переписка" : "личный чат", systemImage: "bubble.left.and.bubble.right")
                    } description: {
                        Text(room.isGroup ? "выбери получателей или напиши @имя в сообщении." : "напиши агенту первое сообщение.")
                    }
                    .padding(.top, 55)
                } else {
                    LazyVStack(spacing: 12) {
                        ForEach(room.messages) { message in
                            let parent = message.replyTo.flatMap { id in room.messages.first { $0.id == id } }
                            MessageBubble(
                                message: message, quote: parent,
                                canReply: room.members.contains { $0.rawValue == message.author },
                                canRetry: !dispatching && !room.messages.contains { $0.status == .sending }
                                    && message.recipients.allSatisfy { store.availableAgents.contains($0) },
                                onReply: {
                                    replyingTo = message.id
                                    writing = true
                                }, onRetry: {
                                    guard !dispatching else { return }
                                    dispatching = true
                                    Task {
                                        await store.retry(chatID: roomID, messageID: message.id)
                                        dispatching = false
                                    }
                                }
                            )
                            .id(message.id)
                        }
                    }
                    .padding(.horizontal, 12).padding(.vertical, 16)
                }
            }
            .scrollDismissesKeyboard(.interactively)
            .onAppear {
                if let last = room.messages.last?.id { reader.scrollTo(last, anchor: .bottom) }
            }
            .onChange(of: room.messages.last?.id) { _, last in
                if let last { withAnimation(.easeOut(duration: 0.18)) { reader.scrollTo(last, anchor: .bottom) } }
            }
        }
    }

    private func compose(_ room: Chat) -> some View {
        let reply = replyMessage(room)
        let recipients = addresses(room)
        return VStack(alignment: .leading, spacing: 9) {
            Divider()
            if let reply {
                HStack {
                    Label("ответ для " + reply.authorLabel, systemImage: "arrowshape.turn.up.left")
                        .font(.subheadline.weight(.semibold))
                    Spacer()
                    Button { replyingTo = nil } label: { Label("отменить ответ", systemImage: "xmark.circle.fill").labelStyle(.iconOnly) }
                }
                .padding(.horizontal, 14)
            } else if room.isGroup {
                Button { writing = false; sheet = .recipients } label: {
                    Label(recipients.count == room.members.count && recipients.count > 1 ? "всем в группе" : recipients.map(\.title).joined(separator: ", "), systemImage: "at")
                        .font(.subheadline.weight(.medium))
                        .lineLimit(1)
                }
                .accessibilityLabel("выбрать получателей")
                .padding(.horizontal, 14)
            }
            HStack(alignment: .bottom, spacing: 9) {
                TextField("сообщение…", text: Binding(
                    get: { store.chats.first { $0.id == roomID }?.draft ?? "" },
                    set: { store.updateDraft(chatID: roomID, text: String($0.prefix(16000))) }
                ), axis: .vertical)
                .focused($writing)
                .lineLimit(1...6)
                .padding(.vertical, 10)
                .padding(.horizontal, 12)
                .background(Color(uiColor: .secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16))
                Button {
                    submit(room)
                } label: {
                    Image(systemName: "arrow.up")
                        .font(.headline.weight(.bold)).foregroundStyle(.white)
                        .frame(width: 43, height: 43)
                        .background(Palette.forest, in: Circle())
                }
                .accessibilityLabel("отправить")
                .disabled(dispatching || room.messages.contains { $0.status == .sending } || room.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .padding(.horizontal, 12)
            if let reply {
                Text("ответит только " + reply.authorLabel)
                    .font(.caption).foregroundStyle(.secondary).padding(.horizontal, 14)
            } else if recipients.contains(where: { !store.availableAgents.contains($0) }) {
                Text("часть адресатов ещё не подключена. сообщение можно сохранить как черновик.")
                    .font(.caption).foregroundStyle(.secondary).padding(.horizontal, 14)
            }
        }
        .padding(.bottom, 8)
        .background(Color(uiColor: .systemGroupedBackground))
    }

    private func addresses(_ room: Chat) -> [AgentID] {
        if let reply = replyMessage(room), let target = AgentID(rawValue: reply.author) { return [target] }
        let targets = selected.map { wanted in room.members.filter { wanted.contains($0) } }
        if let targets, !targets.isEmpty { return targets }
        return room.members
    }

    private func replyMessage(_ room: Chat) -> ChatMessage? {
        room.messages.first { message in
            message.id == replyingTo && room.members.contains { $0.rawValue == message.author }
        }
    }

    private func submit(_ room: Chat) {
        guard !dispatching else { return }
        let text = room.draft
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let reply = replyMessage(room)
        let recipients = addresses(room)
        let previousCount = room.messages.count
        dispatching = true
        Task {
            await store.send(chatID: roomID, text: text, recipients: recipients, replyTo: reply?.id)
            if let saved = store.chats.first(where: { $0.id == roomID }), saved.messages.count > previousCount {
                replyingTo = nil
            }
            dispatching = false
        }
    }
}

private struct RecipientsSheet: View {
    @Environment(\.dismiss) private var dismiss
    let members: [AgentID]
    @State private var selection: Set<AgentID>
    let save: (Set<AgentID>) -> Void

    init(members: [AgentID], current: Set<AgentID>, save: @escaping (Set<AgentID>) -> Void) {
        self.members = members
        _selection = State(initialValue: current)
        self.save = save
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    ForEach(members) { agent in
                        AgentToggle(agent: agent, selection: $selection, showHandle: true)
                    }
                } footer: {
                    Text("чтобы обратиться к агенту в тексте, напиши @ и его имя. в группе участники тоже могут звать друг друга.")
                }
            }
            .navigationTitle("кому написать")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("отмена") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("готово") { save(selection); dismiss() }.disabled(selection.isEmpty)
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}

private struct MessageBubble: View {
    let message: ChatMessage
    let quote: ChatMessage?
    let canReply: Bool
    let canRetry: Bool
    let onReply: () -> Void
    let onRetry: () -> Void
    private var mine: Bool { message.author == "user" }

    private var statusText: String {
        switch message.status {
        case .draft: return "черновик"
        case .sending: return "отправляется"
        case .sent: return "отправлено"
        case .failed: return "ошибка отправки"
        case .unconfirmed: return "без подтверждения"
        }
    }

    var body: some View {
        HStack {
            if mine { Spacer(minLength: 28) }
            VStack(alignment: .leading, spacing: 7) {
                Text(message.authorLabel).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                if let quote {
                    HStack(spacing: 7) {
                        RoundedRectangle(cornerRadius: 2).fill(Palette.forest.opacity(0.5)).frame(width: 3)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(quote.authorLabel).fontWeight(.semibold)
                            Text(quote.text).lineLimit(2)
                        }.font(.caption)
                    }
                    .fixedSize(horizontal: false, vertical: true)
                    .foregroundStyle(.secondary)
                }
                Text(message.text).textSelection(.enabled)
                HStack(spacing: 5) {
                    Text(message.date, style: .time)
                    if mine { Text("· " + statusText) }
                }.font(.caption2).foregroundStyle(.secondary)
                if let failure = message.failure, !failure.isEmpty {
                    Text(failure).font(.caption).foregroundStyle(.secondary)
                }
                if canReply {
                    Button(action: onReply) {
                        Label("ответить", systemImage: "arrowshape.turn.up.left")
                    }.font(.caption.weight(.medium))
                }
                if mine && canRetry && (message.status == .draft || message.status == .failed || message.status == .unconfirmed) {
                    Button(message.status == .draft ? "отправить черновик" : "повторить", action: onRetry)
                        .font(.caption.weight(.medium))
                }
            }
            .padding(12)
            .background(mine ? Color(uiColor: .tertiarySystemFill) : Color(uiColor: .secondarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 16))
            if !mine { Spacer(minLength: 28) }
        }
    }
}
