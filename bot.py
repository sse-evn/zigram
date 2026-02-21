# bot.py
import os
import asyncio
import hashlib
from dataclasses import dataclass
from urllib.parse import urlencode, urlparse

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int((os.getenv("ADMIN_ID", "0") or "0").strip())
SERVERS_RAW = os.getenv("SERVERS", "").strip()

PAGE_SIZE = 8

bot = Bot(BOT_TOKEN)
dp = Dispatcher()

@dataclass(frozen=True)
class Server:
    key: str
    base: str
    token: str

def _hostport(base: str) -> str:
    u = urlparse(base)
    hp = u.netloc or base.replace("http://", "").replace("https://", "")
    return hp.rstrip("/")

def parse_servers(raw: str) -> list[Server]:
    out: list[Server] = []
    idx = 1
    for part in [p.strip() for p in raw.split(";") if p.strip()]:
        seg = [s.strip() for s in part.split("|") if s.strip()]
        if len(seg) == 3:
            key, base, token = seg
            out.append(Server(key=key, base=base.rstrip("/"), token=token))
        elif len(seg) == 2:
            base, token = seg
            key = _hostport(base) or f"srv{idx}"
            out.append(Server(key=key, base=base.rstrip("/"), token=token))
            idx += 1
    return out

SERVERS = parse_servers(SERVERS_RAW)
SERVERS_BY_KEY = {s.key: s for s in SERVERS}
ACTIVE_SERVER_KEY: dict[int, str] = {}
LAST_MSG_SIG: dict[tuple[int, int], str] = {}

if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN empty")
if not ADMIN_ID:
    raise SystemExit("ADMIN_ID empty")
if not SERVERS:
    raise SystemExit("SERVERS empty/invalid")

def is_admin(uid: int) -> bool:
    return uid == ADMIN_ID

def get_active_server(uid: int) -> Server:
    k = ACTIVE_SERVER_KEY.get(uid)
    if k and k in SERVERS_BY_KEY:
        return SERVERS_BY_KEY[k]
    return SERVERS[0]

def set_active_server(uid: int, key: str):
    if key in SERVERS_BY_KEY:
        ACTIVE_SERVER_KEY[uid] = key

def api_url(server: Server, path: str) -> str:
    return f"{server.base}{path}"

def api_post_url(server: Server, path: str, params: dict) -> str:
    q = dict(params)
    q["token"] = server.token
    return f"{server.base}{path}?{urlencode(q)}"

async def http_get_json(url: str):
    async with aiohttp.ClientSession() as s:
        async with s.get(url, timeout=8) as r:
            r.raise_for_status()
            return await r.json()

async def http_post_json(url: str):
    async with aiohttp.ClientSession() as s:
        async with s.post(url, timeout=8) as r:
            r.raise_for_status()
            return await r.json()

async def safe_edit(cb: CallbackQuery, text: str, reply_markup: InlineKeyboardMarkup | None = None, parse_mode: str | None = None):
    msg = cb.message
    key = (msg.chat.id, msg.message_id)
    sig_src = (text or "") + "|" + repr(reply_markup)
    sig = hashlib.sha256(sig_src.encode("utf-8")).hexdigest()
    if LAST_MSG_SIG.get(key) == sig:
        await cb.answer("Без изменений")
        return
    try:
        await msg.edit_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
        LAST_MSG_SIG[key] = sig
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            LAST_MSG_SIG[key] = sig
            await cb.answer("Без изменений")
            return
        raise

async def server_probe(server: Server) -> tuple[bool, str]:
    try:
        await http_get_json(api_url(server, "/sampleplugin/status"))
        hp = _hostport(server.base)
        return True, f"{server.key} ({hp})"
    except Exception:
        hp = _hostport(server.base)
        return False, f"{server.key} ({hp})"

async def status_text(server: Server) -> str:
    s = await http_get_json(api_url(server, "/sampleplugin/status"))
    w = s.get("weather", {})
    cap = s.get("capabilities", {})
    plug = s.get("plugin", {})
    hp = _hostport(server.base)
    return (
        f"🖥 <b>{server.key}</b> <code>{hp}</code>\n\n"
        f"🧩 <b>{plug.get('name')}</b>\n"
        f"📄 cfg: <code>{plug.get('serverCfgPath')}</code> {'✅' if plug.get('hasServerCfg') else '❌'}\n\n"
        f"⚙️ WeatherFX: {'✅' if cap.get('enableWeatherFx') else '❌'}\n"
        f"🌦 <code>{w.get('currentWeatherFxType')}</code>\n"
        f"🌧 <code>{w.get('rainIntensity')}</code> / <code>{w.get('rainWetness')}</code> / <code>{w.get('rainWater')}</code>\n"
        f"🛞 <code>{w.get('trackGrip')}</code>\n"
    )

def main_kb(server_key: str):
    kb = InlineKeyboardBuilder()
    kb.button(text=f"🖥 {server_key}", callback_data="servers")
    kb.button(text="📊 Статус", callback_data=f"status:{server_key}")
    kb.button(text="🔄 Refresh", callback_data=f"refresh:{server_key}")
    kb.button(text="👥 Игроки", callback_data=f"players:{server_key}")
    kb.button(text="🌤 Classic", callback_data=f"classic:{server_key}")
    kb.button(text="🌦 CSP", callback_data=f"csp:{server_key}:0")
    kb.button(text="🌧 Rain", callback_data=f"rain_menu:{server_key}")
    kb.button(text="🕒 Время", callback_data=f"time_menu:{server_key}")
    kb.adjust(2, 2, 2, 2)
    return kb.as_markup()

def servers_kb(active_key: str, statuses: dict[str, tuple[bool, str]]):
    kb = InlineKeyboardBuilder()
    for s in SERVERS:
        ok, label = statuses.get(s.key, (False, s.key))
        mark = "✅" if ok else "❌"
        star = "⭐" if s.key == active_key else ""
        kb.button(text=f"{mark} {label} {star}".strip(), callback_data=f"server_set:{s.key}")
    kb.button(text="⬅️ Назад", callback_data=f"back:{active_key}")
    kb.adjust(1)
    return kb.as_markup()

@dp.message(Command("start"))
async def start(m: Message):
    if not is_admin(m.from_user.id):
        return await m.answer("⛔ Нет доступа")
    srv = get_active_server(m.from_user.id)
    await m.answer("🎮 AssettoServer", reply_markup=main_kb(srv.key))

@dp.message(Command("dry"))
async def dry(m: Message):
    if not is_admin(m.from_user.id):
        return
    srv = get_active_server(m.from_user.id)
    await http_post_json(api_post_url(srv, "/sampleplugin/weather/rain", {"intensity": 0, "wetness": 0, "water": 0}))
    await m.answer(f"☀️ Dry: {srv.key}", reply_markup=main_kb(srv.key))

@dp.message(Command("rain"))
async def rain(m: Message):
    if not is_admin(m.from_user.id):
        return
    srv = get_active_server(m.from_user.id)
    await http_post_json(api_post_url(srv, "/sampleplugin/weather/rain", {"intensity": 0.4, "wetness": 0.5, "water": 0.3}))
    await m.answer(f"🌧 Rain: {srv.key}", reply_markup=main_kb(srv.key))

@dp.message(Command("grip"))
async def grip(m: Message):
    if not is_admin(m.from_user.id):
        return
    srv = get_active_server(m.from_user.id)
    await http_post_json(api_post_url(srv, "/sampleplugin/weather/grip", {"value": 0.95}))
    await m.answer(f"🛞 Grip 0.95: {srv.key}", reply_markup=main_kb(srv.key))

@dp.message(Command("time"))
async def time_cmd(m: Message):
    if not is_admin(m.from_user.id):
        return
    parts = (m.text or "").split(maxsplit=1)
    if len(parts) < 2:
        return await m.answer("Используй: /time 14:30")
    val = parts[1].strip()
    srv = get_active_server(m.from_user.id)
    res = await http_post_json(api_post_url(srv, "/sampleplugin/time/set", {"value": val}))
    if res.get("ok"):
        await m.answer(f"🕒 Time <code>{val}</code> ({srv.key})", parse_mode="HTML", reply_markup=main_kb(srv.key))
    else:
        await m.answer(f"❌ <code>{res}</code>", parse_mode="HTML", reply_markup=main_kb(srv.key))

@dp.callback_query(F.data == "servers")
async def servers_menu(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    active = get_active_server(cb.from_user.id).key
    statuses: dict[str, tuple[bool, str]] = {}
    for s in SERVERS:
        statuses[s.key] = await server_probe(s)
    await safe_edit(cb, "🖥 Серверы", reply_markup=servers_kb(active, statuses))
    await cb.answer()

@dp.callback_query(F.data.startswith("server_set:"))
async def server_set(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    set_active_server(cb.from_user.id, key)
    srv = get_active_server(cb.from_user.id)
    await safe_edit(cb, f"✅ <code>{srv.key}</code>", reply_markup=main_kb(srv.key), parse_mode="HTML")
    await cb.answer()

@dp.callback_query(F.data.startswith("back:"))
async def back(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    await safe_edit(cb, "🎮 AssettoServer", reply_markup=main_kb(key))
    await cb.answer()

@dp.callback_query(F.data.startswith("status:"))
async def status_cb(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    txt = await status_text(srv)
    await safe_edit(cb, txt, reply_markup=main_kb(srv.key), parse_mode="HTML")
    await cb.answer()

@dp.callback_query(F.data.startswith("refresh:"))
async def refresh_cb(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    txt = await status_text(srv)
    await safe_edit(cb, txt, reply_markup=main_kb(srv.key), parse_mode="HTML")
    await cb.answer("🔄")

@dp.callback_query(F.data.startswith("players:"))
async def players_cb(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    data = await http_get_json(api_url(srv, "/sampleplugin/players"))
    players = data.get("players", [])
    if not players:
        text = f"👥 <b>Игроки</b> ({srv.key})\n\nНет подключенных"
    else:
        lines = [f"👥 <b>Игроки</b> ({srv.key})\n"]
        for p in players[:40]:
            name = p.get("name") or "-"
            guid = p.get("guid") or "-"
            conn = "✅" if p.get("connected") else "❌"
            carid = p.get("carId")
            lines.append(f"{conn} <b>{name}</b> <code>{guid}</code> (car={carid})")
        text = "\n".join(lines)
    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 Refresh", callback_data=f"players:{srv.key}")
    kb.button(text="⬅️ Назад", callback_data=f"back:{srv.key}")
    kb.adjust(2)
    await safe_edit(cb, text, reply_markup=kb.as_markup(), parse_mode="HTML")
    await cb.answer()

@dp.callback_query(F.data.startswith("classic:"))
async def classic_menu(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    data = await http_get_json(api_url(srv, "/sampleplugin/weather/classic/list"))
    items = data.get("items", [])
    kb = InlineKeyboardBuilder()
    for it in items[:12]:
        kb.button(text=f"{it['key']}", callback_data=f"classic_set:{srv.key}:{it['id']}")
    kb.button(text="⬅️ Назад", callback_data=f"back:{srv.key}")
    kb.adjust(2, 2, 2, 2, 2, 2, 1)
    await safe_edit(cb, f"🌤 Classic ({srv.key})", reply_markup=kb.as_markup())
    await cb.answer()

@dp.callback_query(F.data.startswith("classic_set:"))
async def classic_set(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    _, key, wid_s = cb.data.split(":")
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    wid = int(wid_s)
    await http_post_json(api_post_url(srv, "/sampleplugin/weather/classic/set", {"id": wid}))
    await cb.answer(f"WEATHER_{wid}")

@dp.callback_query(F.data.startswith("rain_menu:"))
async def rain_menu(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    kb = InlineKeyboardBuilder()
    kb.button(text="☀️ Dry", callback_data=f"rain:{key}:0:0:0")
    kb.button(text="🌦 Light", callback_data=f"rain:{key}:0.2:0.3:0.1")
    kb.button(text="🌧 Medium", callback_data=f"rain:{key}:0.4:0.5:0.3")
    kb.button(text="⛈ Heavy", callback_data=f"rain:{key}:0.7:0.8:0.7")
    kb.button(text="⬅️ Назад", callback_data=f"back:{key}")
    kb.adjust(2, 2, 1)
    await safe_edit(cb, f"🌧 Rain ({key})", reply_markup=kb.as_markup())
    await cb.answer()

@dp.callback_query(F.data.startswith("rain:"))
async def rain_set(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    _, key, i, w, wa = cb.data.split(":")
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    await http_post_json(api_post_url(srv, "/sampleplugin/weather/rain", {"intensity": float(i), "wetness": float(w), "water": float(wa)}))
    await cb.answer("✅")

@dp.callback_query(F.data.startswith("time_menu:"))
async def time_menu(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    key = cb.data.split(":", 1)[1]
    kb = InlineKeyboardBuilder()
    presets = ["06:00", "07:30", "08:00", "10:00", "12:00", "14:00", "18:30", "23:00"]
    for t in presets:
        kb.button(text=t, callback_data=f"time_set:{key}:{t}")
    kb.button(text="⬅️ Назад", callback_data=f"back:{key}")
    kb.adjust(4, 4, 1)
    await safe_edit(cb, f"🕒 Time ({key})", reply_markup=kb.as_markup())
    await cb.answer()

@dp.callback_query(F.data.startswith("time_set:"))
async def time_set(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    _, key, val = cb.data.split(":", 2)
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    res = await http_post_json(api_post_url(srv, "/sampleplugin/time/set", {"value": val}))
    await cb.answer("✅" if res.get("ok") else "❌", show_alert=not res.get("ok"))

@dp.callback_query(F.data.startswith("csp:"))
async def csp_menu(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    _, key, page_s = cb.data.split(":")
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    page = int(page_s)
    data = await http_get_json(api_url(srv, "/sampleplugin/weather/csp/list"))
    items = data.get("items", [])
    total = len(items)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    start = page * PAGE_SIZE
    end = start + PAGE_SIZE
    page_items = items[start:end]
    kb = InlineKeyboardBuilder()
    for name in page_items:
        kb.button(text=name, callback_data=f"csp_set:{key}:{name}")
    if page > 0:
        kb.button(text="⬅️ Prev", callback_data=f"csp:{key}:{page-1}")
    if page < pages - 1:
        kb.button(text="Next ➡️", callback_data=f"csp:{key}:{page+1}")
    kb.button(text="⬅️ Назад", callback_data=f"back:{key}")
    kb.adjust(2, 2, 2, 2, 2, 1)
    await safe_edit(cb, f"🌦 CSP ({key}) {page+1}/{pages}", reply_markup=kb.as_markup())
    await cb.answer()

@dp.callback_query(F.data.startswith("csp_set:"))
async def csp_set(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        return
    _, key, name = cb.data.split(":", 2)
    srv = SERVERS_BY_KEY.get(key, get_active_server(cb.from_user.id))
    res = await http_post_json(api_post_url(srv, "/sampleplugin/weather/csp/set", {"type": name, "duration": 30}))
    await cb.answer("✅" if res.get("ok") else "❌", show_alert=not res.get("ok"))

async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
