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

# Инициализация приложения Flask
приложение = Flask(__name__)
CORS(приложение)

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
        ответ = requests.get(f"{URL_БАЗЫ_FIREBASE}/accounts.json", timeout=10).json() or []
        return ответ if isinstance(ответ, list) else []
    except Exception:
        return []


def сопоставить_причину(текст_причины: str):
    строка = (текст_причины or "").lower()
    for ключ, объект_причины in КАРТА_ПРИЧИН.items():
        if ключ in строка:
            return объект_причины
    return InputReportReasonOther()


def очистить_имя_цели(цель: str) -> str:
    очищенная = (цель or "").strip()
    if "/t.me/" in очищенная:
        части = очищенная.rstrip("/").split("/")
        if части[-1].isdigit() and len(части) >= 2:
            return части[-2]
        return части[-1]
    return очищенная


async def выполнить_задачу_одной_сессии(
    api_id,
    api_hash,
    объект_аккаунта,
    список_целей,
    текст_причины,
    текст_сообщения,
    задержка_сек,
):
    телефон = str(объект_аккаунта.get("phone", "Аккаунт"))
    строка_сессии = (объект_аккаунта.get("session_string") or "").strip()
    журнал_аккаунта = []
    отправлено = 0
    ошибок = 0

    if not строка_сессии:
        return {
            "phone": телефон,
            "connected": False,
            "sent": 0,
            "failed": len(список_целей),
            "logs": [f"[{телефон}] Не найдена строка сессии (укажите TG_SESSION_STRING в Render Env или session_string для аккаунта)"],
        }

    клиент = TelegramClient(StringSession(строка_сессии), int(api_id), api_hash)
    try:
        await клиент.connect()
        if not await клиент.is_user_authorized():
            await клиент.disconnect()
            return {
                "phone": телефон,
                "connected": False,
                "sent": 0,
                "failed": len(список_целей),
                "logs": [f"[{телефон}] Сессия не авторизована или устарела"],
            }

        журнал_аккаунта.append(f"[{телефон}] Подключено")
        объект_причины = сопоставить_причину(текст_причины)

        for индекс, цель in enumerate(список_целей, start=1):
            журнал_аккаунта.append(f"[{телефон}] [{индекс}/{len(список_целей)}] {цель}")
            try:
                сущность = await клиент.get_entity(очистить_имя_цели(цель))
                await клиент(
                    ReportPeerRequest(
                        peer=сущность,
                        reason=объект_причины,
                        message=текст_сообщения or "",
                    )
                )
                отправлено += 1
                журнал_аккаунта.append(f"[{телефон}] Жалоба отправлена — {текст_причины.lower()}")
            except Exception as ошибка:
                ошибок += 1
                журнал_аккаунта.append(f"[{телефон}] Ошибка для {цель}: {str(ошибка)}")

            if задержка_сек > 0 and индекс < len(список_целей):
                await asyncio.sleep(задержка_сек)

    except Exception as ошибка:
        ошибок = len(список_целей)
        журнал_аккаунта.append(f"[{телефон}] Ошибка подключения: {str(ошибка)}")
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


@приложение.route("/")
def главная_страница():
    return send_from_directory(".", "index.html")


@приложение.route("/api/status", methods=["GET"])
def статус_апи():
    api_id = os.environ.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH")
    сессия_по_умолчанию = os.environ.get("TG_SESSION_STRING")
    аккаунты = получить_аккаунты_из_firebase()
    return jsonify({
        "connected": True,
        "env_configured": bool(api_id and api_hash and сессия_по_умолчанию),
        "accounts_count": len(аккаунты),
    })


@приложение.route("/api/execute", methods=["POST"])
def выполнить_модуль_апи():
    данные = request.get_json(silent=True) or {}

    api_id = os.environ.get("TG_API_ID")
    api_hash = os.environ.get("TG_API_HASH")
    резервная_сессия = (os.environ.get("TG_SESSION_STRING") or "").strip()

    if not (api_id and api_hash):
        return jsonify({
            "ok": False,
            "error": "Укажите TG_API_ID и TG_API_HASH в настройках Environment на Render.",
        }), 400

    запрошенные_аккаунты = данные.get("accounts")
    if not isinstance(запрошенные_аккаунты, list) or len(запрошенные_аккаунты) == 0:
        запрошенные_аккаунты = получить_аккаунты_из_firebase()

    нормализованные_аккаунты = []
    for аккаунт in запрошенные_аккаунты:
        if isinstance(аккаунт, dict):
            сессия = (аккаунт.get("session_string") or резервная_сессия).strip()
            нормализованные_аккаунты.append({
                "phone": аккаунт.get("phone", "Аккаунт"),
                "session_string": сессия,
            })

    if len(нормализованные_аккаунты) == 0 and резервная_сессия:
        нормализованные_аккаунты.append({
            "phone": "СессияПоУмолчанию",
            "session_string": резервная_сессия,
        })

    if len(нормализованные_аккаунты) == 0:
        return jsonify({
            "ok": False,
            "error": "Укажите TG_SESSION_STRING в Render Environment или добавьте session_string для аккаунтов.",
        }), 400

    цели = [ц.strip() for ц in (данные.get("targets") or []) if str(ц).strip()]
    if not цели:
        return jsonify({"ok": False, "error": "Укажите хотя бы одну цель."}), 400

    причина = данные.get("reason", "Нарушение авторских прав")
    сообщение = данные.get("message", "")
    задержка = max(0, int(данные.get("delay", 1) or 0))
    макс_одновременно = max(1, min(10, int(данные.get("max_concurrent", 5) or 5)))

    цикл_событий = asyncio.new_event_loop()
    asyncio.set_event_loop(цикл_событий)
    try:
        результаты = цикл_событий.run_until_complete(
            выполнить_пакет_сессий(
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
        return jsonify({"ok": False, "error": str(ошибка)}), 500
    finally:
        цикл_событий.close()


if __name__ == "__main__":
    порт = int(os.environ.get("PORT", 10000))
    приложение.run(host="0.0.0.0", port=порт)
