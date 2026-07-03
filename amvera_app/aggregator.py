"""
Авто-агрегатор «белых списков» (free VPN-серверов).

Что делает:
  1. Качает публичные подписки из sources.txt.
  2. Декодирует base64, парсит конфиги (vless/vmess/ss/trojan/hysteria2/tuic).
  3. Убирает дубли по host:port.
  4. Лёгкая проверка живости: TCP-connect + (опц.) TLS-handshake. Без запуска
     прокси-ядер — бережём ресурсы Amvera. Финальный замер скорости делает
     Hiddify на устройстве.
  5. Ваш VPS (MY_SERVERS) всегда идёт первым.
  6. Собирает base64-подписку (sub.txt) и пишет status.json + историю в DATA_DIR.

Запуск вручную (локальный тест):  python aggregator.py
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import socket
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx

# логи не должны падать из-за кодировки консоли (Windows cp1251 и т.п.)
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ----------------------------- настройки ------------------------------------

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data" if Path("/data").exists() else HERE / "data"))
SOURCES_FILE = Path(os.environ.get("SOURCES_FILE", HERE / "sources.txt"))

SUB_FILE = DATA_DIR / "sub.txt"
STATUS_FILE = DATA_DIR / "status.json"
HISTORY_FILE = DATA_DIR / "status_history.json"
POOL_FILE = DATA_DIR / "pool.json"  # пул бесплатных узлов для персональных подписок

# сколько бесплатных узлов максимум кладём в подписку
MAX_FREE = int(os.environ.get("MAX_FREE", "60"))
# таймаут проверки живости, сек
CHECK_TIMEOUT = float(os.environ.get("CHECK_TIMEOUT", "2"))
# одновременных проверок
CHECK_CONCURRENCY = int(os.environ.get("CHECK_CONCURRENCY", "150"))
# максимум узлов, которые реально проверяем; остальные включаем «без проверки»
# (их отфильтрует Hiddify на устройстве) — чтобы прогон не растягивался надолго
LIVENESS_MAX = int(os.environ.get("LIVENESS_MAX", "600"))
# таймаут скачивания источника, сек
FETCH_TIMEOUT = float(os.environ.get("FETCH_TIMEOUT", "20"))

UDP_SCHEMES = {"hysteria2", "hy2", "tuic"}

# Извлекаем конфиги по самой схеме — так имя, склеенное перед ссылкой, не ломает
# разбор, и ловим несколько конфигов в одной строке. Длинные схемы — раньше коротких.
CONFIG_RE = re.compile(
    r"(?i)(?:vmess|vless|trojan|hysteria2|hy2|tuic|ssr|ss)://[^\s<>\"']+"
)

# ----------------------------- утилиты --------------------------------------


def _b64decode(s: str) -> bytes:
    """Декод base64 с авто-починкой паддинга и url-safe алфавита."""
    s = s.strip().replace("-", "+").replace("_", "/")
    s += "=" * (-len(s) % 4)
    return base64.b64decode(s)


def _split_hostport(authority: str) -> tuple[str | None, int | None]:
    authority = authority.strip().rstrip("/")
    if not authority:
        return None, None
    if authority.startswith("["):  # IPv6 [::1]:443
        host, _, rest = authority[1:].partition("]")
        port = rest.lstrip(":")
        return host, int(port) if port.isdigit() else None
    if ":" in authority:
        host, port = authority.rsplit(":", 1)
        return host, int(port) if port.isdigit() else None
    return authority, None


def _node(raw: str, proto: str, host: str, port: int, name: str, udp: bool) -> dict:
    return {
        "raw": raw,
        "proto": proto,
        "host": host,
        "port": port,
        "name": (name or f"{proto}-{host}").strip()[:80],
        "udp": udp,
        "alive": None,   # None = не проверяли (UDP), True/False = результат
        "latency": None,  # мс
    }


def parse_line(line: str) -> dict | None:
    """Разобрать одну конфиг-ссылку в узел. Возвращает None, если не вышло."""
    line = line.strip()
    if "://" not in line:
        return None
    scheme = line.split("://", 1)[0].lower()
    try:
        if scheme == "vmess":
            data = json.loads(_b64decode(line.split("://", 1)[1]).decode("utf-8", "ignore"))
            host = str(data.get("add", "")).strip()
            port = int(str(data.get("port", "0")).strip() or 0)
            name = str(data.get("ps", "") or "")
            if not host or not port:
                return None
            return _node(line, "vmess", host, port, name, udp=False)

        # URI-подобные схемы: scheme://userinfo@host:port?query#name
        rest = line.split("://", 1)[1]
        name = ""
        if "#" in rest:
            rest, frag = rest.split("#", 1)
            name = urllib.parse.unquote(frag)
        main = rest.split("?", 1)[0]

        if scheme == "ss" and "@" not in main:
            # форма ss://base64(method:pass@host:port)
            main = _b64decode(main).decode("utf-8", "ignore")

        authority = main.rsplit("@", 1)[-1]
        host, port = _split_hostport(authority)
        if not host or not port:
            return None

        proto = "hysteria2" if scheme in ("hysteria2", "hy2") else scheme
        return _node(line, proto, host, port, name, udp=scheme in UDP_SCHEMES)
    except Exception:
        return None


def maybe_decode_subscription(text: str) -> str:
    """Многие подписки приходят как base64 всего списка — разворачиваем."""
    t = text.strip()
    if "://" in t:
        return t
    try:
        dec = _b64decode(t).decode("utf-8", "ignore")
        if "://" in dec:
            return dec
    except Exception:
        pass
    return t


# ----------------------------- сеть -----------------------------------------


async def fetch_source(client: httpx.AsyncClient, url: str) -> list[dict]:
    try:
        r = await client.get(url, timeout=FETCH_TIMEOUT, follow_redirects=True)
        r.raise_for_status()
    except Exception as e:
        print(f"  ! источник недоступен: {url} ({e.__class__.__name__})")
        return []
    text = maybe_decode_subscription(r.text)
    nodes = []
    for raw in CONFIG_RE.findall(text):
        node = parse_line(raw)
        if node:
            nodes.append(node)
    print(f"  + {url} -> {len(nodes)} конфигов")
    return nodes


async def check_alive(node: dict, sem: asyncio.Semaphore) -> None:
    """Просто TCP-connect к host:port (без TLS — иначе vless-tcp без TLS даёт
    ложные «мёртв»). UDP-протоколы не трогаем — их проверит Hiddify."""
    if node["udp"]:
        return  # alive остаётся None → «не проверяли», но в подписку попадёт
    host, port = node["host"], node["port"]
    async with sem:
        loop = asyncio.get_event_loop()
        start = loop.time()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=CHECK_TIMEOUT
            )
            node["alive"] = True
            node["latency"] = int((loop.time() - start) * 1000)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
        except Exception:
            node["alive"] = False
            node["latency"] = None


# ----------------------------- свои серверы ---------------------------------


def load_my_servers() -> list[dict]:
    """Конфиги вашего VPS: из env MY_SERVERS (разделитель — перевод строки
    или ';') либо из файла my_servers.txt рядом со скриптом / в DATA_DIR."""
    raw = os.environ.get("MY_SERVERS", "")
    blobs: list[str] = []
    if raw:
        blobs.extend(raw.replace(";", "\n").split("\n"))
    for path in (DATA_DIR / "my_servers.txt", HERE / "my_servers.txt"):
        if path.exists():
            blobs.extend(path.read_text(encoding="utf-8").split("\n"))
            break
    nodes = []
    seen = set()
    for b in blobs:
        node = parse_line(b)
        if node and node["raw"] not in seen:
            seen.add(node["raw"])
            node["mine"] = True
            nodes.append(node)
    return nodes


# ----------------------------- сборка ---------------------------------------


def _dedup(nodes: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for n in nodes:
        key = (n["proto"], n["host"], n["port"])
        if key in seen:
            continue
        seen.add(key)
        out.append(n)
    return out


def build_subscription(my: list[dict], free: list[dict]) -> str:
    # порядок: мои → живые TCP по задержке → непроверенные UDP
    alive = [n for n in free if n["alive"] is True]
    untested = [n for n in free if n["alive"] is None]
    alive.sort(key=lambda n: n["latency"] if n["latency"] is not None else 10**9)
    chosen = my + (alive + untested)[:MAX_FREE]
    body = "\n".join(n["raw"] for n in chosen)
    return base64.b64encode(body.encode("utf-8")).decode("ascii")


def _slim(n: dict) -> dict:
    return {
        "name": n["name"],
        "proto": n["proto"],
        "host": n["host"],
        "port": n["port"],
        "alive": n["alive"],
        "latency": n["latency"],
        "mine": n.get("mine", False),
    }


def write_outputs(my: list[dict], free: list[dict], sub: str) -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SUB_FILE.write_text(sub, encoding="ascii")

    alive = [n for n in free if n["alive"] is True]
    untested = [n for n in free if n["alive"] is None]
    by_proto: dict[str, int] = {}
    for n in free:
        by_proto[n["proto"]] = by_proto.get(n["proto"], 0) + 1
    best = min(alive, key=lambda n: n["latency"], default=None)

    # для дашборда показываем живые/непроверенные, отсортированные
    alive.sort(key=lambda n: n["latency"] if n["latency"] is not None else 10**9)
    shown = (my + alive + untested)[: MAX_FREE + len(my)]

    # пул бесплатных узлов (raw) для сборки персональных подписок на лету
    pool = [n["raw"] for n in (alive + untested)[:MAX_FREE]]
    if not alive and POOL_FILE.exists():  # keep-last-good: не затираем пустым при сбое
        try:
            old = json.loads(POOL_FILE.read_text(encoding="utf-8"))
        except Exception:
            old = []
        if old:
            print("  ! 0 живых — сохраняю прошлый рабочий pool.json (keep-last-good)")
            pool = old
    POOL_FILE.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")

    status = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "counts": {
            "parsed": len(free),
            "alive": len(alive),
            "untested": len(untested),
            "by_proto": by_proto,
        },
        "best": {"name": best["name"], "latency": best["latency"]} if best else None,
        "my_servers": [_slim(n) for n in my],
        "servers": [_slim(n) for n in shown],
    }
    STATUS_FILE.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

    # история (для графика)
    history = []
    if HISTORY_FILE.exists():
        try:
            history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            history = []
    history.append({"t": status["updated_at"], "alive": len(alive), "parsed": len(free)})
    history = history[-300:]
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
    return status


def load_sources() -> list[str]:
    if not SOURCES_FILE.exists():
        print(f"! нет файла источников: {SOURCES_FILE}")
        return []
    urls = []
    for line in SOURCES_FILE.read_text(encoding="utf-8").split("\n"):
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line)
    return urls


# ----------------------------- точка входа ----------------------------------


async def run_once() -> dict:
    t0 = time.time()
    print(f"[{datetime.now().strftime('%H:%M:%S')}] старт прогона агрегатора")

    sources = load_sources()
    my = load_my_servers()
    print(f"  свои серверы (MY_SERVERS): {len(my)}")

    all_nodes: list[dict] = []
    headers = {"User-Agent": "Mozilla/5.0 (sub-aggregator)"}
    async with httpx.AsyncClient(headers=headers) as client:
        results = await asyncio.gather(*(fetch_source(client, u) for u in sources))
    for batch in results:
        all_nodes.extend(batch)

    free = _dedup(all_nodes)
    print(f"  всего после dedup: {len(free)} (из {len(all_nodes)})")
    if not all_nodes:
        print("  ⚠ источники не дали конфигов — возможно, нет доступа в интернет из контейнера")

    # open_connection резолвит имена в пуле потоков; стандартный пул мал, и тысячи
    # доменов становятся узким местом — расширяем под нашу конкуррентность.
    loop = asyncio.get_event_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=max(64, CHECK_CONCURRENCY)))

    # глушим шум от DNS-сбоев мёртвых узлов (иначе сотни «Future exception was
    # never retrieved» в логах при проверке несуществующих доменов)
    def _quiet(loop_, context):
        if isinstance(context.get("exception"), (socket.gaierror, OSError)):
            return
        loop_.default_exception_handler(context)

    loop.set_exception_handler(_quiet)

    tcp_nodes = [n for n in free if not n["udp"]]
    to_check = tcp_nodes[:LIVENESS_MAX]
    skipped = len(tcp_nodes) - len(to_check)
    if skipped:
        print(f"  ! проверяем {len(to_check)} узлов; ещё {skipped} включаем без "
              f"проверки (лимит LIVENESS_MAX={LIVENESS_MAX})")
    sem = asyncio.Semaphore(CHECK_CONCURRENCY)
    # проверяем и свои серверы — чтобы кабинет показывал статус VPS (online/offline)
    my_check = [n for n in my if not n["udp"]]
    await asyncio.gather(*(check_alive(n, sem) for n in to_check + my_check))

    sub = build_subscription(my, free)
    status = write_outputs(my, free, sub)

    print(
        f"  готово за {time.time()-t0:.1f}с | живых: {status['counts']['alive']} "
        f"| без проверки: {status['counts']['untested']} "
        f"| в подписке: свои {len(my)} + бесплатные"
    )
    print(f"  → {SUB_FILE}")
    return status


if __name__ == "__main__":
    asyncio.run(run_once())
