"""
Telegram-бот на httpx (без aiogram).

Почему httpx, а не aiogram: на Amvera клиент aiogram по неизвестной причине не
выходит в long-polling (виснет молча), хотя httpx достучивается до api.telegram.org
без проблем. Поэтому делаем простой long-polling на httpx — он работает.

Запускается из app.py, только если задан BOT_TOKEN. Команды:
  /start, /help, /trial, /my, и для админов /new /list /extend /del
"""

from __future__ import annotations

import asyncio
import os

import httpx

import store

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
TRIAL_DAYS = int(os.environ.get("TRIAL_DAYS", "3"))
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()}
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
STATE = {"phase": "init", "loops": 0, "last_err": None, "username": None}  # для диагностики


def sub_link(token: str) -> str:
    return f"{PUBLIC_URL or '<задайте PUBLIC_URL>'}/sub/{token}"


def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS


def _find_by_note(note: str) -> dict | None:
    for u in store.list_users():
        if u.get("note") == note:
            return u
    return None


async def _send(c: httpx.AsyncClient, chat_id: int, text: str) -> None:
    try:
        await c.post(
            f"{API}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown",
                  "disable_web_page_preview": True},
        )
    except Exception as e:  # noqa: BLE001
        print(f"bot send error: {e}")


async def _handle(c: httpx.AsyncClient, msg: dict) -> None:
    chat_id = msg["chat"]["id"]
    uid = msg.get("from", {}).get("id", 0)
    parts = (msg.get("text") or "").strip().split()
    if not parts:
        return
    cmd, args = parts[0].lower().split("@")[0], parts[1:]

    if cmd in ("/start", "/help"):
        t = ("👋 Привет! Это VPN-сервис.\n\n"
             "• /trial — получить пробный доступ\n"
             "• /my — моя ссылка-подписка\n\n"
             "Вставьте ссылку-подписку в приложение Happ или Hiddify.")
        if is_admin(uid):
            t += ("\n\n🛠 Админ:\n/new <имя> <дней> — создать клиента\n"
                  "/list — список\n/extend <id> <дней> — продлить\n/del <id> — удалить")
        await _send(c, chat_id, t)

    elif cmd == "/trial":
        if TRIAL_DAYS <= 0:
            await _send(c, chat_id, "Пробный период сейчас недоступен.")
            return
        note = f"tg:{uid}"
        u = _find_by_note(note)
        if not u:
            name = "@" + (msg.get("from", {}).get("username") or str(uid))
            u = store.create_user(name=name, days=TRIAL_DAYS, include_free=True, note=note)
            head = f"✅ Пробный доступ на {TRIAL_DAYS} дн."
        else:
            head = f"Ваша подписка (статус: {u['status']})."
        await _send(c, chat_id, f"{head}\n\nСсылка-подписка:\n`{sub_link(u['token'])}`")

    elif cmd == "/my":
        u = _find_by_note(f"tg:{uid}")
        if not u:
            await _send(c, chat_id, "У вас ещё нет подписки. Нажмите /trial.")
            return
        left = "∞" if u["days_left"] is None else f"{u['days_left']} дн"
        await _send(c, chat_id, f"Статус: {u['status']}, осталось: {left}\n\n`{sub_link(u['token'])}`")

    elif cmd == "/new" and is_admin(uid):
        name = args[0] if args else "client"
        days = int(args[1]) if len(args) > 1 and args[1].isdigit() else 30
        u = store.create_user(name=name, days=days, include_free=True, note="")
        await _send(c, chat_id, f"✅ {name}, {days} дн.\n`{sub_link(u['token'])}`")

    elif cmd == "/list" and is_admin(uid):
        s = store.stats()
        rows = "\n".join(
            f"#{u['id']} {u['name']} — {u['status']}"
            f"{'' if u['days_left'] is None else ' (' + str(u['days_left']) + 'д)'}"
            for u in store.list_users()[:50]
        )
        await _send(c, chat_id, f"Всего {s['total']} | активных {s['active']}\n\n{rows or 'пусто'}")

    elif cmd == "/extend" and is_admin(uid):
        if len(args) < 2 or not args[0].isdigit():
            await _send(c, chat_id, "Использование: /extend <id> <дней>")
            return
        u = store.extend_user(int(args[0]), int(args[1]) if args[1].lstrip("-").isdigit() else 30)
        await _send(c, chat_id, "Продлено." if u else "Клиент не найден.")

    elif cmd == "/del" and is_admin(uid):
        if not args or not args[0].isdigit():
            await _send(c, chat_id, "Использование: /del <id>")
            return
        store.delete_user(int(args[0]))
        await _send(c, chat_id, "Удалено.")


async def run() -> None:
    STATE["phase"] = "starting"
    print(f"Telegram-бот (httpx) запускается, admin_ids={ADMIN_IDS}")
    async with httpx.AsyncClient(timeout=40) as c:
        me = (await c.get(f"{API}/getMe")).json()
        STATE["username"] = me.get("result", {}).get("username")
        STATE["phase"] = "got_me"
        print(f"Telegram-бот запущен: @{STATE['username']}")

        # пропустить накопленный бэклог апдейтов
        offset = None
        try:
            r = await c.get(f"{API}/getUpdates", params={"offset": -1, "timeout": 0})
            ups = r.json().get("result", [])
            if ups:
                offset = ups[-1]["update_id"] + 1
        except Exception:
            pass

        STATE["phase"] = "polling"
        while True:
            STATE["loops"] += 1
            try:
                params = {"timeout": 30}
                if offset is not None:
                    params["offset"] = offset
                r = await c.get(f"{API}/getUpdates", params=params)
                data = r.json()
                STATE["last_err"] = None if data.get("ok") else repr(data)[:300]
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    msg = upd.get("message")
                    if msg and msg.get("text"):
                        await _handle(c, msg)
            except Exception as e:  # noqa: BLE001
                STATE["last_err"] = repr(e)[:300]
                print(f"bot poll error: {e}")
                await asyncio.sleep(3)
