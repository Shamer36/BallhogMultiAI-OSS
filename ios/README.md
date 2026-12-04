# приложение для iPhone

клиент на SwiftUI использует тот же сервер и приглашения, что и веб-приложение. история чатов хранится в зашифрованном архиве на устройстве. веб-клиент ведёт свою историю отдельно.

## сборка

1. разверните сервер и настройте HTTPS с доверенным сертификатом.
2. в Build Settings цели Ballhog задайте `MESSENGER_ORIGIN` со своим адресом вместо `https://chat.example.org`. адрес состоит из схемы, имени хоста и при необходимости порта. приложение использует его для запросов и проверки ссылок-приглашений.
3. откройте `Ballhog.xcodeproj` в Xcode 16 или новее на macOS. выберите схему `Ballhog` и симулятор с iOS 17 или новее. нажмите Run.
4. для сборки на своём iPhone выберите команду подписи в Signing & Capabilities и задайте собственный bundle identifier вместо `org.example.Ballhog`. выберите подключённый iPhone в качестве устройства и нажмите Run.

для регистрации откройте вкладку «по приглашению», вставьте ссылку от администратора своего сервера и задайте пароль. список доступных моделей определяется настройками сервера.

## проверка

для проверки сборки в симуляторе выполните из каталога `ios`:

```sh
xcodebuild -project Ballhog.xcodeproj -scheme Ballhog -configuration Debug \
  -destination 'generic/platform=iOS Simulator' -derivedDataPath /tmp/ballhog-build \
  MESSENGER_ORIGIN='https://chat.example.org' CODE_SIGNING_ALLOWED=NO build
/usr/libexec/PlistBuddy -c 'Print :BallhogGatewayOrigin' \
  /tmp/ballhog-build/Build/Products/Debug-iphonesimulator/Ballhog.app/Info.plist
```

автономные проверки конфигурации сервера и обратного вызова OAuth работают с Foundation. из того же каталога выполните:

```sh
swiftc Ballhog/GatewayConfiguration.swift Tests/GatewayConfigurationChecks.swift -o /tmp/ballhog-origin-checks
/tmp/ballhog-origin-checks
swiftc Ballhog/ComputerOAuthCallback.swift Tests/ComputerOAuthCallbackChecks.swift -o /tmp/ballhog-callback-checks
/tmp/ballhog-callback-checks
```
