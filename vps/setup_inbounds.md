# Настройка VPS: панель 3x-ui, инбаунды Reality + Hysteria2

Делается один раз, после `install_3xui.sh`. В конце вы получите **две share-ссылки**
(`vless://…` и `hysteria2://…`) — их вставите в переменную `MY_SERVERS` приложения на Amvera.

---

## A. Вход в панель и защита (обязательно)

1. На сервере выполните `x-ui` → пункт **«View Current Settings»** — увидите адрес, порт,
   путь (`webBasePath`), логин/пароль панели.
2. Откройте панель в браузере: `http://ВАШ_IP:ПОРТ/ПУТЬ`.
3. Сразу усильте защиту (`x-ui` → соответствующие пункты, либо в панели *Настройки*):
   - **смените логин и пароль** на длинные;
   - **смените порт** панели на нестандартный (напр. 2 53xx);
   - задайте **секретный `webBasePath`** (напр. `/my-secret-panel`) — без него панель легко находят сканеры;
   - желательно включить **HTTPS панели** (самоподписанный или по домену).
4. Запомните новый адрес панели.

---

## B. Инбаунд №1 — VLESS-Reality (основной, маскировка под TLS-сайт)

В панели: **Inbounds → Add Inbound**.

| Поле | Значение |
|---|---|
| Remark | `Reality` |
| Protocol | `vless` |
| Port | `443` |
| Client → Flow | `xtls-rprx-vision` |
| Security | `reality` |

В блоке **Reality**:
- **uTLS**: `chrome`
- **Dest (Target)**: `www.microsoft.com:443` (реальный сайт с TLS 1.3 + HTTP/2; можно `www.cloudflare.com:443`, `dl.google.com:443`)
- **Server Names (SNI)**: `www.microsoft.com` (тот же домен, что в Dest)
- **Public/Private Key**: нажмите кнопку генерации ключей (x25519) — пара создастся сама
- **Short Ids**: нажмите кнопку генерации

Нажмите **Create/Save**. Клиент (UUID) создаётся автоматически.

> Почему Reality: он маскирует ваш трафик под обычное TLS-соединение с настоящим сайтом
> (microsoft и т.п.), поэтому DPI его труднее всего отличить.

---

## C. Инбаунд №2 — Hysteria2 (резерв, UDP/QUIC)

**Inbounds → Add Inbound**.

| Поле | Значение |
|---|---|
| Remark | `Hysteria2` |
| Protocol | `hysteria2` |
| Port | `2096` (UDP; отдельный от 443) |
| Password / Auth | задайте длинный пароль |
| Obfs (если есть) | `salamander` + пароль обфускации |

**TLS для Hysteria2 (обязателен):**
- **Если есть домен** на этот VPS: запросите сертификат Let's Encrypt прямо в панели (кнопка *Get/Request Cert*) — самый надёжный вариант.
- **Если домена нет**: сгенерируйте самоподписанный сертификат и укажите его. Тогда в клиенте позже включается «Allow insecure / insecure=1». Быстрая генерация на сервере:
  ```bash
  mkdir -p /etc/xui-cert
  openssl req -x509 -newkey rsa:2048 -keyout /etc/xui-cert/key.pem \
    -out /etc/xui-cert/cert.pem -days 3650 -nodes -subj "/CN=bing.com"
  ```
  В инбаунде укажите пути `/etc/xui-cert/cert.pem` и `/etc/xui-cert/key.pem`.

Нажмите **Create/Save**.

> Зачем второй протокол: когда провайдер режет TCP/Reality, UDP-Hysteria2 часто
> продолжает работать. Hiddify сам выберет тот, что быстрее на устройстве.

---

## D. Открыть порты в файрволе

На сервере (UFW уже включён скриптом, открыт только SSH):

```bash
ufw allow 443/tcp     # VLESS-Reality
ufw allow 2096/udp    # Hysteria2 (ваш порт)
ufw allow ПОРТ_ПАНЕЛИ/tcp   # порт панели 3x-ui (тот, что задали в п. A)
ufw status
```

---

## E. Забрать share-ссылки → в `MY_SERVERS`

1. В списке инбаундов у каждого нажмите иконку **share / QR** → скопируйте ссылку.
2. Должно получиться две строки вида:
   - `vless://UUID@ВАШ_IP:443?type=tcp&security=reality&pbk=…&sni=www.microsoft.com&fp=chrome&flow=xtls-rprx-vision#Reality`
   - `hysteria2://ПАРОЛЬ@ВАШ_IP:2096?insecure=1&sni=bing.com#Hysteria2`
3. Проверьте, что в ссылках стоит **публичный IP** вашего VPS (а не `0.0.0.0`/внутренний).
4. Эти две строки через `;` пойдут в переменную **`MY_SERVERS`** приложения на Amvera
   (см. `amvera_app/.env.example` и `README.md`).

---

## Быстрая самопроверка

- На ПК поставьте Hiddify (см. `docs/clients_setup_RU.md`), импортируйте **только** ссылку Reality,
  подключитесь → откройте `https://whatismyipaddress.com` → должен показать IP вашего VPS и страну
  локации (NL/DE/FI). Значит тоннель работает.
- Затем то же со ссылкой Hysteria2.

Дальше переходим к Amvera (Часть B в `README.md`).
