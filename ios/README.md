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

## подключение личного тарифа chatgpt

владельцу совместимого self-hosted сервера в разделе «аккаунт» доступна кнопка **Continue with ChatGPT**. выберите свой аккаунт в системном браузере и разрешите использование тарифа. iphone принимает ответ на локальном адресе и проверяет подпись openai. после этого приложение покажет подтверждённый аккаунт и полный https-адрес вашего сервера.

нажмите «разрешить передачу на этот сервер», если это ваш vps. подключение позволяет серверу получать ответы и продлевать разрешение без телефона. каждое устройство сохраняет собственный идентификатор. после передачи обновлениями токена занимается сервер. при наличии нескольких подключений выберите нужный аккаунт в том же разделе.

доступ зависит от разрешений аккаунта и тарифа. запросы расходуют лимит chatgpt или доступные кредиты. [управление расходом](https://chatgpt.com/settings/usage) · [документация openai для self-hosted vm](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms)

## модели и скорость

в личном или групповом чате нажмите кнопку с ползунками «модели и скорость». в группе выберите участника. приложение запрашивает доступные этому агенту модели с вашего сервера. режим «обычная» используется по умолчанию. переключатель fast появляется для моделей, для которых сервер подтвердил поддержку ускоренного режима. fast может стоить дороже или быстрее расходовать лимит тарифа.

настройки действуют в выбранном чате для новых сообщений. повторная отправка сохраняет исходные параметры. чтобы применить другую модель к уже отправленному запросу, отправьте новое сообщение.

проверки параметров и совместимости истории можно запустить из каталога `ios`. для проверки подписей openid требуется macos с apple security и cryptokit.

```sh
swiftc Ballhog/Models.swift Tests/ModelChoiceChecks.swift -o /tmp/ballhog-model-checks
/tmp/ballhog-model-checks
swiftc Ballhog/ComputerOAuthCallback.swift Ballhog/NoRedirects.swift Ballhog/ChatGPTPlan.swift \
  Ballhog/PlanIDToken.swift Tests/PlanChecks.swift -o /tmp/ballhog-plan-checks
/tmp/ballhog-plan-checks
```
