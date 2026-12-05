import asyncio
import os
import random
import re
import threading
import time
from flask import Flask, jsonify, redirect, render_template_string, request, url_for
import requests
from telethon import TelegramClient
from telethon.errors import FloodWaitError, SessionPasswordNeededError
from telethon.sessions import StringSession
from telethon.tl import functions, types

app = Flask(__name__)

FIREBASE_DB_URL = (
    os.environ.get(
        "FIREBASE_DB_URL",
        "https://my-solutions-124d4-default-rtdb.asia-southeast1.firebasedatabase.app",
    )
    .strip()
    .rstrip("/")
)
FIREBASE_ROOT = "solutions_dashboard"

STATE = {
    "running": False,
    "stop_requested": False,
    "logs": [],
    "stats": {"sent": 0, "failed": 0, "skipped_flood": 0},
    "saved_sessions": [],
    "accounts_meta": {},
    "last_config": {},
}
STATE_LOCK = threading.Lock()

PENDING_LOGINS = {}
PENDING_LOCK = threading.Lock()

REASON_OPTIONS = [
    ("dont_like", "Мне это не нравится"),
    ("child_abuse", "Жестокое обращение с детьми"),
    ("violence", "Насилие"),
    ("illegal_weapons", "Нелегальные товары — Оружие"),
    ("illegal_drugs", "Нелегальные товары — Наркотики"),
    ("fake_docs", "Нелегальные товары — Поддельные документы"),
    ("counterfeit_money", "Нелегальные товары — Фальшивые деньги"),
    ("illegal_other", "Нелегальные товары — Другое"),
    ("adult_csam", "Неприемлемый контент для взрослых — Дети"),
    ("non_consensual", "Контент для взрослых без согласия"),
    ("spam", "Спам"),
    ("scam", "Мошенничество / Фейковый аккаунт"),
]


def db_url(path: str) -> str:
    clean_path = path.strip("/")
    return f"{FIREBASE_DB_URL}/{FIREBASE_ROOT}/{clean_path}.json"


def db_get(path: str):
    if not FIREBASE_DB_URL:
        return None
    try:
        resp = requests.get(db_url(path), timeout=8)
        if resp.ok:
            return resp.json()
    except Exception:
        pass
    return None


def db_put(path: str, data):
    if not FIREBASE_DB_URL:
        return False
    try:
        resp = requests.put(db_url(path), json=data, timeout=8)
        return resp.ok
    except Exception:
        return False


def sync_runtime_to_db():
    with STATE_LOCK:
        payload = {
            "logs": STATE["logs"][-200:],
            "stats": dict(STATE["stats"]),
            "accounts_meta": dict(STATE["accounts_meta"]),
            "updated_at": int(time.time()),
        }
    db_put("runtime", payload)


def load_initial_from_db():
    saved = db_get("sessions")
    cfg = db_get("config")
    runtime = db_get("runtime")
    with STATE_LOCK:
        if isinstance(saved, list):
            STATE["saved_sessions"] = [str(s).strip() for s in saved if str(s).strip()]
        elif isinstance(saved, dict):
            STATE["saved_sessions"] = [str(v).strip() for v in saved.values() if str(v).strip()]

        if isinstance(cfg, dict):
            STATE["last_config"] = cfg

        if isinstance(runtime, dict):
            if isinstance(runtime.get("logs"), list):
                STATE["logs"] = [str(x) for x in runtime["logs"][-400:]]
            if isinstance(runtime.get("accounts_meta"), dict):
                STATE["accounts_meta"] = dict(runtime["accounts_meta"])
            if isinstance(runtime.get("stats"), dict):
                STATE["stats"] = {
                    "sent": int(runtime["stats"].get("sent", 0) or 0),
                    "failed": int(runtime["stats"].get("failed", 0) or 0),
                    "skipped_flood": int(runtime["stats"].get("skipped_flood", 0) or 0),
                }


def add_log(msg: str, persist: bool = False):
    ts = time.strftime("%H:%M:%S")
    with STATE_LOCK:
        STATE["logs"].append(f"[{ts}] {msg}")
        if len(STATE["logs"]) > 400:
            STATE["logs"] = STATE["logs"][-400:]
    if persist:
        sync_runtime_to_db()


def apply_spintax(text: str) -> str:
    pattern = re.compile(r"\{([^{}]+)\}")
    while True:
        match = pattern.search(text)
        if not match:
            break
        choices = match.group(1).split("|")
        text = text[: match.start()] + random.choice(choices) + text[match.end() :]
    return text.strip()[:100]


def parse_target_link(raw_link: str):
    link = raw_link.strip()
    if not link:
        return None
    clean = re.sub(r"^https?://", "", link).strip("/")
    parts = clean.split("/")
    if not parts or ("t.me" not in parts[0] and not parts[0].endswith("t.me")):
        return {"peer": link, "msg_id": None}

    if len(parts) >= 3 and parts[1] == "c" and parts[2].isdigit():
        channel_id = int("-100" + parts[2])
        msg_id = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else None
        return {"peer": channel_id, "msg_id": msg_id}

    username = parts[1].lstrip("@") if len(parts) >= 2 else None
    msg_id = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else None
    return {"peer": username, "msg_id": msg_id}


def parse_proxy_line(raw: str):
    line = (raw or "").strip()
    if not line:
        return None
    proxy_type = "socks5"
    clean = line
    if "://" in line:
        scheme, rest = line.split("://", 1)
        scheme = scheme.lower()
        if scheme in ("socks5", "socks4", "http", "https"):
            proxy_type = "http" if scheme == "https" else scheme
        clean = rest

    auth = None
    hostport = clean
    if "@" in clean:
        creds, hostport = clean.rsplit("@", 1)
        if ":" in creds:
            u, p = creds.split(":", 1)
            auth = (u, p)

    parts = hostport.split(":")
    if len(parts) < 2:
        return None
    host = parts[0].strip()
    try:
        port = int(parts[1].strip())
    except ValueError:
        return None

    if len(parts) >= 4 and not auth:
        auth = (parts[2].strip(), parts[3].strip())

    cfg = (proxy_type, host, port)
    if auth:
        cfg = (proxy_type, host, port, True, auth[0], auth[1])
    return cfg


def build_accounts_cards(sessions: list[str]) -> list[dict]:
    with STATE_LOCK:
        meta_map = dict(STATE["accounts_meta"])
    cards = []
    for idx, s in enumerate(sessions):
        key = str(idx)
        info = meta_map.get(key) or {}
        label = info.get("label") or info.get("phone") or info.get("user_id") or f"Аккаунт #{idx + 1}"
        status = info.get("status") or "Saved"
        has_proxy = bool(info.get("has_proxy"))
        cards.append({
            "index": idx,
            "label": str(label),
            "status": str(status),
            "valid": status.lower() == "valid",
            "has_proxy": has_proxy,
        })
    return cards


def get_selected_sessions(payload: dict) -> list[tuple[int, str]]:
    with STATE_LOCK:
        all_sessions = list(STATE["saved_sessions"])

    raw_sessions = (payload.get("sessions") or "").strip()
    if raw_sessions:
        new_list = [line.strip() for line in raw_sessions.splitlines() if line.strip()]
        if new_list:
            all_sessions = new_list
            with STATE_LOCK:
                STATE["saved_sessions"] = all_sessions
            db_put("sessions", all_sessions)

    if not all_sessions:
        env_sessions = os.environ.get("TG_SESSIONS") or os.environ.get("TG_SESSION_STRING") or ""
        all_sessions = [line.strip() for line in env_sessions.splitlines() if line.strip()]

    selected_indices = payload.get("selected_indices")
    if isinstance(selected_indices, list) and len(selected_indices) > 0:
        valid_pairs = []
        for i in selected_indices:
            if isinstance(i, int) and 0 <= i < len(all_sessions):
                valid_pairs.append((i, all_sessions[i]))
        if valid_pairs:
            return valid_pairs

    return [(i, s) for i, s in enumerate(all_sessions)]


async def check_single_session_async(idx: int, session_str: str, api_id: int, api_hash: str, proxy_tuple=None):
    client = TelegramClient(StringSession(session_str), api_id, api_hash, proxy=proxy_tuple)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            with STATE_LOCK:
                STATE["accounts_meta"][str(idx)] = {
                    "label": f"Аккаунт #{idx + 1}",
                    "status": "Invalid",
                    "has_proxy": bool(proxy_tuple),
                }
            add_log(f"Аккаунт #{idx + 1}: сессия не авторизована", persist=True)
            return

        me = await client.get_me()
        phone_val = getattr(me, "phone", None)
        uname = getattr(me, "username", None)
        label_val = f"+{phone_val}" if phone_val else (f"@{uname}" if uname else str(me.id))
        with STATE_LOCK:
            STATE["accounts_meta"][str(idx)] = {
                "label": label_val,
                "phone": str(phone_val or ""),
                "user_id": str(me.id),
                "status": "Valid",
                "has_proxy": bool(proxy_tuple),
            }
        add_log(f"Аккаунт #{idx + 1} ({label_val}): Valid", persist=True)
    except Exception as exc:
        with STATE_LOCK:
            STATE["accounts_meta"][str(idx)] = {
                "label": f"Аккаунт #{idx + 1}",
                "status": "Error",
                "has_proxy": bool(proxy_tuple),
            }
        add_log(f"Аккаунт #{idx + 1}: ошибка проверки -> {exc}", persist=True)
    finally:
        await client.disconnect()


def refresh_sessions_worker(selected_indices=None, proxy_raw=""):
    api_id_raw = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    if not api_id_raw.isdigit() or not api_hash:
        add_log("Ошибка: не заданы TG_API_ID или TG_API_HASH", persist=True)
        return

    api_id = int(api_id_raw)
    proxy_tuple = parse_proxy_line(proxy_raw)
    pairs = get_selected_sessions({"selected_indices": selected_indices or []})
    if not pairs:
        add_log("Нет сохраненных сессий для проверки.", persist=True)
        return

    add_log(f"Проверка аккаунтов: {len(pairs)}...", persist=True)

    async def run_checks():
        tasks = [
            asyncio.create_task(check_single_session_async(idx, s_str, api_id, api_hash, proxy_tuple=proxy_tuple))
            for idx, s_str in pairs
        ]
        await asyncio.gather(*tasks)

    asyncio.run(run_checks())
    sync_runtime_to_db()
    add_log("Проверка аккаунтов завершена.", persist=True)


async def execute_report_for_account(orig_idx: int, session_str: str, order_num: int, api_id: int, api_hash: str, payload: dict, proxy_tuple=None):
    client = TelegramClient(StringSession(session_str), api_id, api_hash, proxy=proxy_tuple)
    delay_min = float(payload.get("delay_min", 1) or 0)
    delay_max = float(payload.get("delay_max", 5) or delay_min)
    max_flood_wait = int(payload.get("max_flood_wait", 500) or 500)

    try:
        await client.connect()
        if not await client.is_user_authorized():
            add_log(f"Аккаунт #{orig_idx + 1}: сессия не авторизована", persist=True)
            with STATE_LOCK:
                STATE["stats"]["failed"] += 1
            return

        me = await client.get_me()
        phone_val = getattr(me, "phone", None)
        ident_label = f"+{phone_val}" if phone_val else (getattr(me, "username", None) or me.id)
        with STATE_LOCK:
            STATE["accounts_meta"][str(orig_idx)] = {
                "label": str(ident_label),
                "phone": str(phone_val or ""),
                "user_id": str(me.id),
                "status": "Valid",
                "has_proxy": bool(proxy_tuple),
            }
        add_log(f"Аккаунт #{orig_idx + 1} ({ident_label}): подключен", persist=True)

        raw_links = [line.strip() for line in (payload.get("links") or "").splitlines() if line.strip()]
        targets = [p for p in (parse_target_link(l) for l in raw_links) if p]
        reasons = payload.get("reasons") or ["other"]
        message_text = (payload.get("message") or "")[:100]
        msg_mode = payload.get("msg_mode", "last")
        recent_count = int(payload.get("recent_count", 20) or 20)
        option_bytes = (",".join(reasons)).encode("utf-8")

        for t in targets:
            if STATE["stop_requested"]:
                break
            peer = t["peer"]
            msg_ids = []
            if t["msg_id"] is not None:
                msg_ids = [t["msg_id"]]
            elif msg_mode == "last":
                async for m in client.iter_messages(peer, limit=1):
                    msg_ids = [m.id]
            elif msg_mode == "recent":
                fetched = []
                async for m in client.iter_messages(peer, limit=max(1, recent_count)):
                    fetched.append(m.id)
                msg_ids = fetched

            try:
                entity = await client.get_input_entity(peer)
                final_msg = apply_spintax(message_text) if message_text else ""
                if msg_ids:
                    await client(
                        functions.messages.ReportRequest(
                            peer=entity,
                            id=msg_ids,
                            option=option_bytes,
                            message=final_msg,
                        )
                    )
                else:
                    await client(
                        functions.account.ReportPeerRequest(
                            peer=entity,
                            reason=types.InputReportReasonOther(),
                            message=final_msg or ",".join(reasons),
                        )
                    )
                with STATE_LOCK:
                    STATE["stats"]["sent"] += 1
                add_log(f"Аккаунт #{orig_idx + 1}: жалоба отправлена на {peer} (сообщения={msg_ids or 'профиль/чат'})", persist=True)
            except FloodWaitError as fw:
                if fw.seconds > max_flood_wait:
                    with STATE_LOCK:
                        STATE["stats"]["skipped_flood"] += 1
                    add_log(
                        f"Аккаунт #{orig_idx + 1}: FloodWait {fw.seconds}с > лимита ({max_flood_wait}с), остановка",
                        persist=True,
                    )
                    break
                add_log(f"Аккаунт #{orig_idx + 1}: FloodWait {fw.seconds}с, ожидание...", persist=True)
                await asyncio.sleep(fw.seconds + 1)
            except Exception as exc:
                with STATE_LOCK:
                    STATE["stats"]["failed"] += 1
                add_log(f"Аккаунт #{orig_idx + 1}: ошибка жалобы на {peer} -> {exc}", persist=True)

            if delay_max > 0:
                await asyncio.sleep(random.uniform(delay_min, delay_max))

    except FloodWaitError as fw:
        with STATE_LOCK:
            STATE["stats"]["skipped_flood"] += 1
        add_log(f"Аккаунт #{orig_idx + 1}: FloodWait {fw.seconds}с", persist=True)
    except Exception as exc:
        with STATE_LOCK:
            STATE["stats"]["failed"] += 1
        add_log(f"Аккаунт #{orig_idx + 1}: ошибка -> {exc}", persist=True)
    finally:
        await client.disconnect()


def run_batch_job(payload: dict):
    try:
        api_id_raw = os.environ.get("TG_API_ID", "").strip()
        api_hash = os.environ.get("TG_API_HASH", "").strip()
        if not api_id_raw.isdigit() or not api_hash:
            add_log("Ошибка: не заданы TG_API_ID или TG_API_HASH в переменных окружения", persist=True)
            return

        api_id = int(api_id_raw)
        pairs = get_selected_sessions(payload)
        if not pairs:
            add_log("Ошибка: нет доступных сессий для запуска", persist=True)
            return

        proxy_tuple = parse_proxy_line(payload.get("proxy", ""))
        threads = max(1, min(5, int(payload.get("threads", 1) or 1)))
        start_delay_min = float(payload.get("start_delay_min", 0.5) or 0)
        start_delay_max = float(payload.get("start_delay_max", 2) or start_delay_min)

        clean_config = {
            "links": payload.get("links", ""),
            "reasons": payload.get("reasons") or [],
            "message": (payload.get("message") or "")[:100],
            "msg_mode": payload.get("msg_mode", "last"),
            "recent_count": int(payload.get("recent_count", 20) or 20),
            "delay_min": float(payload.get("delay_min", 1) or 0),
            "delay_max": float(payload.get("delay_max", 10) or 1),
            "max_flood_wait": int(payload.get("max_flood_wait", 500) or 500),
            "threads": threads,
            "start_delay_min": start_delay_min,
            "start_delay_max": start_delay_max,
        }
        with STATE_LOCK:
            STATE["last_config"] = clean_config
            STATE["running"] = True
            STATE["stop_requested"] = False
            STATE["stats"] = {"sent": 0, "failed": 0, "skipped_flood": 0}
        db_put("config", clean_config)

        add_log(f"Запуск задачи на аккаунтах: {len(pairs)}, потоков: {threads}", persist=True)

        async def runner():
            sem = asyncio.Semaphore(threads)

            async def guarded(order_i, orig_i, s):
                async with sem:
                    sw = random.uniform(start_delay_min, start_delay_max)
                    if sw > 0 and not STATE["stop_requested"]:
                        await asyncio.sleep(sw)
                    if STATE["stop_requested"]:
                        return
                    await execute_report_for_account(orig_i, s, order_i, api_id, api_hash, payload, proxy_tuple=proxy_tuple)

            tasks = [
                asyncio.create_task(guarded(order_idx + 1, orig_i, s))
                for order_idx, (orig_i, s) in enumerate(pairs)
            ]
            await asyncio.gather(*tasks)

        asyncio.run(runner())
        add_log("Задача завершена.", persist=True)
    finally:
        with STATE_LOCK:
            STATE["running"] = False
            STATE["stop_requested"] = False
        sync_runtime_to_db()


def save_new_session_to_state(session_str: str, label: str = "", has_proxy: bool = False):
    clean_s = (session_str or "").strip()
    if not clean_s:
        return 0
    with STATE_LOCK:
        if clean_s not in STATE["saved_sessions"]:
            STATE["saved_sessions"].append(clean_s)
        idx = STATE["saved_sessions"].index(clean_s)
        current_meta = STATE["accounts_meta"].get(str(idx)) or {}
        STATE["accounts_meta"][str(idx)] = {
            "label": label or current_meta.get("label") or f"Аккаунт #{idx + 1}",
            "status": "Valid",
            "has_proxy": has_proxy or bool(current_meta.get("has_proxy")),
        }
        sessions_copy = list(STATE["saved_sessions"])
    db_put("sessions", sessions_copy)
    sync_runtime_to_db()
    return len(sessions_copy)


load_initial_from_db()


DASHBOARD_HTML = """
<!doctype html>
<html lang="ru">
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Telegram Репортер — Панель управления</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0; background: #071212; color: #d8ece8;
      font-family: 'Segoe UI', Arial, sans-serif; font-size: 13px;
    }
    .topbar {
      height: 44px; background: #091817; border-bottom: 1px solid #13312d;
      display: flex; align-items: center; justify-content: space-between; padding: 0 14px;
    }
    .topbar-left { display: flex; align-items: center; gap: 10px; font-weight: 600; color: #ecfdf5; }
    .badge {
      background: rgba(16, 185, 129, 0.15); border: 1px solid rgba(16, 185, 129, 0.4);
      color: #34d399; padding: 2px 8px; border-radius: 999px; font-size: 11px;
    }
    .topbar-right { font-size: 12px; color: #8cb3ac; }
    .layout { display: grid; grid-template-columns: 1fr 1.15fr; min-height: calc(100vh - 44px); }
    .left-pane { padding: 12px; border-right: 1px solid #13312d; overflow-y: auto; }
    .right-pane { padding: 12px; display: flex; flex-direction: column; gap: 10px; }
    .panel {
      background: #0a1b1a; border: 1px solid #143632; border-radius: 7px; padding: 10px; margin-bottom: 10px;
    }
    .panel-title {
      font-size: 12px; font-weight: 600; color: #a7f3d0; margin-bottom: 8px;
      display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
    }
    .reason-list {
      max-height: 155px; overflow-y: auto; background: #061111; border: 1px solid #122d29;
      border-radius: 5px; padding: 6px 8px; display: flex; flex-direction: column; gap: 5px;
    }
    .reason-item { display: flex; align-items: center; gap: 7px; color: #cfe7e2; font-size: 12px; cursor: pointer; }
    .reason-item input { accent-color: #10b981; margin: 0; }
    textarea, input[type="text"], input[type="number"], input[type="password"], select {
      width: 100%; background: #061111; color: #ecfdf5; border: 1px solid #173e39;
      border-radius: 5px; padding: 7px 9px; font-size: 12px; outline: none; margin-bottom: 6px;
    }
    textarea:focus, input:focus, select:focus { border-color: #10b981; }
    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
    .grid-3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 6px; }
    .sub-lbl { font-size: 11px; color: #8cb3ac; margin-bottom: 3px; display: block; }
    .control-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 6px; }
    .btn-go {
      background: #059669; color: #fff; border: none; border-radius: 5px;
      padding: 8px 12px; font-weight: 600; cursor: pointer; font-size: 12px;
    }
    .btn-go:hover { background: #10b981; }
    .btn-halt {
      background: #7f1d1d; color: #fecaca; border: 1px solid #b91c1c; border-radius: 5px;
      padding: 8px 12px; font-weight: 600; cursor: pointer; font-size: 12px;
    }
    .btn-halt:hover { background: #991b1b; }
    .btn-mini {
      background: #0f2c29; color: #a7f3d0; border: 1px solid #1b4d46;
      border-radius: 4px; padding: 4px 8px; font-size: 11px; cursor: pointer;
    }
    .btn-mini:hover { background: #153c38; }

    .acc-toolbar { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
    .pill-sel {
      background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(16, 185, 129, 0.45);
      color: #6ee7b7; padding: 3px 8px; border-radius: 5px; font-size: 11px; font-weight: 600;
    }
    .acc-grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
      gap: 7px; max-height: 210px; overflow-y: auto;
      background: #061111; border: 1px solid #122d29; border-radius: 6px; padding: 8px;
    }
    .acc-card {
      background: #0b1e1d; border: 1px solid #193f3a; border-radius: 6px;
      padding: 7px 8px; display: flex; flex-direction: column; gap: 5px; cursor: pointer;
    }
    .acc-card.selected { border-color: #10b981; background: #0e2b27; }
    .acc-top { display: flex; align-items: center; gap: 6px; font-weight: 600; color: #ecfdf5; font-size: 11px; word-break: break-all; }
    .acc-top input { margin: 0; accent-color: #10b981; cursor: pointer; }
    .acc-badges { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
    .tag-valid {
      background: rgba(16, 185, 129, 0.18); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.35);
      padding: 1px 6px; border-radius: 4px; font-size: 10px;
    }
    .tag-other {
      background: rgba(251, 191, 36, 0.15); color: #fcd34d; border: 1px solid rgba(251, 191, 36, 0.35);
      padding: 1px 6px; border-radius: 4px; font-size: 10px;
    }
    .tag-proxy {
      background: rgba(99, 102, 241, 0.2); color: #a5b4fc; border: 1px solid rgba(99, 102, 241, 0.4);
      padding: 1px 6px; border-radius: 4px; font-size: 10px;
    }

    .stats-bar {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px;
      background: #061111; border: 1px solid #122d29; border-radius: 6px; padding: 8px;
    }
    .stat-cell { text-align: center; }
    .stat-num { font-size: 15px; font-weight: 700; color: #34d399; }
    .stat-lbl { font-size: 10px; color: #7ca39c; }
    pre#logs {
      margin: 0; background: #050e0e; border: 1px solid #13312d; border-radius: 6px;
      padding: 10px; color: #6ee7b7; font-size: 11px; overflow-y: auto; line-height: 1.45;
      flex: 1; min-height: 220px; max-height: 360px;
    }
    .hint { font-size: 11px; color: #789e97; line-height: 1.45; }
    @media (max-width: 900px) {
      .layout { grid-template-columns: 1fr; }
      .left-pane { border-right: none; border-bottom: 1px solid #13312d; }
    }
  </style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-left">
      <span>[777] - Telegram Репортер</span>
      <span class="badge">БД: Firebase</span>
      <span id="jobBadge" class="badge">{{ "РАБОТАЕТ" if running else "ОЖИДАНИЕ" }}</span>
    </div>
    <div class="topbar-right">
      <span>Прямой доступ</span>
    </div>
  </div>

  <div class="layout">
    <main class="left-pane">
      <div class="panel">
        <div class="panel-title">
          <span>Причины жалобы</span>
          <button type="button" class="btn-mini" onclick="toggleAllReasons()">Выбрать / Снять все</button>
        </div>
        <div class="reason-list">
          {% set selected_reasons = cfg.get("reasons", []) %}
          {% for key, title in reasons %}
            <label class="reason-item">
              <input type="checkbox" class="reason-cb" value="{{ key }}" {% if key in selected_reasons %}checked{% endif %}>
              <span>{{ title }}</span>
            </label>
          {% endfor %}
        </div>
      </div>

      <div class="panel">
        <div class="panel-title"><span>Текст жалобы (необязательно, до 100 символов, спинтакс)</span></div>
        <input id="message" type="text" maxlength="100" value="{{ cfg.get('message', '') }}" placeholder="{Спам|Фейковый канал|Мошенничество}">
      </div>

      <div class="panel">
        <div class="panel-title"><span>Если ссылка на конкретный пост/сообщение не указана</span></div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Режим выбора</span>
            <select id="msg_mode">
              <option value="last" {% if cfg.get("msg_mode", "last") == "last" %}selected{% endif %}>Последнее сообщение</option>
              <option value="recent" {% if cfg.get("msg_mode") == "recent" %}selected{% endif %}>Последние N сообщений</option>
            </select>
          </div>
          <div>
            <span class="sub-lbl">Макс. последних сообщений (N)</span>
            <input id="recent_count" type="number" min="1" max="100" value="{{ cfg.get('recent_count', 20) }}">
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-title">
          <span>Аккаунты (<span id="accTotalCount">{{ accounts|length }}</span>)</span>
          <div class="acc-toolbar">
            <span class="pill-sel">Выбрано: <span id="selectedCount">0</span></span>
            <button type="button" class="btn-mini" onclick="toggleSelectAllAccounts()">Выбрать все</button>
            <button type="button" class="btn-mini" onclick="refreshAccounts()">Обновить</button>
          </div>
        </div>

        <div id="accountsGrid" class="acc-grid"></div>

        <div style="margin-top:8px;">
          <span class="sub-lbl">Добавить по StringSession (по одной на строку)</span>
          <textarea id="sessions" rows="3" placeholder="Вставьте StringSession Telethon, по одной на строку">{{ saved_sessions_text }}</textarea>
          <div class="control-row">
            <button type="button" class="btn-go" onclick="saveSessions()">Сохранить сессии</button>
            <button type="button" class="btn-mini" onclick="refreshAccounts()">Проверить статус</button>
          </div>
          <div class="hint" id="saveStatus" style="margin-top:4px;">Сохранено сессий в Firebase: {{ saved_session_count }}</div>
        </div>

        <div style="margin-top:10px; padding-top:8px; border-top:1px solid #143632;">
          <span class="sub-lbl">Добавить аккаунт по телефону и коду (OTP)</span>
          <div class="grid-2">
            <input id="loginPhone" type="text" placeholder="+8801XXXXXXXXX или +79XXXXXXXXX">
            <button type="button" class="btn-mini" onclick="sendLoginCode()">Отправить код</button>
          </div>
          <div class="grid-3">
            <input id="loginCode" type="text" placeholder="Код из Telegram">
            <input id="loginPassword" type="password" placeholder="2FA пароль (если есть)">
            <button type="button" class="btn-go" onclick="confirmLoginCode()">Войти и добавить</button>
          </div>
          <div class="hint" id="phoneLoginStatus">Введите номер телефона и нажмите «Отправить код».</div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-title"><span>Задержки, FloodWait и прокси</span></div>
        <span class="sub-lbl">Прокси (необязательно: socks5://ip:port:user:pass)</span>
        <input id="proxyInput" type="text" placeholder="socks5://1.2.3.4:1080:user:pass">
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Мин. задержка (сек)</span>
            <input id="delay_min" type="number" step="0.5" value="{{ cfg.get('delay_min', 1) }}">
          </div>
          <div>
            <span class="sub-lbl">Макс. задержка (сек)</span>
            <input id="delay_max" type="number" step="0.5" value="{{ cfg.get('delay_max', 10) }}">
          </div>
        </div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Макс. FloodWait (сек)</span>
            <input id="max_flood_wait" type="number" value="{{ cfg.get('max_flood_wait', 500) }}">
          </div>
          <div>
            <span class="sub-lbl">Потоки (1-5)</span>
            <input id="threads" type="number" min="1" max="5" value="{{ cfg.get('threads', 1) }}">
          </div>
        </div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Старт аккаунта мин. (сек)</span>
            <input id="start_delay_min" type="number" step="0.5" value="{{ cfg.get('start_delay_min', 0.5) }}">
          </div>
          <div>
            <span class="sub-lbl">Старт аккаунта макс. (сек)</span>
            <input id="start_delay_max" type="number" step="0.5" value="{{ cfg.get('start_delay_max', 2) }}">
          </div>
        </div>
        <div class="control-row">
          <button type="button" class="btn-go" onclick="startJob()">Запустить задачу</button>
          <button type="button" class="btn-halt" onclick="stopJob()">Остановить</button>
        </div>
      </div>
    </main>

    <section class="right-pane">
      <div class="panel" style="margin-bottom:0;">
        <div class="panel-title"><span>Целевые ссылки</span></div>
        <textarea id="links" rows="4" placeholder="https://t.me/channel_name/123&#10;https://t.me/c/1234567890/12&#10;https://t.me/username">{{ cfg.get("links", "") }}</textarea>
      </div>

      <div class="stats-bar">
        <div class="stat-cell">
          <div class="stat-num" id="stSent">{{ stats.sent }}</div>
          <div class="stat-lbl">Отправлено</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stFail" style="color:#f87171;">{{ stats.failed }}</div>
          <div class="stat-lbl">Ошибки</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stFlood" style="color:#fbbf24;">{{ stats.skipped_flood }}</div>
          <div class="stat-lbl">Пропуск Flood</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stSessions" style="color:#38bdf8;">{{ saved_session_count }}</div>
          <div class="stat-lbl">Сессии</div>
        </div>
      </div>

      <div class="panel" style="flex:1; display:flex; flex-direction:column; margin-bottom:0;">
        <div class="panel-title">
          <span>Действия и логи</span>
          <button type="button" class="btn-mini" onclick="clearLogs()">Очистить</button>
        </div>
        <pre id="logs"></pre>
      </div>
    </section>
  </div>

<script>
let CURRENT_ACCOUNTS = {{ accounts | tojson }};
let SELECTED_INDICES = new Set();
let PHONE_LOGIN_ID = "";

function renderAccountsGrid(accounts) {
  CURRENT_ACCOUNTS = accounts || [];
  const grid = document.getElementById('accountsGrid');
  document.getElementById('accTotalCount').textContent = CURRENT_ACCOUNTS.length;
  document.getElementById('stSessions').textContent = CURRENT_ACCOUNTS.length;

  const validSet = new Set(CURRENT_ACCOUNTS.map(a => a.index));
  SELECTED_INDICES = new Set(Array.from(SELECTED_INDICES).filter(i => validSet.has(i)));

  if (!CURRENT_ACCOUNTS.length) {
    grid.innerHTML = '<div class="hint">Нет добавленных аккаунтов. Добавьте StringSession или войдите по телефону.</div>';
    updateSelectedBadge();
    return;
  }

  grid.innerHTML = CURRENT_ACCOUNTS.map(acc => {
    const checked = SELECTED_INDICES.has(acc.index);
    const statusCls = acc.valid ? 'tag-valid' : 'tag-other';
    const statusTxt = acc.valid ? '✓ Valid' : acc.status;
    const proxyBadge = acc.has_proxy ? '<span class="tag-proxy">Proxy</span>' : '';
    return `
      <div class="acc-card ${checked ? 'selected' : ''}" onclick="toggleAccount(${acc.index}, event)">
        <div class="acc-top">
          <input type="checkbox" class="acc-cb" data-idx="${acc.index}" ${checked ? 'checked' : ''} onclick="event.stopPropagation(); toggleAccount(${acc.index}, event)">
          <span>${acc.label}</span>
        </div>
        <div class="acc-badges">
          <span class="${statusCls}">${statusTxt}</span>
          ${proxyBadge}
        </div>
      </div>
    `;
  }).join('');
  updateSelectedBadge();
}

function toggleAccount(idx) {
  if (SELECTED_INDICES.has(idx)) {
    SELECTED_INDICES.delete(idx);
  } else {
    SELECTED_INDICES.add(idx);
  }
  renderAccountsGrid(CURRENT_ACCOUNTS);
}

function toggleSelectAllAccounts() {
  if (!CURRENT_ACCOUNTS.length) return;
  if (SELECTED_INDICES.size === CURRENT_ACCOUNTS.length) {
    SELECTED_INDICES.clear();
  } else {
    SELECTED_INDICES = new Set(CURRENT_ACCOUNTS.map(a => a.index));
  }
  renderAccountsGrid(CURRENT_ACCOUNTS);
}

function updateSelectedBadge() {
  document.getElementById('selectedCount').textContent = SELECTED_INDICES.size;
}

function toggleAllReasons() {
  const cbs = document.querySelectorAll('.reason-cb');
  const allChecked = Array.from(cbs).every(c => c.checked);
  cbs.forEach(c => c.checked = !allChecked);
}

async function saveSessions() {
  const sessionsText = document.getElementById('sessions').value;
  const res = await fetch('/api/save-sessions', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ sessions: sessionsText })
  });
  const data = await res.json();
  document.getElementById('saveStatus').textContent = data.ok
    ? 'Сохранено сессий в Firebase: ' + data.count
    : 'Не удалось сохранить сессии.';
  if (data.accounts) renderAccountsGrid(data.accounts);
  pollStatus();
}

async function refreshAccounts() {
  const res = await fetch('/api/refresh-accounts', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      selected_indices: Array.from(SELECTED_INDICES),
      proxy: document.getElementById('proxyInput').value
    })
  });
  await res.json();
  pollStatus();
}

async function sendLoginCode() {
  const phone = document.getElementById('loginPhone').value.trim();
  const proxy = document.getElementById('proxyInput').value.trim();
  const statusEl = document.getElementById('phoneLoginStatus');
  if (!phone) {
    statusEl.textContent = 'Введите номер телефона.';
    return;
  }
  statusEl.textContent = 'Отправка кода...';
  const res = await fetch('/api/phone-login/send-code', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ phone, proxy })
  });
  const data = await res.json();
  if (data.ok) {
    PHONE_LOGIN_ID = data.login_id;
    statusEl.textContent = 'Код отправлен на ' + phone + '. Введите код.';
  } else {
    statusEl.textContent = 'Ошибка: ' + (data.error || 'не удалось отправить код');
  }
}

async function confirmLoginCode() {
  const code = document.getElementById('loginCode').value.trim();
  const password = document.getElementById('loginPassword').value;
  const statusEl = document.getElementById('phoneLoginStatus');
  if (!PHONE_LOGIN_ID || !code) {
    statusEl.textContent = 'Сначала отправьте код и введите его.';
    return;
  }
  statusEl.textContent = 'Вход в аккаунт...';
  const res = await fetch('/api/phone-login/verify', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ login_id: PHONE_LOGIN_ID, code, password })
  });
  const data = await res.json();
  if (data.ok) {
    statusEl.textContent = 'Аккаунт успешно добавлен! Всего: ' + data.count;
    document.getElementById('loginCode').value = '';
    document.getElementById('loginPassword').value = '';
    if (data.accounts) renderAccountsGrid(data.accounts);
    pollStatus();
  } else {
    statusEl.textContent = 'Ошибка: ' + (data.error || 'неверный код/пароль');
  }
}

async function startJob() {
  const reasons = Array.from(document.querySelectorAll('.reason-cb:checked')).map(c => c.value);
  const body = {
    links: document.getElementById('links').value,
    reasons,
    message: document.getElementById('message').value,
    msg_mode: document.getElementById('msg_mode').value,
    recent_count: document.getElementById('recent_count').value,
    delay_min: document.getElementById('delay_min').value,
    delay_max: document.getElementById('delay_max').value,
    max_flood_wait: document.getElementById('max_flood_wait').value,
    threads: document.getElementById('threads').value,
    start_delay_min: document.getElementById('start_delay_min').value,
    start_delay_max: document.getElementById('start_delay_max').value,
    sessions: document.getElementById('sessions').value,
    selected_indices: Array.from(SELECTED_INDICES),
    proxy: document.getElementById('proxyInput').value,
  };
  await fetch('/api/start', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body) });
  pollStatus();
}

async function stopJob() {
  await fetch('/api/stop', { method: 'POST' });
  pollStatus();
}

async function clearLogs() {
  await fetch('/api/clear', { method: 'POST' });
  pollStatus();
}

async function pollStatus() {
  const res = await fetch('/api/status');
  const data = await res.json();
  document.getElementById('jobBadge').textContent = data.running ? 'РАБОТАЕТ' : 'ОЖИДАНИЕ';
  document.getElementById('stSent').textContent = data.stats.sent;
  document.getElementById('stFail').textContent = data.stats.failed;
  document.getElementById('stFlood').textContent = data.stats.skipped_flood;
  if (data.accounts) {
    renderAccountsGrid(data.accounts);
  }
  const logEl = document.getElementById('logs');
  logEl.textContent = data.logs.join('\n');
  logEl.scrollTop = logEl.scrollHeight;
}

renderAccountsGrid(CURRENT_ACCOUNTS);
setInterval(pollStatus, 2000);
pollStatus();
</script>
</body>
</html>
"""


@app.route("/login", methods=["GET", "POST"])
def login_page():
    return redirect(url_for("index"))


@app.route("/logout")
def logout_page():
    return redirect(url_for("index"))


@app.route("/")
def index():
    with STATE_LOCK:
        saved_list = list(STATE["saved_sessions"])
        cfg = dict(STATE["last_config"])
        stats = dict(STATE["stats"])
        running = STATE["running"]

    return render_template_string(
        DASHBOARD_HTML,
        running=running,
        saved_session_count=len(saved_list),
        saved_sessions_text="\n".join(saved_list),
        accounts=build_accounts_cards(saved_list),
        cfg=cfg,
        stats=stats,
        reasons=REASON_OPTIONS,
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok", "running": STATE["running"]})


@app.route("/api/save-sessions", methods=["POST"])
def api_save_sessions():
    payload = request.get_json(force=True, silent=True) or {}
    raw = str(payload.get("sessions") or "")
    sessions = [line.strip() for line in raw.splitlines() if line.strip()]
    ok = db_put("sessions", sessions)
    with STATE_LOCK:
        STATE["saved_sessions"] = sessions
        cleaned_meta = {}
        for i in range(len(sessions)):
            if str(i) in STATE["accounts_meta"]:
                cleaned_meta[str(i)] = STATE["accounts_meta"][str(i)]
        STATE["accounts_meta"] = cleaned_meta
    add_log(f"Сохранено сессий в Firebase: {len(sessions)}", persist=True)
    return jsonify({"ok": ok, "count": len(sessions), "accounts": build_accounts_cards(sessions)})


@app.route("/api/refresh-accounts", methods=["POST"])
def api_refresh_accounts():
    payload = request.get_json(force=True, silent=True) or {}
    selected_indices = payload.get("selected_indices") or []
    proxy_raw = str(payload.get("proxy") or "")
    t = threading.Thread(target=refresh_sessions_worker, args=(selected_indices, proxy_raw), daemon=True)
    t.start()
    return jsonify({"ok": True})


def _send_code_sync(phone: str, api_id: int, api_hash: str, proxy_tuple=None):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    client = TelegramClient(StringSession(), api_id, api_hash, proxy=proxy_tuple)
    loop.run_until_complete(client.connect())
    sent = loop.run_until_complete(client.send_code_request(phone))
    return loop, client, sent.phone_code_hash


@app.route("/api/phone-login/send-code", methods=["POST"])
def api_phone_send_code():
    api_id_raw = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    if not api_id_raw.isdigit() or not api_hash:
        return jsonify({"ok": False, "error": "TG_API_ID или TG_API_HASH не заданы"}), 400

    payload = request.get_json(force=True, silent=True) or {}
    phone = str(payload.get("phone") or "").strip()
    proxy_tuple = parse_proxy_line(str(payload.get("proxy") or ""))
    if not phone:
        return jsonify({"ok": False, "error": "Номер телефона пуст"}), 400

    try:
        loop, client, phone_code_hash = _send_code_sync(phone, int(api_id_raw), api_hash, proxy_tuple=proxy_tuple)
        login_id = f"{int(time.time())}_{random.randint(1000, 9999)}"
        with PENDING_LOCK:
            PENDING_LOGINS[login_id] = {
                "loop": loop,
                "client": client,
                "phone": phone,
                "phone_code_hash": phone_code_hash,
                "has_proxy": bool(proxy_tuple),
            }
        add_log(f"Отправлен код подтверждения на {phone}", persist=True)
        return jsonify({"ok": True, "login_id": login_id})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/phone-login/verify", methods=["POST"])
def api_phone_verify():
    payload = request.get_json(force=True, silent=True) or {}
    login_id = str(payload.get("login_id") or "").strip()
    code = str(payload.get("code") or "").strip()
    password = str(payload.get("password") or "")

    with PENDING_LOCK:
        entry = PENDING_LOGINS.get(login_id)
    if not entry:
        return jsonify({"ok": False, "error": "Сессия входа не найдена. Отправьте код заново."}), 400

    loop = entry["loop"]
    client = entry["client"]
    phone = entry["phone"]
    phone_code_hash = entry["phone_code_hash"]
    has_proxy = entry["has_proxy"]

    try:
        try:
            loop.run_until_complete(client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash))
        except SessionPasswordNeededError:
            if not password:
                return jsonify({"ok": False, "error": "Требуется 2FA пароль"}), 400
            loop.run_until_complete(client.sign_in(password=password))

        me = loop.run_until_complete(client.get_me())
        s_str = client.session.save()
        label_val = f"+{getattr(me, 'phone', None) or phone.lstrip('+')}"
        total_count = save_new_session_to_state(s_str, label=label_val, has_proxy=has_proxy)
        add_log(f"Добавлен аккаунт {label_val} (id={me.id})", persist=True)

        with PENDING_LOCK:
            PENDING_LOGINS.pop(login_id, None)
        try:
            loop.run_until_complete(client.disconnect())
            loop.close()
        except Exception:
            pass

        with STATE_LOCK:
            cards = build_accounts_cards(STATE["saved_sessions"])
        return jsonify({"ok": True, "count": total_count, "accounts": cards})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/start", methods=["POST"])
def api_start():
    if STATE["running"]:
        return jsonify({"ok": False, "error": "Already running"}), 400
    payload = request.get_json(force=True, silent=True) or {}
    t = threading.Thread(target=run_batch_job, args=(payload,), daemon=True)
    t.start()
    return jsonify({"ok": True})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    with STATE_LOCK:
        STATE["stop_requested"] = True
    add_log("Запрошена остановка...", persist=True)
    return jsonify({"ok": True})


@app.route("/api/clear", methods=["POST"])
def api_clear():
    with STATE_LOCK:
        STATE["logs"] = []
    sync_runtime_to_db()
    return jsonify({"ok": True})


@app.route("/api/status")
def api_status():
    with STATE_LOCK:
        return jsonify({
            "running": STATE["running"],
            "logs": list(STATE["logs"]),
            "stats": dict(STATE["stats"]),
            "accounts": build_accounts_cards(STATE["saved_sessions"]),
        })
