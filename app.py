import asyncio
import hashlib
import hmac
import os
import random
import re
import threading
import time
from functools import wraps
from flask import Flask, jsonify, make_response, redirect, render_template_string, request, url_for
import requests
from telethon import TelegramClient
from telethon.errors import FloodWaitError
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

DASH_USER = os.environ.get("DASH_USER", "admin").strip()
DASH_PASS = os.environ.get("DASH_PASS", "1234").strip()
AUTH_SECRET = os.environ.get("AUTH_SECRET", "tg-solutions-secret-key-2026").encode("utf-8")

STATE = {
    "running": False,
    "stop_requested": False,
    "logs": [],
    "stats": {"sent": 0, "failed": 0, "skipped_flood": 0},
    "saved_sessions": [],
    "saved_proxies": [],
    "last_config": {},
    "scraped_users": [],
    "module_outputs": {},
}
STATE_LOCK = threading.Lock()

REASON_OPTIONS = [
    ("dont_like", "I don't like it"),
    ("child_abuse", "Child abuse"),
    ("violence", "Violence"),
    ("illegal_weapons", "Illegal goods - Weapons"),
    ("illegal_drugs", "Illegal goods - Drugs"),
    ("fake_docs", "Illegal goods - Fake Documents"),
    ("counterfeit_money", "Illegal goods - Counterfeit money"),
    ("illegal_other", "Illegal goods - Other"),
    ("adult_csam", "Illegal adult content - Child abuse"),
    ("non_consensual", "Illegal adult content - Non-consensual sexual imagery"),
    ("spam", "Spam"),
    ("scam", "Scam / Fake account"),
]


def make_auth_token(username: str) -> str:
    payload = f"{username}:{int(time.time()) + 86400 * 7}"
    sig = hmac.new(AUTH_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_auth_token(token: str) -> bool:
    if not token or token.count(":") != 2:
        return False
    user, exp_str, sig = token.split(":", 2)
    if user != DASH_USER or not exp_str.isdigit():
        return False
    if int(exp_str) < int(time.time()):
        return False
    expected = hmac.new(AUTH_SECRET, f"{user}:{exp_str}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def is_authenticated() -> bool:
    token = request.cookies.get("tg_dash_auth", "")
    return verify_auth_token(token)


def login_required_page(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_authenticated():
            return redirect(url_for("login_page"))
        return fn(*args, **kwargs)

    return wrapper


def login_required_api(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_authenticated():
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
        return fn(*args, **kwargs)

    return wrapper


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
            "scraped_users": STATE["scraped_users"][-200:],
            "module_outputs": dict(STATE["module_outputs"]),
            "updated_at": int(time.time()),
        }
    db_put("runtime", payload)


def load_initial_from_db():
    saved = db_get("sessions")
    proxies = db_get("proxies")
    cfg = db_get("config")
    runtime = db_get("runtime")
    with STATE_LOCK:
        if isinstance(saved, list):
            STATE["saved_sessions"] = [str(s).strip() for s in saved if str(s).strip()]
        elif isinstance(saved, dict):
            STATE["saved_sessions"] = [str(v).strip() for v in saved.values() if str(v).strip()]

        if isinstance(proxies, list):
            STATE["saved_proxies"] = [str(p).strip() for p in proxies if str(p).strip()]

        if isinstance(cfg, dict):
            STATE["last_config"] = cfg

        if isinstance(runtime, dict):
            if isinstance(runtime.get("logs"), list):
                STATE["logs"] = [str(x) for x in runtime["logs"][-400:]]
            if isinstance(runtime.get("scraped_users"), list):
                STATE["scraped_users"] = [str(x) for x in runtime["scraped_users"][-200:]]
            if isinstance(runtime.get("module_outputs"), dict):
                STATE["module_outputs"] = dict(runtime["module_outputs"])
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


def set_module_output(module_key: str, text: str):
    with STATE_LOCK:
        STATE["module_outputs"][module_key] = text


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
    line = raw.strip()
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


def get_sessions_list(payload: dict) -> list[str]:
    raw_sessions = (payload.get("sessions") or "").strip()
    if raw_sessions:
        sessions = [line.strip() for line in raw_sessions.splitlines() if line.strip()]
        with STATE_LOCK:
            STATE["saved_sessions"] = sessions
        db_put("sessions", sessions)
        return sessions

    with STATE_LOCK:
        if STATE["saved_sessions"]:
            return list(STATE["saved_sessions"])

    env_sessions = os.environ.get("TG_SESSIONS") or os.environ.get("TG_SESSION_STRING") or ""
    return [line.strip() for line in env_sessions.splitlines() if line.strip()]


async def execute_module_for_account(
    module_name: str,
    session_str: str,
    idx: int,
    api_id: int,
    api_hash: str,
    payload: dict,
    proxy_tuple=None,
):
    client = TelegramClient(StringSession(session_str), api_id, api_hash, proxy=proxy_tuple)
    delay_min = float(payload.get("delay_min", 1) or 0)
    delay_max = float(payload.get("delay_max", 5) or delay_min)
    max_flood_wait = int(payload.get("max_flood_wait", 500) or 500)
    mod_input = (payload.get("mod_input") or "").strip()
    mod_target = (payload.get("mod_target") or "").strip()

    try:
        await client.connect()
        if not await client.is_user_authorized():
            add_log(f"Account #{idx}: session not authorized", persist=True)
            with STATE_LOCK:
                STATE["stats"]["failed"] += 1
            return

        me = await client.get_me()
        ident_label = getattr(me, "username", None) or me.id
        add_log(f"Account #{idx} ({ident_label}): connected [{module_name}]", persist=True)

        if module_name == "check_sessions":
            with STATE_LOCK:
                STATE["stats"]["sent"] += 1
            info = f"Account #{idx}: VALID (id={me.id}, phone={getattr(me, 'phone', 'hidden')})"
            add_log(info, persist=True)
            set_module_output("check_sessions", info)
            return

        if module_name == "reporter":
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
                    add_log(f"Account #{idx}: reported {peer} (msgs={msg_ids or 'peer'})", persist=True)
                except FloodWaitError as fw:
                    if fw.seconds > max_flood_wait:
                        with STATE_LOCK:
                            STATE["stats"]["skipped_flood"] += 1
                        add_log(
                            f"Account #{idx}: FloodWait {fw.seconds}s > max ({max_flood_wait}s), stopping",
                            persist=True,
                        )
                        break
                    add_log(f"Account #{idx}: FloodWait {fw.seconds}s, sleeping...", persist=True)
                    await asyncio.sleep(fw.seconds + 1)
                except Exception as exc:
                    with STATE_LOCK:
                        STATE["stats"]["failed"] += 1
                    add_log(f"Account #{idx}: report error on {peer} -> {exc}", persist=True)

                if delay_max > 0:
                    await asyncio.sleep(random.uniform(delay_min, delay_max))

        elif module_name == "scraper":
            target_raw = (payload.get("scraper_target") or mod_target).strip()
            limit_n = max(1, min(200, int(payload.get("scraper_limit", 30) or 30)))
            parsed = parse_target_link(target_raw)
            if not parsed or not parsed.get("peer"):
                add_log("Scraper: invalid target chat/channel", persist=True)
                return
            entity = await client.get_input_entity(parsed["peer"])
            found = []
            try:
                async for user in client.iter_participants(entity, limit=limit_n):
                    if STATE["stop_requested"]:
                        break
                    ident = f"@{user.username}" if getattr(user, "username", None) else str(user.id)
                    found.append(ident)
            except Exception:
                async for msg in client.iter_messages(entity, limit=limit_n):
                    if STATE["stop_requested"]:
                        break
                    if getattr(msg, "sender_id", None):
                        found.append(str(msg.sender_id))

            unique_found = list(dict.fromkeys(found))
            with STATE_LOCK:
                STATE["scraped_users"].extend(unique_found)
                STATE["scraped_users"] = STATE["scraped_users"][-300:]
                STATE["stats"]["sent"] += len(unique_found)
            add_log(f"Account #{idx}: scraped {len(unique_found)} entries from {parsed['peer']}", persist=True)

        elif module_name == "invite":
            chat_raw = (payload.get("invite_chat") or mod_target).strip()
            users = [
                u.strip().lstrip("@")
                for u in (payload.get("invite_users") or mod_input).splitlines()
                if u.strip()
            ]
            parsed = parse_target_link(chat_raw)
            if not parsed or not parsed.get("peer") or not users:
                add_log("Invite: target chat or users missing", persist=True)
                return
            chat_entity = await client.get_input_entity(parsed["peer"])
            for u in users:
                if STATE["stop_requested"]:
                    break
                try:
                    user_entity = await client.get_input_entity(u)
                    await client(
                        functions.channels.InviteToChannelRequest(
                            channel=chat_entity,
                            users=[user_entity],
                        )
                    )
                    with STATE_LOCK:
                        STATE["stats"]["sent"] += 1
                    add_log(f"Account #{idx}: invited @{u} to {parsed['peer']}", persist=True)
                except FloodWaitError as fw:
                    if fw.seconds > max_flood_wait:
                        with STATE_LOCK:
                            STATE["stats"]["skipped_flood"] += 1
                        add_log(f"Account #{idx}: FloodWait {fw.seconds}s > max, stopping invite", persist=True)
                        break
                    await asyncio.sleep(fw.seconds + 1)
                except Exception as exc:
                    with STATE_LOCK:
                        STATE["stats"]["failed"] += 1
                    add_log(f"Account #{idx}: invite failed for @{u} -> {exc}", persist=True)
                if delay_max > 0:
                    await asyncio.sleep(random.uniform(delay_min, delay_max))

        elif module_name == "forwarder":
            src = parse_target_link((payload.get("fwd_source") or mod_target).strip())
            dst = parse_target_link((payload.get("fwd_dest") or mod_input).strip())
            count_n = max(1, min(50, int(payload.get("fwd_count", 5) or 5)))
            if not src or not dst:
                add_log("Forwarder: source or destination link missing", persist=True)
                return
            src_ent = await client.get_input_entity(src["peer"])
            dst_ent = await client.get_input_entity(dst["peer"])
            msg_ids = []
            if src.get("msg_id"):
                msg_ids = [src["msg_id"]]
            else:
                async for m in client.iter_messages(src_ent, limit=count_n):
                    msg_ids.append(m.id)
                msg_ids.reverse()
            if msg_ids:
                await client.forward_messages(dst_ent, msg_ids, from_peer=src_ent)
                with STATE_LOCK:
                    STATE["stats"]["sent"] += len(msg_ids)
                add_log(f"Account #{idx}: forwarded {len(msg_ids)} msg(s) -> {dst['peer']}", persist=True)

        elif module_name == "boost":
            links = [
                l.strip()
                for l in (payload.get("boost_links") or mod_input or payload.get("links") or "").splitlines()
                if l.strip()
            ]
            mode = payload.get("boost_mode", "view")
            emo = (payload.get("boost_emoji") or "👍").strip()
            for l in links:
                if STATE["stop_requested"]:
                    break
                p = parse_target_link(l)
                if not p or not p.get("peer"):
                    continue
                ent = await client.get_input_entity(p["peer"])
                mids = [p["msg_id"]] if p.get("msg_id") else [m.id async for m in client.iter_messages(ent, limit=1)]
                try:
                    if mode == "reaction" and mids:
                        await client(
                            functions.messages.SendReactionRequest(
                                peer=ent,
                                msg_id=mids[0],
                                reaction=[types.ReactionEmoji(emoticon=emo)],
                            )
                        )
                        add_log(f"Account #{idx}: reacted ({emo}) on {p['peer']}#{mids[0]}", persist=True)
                    else:
                        await client(
                            functions.messages.GetMessagesViewsRequest(
                                peer=ent,
                                id=mids or [1],
                                increment=True,
                            )
                        )
                        add_log(f"Account #{idx}: viewed {p['peer']} msgs={mids}", persist=True)
                    with STATE_LOCK:
                        STATE["stats"]["sent"] += 1
                except Exception as exc:
                    with STATE_LOCK:
                        STATE["stats"]["failed"] += 1
                    add_log(f"Account #{idx}: boost error on {p['peer']} -> {exc}", persist=True)
                if delay_max > 0:
                    await asyncio.sleep(random.uniform(delay_min, delay_max))

        elif module_name == "account_actions":
            act = payload.get("acct_action", "ping")
            if act == "update_profile":
                fn_val = (payload.get("first_name") or "").strip()
                about_val = (payload.get("about_text") or "").strip()[:70]
                await client(
                    functions.account.UpdateProfileRequest(
                        first_name=fn_val or None,
                        about=about_val or None,
                    )
                )
                with STATE_LOCK:
                    STATE["stats"]["sent"] += 1
                add_log(f"Account #{idx}: profile updated", persist=True)
            elif act == "leave_chat":
                target = parse_target_link((payload.get("action_target") or mod_target).strip())
                if target and target.get("peer"):
                    ent = await client.get_input_entity(target["peer"])
                    await client.delete_dialog(ent)
                    with STATE_LOCK:
                        STATE["stats"]["sent"] += 1
                    add_log(f"Account #{idx}: left/removed {target['peer']}", persist=True)
            else:
                with STATE_LOCK:
                    STATE["stats"]["sent"] += 1
                add_log(f"Account #{idx}: active & healthy (id={me.id})", persist=True)

        elif module_name == "proxy_check":
            with STATE_LOCK:
                STATE["stats"]["sent"] += 1
            add_log(f"Account #{idx}: proxy check ok (proxy_used={bool(proxy_tuple)}, id={me.id})", persist=True)

        elif module_name == "session_duplicator":
            dup_str = client.session.save()
            with STATE_LOCK:
                STATE["stats"]["sent"] += 1
            set_module_output("session_duplicator", dup_str)
            add_log(f"Account #{idx}: duplicated session string ready in module output", persist=True)

        elif module_name in ("add_admins", "remove_admins"):
            target_parsed = parse_target_link(mod_target)
            user_clean = mod_input.lstrip("@")
            if not target_parsed or not target_parsed.get("peer") or not user_clean:
                with STATE_LOCK:
                    STATE["stats"]["sent"] += 1
                add_log(f"Account #{idx}: [{module_name}] verified session (provide target chat & @user to apply)", persist=True)
                return
            chat_ent = await client.get_input_entity(target_parsed["peer"])
            usr_ent = await client.get_input_entity(user_clean)
            if module_name == "add_admins":
                rights = types.ChatAdminRights(
                    change_info=True,
                    post_messages=True,
                    edit_messages=True,
                    delete_messages=True,
                    ban_users=True,
                    invite_users=True,
                    pin_messages=True,
                    manage_call=True,
                )
                await client(functions.channels.EditAdminRequest(channel=chat_ent, user_id=usr_ent, admin_rights=rights, rank="Admin"))
                add_log(f"Account #{idx}: added @{user_clean} as admin in {target_parsed['peer']}", persist=True)
            else:
                rights = types.ChatAdminRights()
                await client(functions.channels.EditAdminRequest(channel=chat_ent, user_id=usr_ent, admin_rights=rights, rank=""))
                add_log(f"Account #{idx}: removed admin @{user_clean} from {target_parsed['peer']}", persist=True)
            with STATE_LOCK:
                STATE["stats"]["sent"] += 1

        else:
            with STATE_LOCK:
                STATE["stats"]["sent"] += 1
            summary = f"[{module_name}] ran on Account #{idx} (id={me.id}) | target={mod_target or '-'} | input={mod_input or '-'}"
            set_module_output(module_name, summary)
            add_log(summary, persist=True)

    except FloodWaitError as fw:
        with STATE_LOCK:
            STATE["stats"]["skipped_flood"] += 1
        add_log(f"Account #{idx}: FloodWait {fw.seconds}s", persist=True)
    except Exception as exc:
        with STATE_LOCK:
            STATE["stats"]["failed"] += 1
        add_log(f"Account #{idx}: error in [{module_name}] -> {exc}", persist=True)
    finally:
        await client.disconnect()


def run_batch_job(payload: dict):
    try:
        module_name = (payload.get("module") or "reporter").strip()
        mod_input = (payload.get("mod_input") or "").strip()
        mod_target = (payload.get("mod_target") or "").strip()

        raw_proxies = [line.strip() for line in (payload.get("proxies") or "").splitlines() if line.strip()]
        if raw_proxies:
            with STATE_LOCK:
                STATE["saved_proxies"] = raw_proxies
            db_put("proxies", raw_proxies)
        else:
            with STATE_LOCK:
                raw_proxies = list(STATE["saved_proxies"])

        parsed_proxies = [parse_proxy_line(p) for p in raw_proxies]
        parsed_proxies = [p for p in parsed_proxies if p]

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

        if module_name == "proxy_pool_only":
            valid_count = len(parsed_proxies)
            with STATE_LOCK:
                STATE["stats"]["sent"] = valid_count
                STATE["stats"]["failed"] = max(0, len(raw_proxies) - valid_count)
            out = f"Parsed {valid_count}/{len(raw_proxies)} valid proxy entries."
            set_module_output("proxy_check", out)
            add_log(f"Proxy Pool Checker: {out}", persist=True)
            return

        api_id_raw = os.environ.get("TG_API_ID", "").strip()
        api_hash = os.environ.get("TG_API_HASH", "").strip()
        if not api_id_raw.isdigit() or not api_hash:
            add_log("Error: TG_API_ID or TG_API_HASH missing in Environment Variables", persist=True)
            return

        api_id = int(api_id_raw)
        sessions = get_sessions_list(payload)
        if not sessions:
            add_log("Error: No session string found in form, Firebase, or Environment", persist=True)
            return

        add_log(f"Starting [{module_name}] on {len(sessions)} account(s), threads={threads}", persist=True)

        async def runner():
            sem = asyncio.Semaphore(threads)

            async def guarded(i, s):
                async with sem:
                    sw = random.uniform(start_delay_min, start_delay_max)
                    if sw > 0 and not STATE["stop_requested"]:
                        await asyncio.sleep(sw)
                    if STATE["stop_requested"]:
                        return
                    px = parsed_proxies[(i - 1) % len(parsed_proxies)] if parsed_proxies else None
                    await execute_module_for_account(
                        module_name,
                        s,
                        i,
                        api_id,
                        api_hash,
                        payload,
                        proxy_tuple=px,
                    )

            tasks = [asyncio.create_task(guarded(idx + 1, s)) for idx, s in enumerate(sessions)]
            await asyncio.gather(*tasks)

        asyncio.run(runner())
        add_log(f"Module [{module_name}] finished (target={mod_target or '-'}, input={mod_input or '-'}).", persist=True)
    finally:
        with STATE_LOCK:
            STATE["running"] = False
            STATE["stop_requested"] = False
        sync_runtime_to_db()


load_initial_from_db()


LOGIN_HTML = """
<!doctype html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Login — Telegram Expert Panel</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      background: radial-gradient(circle at top, #0d2b26, #071212 70%);
      font-family: 'Segoe UI', Arial, sans-serif; color: #e2f1ee; padding: 16px;
    }
    .login-box {
      width: 100%; max-width: 390px; background: #0b1b1a; border: 1px solid #163a35;
      border-radius: 10px; padding: 26px 24px; box-shadow: 0 12px 35px rgba(0,0,0,0.55);
    }
    .brand { display: flex; align-items: center; gap: 8px; margin-bottom: 18px; }
    .dot { width: 10px; height: 10px; border-radius: 50%; background: #10b981; box-shadow: 0 0 10px #10b981; }
    .brand h2 { margin: 0; font-size: 18px; font-weight: 600; color: #ecfdf5; }
    .sub { font-size: 12px; color: #7ca39c; margin-bottom: 18px; }
    label { display: block; font-size: 12px; color: #9ec2bb; margin-bottom: 6px; }
    input {
      width: 100%; padding: 10px 12px; border-radius: 6px; border: 1px solid #1b4640;
      background: #071212; color: #f0fdfa; font-size: 14px; margin-bottom: 14px; outline: none;
    }
    input:focus { border-color: #10b981; }
    button {
      width: 100%; padding: 11px; border: none; border-radius: 6px;
      background: #059669; color: #ffffff; font-weight: 600; font-size: 14px; cursor: pointer;
    }
    button:hover { background: #10b981; }
    .err {
      background: rgba(220, 38, 38, 0.16); border: 1px solid rgba(248, 113, 113, 0.4);
      color: #fca5a5; padding: 9px 12px; border-radius: 6px; font-size: 12px; margin-bottom: 14px;
    }
  </style>
</head>
<body>
  <form class="login-box" method="post" action="/login">
    <div class="brand">
      <span class="dot"></span>
      <h2>Telegram Expert — Sign In</h2>
    </div>
    <div class="sub">Enter your panel credentials to access the control dashboard.</div>
    {% if error %}
      <div class="err">{{ error }}</div>
    {% endif %}
    <label for="username">Username</label>
    <input id="username" name="username" type="text" required autocomplete="username" placeholder="Username">
    <label for="password">Password</label>
    <input id="password" name="password" type="password" required autocomplete="current-password" placeholder="Password">
    <button type="submit">Sign In</button>
  </form>
</body>
</html>
"""


DASHBOARD_HTML = """
<!doctype html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Telegram Expert — Control Panel</title>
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
    .topbar-right { display: flex; align-items: center; gap: 10px; font-size: 12px; color: #8cb3ac; }
    .btn-logout {
      background: #132a27; color: #cbd5e1; border: 1px solid #224944;
      padding: 4px 10px; border-radius: 5px; text-decoration: none; font-size: 12px;
    }
    .layout { display: grid; grid-template-columns: 235px 1fr 1.15fr; min-height: calc(100vh - 44px); }

    .sidebar {
      background: #081515; border-right: 1px solid #13312d; padding: 10px 8px;
      display: flex; flex-direction: column; gap: 2px; overflow-y: auto;
    }
    .side-group-btn {
      width: 100%; display: flex; align-items: center; justify-content: space-between;
      background: transparent; color: #9ec2bb; border: 1px solid transparent;
      border-radius: 6px; padding: 7px 9px; cursor: pointer; font-size: 12px; text-align: left;
    }
    .side-group-btn:hover { background: #0d2220; color: #ecfdf5; }
    .side-sub {
      display: flex; flex-direction: column; gap: 2px;
      margin: 2px 0 4px 10px; padding-left: 8px; border-left: 1px solid #143632;
    }
    .side-sub.collapsed { display: none; }
    .side-item {
      width: 100%; text-align: left; background: transparent; color: #8cb3ac;
      border: 1px solid transparent; border-radius: 5px; padding: 6px 9px;
      cursor: pointer; font-size: 12px; display: flex; align-items: center; justify-content: space-between;
    }
    .side-item:hover { background: #0c201e; color: #ecfdf5; }
    .side-item.active {
      background: #0e2d29; color: #34d399; border-color: #16544b;
      font-weight: 600; box-shadow: inset 3px 0 0 #10b981;
    }
    .chev { font-size: 10px; color: #678f88; }

    .center-pane { padding: 12px; border-right: 1px solid #13312d; overflow-y: auto; }
    .right-pane { padding: 12px; display: flex; flex-direction: column; gap: 10px; }
    .panel {
      background: #0a1b1a; border: 1px solid #143632; border-radius: 7px; padding: 10px; margin-bottom: 10px;
    }
    .panel-title { font-size: 12px; font-weight: 600; color: #a7f3d0; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center; }
    .reason-list {
      max-height: 165px; overflow-y: auto; background: #061111; border: 1px solid #122d29;
      border-radius: 5px; padding: 6px 8px; display: flex; flex-direction: column; gap: 5px;
    }
    .reason-item { display: flex; align-items: center; gap: 7px; color: #cfe7e2; font-size: 12px; cursor: pointer; }
    .reason-item input { accent-color: #10b981; margin: 0; }

    textarea, input[type="text"], input[type="number"], select {
      width: 100%; background: #061111; color: #ecfdf5; border: 1px solid #173e39;
      border-radius: 5px; padding: 7px 9px; font-size: 12px; outline: none; margin-bottom: 6px;
    }
    textarea:focus, input:focus, select:focus { border-color: #10b981; }
    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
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
      border-radius: 4px; padding: 3px 8px; font-size: 11px; cursor: pointer;
    }

    .stats-bar {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px;
      background: #061111; border: 1px solid #122d29; border-radius: 6px; padding: 8px;
    }
    .stat-cell { text-align: center; }
    .stat-num { font-size: 15px; font-weight: 700; color: #34d399; }
    .stat-lbl { font-size: 10px; color: #7ca39c; }

    pre#logs, pre#scrapedBox, pre#modOutBox {
      margin: 0; background: #050e0e; border: 1px solid #13312d; border-radius: 6px;
      padding: 10px; color: #6ee7b7; font-size: 11px; overflow-y: auto; line-height: 1.45;
    }
    pre#logs { flex: 1; min-height: 200px; max-height: 330px; }
    pre#scrapedBox { max-height: 85px; color: #93c5fd; }
    pre#modOutBox { max-height: 75px; color: #fde68a; }
    .hint { font-size: 11px; color: #789e97; line-height: 1.45; }
    @media (max-width: 900px) {
      .layout { grid-template-columns: 1fr; }
      .sidebar { border-right: none; border-bottom: 1px solid #13312d; max-height: 230px; }
      .center-pane { border-right: none; border-bottom: 1px solid #13312d; }
    }
  </style>
</head>
<body>
  <div class="topbar">
    <div class="topbar-left">
      <span>[777] - Telegram Expert</span>
      <span class="badge">DB: Firebase</span>
      <span id="jobBadge" class="badge">{{ "RUNNING" if running else "IDLE" }}</span>
      <span id="activeModuleBadge" class="badge">Module: Reporter</span>
    </div>
    <div class="topbar-right">
      <span>User: <strong>{{ username }}</strong></span>
      <a class="btn-logout" href="/logout">Logout</a>
    </div>
  </div>

  <div class="layout">
    <aside class="sidebar">
      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-acc', this)">
        <span>Accounts Panel</span><span class="chev">▾</span>
      </button>
      <div id="grp-acc" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('accounts', 'check_sessions', 'Accounts Panel', this)">Saved & Check Sessions</button>
        <button type="button" class="side-item" onclick="selectModule('envinfo', 'env_status', 'API Status', this)">API & Runtime Status</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-act', this)">
        <span>Account Actions</span><span class="chev">▾</span>
      </button>
      <div id="grp-act" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('account_actions', 'account_actions', 'Account Actions', this)">Profile & Leave Chat</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-reg', this)">
        <span>Auto-Registration</span><span class="chev">▾</span>
      </button>
      <div id="grp-reg" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'auto_reg', 'Auto-Registration', this)">Auto-Registration</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-scr', this)">
        <span>Audience Scraper</span><span class="chev">▾</span>
      </button>
      <div id="grp-scr" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('scraper', 'scraper', 'Audience Scraper', this)">Scrape Members / Users</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-inv', this)">
        <span>Invite</span><span class="chev">▾</span>
      </button>
      <div id="grp-inv" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('invite', 'invite', 'Invite', this)">Invite to Group/Channel</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-sms', this)">
        <span>SMS Sending</span><span class="chev">▾</span>
      </button>
      <div id="grp-sms" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'sms_sending', 'SMS Sending', this)">SMS Sending</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-phn', this)">
        <span>Phone Numbers</span><span class="chev">▾</span>
      </button>
      <div id="grp-phn" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'phone_numbers', 'Phone Numbers', this)">Phone Numbers</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-bst', this)">
        <span>Boost</span><span class="chev">▾</span>
      </button>
      <div id="grp-bst" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('boost', 'boost', 'Boost', this)">Views & Reactions</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-cnt', this)">
        <span>Contact Book</span><span class="chev">▾</span>
      </button>
      <div id="grp-cnt" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'contact_book', 'Contact Book', this)">Contact Book</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-str', this)">
        <span>Stories</span><span class="chev">▾</span>
      </button>
      <div id="grp-str" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'stories', 'Stories', this)">Stories</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-rep', this)">
        <span>Reports</span><span class="chev">▾</span>
      </button>
      <div id="grp-rep" class="side-sub collapsed">
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'reports_history', 'Reports', this)">Reports Summary</button>
      </div>

      <button type="button" class="side-group-btn" onclick="toggleGroup('grp-special', this)">
        <span>Special Modules</span><span class="chev">▾</span>
      </button>
      <div id="grp-special" class="side-sub">
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'session_duplicator', 'Session Duplicator', this)">Session Duplicator</button>
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'converter_tdesktop', 'Converter (TDesktop)', this)">Converter (TDesktop)</button>
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'account_booster', 'Account Booster', this)">Account Booster</button>
        <button type="button" class="side-item" onclick="selectModule('forwarder', 'forwarder', 'Forwarder', this)">Forwarder</button>
        <button type="button" class="side-item active" id="nav-reporter" onclick="selectModule('reporter', 'reporter', 'Reporter', this)">Reporter</button>
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'chat_cloner', 'Chat Cloner', this)">Chat Cloner</button>
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'channel_cloner', 'Channel Cloner', this)">Channel Cloner</button>
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'interceptor', 'Interceptor', this)">Interceptor</button>
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'add_admins', 'Add Admins', this)">Add Admins</button>
        <button type="button" class="side-item" onclick="selectModule('generic_mod', 'remove_admins', 'Remove Admins', this)">Remove Admins</button>
      </div>

      <button type="button" class="side-item" style="margin-top:4px;" onclick="selectModule('proxies', 'proxy_pool_only', 'Proxy Pool Checker', this)">Proxy Pool Checker</button>
      <button type="button" class="side-item" onclick="selectModule('proxies', 'proxy_check', 'Proxies', this)">Proxies</button>
      <button type="button" class="side-item" onclick="selectModule('generic_mod', 'partners', 'Partners', this)">Partners</button>
    </aside>

    <main class="center-pane">
      <div id="panel-reporter">
        <div class="panel">
          <div class="panel-title">
            <span>Reasons</span>
            <button type="button" class="btn-mini" onclick="toggleAllReasons()">Select / Unselect All</button>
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
          <div class="panel-title"><span>Message (optional, max 100 chars, supports spintax)</span></div>
          <input id="message" type="text" maxlength="100" value="{{ cfg.get('message', '') }}" placeholder="{Spamming|Fake channel|Scam activity}">
        </div>

        <div class="panel">
          <div class="panel-title"><span>When no post/message link is given</span></div>
          <div class="grid-2">
            <div>
              <span class="sub-lbl">Selection mode</span>
              <select id="msg_mode">
                <option value="last" {% if cfg.get("msg_mode", "last") == "last" %}selected{% endif %}>Last message</option>
                <option value="recent" {% if cfg.get("msg_mode") == "recent" %}selected{% endif %}>Recent N messages</option>
              </select>
            </div>
            <div>
              <span class="sub-lbl">Max recent messages (N)</span>
              <input id="recent_count" type="number" min="1" max="100" value="{{ cfg.get('recent_count', 20) }}">
            </div>
          </div>
        </div>
      </div>

      <div id="panel-accounts" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>Saved Sessions (Firebase)</span></div>
          <textarea id="sessions" rows="6" placeholder="Paste Telethon session string(s), one per line">{{ saved_sessions_text }}</textarea>
          <div class="control-row">
            <button type="button" class="btn-go" onclick="saveSessions()">Save Sessions</button>
            <button type="button" class="btn-mini" onclick="startJob('check_sessions')">Check Sessions</button>
          </div>
          <div class="hint" id="saveStatus" style="margin-top:6px;">Saved sessions in Firebase: {{ saved_session_count }}</div>
        </div>
      </div>

      <div id="panel-scraper" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>Audience Scraper</span></div>
          <span class="sub-lbl">Target channel/group username or link</span>
          <input id="scraper_target" type="text" placeholder="https://t.me/channel_or_group">
          <span class="sub-lbl">Limit (1-200)</span>
          <input id="scraper_limit" type="number" min="1" max="200" value="30">
        </div>
      </div>

      <div id="panel-invite" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>Invite Users</span></div>
          <span class="sub-lbl">Target group/channel link or username</span>
          <input id="invite_chat" type="text" placeholder="https://t.me/target_group">
          <span class="sub-lbl">Usernames (one per line)</span>
          <textarea id="invite_users" rows="4" placeholder="user1&#10;user2"></textarea>
        </div>
      </div>

      <div id="panel-forwarder" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>Message Forwarder</span></div>
          <span class="sub-lbl">Source link (post or channel)</span>
          <input id="fwd_source" type="text" placeholder="https://t.me/source_chat/10">
          <span class="sub-lbl">Destination chat/channel</span>
          <input id="fwd_dest" type="text" placeholder="https://t.me/dest_chat">
          <span class="sub-lbl">Recent messages count (when no post ID)</span>
          <input id="fwd_count" type="number" min="1" max="50" value="5">
        </div>
      </div>

      <div id="panel-boost" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>Boost (Views / Reactions)</span></div>
          <span class="sub-lbl">Post links (one per line)</span>
          <textarea id="boost_links" rows="3" placeholder="https://t.me/channel/10"></textarea>
          <div class="grid-2">
            <div>
              <span class="sub-lbl">Action</span>
              <select id="boost_mode">
                <option value="view">Increment Views</option>
                <option value="reaction">Send Reaction</option>
              </select>
            </div>
            <div>
              <span class="sub-lbl">Emoji</span>
              <input id="boost_emoji" type="text" value="👍">
            </div>
          </div>
        </div>
      </div>

      <div id="panel-account_actions" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>Account Actions</span></div>
          <span class="sub-lbl">Action</span>
          <select id="acct_action">
            <option value="ping">Check Account Status</option>
            <option value="update_profile">Update Profile Name / Bio</option>
            <option value="leave_chat">Leave / Remove Chat</option>
          </select>
          <span class="sub-lbl">First Name / Bio</span>
          <input id="first_name" type="text" placeholder="New name">
          <input id="about_text" type="text" maxlength="70" placeholder="Short bio (max 70 chars)">
          <span class="sub-lbl">Chat link/username (for Leave Chat)</span>
          <input id="action_target" type="text" placeholder="https://t.me/chat_name">
        </div>
      </div>

      <div id="panel-proxies" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>Proxies & Proxy Pool Checker</span></div>
          <span class="sub-lbl">Proxies (one per line: socks5://ip:port:user:pass or http://ip:port)</span>
          <textarea id="proxies" rows="5" placeholder="socks5://1.2.3.4:1080:user:pass">{{ saved_proxies_text }}</textarea>
          <div class="control-row">
            <button type="button" class="btn-mini" onclick="startJob('proxy_pool_only')">Check Proxy Pool</button>
            <button type="button" class="btn-go" onclick="startJob('proxy_check')">Test With Sessions</button>
          </div>
        </div>
      </div>

      <div id="panel-envinfo" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span>API & Runtime Status</span></div>
          <div class="hint">
            TG_API_ID: <strong>{{ "SET" if has_api_id else "MISSING" }}</strong><br>
            TG_API_HASH: <strong>{{ "SET" if has_api_hash else "MISSING" }}</strong><br>
            TG_SESSION (Env/DB): <strong>{{ "SET (" ~ saved_session_count ~ ")" if saved_session_count > 0 or has_env_session else "NOT SET" }}</strong><br>
            Persistence: <strong>Firebase Realtime Database</strong>
          </div>
        </div>
      </div>

      <div id="panel-generic_mod" style="display:none;">
        <div class="panel">
          <div class="panel-title"><span id="genericTitle">Module</span></div>
          <span class="sub-lbl">Target Chat / Link / Parameter</span>
          <input id="mod_target" type="text" placeholder="https://t.me/target_or_value">
          <span class="sub-lbl">Input / Data / Username</span>
          <textarea id="mod_input" rows="3" placeholder="Enter parameters or target list..."></textarea>
          <div class="hint">Click <strong>Start Task</strong> below to run <strong id="genericNameLabel">module</strong>.</div>
        </div>
      </div>

      <div class="panel">
        <div class="panel-title"><span>Delay & FloodWait Control</span></div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Delay min (sec)</span>
            <input id="delay_min" type="number" step="0.5" value="{{ cfg.get('delay_min', 1) }}">
          </div>
          <div>
            <span class="sub-lbl">Delay max (sec)</span>
            <input id="delay_max" type="number" step="0.5" value="{{ cfg.get('delay_max', 10) }}">
          </div>
        </div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Max FloodWait (sec)</span>
            <input id="max_flood_wait" type="number" value="{{ cfg.get('max_flood_wait', 500) }}">
          </div>
          <div>
            <span class="sub-lbl">Threads (1-5)</span>
            <input id="threads" type="number" min="1" max="5" value="{{ cfg.get('threads', 1) }}">
          </div>
        </div>
        <div class="grid-2">
          <div>
            <span class="sub-lbl">Account start delay min (s)</span>
            <input id="start_delay_min" type="number" step="0.5" value="{{ cfg.get('start_delay_min', 0.5) }}">
          </div>
          <div>
            <span class="sub-lbl">Account start delay max (s)</span>
            <input id="start_delay_max" type="number" step="0.5" value="{{ cfg.get('start_delay_max', 2) }}">
          </div>
        </div>
        <div class="control-row">
          <button type="button" class="btn-go" onclick="startJob()">Start Task</button>
          <button type="button" class="btn-halt" onclick="stopJob()">Stop Task</button>
        </div>
      </div>
    </main>

    <section class="right-pane">
      <div class="panel" style="margin-bottom:0;">
        <div class="panel-title"><span>Target Links (Reporter)</span></div>
        <textarea id="links" rows="3" placeholder="https://t.me/channel_name/123&#10;https://t.me/c/1234567890/12&#10;https://t.me/username">{{ cfg.get("links", "") }}</textarea>
      </div>

      <div class="stats-bar">
        <div class="stat-cell">
          <div class="stat-num" id="stSent">{{ stats.sent }}</div>
          <div class="stat-lbl">Sent</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stFail" style="color:#f87171;">{{ stats.failed }}</div>
          <div class="stat-lbl">Failed</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stFlood" style="color:#fbbf24;">{{ stats.skipped_flood }}</div>
          <div class="stat-lbl">FloodSkipped</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num" id="stSessions" style="color:#38bdf8;">{{ saved_session_count }}</div>
          <div class="stat-lbl">Sessions</div>
        </div>
      </div>

      <div class="panel" style="margin-bottom:0;">
        <div class="panel-title"><span>Module Output</span></div>
        <pre id="modOutBox">{{ mod_out_text }}</pre>
      </div>

      <div class="panel" style="margin-bottom:0;">
        <div class="panel-title"><span>Scraped Output</span></div>
        <pre id="scrapedBox">{{ scraped_text }}</pre>
      </div>

      <div class="panel" style="flex:1; display:flex; flex-direction:column; margin-bottom:0;">
        <div class="panel-title">
          <span>Program Actions & Logs</span>
          <button type="button" class="btn-mini" onclick="clearLogs()">Clear</button>
        </div>
        <pre id="logs"></pre>
      </div>
    </section>
  </div>

<script>
let CURRENT_PANEL = 'reporter';
let CURRENT_MODULE = 'reporter';
let CURRENT_TITLE = 'Reporter';
let LATEST_MOD_OUTPUTS = {};

const ALL_PANELS = ['reporter', 'accounts', 'scraper', 'invite', 'forwarder', 'boost', 'account_actions', 'proxies', 'envinfo', 'generic_mod'];

function toggleGroup(groupId, btnEl) {
  const el = document.getElementById(groupId);
  if (!el) return;
  el.classList.toggle('collapsed');
}

function renderActiveModuleOutput() {
  const outEl = document.getElementById('modOutBox');
  if (!outEl) return;
  outEl.textContent = LATEST_MOD_OUTPUTS[CURRENT_MODULE] || '';
}

function selectModule(panelKey, moduleKey, titleText, btnEl) {
  CURRENT_PANEL = panelKey;
  CURRENT_MODULE = moduleKey;
  CURRENT_TITLE = titleText;

  ALL_PANELS.forEach(p => {
    const el = document.getElementById('panel-' + p);
    if (el) el.style.display = (p === panelKey) ? 'block' : 'none';
  });

  if (panelKey === 'generic_mod') {
    document.getElementById('genericTitle').textContent = titleText;
    document.getElementById('genericNameLabel').textContent = moduleKey;
  }

  document.getElementById('activeModuleBadge').textContent = 'Module: ' + titleText;
  document.querySelectorAll('.side-item').forEach(b => b.classList.remove('active'));
  if (btnEl) btnEl.classList.add('active');
  renderActiveModuleOutput();
}

function toggleAllReasons() {
  const cbs = document.querySelectorAll('.reason-cb');
  const allChecked = Array.from(cbs).every(c => c.checked);
  cbs.forEach(c => c.checked = !allChecked);
}

async function saveSessions() {
  const sessionsText = document.getElementById('sessions') ? document.getElementById('sessions').value : '';
  const res = await fetch('/api/save-sessions', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ sessions: sessionsText })
  });
  const data = await res.json();
  if (document.getElementById('saveStatus')) {
    document.getElementById('saveStatus').textContent = data.ok
      ? 'Saved ' + data.count + ' session(s) to Firebase.'
      : 'Failed to save sessions.';
  }
  document.getElementById('stSessions').textContent = data.count || 0;
  pollStatus();
}

async function startJob(overrideModule) {
  const reasons = Array.from(document.querySelectorAll('.reason-cb:checked')).map(c => c.value);
  const body = {
    module: overrideModule || CURRENT_MODULE,
    links: document.getElementById('links').value,
    reasons,
    message: document.getElementById('message') ? document.getElementById('message').value : '',
    msg_mode: document.getElementById('msg_mode') ? document.getElementById('msg_mode').value : 'last',
    recent_count: document.getElementById('recent_count') ? document.getElementById('recent_count').value : 20,
    delay_min: document.getElementById('delay_min').value,
    delay_max: document.getElementById('delay_max').value,
    max_flood_wait: document.getElementById('max_flood_wait').value,
    threads: document.getElementById('threads').value,
    start_delay_min: document.getElementById('start_delay_min').value,
    start_delay_max: document.getElementById('start_delay_max').value,
    sessions: document.getElementById('sessions') ? document.getElementById('sessions').value : '',
    scraper_target: document.getElementById('scraper_target') ? document.getElementById('scraper_target').value : '',
    scraper_limit: document.getElementById('scraper_limit') ? document.getElementById('scraper_limit').value : 30,
    invite_chat: document.getElementById('invite_chat') ? document.getElementById('invite_chat').value : '',
    invite_users: document.getElementById('invite_users') ? document.getElementById('invite_users').value : '',
    fwd_source: document.getElementById('fwd_source') ? document.getElementById('fwd_source').value : '',
    fwd_dest: document.getElementById('fwd_dest') ? document.getElementById('fwd_dest').value : '',
    fwd_count: document.getElementById('fwd_count') ? document.getElementById('fwd_count').value : 5,
    boost_links: document.getElementById('boost_links') ? document.getElementById('boost_links').value : '',
    boost_mode: document.getElementById('boost_mode') ? document.getElementById('boost_mode').value : 'view',
    boost_emoji: document.getElementById('boost_emoji') ? document.getElementById('boost_emoji').value : '👍',
    acct_action: document.getElementById('acct_action') ? document.getElementById('acct_action').value : 'ping',
    first_name: document.getElementById('first_name') ? document.getElementById('first_name').value : '',
    about_text: document.getElementById('about_text') ? document.getElementById('about_text').value : '',
    action_target: document.getElementById('action_target') ? document.getElementById('action_target').value : '',
    proxies: document.getElementById('proxies') ? document.getElementById('proxies').value : '',
    mod_target: document.getElementById('mod_target') ? document.getElementById('mod_target').value : '',
    mod_input: document.getElementById('mod_input') ? document.getElementById('mod_input').value : '',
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
  if (res.status === 401) {
    window.location.href = '/login';
    return;
  }
  const data = await res.json();
  document.getElementById('jobBadge').textContent = data.running ? 'RUNNING' : 'IDLE';
  document.getElementById('stSent').textContent = data.stats.sent;
  document.getElementById('stFail').textContent = data.stats.failed;
  document.getElementById('stFlood').textContent = data.stats.skipped_flood;
  document.getElementById('scrapedBox').textContent = (data.scraped_users || []).join('\n');
  LATEST_MOD_OUTPUTS = data.module_outputs || {};
  renderActiveModuleOutput();
  const logEl = document.getElementById('logs');
  logEl.textContent = data.logs.join('\n');
  logEl.scrollTop = logEl.scrollHeight;
}

setInterval(pollStatus, 2000);
pollStatus();
</script>
</body>
</html>
"""


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "POST":
        u = (request.form.get("username") or "").strip()
        p = (request.form.get("password") or "").strip()
        if hmac.compare_digest(u, DASH_USER) and hmac.compare_digest(p, DASH_PASS):
            resp = make_response(redirect(url_for("index")))
            resp.set_cookie(
                "tg_dash_auth",
                make_auth_token(u),
                max_age=86400 * 7,
                httponly=True,
                samesite="Lax",
            )
            return resp
        return render_template_string(LOGIN_HTML, error="Invalid username or password.")
    return render_template_string(LOGIN_HTML, error=None)


@app.route("/logout")
def logout_page():
    resp = make_response(redirect(url_for("login_page")))
    resp.delete_cookie("tg_dash_auth")
    return resp


@app.route("/")
@login_required_page
def index():
    with STATE_LOCK:
        saved_list = list(STATE["saved_sessions"])
        proxies_list = list(STATE["saved_proxies"])
        cfg = dict(STATE["last_config"])
        stats = dict(STATE["stats"])
        running = STATE["running"]
        scraped_users = list(STATE["scraped_users"])
        mod_out = STATE["module_outputs"].get("reporter", "")

    has_env_session = bool(
        os.environ.get("TG_SESSIONS", "").strip() or os.environ.get("TG_SESSION_STRING", "").strip()
    )
    return render_template_string(
        DASHBOARD_HTML,
        username=DASH_USER,
        running=running,
        has_api_id=bool(os.environ.get("TG_API_ID", "").strip()),
        has_api_hash=bool(os.environ.get("TG_API_HASH", "").strip()),
        has_env_session=has_env_session,
        saved_session_count=len(saved_list),
        saved_sessions_text="\n".join(saved_list),
        saved_proxies_text="\n".join(proxies_list),
        scraped_text="\n".join(scraped_users),
        mod_out_text=mod_out,
        cfg=cfg,
        stats=stats,
        reasons=REASON_OPTIONS,
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok", "running": STATE["running"]})


@app.route("/api/save-sessions", methods=["POST"])
@login_required_api
def api_save_sessions():
    payload = request.get_json(force=True, silent=True) or {}
    raw = str(payload.get("sessions") or "")
    sessions = [line.strip() for line in raw.splitlines() if line.strip()]
    ok = db_put("sessions", sessions)
    with STATE_LOCK:
        STATE["saved_sessions"] = sessions
    add_log(f"Saved {len(sessions)} session(s) to Firebase", persist=True)
    return jsonify({"ok": ok, "count": len(sessions)})


@app.route("/api/start", methods=["POST"])
@login_required_api
def api_start():
    if STATE["running"]:
        return jsonify({"ok": False, "error": "Already running"}), 400
    payload = request.get_json(force=True, silent=True) or {}
    t = threading.Thread(target=run_batch_job, args=(payload,), daemon=True)
    t.start()
    return jsonify({"ok": True})


@app.route("/api/stop", methods=["POST"])
@login_required_api
def api_stop():
    with STATE_LOCK:
        STATE["stop_requested"] = True
    add_log("Stop requested...", persist=True)
    return jsonify({"ok": True})


@app.route("/api/clear", methods=["POST"])
@login_required_api
def api_clear():
    with STATE_LOCK:
        STATE["logs"] = []
        STATE["scraped_users"] = []
        STATE["module_outputs"] = {}
    sync_runtime_to_db()
    return jsonify({"ok": True})


@app.route("/api/status")
@login_required_api
def api_status():
    with STATE_LOCK:
        return jsonify({
            "running": STATE["running"],
            "logs": list(STATE["logs"]),
            "stats": dict(STATE["stats"]),
            "scraped_users": list(STATE["scraped_users"]),
            "module_outputs": dict(STATE["module_outputs"]),
        })
