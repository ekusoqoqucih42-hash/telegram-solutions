import os
import asyncio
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


def get_firebase_accounts():
    try:
        acc_res = requests.get(f"{FIREBASE_DB_URL}/accounts.json", timeout=10).json() or []
        return acc_res if isinstance(acc_res, list) else []
    except Exception:
        return []


def map_reason(reason_text: str):
    r = (reason_text or "").lower()
    for key, obj in REASON_MAP.items():
        if key in r:
            return obj
    return InputReportReasonOther()


def clean_target_name(target: str) -> str:
    t = (target or "").strip()
    if "/t.me/" in t:
        parts = t.rstrip("/").split("/")
        if parts[-1].isdigit() and len(parts) >= 2:
            return parts[-2]
        return parts[-1]
    return t


async def run_single_session_job(api_id, api_hash, account_obj, targets, reason_text, message_text, delay_sec):
    phone = str(account_obj.get("phone", "Unknown"))
    session_str = (account_obj.get("session_string") or "").strip()
    acc_logs = []
    sent_count = 0
    failed_count = 0

    if not session_str:
        return {
            "phone": phone,
            "connected": False,
            "sent": 0,
            "failed": len(targets),
            "logs": [f"[{phone}] No session string found (set TG_SESSION_STRING in Render Env or account session)"]
        }

    client = TelegramClient(StringSession(session_str), int(api_id), api_hash)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            return {
                "phone": phone,
                "connected": False,
                "sent": 0,
                "failed": len(targets),
                "logs": [f"[{phone}] Session unauthorized or expired"]
            }

        acc_logs.append(f"[{phone}] Connected")
        reason_obj = map_reason(reason_text)

        for idx, target in enumerate(targets, start=1):
            acc_logs.append(f"[{phone}] [{idx}/{len(targets)}] {target}")
            try:
                entity = await client.get_entity(clean_target_name(target))
                await client(
                    ReportPeerRequest(
                        peer=entity,
                        reason=reason_obj,
                        message=message_text or "",
                    )
                )
                sent_count += 1
                acc_logs.append(f"[{phone}] Reported - {reason_text.lower()}")
            except Exception as e:
                failed_count += 1
                acc_logs.append(f"[{phone}] Failed on {target}: {str(e)}")

            if delay_sec > 0 and idx < len(targets):
                await asyncio.sleep(delay_sec)

    except Exception as e:
        failed_count = len(targets)
        acc_logs.append(f"[{phone}] Connection error: {str(e)}")
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass

    return {
        "phone": phone,
        "connected": True,
        "sent": sent_count,
        "failed": failed_count,
        "logs": acc_logs
    }


async def run_multi_session_batch(api_id, api_hash, active_accounts, targets, reason_text, message_text, delay_sec):
    tasks = [
        run_single_session_job(
            api_id=api_id,
            api_hash=api_hash,
            account_obj=acc,
            targets=targets,
            reason_text=reason_text,
            message_text=message_text,
            delay_sec=delay_sec,
        )
        for acc in active_accounts
    ]
    return await asyncio.gather(*tasks)


@app.route("/")
def serve_index():
    return send_from_directory(".", "index.html")


@app.route("/api/status", methods=["GET"])
def api_status():
    api_id = os.environ.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH")
    default_session = os.environ.get("TG_SESSION_STRING")
    accounts = get_firebase_accounts()
    return jsonify({
        "connected": True,
        "env_configured": bool(api_id and api_hash and default_session),
        "accounts_count": len(accounts),
    })


@app.route("/api/execute", methods=["POST"])
def api_execute():
    data = request.get_json(silent=True) or {}

    api_id = os.environ.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH")
    fallback_session = (os.environ.get("TG_SESSION_STRING") or "").strip()

    if not (api_id and api_hash):
        return jsonify({
            "ok": False,
            "error": "Render Environment-এ TG_API_ID এবং TG_API_HASH সেট করুন।"
        }), 400

    requested_accounts = data.get("accounts")
    if not isinstance(requested_accounts, list) or len(requested_accounts) == 0:
        requested_accounts = get_firebase_accounts()

    normalized_accounts = []
    for acc in requested_accounts:
        if isinstance(acc, dict):
            sess = (acc.get("session_string") or fallback_session).strip()
            normalized_accounts.append({
                "phone": acc.get("phone", "Account"),
                "session_string": sess,
            })

    if len(normalized_accounts) == 0 and fallback_session:
        normalized_accounts.append({
            "phone": "DefaultEnvSession",
            "session_string": fallback_session,
        })

    if len(normalized_accounts) == 0:
        return jsonify({
            "ok": False,
            "error": "Render Environment-এ TG_SESSION_STRING বা অ্যাকাউন্টের সাথে session_string দিন।"
        }), 400

    targets = [t.strip() for t in (data.get("targets") or []) if str(t).strip()]
    if not targets:
        return jsonify({"ok": False, "error": "অন্তত একটি Target দিন।"}), 400

    reason = data.get("reason", "Copyright Violation")
    message_text = data.get("message", "")
    delay_sec = max(0, int(data.get("delay", 1) or 0))

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        batch_results = loop.run_until_complete(
            run_multi_session_batch(
                api_id=api_id,
                api_hash=api_hash,
                active_accounts=normalized_accounts,
                targets=targets,
                reason_text=reason,
                message_text=message_text,
                delay_sec=delay_sec,
            )
        )
        total_sent = sum(r.get("sent", 0) for r in batch_results)
        total_failed = sum(r.get("failed", 0) for r in batch_results)
        return jsonify({
            "ok": True,
            "total_sent": total_sent,
            "total_failed": total_failed,
            "results": batch_results,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    finally:
        loop.close()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
