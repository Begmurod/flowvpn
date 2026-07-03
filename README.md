# 🛡️ FlowVPN — панель VPN-подписок с Telegram-ботом

Self-hosted сервис VPN-подписок: выдавайте клиентам **персональные ссылки-подписки
со сроком действия**, управляйте ими из веб-панели и Telegram-бота. Клиенты
подключаются одной ссылкой в **Happ** или **Hiddify** на всех устройствах.
Для обхода блокировок — VLESS-Reality + Hysteria2.

> Self-hosted multi-user VPN subscription manager: per-user subscription links with
> expiry, admin panel, Telegram sales bot, free-server aggregator and monitoring.
> One Docker container, FastAPI + SQLite. Works with Happ / Hiddify.

## Возможности

- 👤 **Мультиподписки** — персональная ссылка `/sub/<token>` каждому клиенту, срок действия, вкл/выкл.
- 🖥 **Админ-панель** `/admin` — создать/продлить/отключить клиента, копирование ссылки, **QR-код**.
- 🤖 **Telegram-бот** — выдача/продажа подписок (`/trial`, `/new`, `/list`, `/extend`, `/del`).
- 🌐 **Авто-агрегатор** бесплатных серверов (VLESS/VMess/SS/Trojan/Hysteria2) — ваш VPS всегда первым.
- 📊 **Мониторинг** `/dashboard` — живость серверов, число клиентов, график (без внешних CDN).
- 📱 Один клиент на всех ОС: Happ (есть в App Store РФ) или Hiddify. **Без лимита устройств.**
- 🐳 Один Docker-контейнер, хранилище — SQLite на диске `/data`.

## Архитектура

- **Это приложение** (FastAPI + SQLite) — панель, бот, агрегатор, раздача подписок. Разворачивается на любом хостинге с Docker (Amvera, VPS, …).
- **Ваш VPS за рубежом** (VLESS-Reality + Hysteria2) — сам VPN-тоннель. Скрипты в [`vps/`](vps/). Его ссылки кладутся в `MY_SERVERS` и попадают первыми в каждую подписку.
- **Клиенты** — Happ / Hiddify, подписка = `https://<ваш-домен>/sub/<token>`.

## Быстрый старт

1. Хостинг с **Docker** + постоянный диск на `/data`. Пример: [Amvera](https://amvera.ru) — деплой прямо из этого репозитория (папка `amvera_app/`, там `Dockerfile`, порт 80, диск `/data`).
2. Задайте **переменные окружения** (см. [`amvera_app/.env.example`](amvera_app/.env.example)). Минимум: `ADMIN_USER`, `ADMIN_PASS`, `ADMIN_TOKEN`, `BRAND_NAME`, `MY_SERVERS`.
   Секреты — через переменные окружения хостинга **или** файл `/data/app.env` (в git не коммитить!).
3. Соберите и запустите контейнер из `amvera_app/`.
4. Откройте `/admin`, создайте клиента, выдайте ссылку-подписку.

Локально через Docker:
```bash
cd amvera_app
docker build -t flowvpn .
docker run -p 8080:80 -v $PWD/data:/data \
  -e ADMIN_USER=admin -e ADMIN_PASS=СМЕНИТЕ -e ADMIN_TOKEN=секрет \
  -e BRAND_NAME=FlowVPN flowvpn
# → http://localhost:8080/admin
```

### Переменные окружения (главное)

| Переменная | Назначение |
|---|---|
| `BRAND_NAME` | название сервиса (лендинг/панель/подписка) |
| `MY_SERVERS` | share-ссылки вашего VPS (через `;`) — первыми в каждой подписке |
| `ADMIN_USER`, `ADMIN_PASS` | вход в `/admin` и `/dashboard` |
| `ADMIN_TOKEN` | admin API / бот (заголовок `X-Admin-Token`) |
| `REFRESH_TOKEN` | секрет для `/refresh/<...>` (пересбор списка по cron) |
| `BOT_TOKEN`, `ADMIN_IDS`, `PUBLIC_URL`, `TRIAL_DAYS` | Telegram-бот |
| `REFRESH_HOURS`, `MAX_FREE`, `LIVENESS_MAX` | тюнинг агрегатора |

Полный список с примерами — [`amvera_app/.env.example`](amvera_app/.env.example).

## Ваш VPS (надёжный обход блокировок)

Бесплатные публичные серверы ненадёжны и быстро блокируются DPI. Для стабильной
работы поднимите свой VPS: [`vps/install_3xui.sh`](vps/install_3xui.sh) +
[`vps/setup_inbounds.md`](vps/setup_inbounds.md) (3x-ui, VLESS-Reality + Hysteria2).
Две share-ссылки положите в `MY_SERVERS`.

## Telegram-бот

Создайте бота у [@BotFather](https://t.me/BotFather), задайте `BOT_TOKEN`, `ADMIN_IDS`
(ваш id от [@userinfobot](https://t.me/userinfobot)) и `PUBLIC_URL`. Клиенты пишут
`/trial`, вы выдаёте платные: `/new <имя> <дней>`. Бот на `httpx` (без aiogram).

## Клиенты

[Happ](https://apps.apple.com/app/happ-proxy-utility/id6504287215) (iOS/Android/ПК/TV,
доступен в App Store РФ) или [Hiddify](https://github.com/hiddify/hiddify-app). Вставьте
ссылку-подписку — приложение само выберет быстрейший сервер. Подробно:
[`docs/clients_setup_RU.md`](docs/clients_setup_RU.md). Продажа: [`docs/RESELLER_GUIDE_RU.md`](docs/RESELLER_GUIDE_RU.md).

## Разработка / тесты

```bash
python -m venv .venv
.venv/bin/pip install -r amvera_app/requirements.txt
python tests/run_tests.py     # автотесты без pytest
```

## Безопасность

- Задайте **свои** `ADMIN_PASS`, `ADMIN_TOKEN`, `REFRESH_TOKEN`. Никогда не коммитьте секреты — `app.env` уже в `.gitignore`.
- Важный трафик (банкинг, пароли) — через ваш VPS, не через бесплатные узлы.

## Дисклеймер

Личный инструмент приватности и доступа к информации. Законодательство о VPN
различается по странам — ответственность за использование лежит на вас. Не
предназначено для противоправных целей.

## Лицензия

[MIT](LICENSE).
