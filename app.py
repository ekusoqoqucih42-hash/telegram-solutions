import os
import asyncio
import threading
import requests
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.account import ReportPeerRequest
from telethon.tl.types import (
    InputReportReasonSpam,
    InputReportReasonViolence,
    InputReportReasonPornography,
    InputReportReasonChildAbuse,
    InputReportReasonCopyright,
    InputReportReasonIllegalDrugs,
    InputReportReasonPersonalDetails,
    InputReportReasonOther,
)

app = Flask(__name__)
CORS(app)

FIREBASE_DB_URL = "https://my-solutions-124d4-default-rtdb.asia-southeast1.firebasedatabase.app"

REASON_MAP = {
    "spam": InputReportReasonSpam(),
    "violence": InputReportReasonViolence(),
    "adult": InputReportReasonPornography(),
    "child": InputReportReasonChildAbuse(),
    "copyright": InputReportReasonCopyright(),
    "illegal": InputReportReasonIllegalDrugs(),
    "personal": InputReportReasonPersonalDetails(),
    "other": InputReportReasonOther(),
}


def get_firebase_config():
    try:
        env_res = requests.get(f"{FIREBASE_DB_URL}/env_vars.json", timeout=10).json() or {}
        acc_res = requests.get(f"{FIREBASE_DB_URL}/accounts.json", timeout=10).json() or []
        return env_res, acc_res
    except Exception:
        return {}, []


def map_reason(reason_text: str):
    r = (reason_text or "").lower()
    for key, obj in REASON_MAP.items():
        if key in r:
            return obj
    return InputReportReasonOther()


async def run_telegram_report(api_id, api_hash, session_str, targets, reason_text, message_text):
    results = []
    client = TelegramClient(StringSession(session_str), int(api_id), api_hash)
    await client.connect()

    if not await client.is_user_authorized():
        await client.disconnect()
        return [{"status": "failed", "error": "Session string is invalid or expired"}]

    reason_obj = map_reason(reason_text)

    for target in targets:
        try:
            clean_target = target.strip()
            if "/t.me/" in clean_target:
                parts = clean_target.rstrip("/").split("/")
                if parts[-1].isdigit():
                    clean_target = parts[-2]
                else:
                    clean_target = parts[-1]

            entity = await client.get_entity(clean_target)
            await client(
                ReportPeerRequest(
                    peer=entity,
                    reason=reason_obj,
                    message=message_text or "",
                )
            )
            results.append({"target": target, "status": "success"})
        except Exception as e:
            results.append({"target": target, "status": "failed", "error": str(e)})

    await client.disconnect()
    return results


@app.route("/")
def serve_index():
    return send_from_directory(".", "index.html")


@app.route("/api/status", methods=["GET"])
def api_status():
    env_vars, accounts = get_firebase_config()
    has_creds = bool(env_vars.get("TG_API_ID") and env_vars.get("TG_API_HASH") and env_vars.get("TG_SESSION_STRING"))
    return jsonify({
        "connected": True,
        "credentials_configured": has_creds,
        "accounts_count": len(accounts) if isinstance(accounts, list) else 0,
    })


@app.route("/api/execute", methods=["POST"])
def api_execute():
    data = request.get_json(silent=True) or {}
    env_vars, _ = get_firebase_config()

    api_id = env_vars.get("TG_API_ID") or os.environ.get("TG_API_ID")
    api_hash = env_vars.get("TG_API_HASH") or os.environ.get("TG_API_HASH")
    session_str = env_vars.get("TG_SESSION_STRING") or os.environ.get("TG_SESSION_STRING")

    if not (api_id and api_hash and session_str):
        return jsonify({
            "ok": False,
            "error": "TG_API_ID, TG_API_HASH বা TG_SESSION_STRING সেট করা নেই। Admin প্যানেল থেকে সেভ করুন।"
        }), 400

    targets = data.get("targets", [])
    reason = data.get("reason", "Other")
    message_text = data.get("message", "")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        results = loop.run_until_complete(
            run_telegram_report(api_id, api_hash, session_str, targets, reason, message_text)
        )
        return jsonify({"ok": True, "results": results})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    finally:
        loop.close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
