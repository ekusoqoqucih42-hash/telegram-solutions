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

URL_БАЗЫ_FIREBASE = "https://my-solutions-124d4-default-rtdb.asia-southeast1.firebasedatabase.app"

КАРТА_ПРИЧИН = {
    "спам": InputReportReasonSpam(),
    "насили": InputReportReasonViolence(),
    "18+": InputReportReasonPornography(),
    "дет": InputReportReasonChildAbuse(),
    "авторск": InputReportReasonCopyright(),
    "незакон": InputReportReasonIllegalDrugs(),
    "личн": InputReportReasonPersonalDetails(),
    "друг": InputReportReasonOther(),
}


def получить_аккаунты_из_firebase():
    try:
        resp = requests.get(f"{URL_БАЗЫ_FIREBASE}/accounts.json", timeout=10)
        resp.raise_for_status()
        ответ = resp.json()
        if isinstance(ответ, list):
            return [a for a in ответ if isinstance(a, dict)]
        if isinstance(ответ, dict):
            return [a for a in ответ.values() if isinstance(a, dict)]
        return []
    except Exception as e:
        print(f"[FIREBASE ACCOUNTS ERROR] {type(e).__name__}: {e}", flush=True)
        return []


def получить_system_update_из_firebase():
    try:
        resp = requests.get(f"{URL_БАЗЫ_FIREBASE}/system_update.json", timeout=10)
        resp.raise_for_status()
        ответ = resp.json()
        return ответ if isinstance(ответ, dict) else {}
    except Exception as e:
        print(f"[FIREBASE SYS ERROR] {type(e).__name__}: {e}", flush=True)
        return {}


def сопоставить_причину(текст_причины: str):
    строка = (текст_причины or "").lower()
    for ключ, объект_причины in КАРТА_ПРИЧИН.items():
        if ключ in строка:
            return объект_причины
    return InputReportReasonOther()


def очистить_имя_цели(цель: str) -> str:
    очищенная = (цель or "").strip()
    if очищенная.startswith("https://") or очищенная.startswith("http://"):
        очищенная = очищенная.split("://", 1)[1]
    if очищенная.startswith("t.me/") or очищенная.startswith("telegram.me/"):
        части = [p for p in очищенная.split("/") if p]
        if len(части) >= 2:
            if части[-1].isdigit() and len(части) >= 3:
                return части[-2]
            return части[-1]
    return очищенная


def собрать_прокси(объект_аккаунта: dict):
    хост = str(объект_аккаунта.get("proxy_host") or "").strip()
    порт_raw = объект_аккаунта.get("proxy_port")
    if not хост or not порт_raw:
        return None

    try:
        порт = int(порт_raw)
    except (ValueError, TypeError):
        return None

    тип = str(объект_аккаунта.get("proxy_type") or "socks5").strip().lower()
    пользователь = str(объект_аккаунта.get("proxy_user") or "").strip() or None
    пароль = str(объект_аккаунта.get("proxy_pass") or "").strip() or None

    if "http" in тип:
        return ("http", хост, порт, True, пользователь, пароль)
    if "socks4" in тип:
        return ("socks4", хост, порт, True, пользователь, пароль)
    return ("socks5", хост, порт, True, пользователь, пароль)


async def выполнить_задачу_одной_сессии(
    модуль,
    api_id,
    api_hash,
    объект_аккаунта,
    список_целей,
    текст_причины,
    текст_сообщения,
    задержка_сек,
):
    телефон = str(объект_аккаунта.get("phone") or "Аккаунт")
    строка_сессии = str(объект_аккаунта.get("session_string") or "").strip()
    прокси = собрать_прокси(объект_аккаунта)
    журнал_аккаунта = []
    отправлено = 0
    ошибок = 0

    if not строка_сессии:
        msg = f"[{телефон}] Не найдена строка сессии (укажите TG_SESSION_STRING в System Update или Render Env)"
        print(f"[SESSION ERROR] {msg}", flush=True)
        return {
            "phone": телефон,
            "connected": False,
            "sent": 0,
            "failed": len(список_целей),
            "logs": [msg],
        }

    if модуль == "mass_dm_user" and not str(текст_сообщения or "").strip():
        msg = f"[{телефон}] Введите текст сообщения для отправки"
        print(f"[DM ERROR] {msg}", flush=True)
        return {
            "phone": телефон,
            "connected": False,
            "sent": 0,
            "failed": len(список_целей),
            "logs": [msg],
        }

    клиент = TelegramClient(
        StringSession(строка_сессии),
        int(api_id),
        api_hash,
        proxy=прокси,
    )
    try:
        await клиент.connect()
        if not await клиент.is_user_authorized():
            await клиент.disconnect()
            msg = f"[{телефон}] Сессия не авторизована или устарела"
            print(f"[AUTH ERROR] {msg}", flush=True)
            return {
                "phone": телефон,
                "connected": False,
                "sent": 0,
                "failed": len(список_целей),
                "logs": [msg],
            }

        режим_сети = f"прокси {прокси[0]}://{прокси[1]}:{прокси[2]}" if прокси else "прямое подключение"
        журнал_аккаунта.append(f"[{телефон}] Подключено ({режим_сети})")
        print(f"[CONNECTED] {телефон} via {режим_сети} (module={модуль})", flush=True)

        объект_причины = сопоставить_причину(текст_причины)

        for индекс, цель in enumerate(список_целей, start=1):
            цель_очищ = очистить_имя_цели(цель)
            журнал_аккаунта.append(f"[{телефон}] [{индекс}/{len(список_целей)}] {цель_очищ}")
            try:
                сущность = await клиент.get_entity(цель_очищ)

                if модуль == "mass_dm_user":
                    await клиент.send_message(сущность, str(текст_сообщения))
                    отправлено += 1
                    ok_msg = f"[{телефон}] Сообщение отправлено -> {цель_очищ}"
                    журнал_аккаунта.append(ok_msg)
                    print(f"[DM OK] {ok_msg}", flush=True)
                else:
                    await клиент(
                        ReportPeerRequest(
                            peer=сущность,
                            reason=объект_причины,
                            message=str(текст_сообщения or ""),
                        )
                    )
                    отправлено += 1
                    ok_msg = f"[{телефон}] Жалоба отправлена — {str(текст_причины).lower()}"
                    журнал_аккаунта.append(ok_msg)
                    print(f"[REPORT OK] {ok_msg} -> {цель_очищ}", flush=True)

            except Exception as ошибка:
                ошибок += 1
                err_msg = f"[{телефон}] Ошибка для {цель_очищ}: {type(ошибка).__name__}: {str(ошибка)}"
                журнал_аккаунта.append(err_msg)
                print(f"[TASK ERR] {err_msg}", flush=True)

            if задержка_сек > 0 and индекс < len(список_целей):
                await asyncio.sleep(задержка_сек)

    except Exception as ошибка:
        ошибок = len(список_целей)
        conn_msg = f"[{телефон}] Ошибка подключения: {type(ошибка).__name__}: {str(ошибка)}"
        журнал_аккаунта.append(conn_msg)
        print(f"[CONN ERR] {conn_msg}", flush=True)
    finally:
        try:
            await клиент.disconnect()
        except Exception:
            pass

    return {
        "phone": телефон,
        "connected": True,
        "sent": отправлено,
        "failed": ошибок,
        "logs": журнал_аккаунта,
    }


async def выполнить_пакет_сессий(
    модуль,
    api_id,
    api_hash,
    активные_аккаунты,
    список_целей,
    текст_причины,
    текст_сообщения,
    задержка_сек,
    размер_пакета=5,
):
    все_результаты = []
    безопасный_пакет = max(1, min(10, int(размер_пакета or 5)))

    for i in range(0, len(активные_аккаунты), безопасный_пакет):
        пакет = активные_аккаунты[i:i + безопасный_пакет]
        задачи = [
            выполнить_задачу_одной_сессии(
                модуль=модуль,
                api_id=api_id,
                api_hash=api_hash,
                объект_аккаунта=аккаунт,
                список_целей=список_целей,
                текст_причины=текст_причины,
                текст_сообщения=текст_сообщения,
                задержка_сек=задержка_сек,
            )
            for аккаунт in пакет
        ]
        результаты_пакета = await asyncio.gather(*задачи)
        все_результаты.extend(результаты_пакета)

        if i + безопасный_пакет < len(активные_аккаунты):
            await asyncio.sleep(1.5)

    return все_результаты


@app.route("/")
def главная_страница():
    return send_from_directory(".", "index.html")


@app.route("/api/status", methods=["GET"])
def статус_апи():
    fb_sys = получить_system_update_из_firebase()
    api_id = fb_sys.get("tg_api_id") or os.environ.get("TG_API_ID")
    api_hash = fb_sys.get("tg_api_hash") or os.environ.get("TG_API_HASH")
    сессия_по_умолчанию = fb_sys.get("tg_session_string") or os.environ.get("TG_SESSION_STRING")
    аккаунты = получить_аккаунты_из_firebase()
    return jsonify({
        "connected": True,
        "env_configured": bool(api_id and api_hash and сессия_по_умолчанию),
        "accounts_count": len(аккаунты),
    })


@app.route("/api/execute", methods=["POST"])
def выполнить_модуль_апи():
    данные = request.get_json(silent=True) or {}
    модуль = str(данные.get("module") or "mass_reporter").strip()

    if модуль not in ("mass_reporter", "mass_dm_user"):
        return jsonify({
            "ok": False,
            "error": f"Модуль '{модуль}' пока не реализован на сервере. Доступны M1 (mass_dm_user) и M12 (mass_reporter).",
        }), 400

    sys_req = данные.get("system_config") if isinstance(данные.get("system_config"), dict) else {}
    fb_sys = получить_system_update_из_firebase()

    api_id = (
        str(sys_req.get("tg_api_id") or "").strip()
        or str(fb_sys.get("tg_api_id") or "").strip()
        or str(os.environ.get("TG_API_ID") or "").strip()
    )
    api_hash = (
        str(sys_req.get("tg_api_hash") or "").strip()
        or str(fb_sys.get("tg_api_hash") or "").strip()
        or str(os.environ.get("TG_API_HASH") or "").strip()
    )
    резервная_сессия = (
        str(sys_req.get("tg_session_string") or "").strip()
        or str(fb_sys.get("tg_session_string") or "").strip()
        or str(os.environ.get("TG_SESSION_STRING") or "").strip()
    )

    if not (api_id and api_hash):
        return jsonify({
            "ok": False,
            "error": "Укажите TG_API_ID и TG_API_HASH в System Update или Render Environment.",
        }), 400

    запрошенные_аккаунты = данные.get("accounts")
    if not isinstance(запрошенные_аккаунты, list) or len(запрошенные_аккаунты) == 0:
        запрошенные_аккаунты = получить_аккаунты_из_firebase()

    нормализованные_аккаунты = []
    for аккаунт in запрошенные_аккаунты:
        if isinstance(аккаунт, dict):
            сессия = str(аккаунт.get("session_string") or резервная_сессия).strip()
            нормализованные_аккаунты.append({
                "phone": аккаунт.get("phone") or "Аккаунт",
                "session_string": сессия,
                "proxy_type": аккаунт.get("proxy_type") or fb_sys.get("proxy_type") or "",
                "proxy_host": аккаунт.get("proxy_host") or fb_sys.get("proxy_host") or "",
                "proxy_port": аккаунт.get("proxy_port") or fb_sys.get("proxy_port") or "",
                "proxy_user": аккаунт.get("proxy_user") or fb_sys.get("proxy_user") or "",
                "proxy_pass": аккаунт.get("proxy_pass") or fb_sys.get("proxy_pass") or "",
            })

    if len(нормализованные_аккаунты) == 0 and резервная_сессия:
        нормализованные_аккаунты.append({
            "phone": "СессияПоУмолчанию",
            "session_string": резервная_сессия,
            "proxy_type": fb_sys.get("proxy_type") or "",
            "proxy_host": fb_sys.get("proxy_host") or "",
            "proxy_port": fb_sys.get("proxy_port") or "",
            "proxy_user": fb_sys.get("proxy_user") or "",
            "proxy_pass": fb_sys.get("proxy_pass") or "",
        })

    if len(нормализованные_аккаунты) == 0:
        return jsonify({
            "ok": False,
            "error": "Укажите TG_SESSION_STRING в System Update / Render или добавьте session_string.",
        }), 400

    цели = [str(ц).strip() for ц in (данные.get("targets") or []) if str(ц).strip()]
    if not цели:
        return jsonify({"ok": False, "error": "Укажите хотя бы одну цель."}), 400

    причина = str(данные.get("reason") or "Нарушение авторских прав")
    сообщение = str(данные.get("message") or "")
    задержка = max(0, int(данные.get("delay", 1) or 0))
    макс_одновременно = max(1, min(10, int(данные.get("max_concurrent", 5) or 5)))

    print(f"[API EXECUTE] module={модуль} accounts={len(нормализованные_аккаунты)} targets={len(цели)}", flush=True)

    цикл_событий = asyncio.new_event_loop()
    asyncio.set_event_loop(цикл_событий)
    try:
        результаты = цикл_событий.run_until_complete(
            выполнить_пакет_сессий(
                модуль=модуль,
                api_id=api_id,
                api_hash=api_hash,
                активные_аккаунты=нормализованные_аккаунты,
                список_целей=цели,
                текст_причины=причина,
                текст_сообщения=сообщение,
                задержка_сек=задержка,
                размер_пакета=макс_одновременно,
            )
        )
        всего_отправлено = sum(р.get("sent", 0) for р in результаты)
        всего_ошибок = sum(р.get("failed", 0) for р in результаты)
        return jsonify({
            "ok": True,
            "total_sent": всего_отправлено,
            "total_failed": всего_ошибок,
            "results": результаты,
        })
    except Exception as ошибка:
        print(f"[API EXECUTE FATAL] {type(ошибка).__name__}: {ошибка}", flush=True)
        return jsonify({"ok": False, "error": str(ошибка)}), 500
    finally:
        цикл_событий.close()


if __name__ == "__main__":
    порт = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=порт)
