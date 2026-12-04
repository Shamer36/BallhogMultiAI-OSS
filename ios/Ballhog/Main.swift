import SwiftUI

@main
struct BallhogApp: App {
    @StateObject private var store = MessengerStore()
    @Environment(\.scenePhase) private var scenePhase
    @State private var checkingSession = true
    @State private var completedStartup = false

    var body: some Scene {
        WindowGroup {
            ZStack {
                switch store.phase {
                case .signedIn:
                    MessengerHome()
                        .id(store.user?.id)
                case .signedOut:
                    AccessScreen()
                case .loading:
                    SessionCover()
                case .unavailable:
                    ContentUnavailableView {
                        Label("сервер недоступен", systemImage: "wifi.slash")
                    } description: {
                        Text("подключись к сети, чтобы открыть личные чаты.")
                    } actions: {
                        Button("повторить") { Task { await store.restore() } }
                            .buttonStyle(.borderedProminent)
                    }
                }
                if scenePhase != .active || checkingSession {
                    SessionCover()
                }
            }
            .environment(\.sessionIsCovered, scenePhase != .active || checkingSession)
            .environmentObject(store)
            .environment(\.locale, Locale(identifier: "ru"))
            .tint(Palette.forest)
            .task(id: scenePhase) {
                guard scenePhase == .active else {
                    checkingSession = true
                    return
                }
                // Password AutoFill temporarily deactivates the signed-out form.
                if completedStartup && store.phase == .signedOut {
                    checkingSession = false
                    return
                }
                checkingSession = true
                await store.restore()
                if !Task.isCancelled { completedStartup = true; checkingSession = false }
            }
            .alert("сообщение", isPresented: Binding(
                get: { store.errorMessage != nil && scenePhase == .active && !checkingSession },
                set: { if !$0 { store.errorMessage = nil } }
            )) {
                Button("закрыть") { store.errorMessage = nil }
            } message: {
                Text(store.errorMessage ?? "")
            }
        }
    }
}

private struct SessionIsCovered: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    var sessionIsCovered: Bool {
        get { self[SessionIsCovered.self] }
        set { self[SessionIsCovered.self] = newValue }
    }
}

struct ShieldPresentedSheet: ViewModifier {
    @Environment(\.sessionIsCovered) private var covered
    func body(content: Content) -> some View {
        content.accessibilityHidden(covered).overlay {
            if covered { SessionCover() }
        }
    }
}

private struct SessionCover: View {
    var body: some View {
        ZStack {
            Color(uiColor: .systemBackground).ignoresSafeArea()
            VStack(spacing: 16) {
                BrandMark()
                ProgressView().accessibilityLabel("проверяем вход")
            }
        }
        .accessibilityAddTraits(.isModal)
    }
}
