<div align="center" markdown>
  <h1>Xatabchik | Telegram-бот для продажи VPN</h1>
  <p align="center">
    <a href="#-расширение-функциональности-модули">Модули</a> •
    <a href="#%EF%B8%8F-установка-под-ключ">Установка и обновление</a> •
    <a href="#-%D0%B1%D0%B0%D0%B3%D0%B8-%D0%B8-%D0%BF%D1%80%D0%B5%D0%B4%D0%BB%D0%BE%D0%B6%D0%B5%D0%BD%D0%B8%D1%8F">Баги и предложения</a> •
    <a href="https://hostoff.link/invite/CODEA9517418">Рекомендуемый хостинг</a>
  </p>
  <p align="center">
    <a href="https://github.com/Xatabchik/Xatabchik/releases" target="_blank">
      <img alt="release" src="https://img.shields.io/github/v/release/Xatabchik/Xatabchik?label=release&style=flat-square">
    </a>
    <a href="https://github.com/Xatabchik/Xatabchik/releases" target="_blank">
      <img alt="downloads" src="https://img.shields.io/github/downloads/Xatabchik/Xatabchik/total?label=downloads&style=flat-square">
    </a>
    <a href="https://github.com/Xatabchik/Xatabchik/blob/main/LICENSE" target="_blank">
      <img alt="license" src="https://img.shields.io/github/license/Xatabchik/Xatabchik?label=license&style=flat-square">
    </a>
    <a href="https://github.com/Xatabchik/Xatabchik/commits" target="_blank">
      <img alt="last-commit" src="https://img.shields.io/github/last-commit/Xatabchik/Xatabchik?label=last%20commit&style=flat-square">
    </a>
    <a href="https://github.com/Xatabchik/Xatabchik/issues" target="_blank">
      <img alt="issues" src="https://img.shields.io/github/issues/Xatabchik/Xatabchik?label=issues&style=flat-square">
    </a>
    <a href="https://github.com/Xatabchik/Xatabchik/stargazers" target="_blank">
      <img alt="stars" src="https://img.shields.io/github/stars/Xatabchik/Xatabchik?label=stars&style=flat-square">
    </a>
    <a href="https://www.python.org/downloads/" target="_blank">
      <img alt="python" src="https://img.shields.io/badge/python-%E2%89%A53.10-blue?style=flat-square">
    </a>
  </p>
</div>

**Xatabchik** — комплексное решение для автоматизированной продажи VPN‑конфигураций через Telegram с веб‑панелью на базе Tabler, Telegram Mini App и интеграцией с Remnawave Platform.

Карта кода и функций: [DOCUMENTATION.md](DOCUMENTATION.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [FUNCTIONS_AND_RELATIONS.md](FUNCTIONS_AND_RELATIONS.md).

---

## Основные возможности

- Полностью автоматизированная воронка: онбординг пользователя, проверка подписки и выдача конфигурации сразу после оплаты.
- Единая панель управления: управление хостами Remnawave Platform, тарифами, пользователями, платежами и журналами.
- Telegram Mini App (FastAPI): тот же кабинет в браузере — ключи, оплата, тикеты, email-вход.
- Гибкая биллинг-модель: множество серверов, индивидуальные тарифы, пробные периоды, докупка ГБ/LTE, реферальные начисления.
- Платежи: YooKassa, YooMoney, Platega, RollyPay, CryptoBot, Heleket, TON Connect, Telegram Stars, баланс и реферальный баланс. Вебхуки и чеки YooKassa.
- Support-бот с тикетами (форум-топики) плюс тикеты из основного бота и Mini App.
- Франшиза: управляемые клоны бота на той же БД с комиссией партнёра.
- Плагины в `modules/` без перезапуска ядра.
- Отчёты и диагностика: принудительная подписка, мониторинг ресурсов панели и хостов.
- [Конкурсы](docs/contests.md): общие билеты для нескольких розыгрышей, выгрузка номеров в Excel, ручные итоги и выдача призов.

## 🖼️ Скриншоты
<details>
  <summary><b>Показать скриншоты</b></summary>

  <br>

  ### Веб‑панель

  <table>
    <tr>
      <td align="center" valign="top">
        <a href="docs/screenshots/dashboard.png"><img src="docs/screenshots/dashboard.png" width="480" alt="Dashboard"/></a><br>
        <sub>Дашборд</sub>
      </td>
      <td align="center" valign="top">
        <a href="docs/screenshots/settings.png"><img src="docs/screenshots/settings.png" width="480" alt="Settings"/></a><br>
        <sub>Настройки</sub>
      </td>
    </tr>
    <tr>
      <td align="center" valign="top">
        <a href="docs/screenshots/statistic.png"><img src="docs/screenshots/statistic.png" width="480" alt="Statistics"/></a><br>
        <sub>Статистика и рефералы</sub>
      </td>
      <td align="center" valign="top">
        <a href="docs/screenshots/monitor.png"><img src="docs/screenshots/monitor.png" width="480" alt="System Monitor"/></a><br>
        <sub>Мониторинг системы</sub>
      </td>
    </tr>
    <tr>
      <td align="center" valign="top">
        <a href="docs/screenshots/button_design.png"><img src="docs/screenshots/button_design.png" width="480" alt="Button Constructor"/></a><br>
        <sub>Конструктор кнопок</sub>
      </td>
      <td align="center" valign="top">
        <a href="docs/screenshots/preview.png"><img src="docs/screenshots/preview.png" width="480" alt="Menu Preview"/></a><br>
        <sub>Предпросмотр меню</sub>
      </td>
    </tr>
  </table>

  ### Бот (Telegram)

  <table>
    <tr>
      <td align="center" valign="top">
        <a href="docs/screenshots/bot-main-menu.png"><img src="docs/screenshots/bot-main-menu.png" width="360" alt="Bot Main Menu"/></a><br>
        <sub>Главное меню</sub>
      </td>
      <td align="center" valign="top">
        <a href="docs/screenshots/bot-user-menu.png"><img src="docs/screenshots/bot-user-menu.png" width="360" alt="Bot User Menu"/></a><br>
        <sub>Меню пользователя</sub>
      </td>
      <td align="center" valign="top">
        <a href="docs/screenshots/bot-admin-menu.png"><img src="docs/screenshots/bot-admin-menu.png" width="360" alt="Bot Admin Menu"/></a><br>
        <sub>Админ‑меню</sub>
      </td>
    </tr>
    <tr>
      <td align="center" valign="top">
        <a href="docs/screenshots/bot-settings.png"><img src="docs/screenshots/bot-settings.png" width="360" alt="Bot Settings"/></a><br>
        <sub>Настройки</sub>
      </td>
      <td align="center" valign="top">
        <a href="docs/screenshots/help.png"><img src="docs/screenshots/help.png" width="360" alt="Bot Help"/></a><br>
        <sub>Справка и поддержка</sub>
      </td>
      <td></td>
    </tr>
  </table>

  <br>
  <i>Клик по миниатюре откроет оригинал в полном размере.</i>
</details>

---

## ⚠️ Требования
1) Сервер Ubuntu/Debian с доступом по SSH.
2) Домен, A‑запись которого указывает на IP сервера.
3) Установленная Remnawave Platform на целевых хостах.


---

## 🛠️ Установка «под ключ»
Скрипт поставит Docker, Nginx, Certbot, скачает и развернёт бота и панель.

1) Подключитесь по SSH.

2) Скачайте `install.sh` **конкретного GitHub release tag** (не ветку `main`), сверьте checksum и запустите **локально** — не через `curl | bash`:

```bash
# Tag и SHA256 tarball — со страницы GitHub Releases / своей записи:
export XATABCHIK_INSTALL_TAG=1.9
export XATABCHIK_TARBALL_SHA256='<sha256 archive/refs/tags/${XATABCHIK_INSTALL_TAG}.tar.gz>'

curl -fsSL -o install.sh \
  "https://raw.githubusercontent.com/Xatabchik/Xatabchik/${XATABCHIK_INSTALL_TAG}/install.sh"
# Сверьте SHA256 самого install.sh со своей записью, затем:
# echo '<sha256 install.sh>  install.sh' | sha256sum -c -
bash install.sh
```

Установщик скачает tarball этого тега в `./xatabchik` и сверит `XATABCHIK_TARBALL_SHA256`. Без переменной checksum будет только напечатан — задайте её для обязательной проверки.

3) Следуйте инструкциям установщика:
- Введите домен (например, `shop.example.com`).
- Укажите email для SSL (Let's Encrypt).
- Выберите порт для вебхуков (443 или 8443, по умолчанию 8443).
- Скрипт автоматически поднимет контейнеры и выпишет сертификат.

4) По завершении получите URL панели и первичные доступы:
```
Веб‑панель: https://your-domain.com:8443/login
Логин: admin
Пароль: admin
```

---

## ⚙️ Первичная настройка
1) Войдите в панель и сразу смените логин/пароль в «Настройки → Система → Вход в панель».
2) В «Настройки → Боты и контент» укажите токены и имена обоих ботов, а в «Основной бот» — ещё и Telegram ID администратора. Нажмите «Сохранить блок» в каждой изменённой форме.
3) Откройте «Пакеты и тарифы» в главном меню, настройте подключение Remnawave и добавьте пакет.
4) Создайте тарифы для добавленного пакета (месяцы/цена).
5) Нажмите «Запустить» в шапке панели.

Бот готов к работе.

---

## 💳 Платёжные системы
Откройте «Настройки → Платежи и чеки». Для нового провайдера раскройте «Другие способы оплаты» или найдите его через поиск по настройкам.

Полное описание провайдеров, вебхуков и `process_successful_payment`: [PAYMENTS_DOCUMENTATION.md](PAYMENTS_DOCUMENTATION.md). Поля настроек: [BOT_SETTINGS_GUIDE.md](BOT_SETTINGS_GUIDE.md).

Вебхуки принимают Flask-панель. Если при установке выбран порт `8443`, добавьте его к URL.

### YooKassa
- Укажите `yookassa_shop_id` и `yookassa_secret_key`.
- URL вебхука: `https://your-domain.com/yookassa-webhook` (или `:8443/yookassa-webhook`).
- При желании добавьте почту для чеков.

### YooMoney
- Кошелёк, секрет уведомлений, опционально API-токен и OAuth (`/yoomoney/connect`).
- Вебхук: `https://your-domain.com/yoomoney-webhook`.

### Platega
- `platega_merchant_id`, `platega_secret`, `platega_base_url` (по умолчанию `https://app.platega.io`).
- Вебхук: `https://your-domain.com/platega-webhook` (GET и POST). Телу колбэка панель не доверяет — статус сверяется API.

### RollyPay
- `rollypay_api_key`, `rollypay_signing_secret`, опционально `rollypay_terminal_id`.
- Базовый URL зафиксирован в коде (`https://api.rollypay.io/api/v1`).
- Вебхук: `https://your-domain.com/rollypay-webhook` (HMAC `X-Signature`).

### CryptoBot
- Токен в [@CryptoBot](https://t.me/CryptoBot) → Crypto Pay.
- Вебхук: `https://your-domain.com/cryptobot-webhook`.
- Поле: `cryptobot_token`.

### Heleket
- `heleket_merchant_id` и `heleket_api_key`.
- Вебхук: `https://your-domain.com/heleket-webhook`.

### TON Connect (опционально)
- `ton_wallet_address` и `tonapi_key`.
- Вебхук: `https://your-domain.com/ton-webhook`.

### Telegram Stars
- Флаг `stars_enabled` и курс `stars_per_rub` (> 0).
- Подтверждение приходит апдейтом бота `successful_payment`, не вебхуком Flask.

### Баланс и реферальный баланс
Всегда доступны в боте и Mini App, если на счёте достаточно средств. Провайдер не вызывается.

---

## 🔗 Принудительная подписка и ссылки
Ключевые настройки задаются в БД через веб‑панель:
- `force_subscription`: включить/выключить обязательную подписку (`true`/`false`).
- `channel_url`: ссылка на канал/чат для подписки. Бот должен быть админом канала.
- `terms_url`, `privacy_url`: ссылки на условия и политику — используются в онбординге.

---

## 📊 Мониторинг ресурсов
В разделе «Мониторинг» админ‑меню бота и веб‑панели можно посмотреть загрузку CPU, памяти и диска. Метрики панели собираются локально, метрики VPN‑хостов — по SSH.

В SSH‑настройках хоста укажите:
- `ssh_host` — адрес сервера
- `ssh_port` — порт (по умолчанию 22)
- `ssh_user` — пользователь
- `ssh_password` — пароль (или пусто, если используется ключ)
- `ssh_key_path` — путь к приватному ключу на машине панели (контейнер)

Мониторинг принимает только ключ сервера, уже сохранённый в `ssh_known_hosts` для указанного адреса и порта. Если ключ неизвестен или изменился, подключение отклоняется.

---

## 🤝 Реферальная система
«Рефералка → Уровни и проценты» управляет ставками в боте, Mini App и на сайте.
При обновлении сохраняется классический режим. «Единый процент» и «По уровням»
не начисляют фиксированные бонусы или бесплатные дни. Минимум и способы вывода
задаются отдельно в «Рефералка → Настройки». Ссылки `https://t.me/<bot_username>?start=ref_<telegram_id>`
и `/ref/<id>` продолжают работать.

**Переход на уровни**

1. Перед обновлением сделайте резервную копию SQLite штатным механизмом бэкапа.
   После миграции проверьте «Партнёры» и «Предпросмотр». Неоднозначные старые
   платежи без подтверждённого оплаченного периода не учитываются в активности.
   Миграция не создаёт начислений. Старые записи журнала могут не иметь ставки и уровня.
2. Выберите «По уровням», задайте пороги от нуля, проценты и срок до понижения.
   Предпросмотр показывает распределение по порогам без льготного периода.
   Сохранение новой шкалы порогов пересчитывает уровни сразу; правка одних ставок
   сохраняет действующую отсрочку. Личная ставка в карточке партнёра заменяет
   ставку уровня, в том числе при значении 0. Изменения касаются только новых платежей.
3. Для отключения уровней выберите «Единый процент» или верните «Классический»
   (в нём снова действуют прежние условия, включая настройки бонусов).
   Выключение всей программы приостанавливает начисления, но не списывает остатки.

**Расчёт**

- В зачёт идёт один приглашённый с действующим оплаченным периодом хотя бы по одному
  ключу. Триал, бесплатные дни, полученный подарок и оплата реферальным балансом
  не дают активности. При продлении поверх триала оплаченный период начинается
  после окончания пробного. Ежемесячного сброса нет.
- Прямая внешняя оплата, достигшая порога, получает новую ставку. При пополнении
  основного баланса комиссия начисляется на входящий платёж; расход этих средств
  и автопродление учитывают срок подписки, но не создают повторную комиссию.
- Срок понижения (по умолчанию 7 дней) начинается с первого обнаружения падения
  ниже порога. Возврат к порогу отменяет понижение. Проверка происходит при оплате
  и в планировщике (обычно каждые 5 минут). Уведомления можно отключить.
  При ошибке начисления уже оказанная услуга не выдаётся повторно: формируется
  предупреждение для ручной сверки по ID платежа.

**История операций** в режиме «По уровням» показывает движения реферального баланса
в боте, Mini App и кабинете. В ней видны вознаграждения, ручные корректировки,
переводы на основной баланс, покупки, выводы и возвраты. Время указано по Москве.
При создании заявки сумма списывается один раз. Выплата обновляет статус этой же
операции, а отказ добавляет отдельный возврат. Раздел заявок остаётся доступен отдельно.
Старые заявки, комиссии и переводы отображаются по существующим записям. Ручные
изменения, ранее не попадавшие в журнал, фиксируются только с момента обновления.
Они не увеличивают показатель «Заработано».

---

## 🆘 Настройки поддержки (Support)

В панели `/support` — очередь по времени ожидания ответа, справочники подключения, идеи и запросы возврата. Подробности настройки, правил и защиты финансовых действий: [SUPPORT_BOT_DOCUMENTATION.md](SUPPORT_BOT_DOCUMENTATION.md). Отправка возвратов выключена по умолчанию.

Доступны режимы:

1) Встроенный support‑бот с тикетами
   - Поля: `support_bot_token`, `support_bot_username`, `support_forum_chat_id`.
   - Пользователь пишет боту; админы отвечают в форум-топике. Те же тикеты видны в панели (`/support`) и Mini App.
   - Автозапуск: `auto_start_support_bot`.

2) Встроенная поддержка кабинета и Mini App
   - Пять категорий и переписка доступны без перехода в Telegram. «Оформить возврат» появляется только после отметки «Пользователь хочет возврат» в карточке обращения в панели или Telegram-группе. В основном боте «Помощь» и `/paysupport` открывают настроенный контакт поддержки.

3) Внешний контакт
   - Поле: `support_user` (например, `@username`).
   - Кнопка ведёт в личные сообщения указанному контакту.

`support_text` — текст кнопки/заглушки.

---

## 🧩 Расширение функциональности (модули)
Xatabchik поддерживает расширяемую архитектуру через модульную систему. Вы можете создавать и загружать собственные модули без перезагрузки приложения.

**Документация:**
- [**DOCUMENTATION.md**](DOCUMENTATION.md) — индекс всех руководств
- [**ARCHITECTURE.md**](ARCHITECTURE.md) — процессы и слои
- [**FUNCTIONS_AND_RELATIONS.md**](FUNCTIONS_AND_RELATIONS.md) — функции и связи
- [**MODULES_DOCUMENTATION.md**](MODULES_DOCUMENTATION.md) — создание модулей, структура, безопасность
- [**MODULE_DISTRIBUTION.md**](MODULE_DISTRIBUTION.md) — упаковка и распространение ZIP

**Загрузка модулей:**
1. Подготовьте модуль в виде ZIP архива (см. документацию)
2. Перейдите в админ-панель → **🧩 Модули**
3. Загрузите ZIP файл через форму
4. Модуль автоматически установится и будет включён

**Встроенные возможности модулей:**
- Телеграм-обработчики (команды, колбэки, тексты)
- Веб-маршруты и статические файлы
- Интеграция с базой данных
- Фоновые задачи и планировщик
- Динамические кнопки в меню и клавиатурах

---

## 🔄 Управление и обновление
Все команды выполняются в каталоге проекта на сервере (папка `Xatabchik`).

Просмотр логов в реальном времени:
```bash
docker-compose logs -f
```

Остановка контейнеров:
```bash
docker-compose down
```

Запуск в фоне:
```bash
docker-compose up -d
```

**Обновить до опубликованного релиза** (не до движущейся ветки `main`):

```bash
export XATABCHIK_INSTALL_TAG=1.9
export XATABCHIK_TARBALL_SHA256='<sha256 tarball этого тега>'
# Запустите локальную копию install.sh того же тега — режим обновления
# снимет исходники с release tag / проверит SHA256 tarball.
bash install.sh
```

---

## 📚 Документация по коду

| Документ | О чём |
|----------|--------|
| [DOCUMENTATION.md](DOCUMENTATION.md) | Полный индекс |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Архитектура процессов |
| [FUNCTIONS_AND_RELATIONS.md](FUNCTIONS_AND_RELATIONS.md) | Что / где / зачем по модулям |
| [docs/FUNCTIONS_CATALOG.md](docs/FUNCTIONS_CATALOG.md) | Каталог всех функций |
| [MODULES_AND_FUNCTIONS.md](MODULES_AND_FUNCTIONS.md) | Модули: где используются и кто вызывает функции |
| [docs/code_comments/README.md](docs/code_comments/README.md) | Предлагаемые комментарии к каждой функции (код не менялся) |
| [BOT_HANDLERS_DOCUMENTATION.md](BOT_HANDLERS_DOCUMENTATION.md) | Telegram-хендлеры |
| [ADMIN_PANEL_DOCUMENTATION.md](ADMIN_PANEL_DOCUMENTATION.md) | Flask-панель |
| [WEBAPP_MINIAPP_DOCUMENTATION.md](WEBAPP_MINIAPP_DOCUMENTATION.md) | Mini App |
| [PAYMENTS_DOCUMENTATION.md](PAYMENTS_DOCUMENTATION.md) | Платежи |
| [DATABASE_DOCUMENTATION.md](DATABASE_DOCUMENTATION.md) | SQLite |
| [SCHEDULER_DOCUMENTATION.md](SCHEDULER_DOCUMENTATION.md) | Фоновые задачи |
| [FRANCHISE_IMPLEMENTATION.md](FRANCHISE_IMPLEMENTATION.md) | Клоны ботов |

## 🙌 Баги и предложения
Нашли баг или есть идея? Создайте Issue или пришлите Pull Request.

## Лицензия
Проект распространяется по лицензии [GPLv3](LICENSE).
