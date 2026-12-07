import os
import re
import time
import random
import asyncio
import json
import requests
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.functions.account import ReportPeerRequest
from telethon.tl.functions.channels import (
    JoinChannelRequest,
    LeaveChannelRequest,
    InviteToChannelRequest,
)
from telethon.tl.functions.contacts import ImportContactsRequest, DeleteContactsRequest
from telethon.tl.functions.messages import ImportChatInviteRequest, DeleteHistoryRequest
from telethon.tl.types import (
    InputPhoneContact,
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
    "spam": InputReportReasonSpam(),
    "scam": InputReportReasonSpam(),
    "насили": InputReportReasonViolence(),
    "violence": InputReportReasonViolence(),
    "жесток": InputReportReasonViolence(),
    "18+": InputReportReasonPornography(),
    "adult": InputReportReasonPornography(),
    "porn": InputReportReasonPornography(),
    "контент 18+": InputReportReasonPornography(),
    "дет": InputReportReasonChildAbuse(),
    "child": InputReportReasonChildAbuse(),
    "авторск": InputReportReasonCopyright(),
    "незакон": InputReportReasonIllegalDrugs(),
    "illegal": InputReportReasonIllegalDrugs(),
    "drugs": InputReportReasonIllegalDrugs(),
    "личн": InputReportReasonPersonalDetails(),
    "personal": InputReportReasonPersonalDetails(),
    "друг": InputReportReasonOther(),
    "other": InputReportReasonOther(),
    "like": InputReportReasonOther(),
}

ВСЕ_МОДУЛИ = {
    "mass_dm_user",
    "mass_dm_phone",
    "mass_dm_id",
    "join_groups",
    "leave_groups",
    "add_contacts_group",
    "add_contacts",
    "account_warmup",
    "check_accounts",
    "delete_contacts",
    "delete_messages",
    "mass_reporter",
    "spambot_check",
    "channel_owner",
    "member_scraper",
    "tg_simulator",
    "bot_block",
    "dm_hub",
    "member_add",
    "username_claimer",
    "session_tdata",
}

SPINTAX_PATTERN = re.compile(r"\{([^{}]+)\}")


def применить_spintax(текст: str) -> str:
    if not текст:
        return ""
    результат = str(текст)
    for _ in range(10):
        новый, кол_во = SPINTAX_PATTERN.subn(
            lambda m: random.choice([part.strip() for part in m.group(1).split("|") if part.strip()] or [""]),
            результат,
        )
        результат = новый
        if кол_во == 0:
            break
    return результат[:100]


def случайная_задержка(мин_сек: float, макс_сек: float, резерв_сек: float = 0.0) -> float:
    lo = max(0.0, float(мин_сек if мин_сек is not None else резерв_сек))
    hi = max(lo, float(макс_сек if макс_сек is not None else lo))
    if hi <= 0:
        return 0.0
    return round(random.uniform(lo, hi), 2)


def получить_аккаунты_из_firebase():
    try:
        resp = requests.get(f"{URL_БАЗЫ_FIREBASE}/accounts.json", timeout=6)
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
        resp = requests.get(f"{URL_БАЗЫ_FIREBASE}/system_update.json", timeout=6)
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


def разобрать_ссылку_или_цель(цель: str):
    очищенная = (цель or "").strip()
    без_схемы = очищенная
    if без_схемы.startswith("https://") or без_схемы.startswith("http://"):
        без_схемы = без_схемы.split("://", 1)[1]

    if без_схемы.startswith("t.me/") or без_схемы.startswith("telegram.me/"):
        части = [p for p in без_схемы.split("/") if p]
        if len(части) >= 3 and части[1] == "c" and части[2].lstrip("-").isdigit():
            peer_id = int(f"-100{части[2].lstrip('-')}")
            msg_id = int(части[3]) if len(части) >= 4 and части[3].isdigit() else None
            return peer_id, msg_id
        if len(части) >= 3 and части[-1].isdigit():
            return части[-2], int(части[-1])
        if len(части) >= 2:
            return части[-1].lstrip("@"), None

    чистое = очищенная.lstrip("@").strip()
    if чистое.lstrip("-").isdigit():
        return int(чистое), None
    return чистое, None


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


async def получить_id_сообщений_для_жалобы(клиент, сущность, указанный_msg_id, режим_сообщений, макс_сообщений):
    if указанный_msg_id is not None:
        return [int(указанный_msg_id)]
    if режим_сообщений == "last_message":
        msgs = await клиент.get_messages(сущность, limit=1)
        return [m.id for m in msgs if getattr(m, "id", None)]
    if режим_сообщений == "all_messages":
        лимит = max(1, min(100, int(макс_сообщений or 20)))
        msgs = await клиент.get_messages(сущность, limit=лимит)
        return [m.id for m in msgs if getattr(m, "id", None)]
    return []


async def выполнить_задачу_одной_сессии(
    модуль,
    api_id,
    api_hash,
    объект_аккаунта,
    список_целей,
    список_причин,
    текст_сообщения,
    задержка_мин,
    задержка_макс,
    макс_флуд_ожидание,
    режим_сообщений,
    макс_сообщений,
    задержка_старта_сек=0.0,
):
    телефон = str(объект_аккаунта.get("phone") or "Аккаунт")
    строка_сессии = str(объект_аккаунта.get("session_string") or "").strip()
    прокси = собрать_прокси(объект_аккаунта)
    журнал_аккаунта = []
    отправлено = 0
    ошибок = 0
    подключено = False

    if задержка_старта_сек > 0:
        журнал_аккаунта.append(f"[{телефон}] Ожидание потока: {задержка_старта_сек}с")
        await asyncio.sleep(задержка_старта_сек)

    if not строка_сессии:
        msg = f"[{телефон}] Не найдена строка сессии"
        print(f"[SESSION ERROR] {msg}", flush=True)
        return {
            "phone": телефон,
            "connected": False,
            "sent": 0,
            "failed": max(1, len(список_целей)),
            "logs": [msg],
        }

    if модуль == "session_tdata":
        экспорт = {
            "phone": телефон,
            "api_id": int(api_id),
            "api_hash": str(api_hash),
            "session_string": строка_сессии,
            "proxy": прокси,
        }
        return {
            "phone": телефон,
            "connected": True,
            "sent": 1,
            "failed": 0,
            "logs": [
                f"[{телефон}] Экспорт сессии готов (длина: {len(строка_сессии)})",
                f"[{телефон}] DATA: {json.dumps(экспорт, ensure_ascii=False)}",
            ],
        }

    клиент = None
    try:
        клиент = TelegramClient(
            StringSession(строка_сессии),
            int(api_id),
            api_hash,
            proxy=прокси,
        )
        await клиент.connect()
        if not await клиент.is_user_authorized():
            await клиент.disconnect()
            msg = f"[{телефон}] Сессия не авторизована или устарела"
            print(f"[AUTH ERROR] {msg}", flush=True)
            return {
                "phone": телефон,
                "connected": False,
                "sent": 0,
                "failed": max(1, len(список_целей)),
                "logs": [msg],
            }

        подключено = True
        режим_сети = f"прокси {прокси[0]}://{прокси[1]}:{прокси[2]}" if прокси else "прямое подключение"
        журнал_аккаунта.append(f"[{телефон}] Подключено ({режим_сети}) | модуль: {модуль}")
        print(f"[CONNECTED] {телефон} via {режим_сети} (module={модуль})", flush=True)

        if модуль == "check_accounts":
            me = await клиент.get_me()
            info_msg = f"[{телефон}] Валиден | ID={me.id} | username=@{me.username or 'нет'}"
            журнал_аккаунта.append(info_msg)
            return {
                "phone": телефон,
                "connected": True,
                "sent": 1,
                "failed": 0,
                "logs": журнал_аккаунта,
            }

        if модуль == "spambot_check":
            await клиент.send_message("@SpamBot", "/start")
            await asyncio.sleep(2)
            msgs = await клиент.get_messages("@SpamBot", limit=1)
            reply_text = (msgs[0].message if msgs and msgs[0].message else "Ответ получен").replace("\n", " ")
            sb_msg = f"[{телефон}] @SpamBot: {reply_text[:220]}"
            журнал_аккаунта.append(sb_msg)
            return {
                "phone": телефон,
                "connected": True,
                "sent": 1,
                "failed": 0,
                "logs": журнал_аккаунта,
            }

        if модуль == "dm_hub":
            dialogs = await клиент.get_dialogs(limit=10)
            for d in dialogs:
                журнал_аккаунта.append(f"[{телефон}] Диалог: {d.name} (ID={d.id})")
            return {
                "phone": телефон,
                "connected": True,
                "sent": len(dialogs),
                "failed": 0,
                "logs": журнал_аккаунта,
            }

        причины_задачи = список_причин if список_причин else ["I don't like it"]
        снят_из_за_флуда = False

        for индекс, цель in enumerate(список_целей, start=1):
            if снят_из_за_флуда:
                break

            цель_разобранная, msg_id_из_ссылки = разобрать_ссылку_или_цель(цель)
            журнал_аккаунта.append(f"[{телефон}] [{индекс}/{len(список_целей)}] {цель}")

            try:
                if модуль in ("mass_dm_user", "mass_dm_id"):
                    базовый_текст = str(текст_сообщения or "").strip()
                    if not базовый_текст:
                        raise ValueError("Введите текст сообщения")
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент.send_message(сущность, применить_spintax(базовый_текст))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Сообщение отправлено -> {цель}")

                elif модуль == "mass_dm_phone":
                    базовый_текст = str(текст_сообщения or "").strip()
                    if not базовый_текст:
                        raise ValueError("Введите текст сообщения")
                    тел_очищ = str(цель_разобранная)
                    тел_очищ = тел_очищ if тел_очищ.startswith("+") else f"+{тел_очищ.lstrip('+')}"
                    контакт = InputPhoneContact(client_id=индекс, phone=тел_очищ, first_name="User", last_name="")
                    res_imp = await клиент(ImportContactsRequest([контакт]))
                    if not res_imp.users:
                        raise ValueError(f"Номер {тел_очищ} не найден в Telegram")
                    await клиент.send_message(res_imp.users[0], применить_spintax(базовый_текст))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Сообщение отправлено по номеру -> {тел_очищ}")

                elif модуль == "join_groups":
                    if "joinchat/" in цель or "/+" in цель:
                        invite_hash = цель.rstrip("/").split("/")[-1].lstrip("+")
                        await клиент(ImportChatInviteRequest(invite_hash))
                    else:
                        сущность = await клиент.get_entity(цель_разобранная)
                        await клиент(JoinChannelRequest(сущность))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Вступил -> {цель}")

                elif модуль == "leave_groups":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент(LeaveChannelRequest(сущность))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Вышел -> {цель}")

                elif модуль in ("add_contacts", "add_contacts_group"):
                    тел_очищ = str(цель_разобранная)
                    тел_очищ = тел_очищ if тел_очищ.startswith("+") else f"+{тел_очищ.lstrip('+')}"
                    контакт = InputPhoneContact(client_id=индекс, phone=тел_очищ, first_name=f"Contact_{индекс}", last_name="")
                    res_imp = await клиент(ImportContactsRequest([контакт]))
                    if модуль == "add_contacts_group" and текст_сообщения and res_imp.users:
                        группа_цель, _ = разобрать_ссылку_или_цель(str(текст_сообщения))
                        группа = await клиент.get_entity(группа_цель)
                        await клиент(InviteToChannelRequest(channel=группа, users=res_imp.users))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Контакт обработан -> {тел_очищ}")

                elif модуль == "delete_contacts":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент(DeleteContactsRequest(id=[сущность]))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Контакт удален -> {цель}")

                elif модуль == "delete_messages":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент(DeleteHistoryRequest(peer=сущность, max_id=0, just_clear=True, revoke=True))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] История очищена -> {цель}")

                elif модуль == "member_add":
                    целевой_чат_raw = str(текст_сообщения or "").strip()
                    if not целевой_чат_raw:
                        raise ValueError("Укажите канал/группу в поле сообщения")
                    чат_цель, _ = разобрать_ссылку_или_цель(целевой_чат_raw)
                    канал = await клиент.get_entity(чат_цель)
                    пользователь = await клиент.get_entity(цель_разобранная)
                    await клиент(InviteToChannelRequest(channel=канал, users=[пользователь]))
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Приглашен {цель} в {целевой_чат_raw}")

                elif модуль == "member_scraper":
                    сущность = await клиент.get_entity(цель_разобранная)
                    участники = await клиент.get_participants(сущность, limit=50)
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Участников в {цель}: {len(участники)}")
                    for u in участники[:15]:
                        журнал_аккаунта.append(f"  - id={u.id} | @{u.username or 'no_user'}")

                elif модуль in ("account_warmup", "tg_simulator"):
                    сущность = await клиент.get_entity(цель_разобранная)
                    сообщения = await клиент.get_messages(сущность, limit=3)
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Активность на {цель}: сообщений {len(сообщения)}")

                elif модуль == "bot_block":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент.send_message(сущность, "/start")
                    отправлено += 1
                    журнал_аккаунта.append(f"[{телефон}] Отправлен /start боту {цель}")

                else:
                    сущность = await клиент.get_entity(цель_разобранная)
                    msg_ids = await получить_id_сообщений_для_жалобы(
                        клиент=клиент,
                        сущность=сущность,
                        указанный_msg_id=msg_id_из_ссылки,
                        режим_сообщений=режим_сообщений,
                        макс_сообщений=макс_сообщений,
                    )

                    for p_idx, текст_причины in enumerate(причины_задачи):
                        объект_причины = сопоставить_причину(текст_причины)
                        текст_жалобы = применить_spintax(текст_сообщения)
                        await клиент(
                            ReportPeerRequest(
                                peer=сущность,
                                reason=объект_причины,
                                message=текст_жалобы,
                            )
                        )
                        отправлено += 1
                        доп_инфо = f" | msgs={msg_ids}" if msg_ids else ""
                        ok_msg = f"[{телефон}] Жалоба отправлена ({текст_причины}){доп_инфо}"
                        журнал_аккаунта.append(ok_msg)
                        print(f"[REPORT OK] {ok_msg} -> {цель}", flush=True)

                        if p_idx < len(причины_задачи) - 1:
                            пауза = случайная_задержка(задержка_мин, задержка_макс)
                            if пауза > 0:
                                await asyncio.sleep(пауза)

            except FloodWaitError as fw:
                ошибок += 1
                if fw.seconds > макс_флуд_ожидание:
                    снят_из_за_флуда = True
                    fw_msg = (
                        f"[{телефон}] FloodWait {fw.seconds}с > макс. ожидания {макс_флуд_ожидание}с — "
                        f"аккаунт снят с задачи"
                    )
                    журнал_аккаунта.append(fw_msg)
                    print(f"[FLOODWAIT DROP] {fw_msg}", flush=True)
                    break
                else:
                    fw_msg = f"[{телефон}] FloodWait {fw.seconds}с <= {макс_флуд_ожидание}с — ожидание и продолжение"
                    журнал_аккаунта.append(fw_msg)
                    print(f"[FLOODWAIT WAIT] {fw_msg}", flush=True)
                    await asyncio.sleep(fw.seconds + 1)

            except Exception as ошибка:
                ошибок += 1
                err_msg = f"[{телефон}] Ошибка для {цель}: {type(ошибка).__name__}: {str(ошибка)}"
                журнал_аккаунта.append(err_msg)
                print(f"[TASK ERR] {err_msg}", flush=True)

            if not снят_из_за_флуда and индекс < len(список_целей):
                пауза = случайная_задержка(задержка_мин, задержка_макс)
                if пауза > 0:
                    журнал_аккаунта.append(f"[{телефон}] Пауза между репортами: {пауза}с")
                    await asyncio.sleep(пауза)

    except Exception as ошибка:
        ошибок = max(1, len(список_целей))
        conn_msg = f"[{телефон}] Ошибка подключения: {type(ошибка).__name__}: {str(ошибка)}"
        журнал_аккаунта.append(conn_msg)
        print(f"[CONN ERR] {conn_msg}", flush=True)
    finally:
        if клиент is not None:
            try:
                await клиент.disconnect()
            except Exception:
                pass

    return {
        "phone": телефон,
        "connected": подключено,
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
    список_причин,
    текст_сообщения,
    задержка_мин,
    задержка_макс,
    макс_флуд_ожидание,
    режим_сообщений,
    макс_сообщений,
    задержка_потока_мин,
    задержка_потока_макс,
    размер_пакета=5,
):
    все_результаты = []
    безопасный_пакет = max(1, min(30, int(размер_пакета or 5)))

    for i in range(0, len(активные_аккаунты), безопасный_пакет):
        пакет = активные_аккаунты[i:i + безопасный_пакет]
        задачи = []
        накопленная_задержка_старта = 0.0

        for idx_в_пакете, аккаунт in enumerate(пакет):
            задачи.append(
                выполнить_задачу_одной_сессии(
                    модуль=модуль,
                    api_id=api_id,
                    api_hash=api_hash,
                    объект_аккаунта=аккаунт,
                    список_целей=список_целей,
                    список_причин=список_причин,
                    текст_сообщения=текст_сообщения,
                    задержка_мин=задержка_мин,
                    задержка_макс=задержка_макс,
                    макс_флуд_ожидание=макс_флуд_ожидание,
                    режим_сообщений=режим_сообщений,
                    макс_сообщений=макс_сообщений,
                    задержка_старта_сек=накопленная_задержка_старта,
                )
            )
            if idx_в_пакете < len(пакет) - 1:
                накопленная_задержка_старта += случайная_задержка(задержка_потока_мин, задержка_потока_макс)

        результаты_пакета = await asyncio.gather(*задачи)
        все_результаты.extend(результаты_пакета)

        if i + безопасный_пакет < len(активные_аккаунты):
            await asyncio.sleep(1.0)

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

    if модуль not in ВСЕ_МОДУЛИ:
        return jsonify({"ok": False, "error": f"Неизвестный модуль '{модуль}'."}), 400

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
    виденные_сессии = set()
    for аккаунт in запрошенные_аккаунты:
        if isinstance(аккаунт, dict):
            сессия = str(аккаунт.get("session_string") or резервная_сессия).strip()
            if сессия and сессия in виденные_сессии:
                continue
            if сессия:
                виденные_сессии.add(сессия)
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
    if not цели and модуль not in ("check_accounts", "spambot_check", "dm_hub"):
        return jsonify({"ok": False, "error": "Укажите хотя бы одну цель."}), 400

    причины_raw = данные.get("reasons")
    if isinstance(причины_raw, list) and len(причины_raw) > 0:
        список_причин = [str(p).strip() for p in причины_raw if str(p).strip()]
    else:
        единственная_причина = str(данные.get("reason") or "I don't like it").strip()
        список_причин = [единственная_причина]

    сообщение = str(данные.get("message") or "")[:100]
    базовая_задержка = max(0.0, float(данные.get("delay", 1) or 0))
    задержка_мин = max(0.0, float(данные.get("delay_min", базовая_задержка) if данные.get("delay_min") is not None else базовая_задержка))
    задержка_макс = max(задержка_мин, float(данные.get("delay_max", задержка_мин) if данные.get("delay_max") is not None else задержка_мин))

    макс_флуд_ожидание = max(1, int(данные.get("max_flood_wait", 500) or 500))
    режим_сообщений = str(данные.get("message_mode") or "all_messages").strip()
    макс_сообщений = max(1, min(100, int(данные.get("max_messages", 20) or 20)))

    задержка_потока_мин = max(0.0, float(данные.get("thread_delay_min", 0) or 0))
    задержка_потока_макс = max(задержка_потока_мин, float(данные.get("thread_delay_max", задержка_потока_мин) if данные.get("thread_delay_max") is not None else задержка_потока_мин))
    макс_одновременно = max(1, min(30, int(данные.get("max_concurrent", 5) or 5)))

    print(
        f"[API EXECUTE] module={модуль} accounts={len(нормализованные_аккаунты)} "
        f"targets={len(цели)} reasons={len(список_причин)}",
        flush=True,
    )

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
                список_причин=список_причин,
                текст_сообщения=сообщение,
                задержка_мин=задержка_мин,
                задержка_макс=задержка_макс,
                макс_флуд_ожидание=макс_флуд_ожидание,
                режим_сообщений=режим_сообщений,
                макс_сообщений=макс_сообщений,
                задержка_потока_мин=задержка_потока_мин,
                задержка_потока_макс=задержка_потока_макс,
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
