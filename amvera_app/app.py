"""
FastAPI-приложение (продуктовая версия): мультипользовательские подписки,
админ-панель, API для бота, мониторинг.

Маршруты:
  GET  /                         — брендированный лендинг.
  GET  /healthz                  — проверка живости (Amvera).
  GET  /sub/{token}              — ПЕРСОНАЛЬНАЯ подписка клиента (по его токену).
  GET  /refresh/{token}          — пересобрать пул серверов (token = REFRESH_TOKEN, для cron).
  GET  /dashboard                — мониторинг серверов (Basic auth ADMIN_USER/ADMIN_PASS).
  GET  /status.json              — данные мониторинга (та же авторизация).
  GET  /admin                    — панель управления клиентами (Basic auth).
  ── Admin API (Basic auth ИЛИ заголовок X-Admin-Token: <ADMIN_TOKEN> — для бота) ──
  GET    /admin/api/users        — список клиентов + статистика.
  POST   /admin/api/users        — создать клиента {name, days, include_free, note}.
  POST   /admin/api/users/{id}/extend   {days}
  POST   /admin/api/users/{id}/enable | /disable
  DELETE /admin/api/users/{id}

Запуск (Docker/Amvera):  uvicorn app:app --host 0.0.0.0 --port 80
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import sys
import time
import traceback
from contextlib import asynccontextmanager

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials


# ── секреты из файла на приватном диске /data (а не в коде/git) ──────────────
# Положите /data/app.env на Amvera. Переменные, заданные в UI Amvera, имеют
# приоритет. Загрузка — ДО импорта модулей, читающих окружение.
def _load_env_file() -> None:
    from pathlib import Path

    paths = []
    if os.environ.get("ENV_FILE"):
        paths.append(Path(os.environ["ENV_FILE"]))
    paths.append(Path("/data/app.env"))
    paths.append(Path(__file__).resolve().parent / "app.env")  # файл рядом с кодом
    for p in paths:
        try:
            if not p.exists():
                continue
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())
            break
        except Exception:
            pass


_load_env_file()

import aggregator
import store

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ----------------------------- конфиг ---------------------------------------

BRAND_NAME = os.environ.get("BRAND_NAME", "FlowVPN")
ADMIN_USER = os.environ.get("ADMIN_USER", os.environ.get("DASH_USER", "admin"))
ADMIN_PASS = os.environ.get("ADMIN_PASS", os.environ.get("DASH_PASS", "admin"))
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "changeme-admin-token")
REFRESH_TOKEN = os.environ.get("REFRESH_TOKEN", "changeme-refresh")
REFRESH_HOURS = float(os.environ.get("REFRESH_HOURS", "3"))
SUB_UPDATE_HOURS = int(os.environ.get("SUB_UPDATE_HOURS", "12"))
AGG_STARTUP_DELAY = int(os.environ.get("AGG_STARTUP_DELAY", "15"))  # пауза перед 1-м сбором
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
BOT_ERROR = None  # сюда попадёт причина, если бот не смог запуститься
INSTANCE = secrets.token_hex(4)  # уникален на процесс/реплику — для детекта дублей

XUI_URL = os.environ.get("XUI_URL", "").rstrip("/")
XUI_USER = os.environ.get("XUI_USER", "")
XUI_PASS = os.environ.get("XUI_PASS", "")

# узел-заглушка для истёкших/выключенных подписок (виден в клиенте, не подключается)
EXPIRED_NODE = (
    "vless://00000000-0000-0000-0000-000000000000@127.0.0.1:1?type=tcp&encryption=none"
    "#%E2%9B%94%20%D0%9F%D0%BE%D0%B4%D0%BF%D0%B8%D1%81%D0%BA%D0%B0%20%D0%B8%D1%81%D1%82%D0%B5%D0%BA%D0%BB%D0%B0"
)

security = HTTPBasic(auto_error=False)


def _basic_ok(creds: HTTPBasicCredentials | None) -> bool:
    if not creds:
        return False
    return secrets.compare_digest(creds.username, ADMIN_USER) and secrets.compare_digest(
        creds.password, ADMIN_PASS
    )


def require_admin_basic(creds: HTTPBasicCredentials | None = Depends(security)) -> str:
    """Только Basic-авторизация (для веб-страниц /admin и /dashboard)."""
    if not _basic_ok(creds):
        raise HTTPException(401, "Требуется вход", {"WWW-Authenticate": "Basic"})
    return ADMIN_USER


def require_admin_api(
    request: Request, creds: HTTPBasicCredentials | None = Depends(security)
) -> str:
    """Basic ИЛИ заголовок X-Admin-Token (для бота/скриптов)."""
    token = request.headers.get("X-Admin-Token", "")
    if token and secrets.compare_digest(token, ADMIN_TOKEN):
        return "token"
    if _basic_ok(creds):
        return ADMIN_USER
    raise HTTPException(401, "Требуется вход", {"WWW-Authenticate": "Basic"})


# ----------------------------- жизненный цикл -------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init_db()
    scheduler = None
    if os.environ.get("DISABLE_SCHEDULER") != "1":  # в тестах планировщик не нужен
        scheduler = AsyncIOScheduler(timezone="UTC")
        scheduler.add_job(
            aggregator.run_once, "interval", hours=REFRESH_HOURS,
            id="aggregate", max_instances=1, coalesce=True,
        )
        scheduler.start()
        asyncio.create_task(_safe_run())
        if BOT_TOKEN:
            asyncio.create_task(_start_bot())
    app.state.scheduler = scheduler
    yield
    if scheduler:
        scheduler.shutdown(wait=False)


async def _safe_run():
    await asyncio.sleep(AGG_STARTUP_DELAY)  # дать сети/DNS контейнера подняться
    try:
        await aggregator.run_once()
    except Exception as e:  # noqa: BLE001
        print(f"! ошибка первого прогона агрегатора: {e}")


async def _start_bot():
    global BOT_ERROR
    try:
        import bot

        await bot.run()
    except Exception as e:  # noqa: BLE001
        BOT_ERROR = traceback.format_exc()
        print(f"! Telegram-бот не запущен:\n{BOT_ERROR}")


app = FastAPI(title=f"{BRAND_NAME} backend", lifespan=lifespan)


# ----------------------------- сборка подписки ------------------------------


def build_user_sub(user: dict) -> str:
    """Персональная подписка клиента: ваши серверы + (опц.) бесплатный пул."""
    if not store.is_active(user):
        body = EXPIRED_NODE
        return base64.b64encode(body.encode()).decode()
    seller = [n["raw"] for n in aggregator.load_my_servers()]
    free: list[str] = []
    if user["include_free"] and aggregator.POOL_FILE.exists():
        try:
            free = json.loads(aggregator.POOL_FILE.read_text(encoding="utf-8"))
        except Exception:
            free = []
    body = "\n".join(seller + free) or EXPIRED_NODE
    return base64.b64encode(body.encode()).decode()


def sub_headers(user: dict) -> dict:
    expire = user["expire_unix"] if store.is_active(user) else int(time.time()) - 1
    title = base64.b64encode(f"{BRAND_NAME} — {user['name']}".encode()).decode()
    return {
        "subscription-userinfo": f"upload=0; download=0; total=0; expire={expire}",
        "profile-title": f"base64:{title}",
        "profile-update-interval": str(SUB_UPDATE_HOURS),
        "content-type": "text/plain; charset=utf-8",
    }


# ----------------------------- 3x-ui (опц.) ---------------------------------


async def check_net() -> dict:
    out = {}
    for name, url in (("telegram", "https://api.telegram.org"), ("github", "https://raw.githubusercontent.com")):
        try:
            async with httpx.AsyncClient(timeout=8) as c:
                r = await c.get(url)
            out[name] = f"ok {r.status_code}"
        except Exception as e:  # noqa: BLE001
            out[name] = f"FAIL {type(e).__name__}"
    return out


async def get_xui_stats() -> dict | None:
    if not (XUI_URL and XUI_USER and XUI_PASS):
        return None
    try:
        async with httpx.AsyncClient(timeout=8, verify=False) as c:
            r = await c.post(f"{XUI_URL}/login", data={"username": XUI_USER, "password": XUI_PASS})
            r.raise_for_status()
            for path in ("/panel/api/inbounds/list", "/xui/inbound/list"):
                try:
                    rr = await c.get(f"{XUI_URL}{path}", cookies=r.cookies)
                    if rr.status_code == 200 and rr.headers.get("content-type", "").startswith("application/json"):
                        data = rr.json()
                        inbounds = data.get("obj", data) if isinstance(data, dict) else data
                        return {
                            "up": sum(int(i.get("up", 0)) for i in inbounds),
                            "down": sum(int(i.get("down", 0)) for i in inbounds),
                            "clients": sum(len(i.get("clientStats", []) or []) for i in inbounds),
                            "inbounds": len(inbounds),
                        }
                except Exception:
                    continue
    except Exception:
        return None
    return None


# ----------------------------- публичные маршруты ---------------------------


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def landing():
    return HTMLResponse(LANDING_HTML.replace("{{BRAND}}", BRAND_NAME))


@app.get("/sub/{token}", response_class=PlainTextResponse)
async def subscription(token: str):
    user = store.get_by_token(token)
    if not user:
        raise HTTPException(404, "not found")
    return Response(content=build_user_sub(user), headers=sub_headers(user), media_type="text/plain")


@app.get("/qr/{token}")
async def qr_code(token: str, request: Request):
    """QR-код ссылки-подписки (SVG, генерируется на сервере, без внешних CDN)."""
    try:
        import io
        import segno
    except Exception:
        raise HTTPException(404, "qr unavailable")
    url = f"{str(request.base_url).rstrip('/')}/sub/{token}"
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=4, border=2, dark="#0b0e13", light="#ffffff")
    return Response(content=buf.getvalue(), media_type="image/svg+xml")


@app.get("/refresh/{token}")
async def refresh(token: str):
    if not secrets.compare_digest(token, REFRESH_TOKEN):
        raise HTTPException(404, "not found")
    s = await aggregator.run_once()
    return {"ok": True, "counts": s["counts"], "updated_at": s["updated_at"]}


# ----------------------------- мониторинг -----------------------------------


@app.get("/status.json")
async def status_json(_: str = Depends(require_admin_api)):
    data = {}
    if aggregator.STATUS_FILE.exists():
        data = json.loads(aggregator.STATUS_FILE.read_text(encoding="utf-8"))
    history = []
    if aggregator.HISTORY_FILE.exists():
        try:
            history = json.loads(aggregator.HISTORY_FILE.read_text(encoding="utf-8"))
        except Exception:
            history = []
    data["history"] = history
    data["xui"] = await get_xui_stats()
    data["users"] = store.stats()
    data["bot"] = {"token_set": bool(BOT_TOKEN), "error": BOT_ERROR, "diag": "state",
                   "disable_sched": os.environ.get("DISABLE_SCHEDULER")}
    if BOT_TOKEN:
        try:
            import bot as _bot
            data["bot"]["state"] = _bot.STATE
        except Exception:
            pass
    data["instance"] = INSTANCE
    data["net"] = await check_net()
    return JSONResponse(data)


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(_: str = Depends(require_admin_basic)):
    return HTMLResponse(DASHBOARD_HTML.replace("{{BRAND}}", BRAND_NAME).replace("{{TOKEN}}", ADMIN_TOKEN))


# ----------------------------- админка клиентов -----------------------------


@app.get("/admin", response_class=HTMLResponse)
async def admin_page(_: str = Depends(require_admin_basic)):
    return HTMLResponse(ADMIN_HTML.replace("{{BRAND}}", BRAND_NAME).replace("{{TOKEN}}", ADMIN_TOKEN))


@app.get("/admin/api/users")
async def api_list(_: str = Depends(require_admin_api)):
    return {"users": store.list_users(), "stats": store.stats()}


@app.post("/admin/api/users")
async def api_create(payload: dict, _: str = Depends(require_admin_api)):
    name = str(payload.get("name", "")).strip() or "client"
    days = payload.get("days")
    days = int(days) if days not in (None, "", 0, "0") else None
    include_free = bool(payload.get("include_free", True))
    note = str(payload.get("note", ""))
    user = store.create_user(name, days=days, include_free=include_free, note=note)
    return {"ok": True, "user": user}


@app.post("/admin/api/users/{uid}/extend")
async def api_extend(uid: int, payload: dict, _: str = Depends(require_admin_api)):
    days = int(payload.get("days", 30))
    user = store.extend_user(uid, days)
    if not user:
        raise HTTPException(404, "user not found")
    return {"ok": True, "user": user}


@app.post("/admin/api/users/{uid}/enable")
async def api_enable(uid: int, _: str = Depends(require_admin_api)):
    return {"ok": True, "user": store.set_enabled(uid, True)}


@app.post("/admin/api/users/{uid}/disable")
async def api_disable(uid: int, _: str = Depends(require_admin_api)):
    return {"ok": True, "user": store.set_enabled(uid, False)}


@app.delete("/admin/api/users/{uid}")
async def api_delete(uid: int, _: str = Depends(require_admin_api)):
    store.delete_user(uid)
    return {"ok": True}


# ============================ HTML-шаблоны ==================================

LANDING_HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{BRAND}}</title>
<style>
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
   background:radial-gradient(1200px 600px at 50% -10%,#1b2330,#0b0e13);color:#e6e9ef;
   font:16px/1.6 -apple-system,Segoe UI,Roboto,Arial,sans-serif;text-align:center}
 .card{max-width:560px;padding:40px 28px}
 h1{font-size:40px;margin:0 0 6px} .logo{font-size:56px}
 p{color:#9aa4b6} .feat{display:flex;gap:10px;flex-wrap:wrap;justify-content:center;margin:22px 0}
 .feat span{background:#171b23;border:1px solid #262b36;border-radius:20px;padding:6px 14px;font-size:14px}
 a.btn{display:inline-block;margin-top:10px;color:#0b0e13;background:#ff7a18;font-weight:600;
   text-decoration:none;padding:11px 20px;border-radius:10px}
 .muted{font-size:13px;color:#67718a;margin-top:26px}
</style></head><body><div class="card">
 <div class="logo">🛡️</div><h1>{{BRAND}}</h1>
 <p>Быстрый доступ в интернет без ограничений. Один профиль — все устройства.</p>
 <div class="feat"><span>🔒 Reality + Hysteria2</span><span>📱 iPhone · Android · ПК</span>
   <span>♾️ Без лимита устройств</span><span>⚡ Авто-выбор сервера</span></div>
 <a class="btn" href="/admin">Панель управления</a>
 <div class="muted">Личный VPN-сервис. Для подключения используйте выданную вам ссылку-подписку.</div>
</div></body></html>"""

ADMIN_HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{BRAND}} — клиенты</title>
<style>
 :root{--bg:#0f1115;--card:#171a21;--line:#262b36;--txt:#e6e9ef;--muted:#8b94a7;--ok:#3fb950;--bad:#f85149;--warn:#d29922;--accent:#ff7a18}
 *{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.5 -apple-system,Segoe UI,Roboto,Arial,sans-serif}
 header{padding:16px 22px;border-bottom:1px solid var(--line);display:flex;gap:14px;align-items:center}
 header h1{font-size:18px;margin:0}header a{color:var(--muted);text-decoration:none;font-size:14px}
 .wrap{padding:18px 22px;max-width:1150px;margin:0 auto}
 .cards{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px}
 .card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px;min-width:120px}
 .card .k{color:var(--muted);font-size:12px}.card .v{font-size:22px;font-weight:600}
 .panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:18px}
 label{font-size:13px;color:var(--muted);display:block;margin:6px 0 2px}
 input,select{background:#0f131a;border:1px solid var(--line);color:var(--txt);border-radius:8px;padding:8px 10px;font-size:14px}
 .row{display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end}
 button{background:var(--accent);color:#0b0e13;border:0;border-radius:8px;padding:9px 16px;font-weight:600;cursor:pointer;font-size:14px}
 button.sec{background:#222836;color:var(--txt)}button.danger{background:#3a1d1f;color:#f3a9a9}
 table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
 th{color:var(--muted);font-weight:500}.pill{padding:2px 9px;border-radius:20px;font-size:12px}
 .s-active{background:#16361f;color:#5ad17a}.s-expired{background:#3a2417;color:#e0a872}.s-disabled{background:#3a1d1f;color:#f3a9a9}
 .acts{display:flex;gap:4px;flex-wrap:wrap}.acts button{padding:6px 10px;font-size:12px}
 .lnk{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
 .mini{background:#222836;color:var(--txt);padding:6px 9px;border-radius:7px;cursor:pointer;font-size:12px;border:0}
 .modal{position:fixed;inset:0;background:rgba(0,0,0,.7);display:none;align-items:center;justify-content:center;z-index:9}
 .modal.on{display:flex}.modal .box{background:#fff;padding:16px;border-radius:14px;text-align:center;max-width:90vw}
 .modal img{width:240px;height:240px}.modal .u{color:#333;font-size:12px;word-break:break-all;margin-top:8px;max-width:240px}
 @media(max-width:680px){.row{display:block}.row>div{margin-bottom:8px}}
</style></head><body>
<header><h1>🛡️ {{BRAND}} — клиенты</h1><a href="/dashboard">📊 Мониторинг серверов</a></header>
<div class="wrap">
 <div class="cards">
   <div class="card"><div class="k">Всего</div><div class="v" id="c-total">—</div></div>
   <div class="card"><div class="k">Активных</div><div class="v" id="c-active" style="color:var(--ok)">—</div></div>
   <div class="card"><div class="k">Истекли</div><div class="v" id="c-expired" style="color:var(--warn)">—</div></div>
   <div class="card"><div class="k">Выключены</div><div class="v" id="c-disabled" style="color:var(--bad)">—</div></div>
 </div>

 <div class="panel">
   <b>Новый клиент</b>
   <div class="row">
     <div><label>Имя / контакт</label><input id="f-name" placeholder="напр. @ivan или Иван"></div>
     <div><label>Срок (дней, пусто = бессрочно)</label><input id="f-days" type="number" value="30" style="width:120px"></div>
     <div><label>Бесплатные узлы</label><select id="f-free"><option value="1">включить</option><option value="0">только мои серверы</option></select></div>
     <div><button onclick="createUser()">Создать и выдать ссылку</button></div>
   </div>
   <div id="created" style="margin-top:10px"></div>
 </div>

 <div class="panel" style="overflow:auto">
   <table><thead><tr><th>#</th><th>Имя</th><th>Статус</th><th>Осталось</th><th>Подписка</th><th>Действия</th></tr></thead>
   <tbody id="rows"></tbody></table>
 </div>
</div>
<div class="modal" id="modal" onclick="this.classList.remove('on')"><div class="box" onclick="event.stopPropagation()"><div id="qrimg"></div><div class="u" id="qrurl"></div></div></div>
<script>
const TOKEN="{{TOKEN}}";
const api=(p,m='GET',b=null)=>fetch('/admin/api'+p,{method:m,headers:{'Content-Type':'application/json','X-Admin-Token':TOKEN},
  body:b?JSON.stringify(b):null}).then(r=>r.json());
function subUrl(t){return location.origin+'/sub/'+t}
async function copy(t,el){try{await navigator.clipboard.writeText(subUrl(t))}catch(e){const ta=document.createElement('textarea');ta.value=subUrl(t);document.body.appendChild(ta);ta.select();try{document.execCommand('copy')}catch(_){}ta.remove()}if(el){const o=el.textContent;el.textContent='✓ ок';setTimeout(()=>el.textContent=o,1200)}}
function showQr(t){document.getElementById('qrimg').innerHTML='<img src="/qr/'+t+'" alt="QR">';document.getElementById('qrurl').textContent=subUrl(t);document.getElementById('modal').classList.add('on')}
async function load(){
  let d;try{d=await api('/users')}catch(e){return}
  if(!d||!d.stats){return}
  c_total.textContent=d.stats.total;c_active.textContent=d.stats.active;
  c_expired.textContent=d.stats.expired;c_disabled.textContent=d.stats.disabled;
  rows.innerHTML=d.users.map(u=>{
    const st=u.status==='active'?'s-active':u.status==='expired'?'s-expired':'s-disabled';
    const left=u.days_left==null?'∞':(u.days_left+' дн');
    return `<tr>
      <td data-l="#">${u.id}</td><td data-l="Имя">${(u.name||'').replace(/</g,'&lt;')}</td>
      <td data-l="Статус"><span class="pill ${st}">${u.status}</span></td><td data-l="Осталось">${left}</td>
      <td data-l="Подписка"><div class="lnk"><button class="mini" onclick="copy('${u.token}',this)">📋 копировать</button><button class="mini" onclick="showQr('${u.token}')">QR</button></div></td>
      <td><div class="acts">
        <button class="sec" onclick="extend(${u.id})">+30 дн</button>
        ${u.enabled?`<button class="sec" onclick="toggle(${u.id},'disable')">выкл</button>`
                   :`<button class="sec" onclick="toggle(${u.id},'enable')">вкл</button>`}
        <button class="danger" onclick="del(${u.id})">удалить</button>
      </div></td></tr>`}).join('')||'<tr><td style="color:#8b94a7">клиентов пока нет</td></tr>';
}
async function createUser(){
  const name=f_name.value.trim()||'client';
  const days=f_days.value?parseInt(f_days.value):null;
  const include_free=f_free.value==='1';
  const r=await api('/users','POST',{name,days,include_free});
  document.getElementById('created').innerHTML=
    `✅ Создан. Ссылка: <b style="word-break:break-all">${subUrl(r.user.token)}</b>
     <button class="mini" onclick="copy('${r.user.token}',this)">📋</button>
     <button class="mini" onclick="showQr('${r.user.token}')">QR</button>`;
  f_name.value='';load();
}
async function extend(id){await api('/users/'+id+'/extend','POST',{days:30});load();}
async function toggle(id,a){await api('/users/'+id+'/'+a,'POST',{});load();}
async function del(id){if(confirm('Удалить клиента? Его ссылка перестанет работать.')){await api('/users/'+id,'DELETE');load();}}
load();setInterval(load,15000);
</script></body></html>"""

DASHBOARD_HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{BRAND}} — мониторинг</title>
<style>
 :root{--bg:#0f1115;--card:#171a21;--line:#262b36;--txt:#e6e9ef;--muted:#8b94a7;--ok:#3fb950;--bad:#f85149;--accent:#ff7a18}
 *{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.5 -apple-system,Segoe UI,Roboto,Arial,sans-serif}
 header{padding:16px 22px;border-bottom:1px solid var(--line);display:flex;gap:14px;align-items:center}
 header h1{font-size:18px;margin:0}header a{color:var(--muted);text-decoration:none;font-size:14px}
 header .upd{color:var(--muted);font-size:13px;margin-left:auto}
 .wrap{padding:18px 22px;max-width:1100px;margin:0 auto}
 .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:14px}
 .card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px}
 .card .k{color:var(--muted);font-size:13px}.card .v{font-size:26px;font-weight:600;margin-top:4px}
 .ok{color:var(--ok)}.bad{color:var(--bad)}.muted{color:var(--muted)}
 table{width:100%;border-collapse:collapse;margin-top:8px;font-size:14px}
 th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:500}
 .pill{padding:2px 8px;border-radius:20px;font-size:12px;background:#222836}h2{font-size:15px;margin:26px 0 6px}
 .chartbox{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}.me{color:var(--accent);font-weight:600}
</style></head><body>
<header><h1>📊 {{BRAND}} — мониторинг</h1><a href="/admin">👤 Клиенты</a><span class="upd" id="updated">загрузка…</span></header>
<div class="wrap">
 <div class="cards">
   <div class="card"><div class="k">Ваш VPS</div><div class="v" id="vps">—</div></div>
   <div class="card"><div class="k">Рабочих бесплатных</div><div class="v" id="alive">—</div></div>
   <div class="card"><div class="k">Всего найдено</div><div class="v" id="parsed">—</div></div>
   <div class="card"><div class="k">Лучший узел, мс</div><div class="v" id="best">—</div></div>
   <div class="card"><div class="k">Клиентов активно</div><div class="v" id="users">—</div></div>
 </div>
 <h2>📈 Рабочих серверов во времени</h2><div class="chartbox" id="chart"></div>
 <h2>📋 Серверы</h2>
 <table><thead><tr><th>Имя</th><th>Протокол</th><th>Хост</th><th>Порт</th><th>Статус</th><th>Пинг</th></tr></thead><tbody id="rows"></tbody></table>
</div>
<script>
const TOKEN="{{TOKEN}}";
function sc(n){return n.alive===true?'<span class="ok">● жив</span>':n.alive===false?'<span class="bad">● мёртв</span>':'<span class="muted">● —</span>'}
function spark(vals){
  if(!vals.length)return '<div class="muted">нет данных</div>';
  const w=600,h=90,mx=Math.max(...vals,1),mn=Math.min(...vals,0),sp=(mx-mn)||1;
  const pts=vals.map((v,i)=>{const x=vals.length>1?i/(vals.length-1)*w:0;const y=h-5-((v-mn)/sp)*(h-12);return x.toFixed(0)+','+y.toFixed(1)});
  return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" preserveAspectRatio="none"><polyline points="${pts.join(' ')}" fill="none" stroke="#3fb950" stroke-width="2"/></svg><div class="muted" style="font-size:12px">макс ${mx} · сейчас ${vals[vals.length-1]??'—'}</div>`;
}
async function load(){try{
  const r=await fetch('/status.json',{headers:{'X-Admin-Token':TOKEN}});if(!r.ok)throw new Error(r.status);
  const d=await r.json();const my=d.my_servers||[];
  vps.innerHTML=my.length?(my.some(s=>s.alive===true)?'<span class="ok">● онлайн</span>':'<span class="bad">● оффлайн</span>'):'<span class="muted">не задан</span>';
  alive.textContent=(d.counts&&d.counts.alive)??'—';parsed.textContent=(d.counts&&d.counts.parsed)??'—';
  best.textContent=d.best&&d.best.latency!=null?d.best.latency:'—';
  users.textContent=(d.users&&d.users.active)??'—';
  updated.textContent='обновлено: '+(d.updated_at?new Date(d.updated_at).toLocaleString('ru-RU'):'—');
  rows.innerHTML=(d.servers||[]).map(n=>`<tr><td class="${n.mine?'me':''}">${n.mine?'⭐ ':''}${(n.name||'').replace(/</g,'&lt;')}</td>
    <td><span class="pill">${n.proto}</span></td><td>${n.host}</td><td>${n.port}</td><td>${sc(n)}</td><td>${n.latency!=null?n.latency+' мс':'—'}</td></tr>`).join('')
    ||'<tr><td colspan=6 class="muted">идёт первый сбор…</td></tr>';
  document.getElementById('chart').innerHTML=spark((d.history||[]).map(x=>x.alive));
}catch(e){updated.textContent='ошибка ('+e.message+')'}}
load();setInterval(load,30000);
</script></body></html>"""
