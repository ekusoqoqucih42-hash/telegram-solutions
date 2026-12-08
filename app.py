import os
import re
import time
import uuid
import random
import asyncio
import threading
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
from telethon.tl.functions.messages import (
    ImportChatInviteRequest,
    DeleteHistoryRequest,
    SendMediaRequest,
)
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

try:
    from telethon.tl.types import InputMediaTodo, TodoItem, TodoList
    HAS_TODO_MEDIA = True
except ImportError:
    HAS_TODO_MEDIA = False

app = Flask(__name__)
CORS(app)

URL_БАЗЫ_FIREBASE = "https://my-solutions-124d4-default-rtdb.asia-southeast1.firebasedatabase.app"

JOBS = {}
JOBS_LOCK = threading.Lock()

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


def применить_spintax(текст: str, макс_длина: int = 2000) -> str:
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
    return результат[:макс_длина]


async def отправить_сообщение_или_чекліст(клиент, сущность, базовый_текст: str, режим_чекліста: bool = False):
    обработанный = применить_spintax(базовый_текст, макс_длина=2000).strip()
    if not обработанный:
        raise ValueError("Введите текст сообщения")

    строки = [
        re.sub(r"^[•\-\*►▪▸]+\s*", "", стр).strip()[:120]
        for стр in обработанный.splitlines()
        if re.sub(r"^[•\-\*►▪▸]+\s*", "", стр).strip()
    ]

    if режим_чекліста and HAS_TODO_MEDIA and len(строки) >= 1:
        заголовок = строки[0][:80] if len(строки) > 1 else "Checklist"
        элементы_списка = строки[1:] if len(строки) > 1 else строки
        todo_items = [
            TodoItem(id=idx + 1, title=текст_пункта)
            for idx, текст_пункта in enumerate(элементы_списка[:30])
        ]
        try:
            todo_obj = TodoList(
                title=заголовок,
                items=todo_items,
                others_can_append=False,
                others_can_complete=True,
            )
            media = InputMediaTodo(todo=todo_obj)
            await клиент(SendMediaRequest(peer=сущность, media=media, message=""))
            return "checklist"
        except Exception:
            try:
                media_dict = InputMediaTodo(
                    todo={
                        "title": заголовок,
                        "items": todo_items,
                        "others_can_append": False,
                        "others_can_complete": True,
                    }
                )
                await клиент(SendMediaRequest(peer=сущность, media=media_dict, message=""))
                return "checklist"
            except Exception:
                pass

    await клиент.send_message(сущность, обработанный[:4096])
    return "text"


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


def обновить_состояние_джоба(job_id: str, new_logs=None, sent_delta=0, failed_delta=0, connected_delta=0, status=None, error=None):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        if new_logs:
            job["logs"].extend(new_logs)
        job["total_sent"] += int(sent_delta or 0)
        job["total_failed"] += int(failed_delta or 0)
        job["connected_accounts"] += int(connected_delta or 0)
        if status:
            job["status"] = status
        if error:
            job["error"] = error
        job["updated_at"] = time.time()


def джоб_остановлен(job_id: str) -> bool:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return bool(job and job.get("stop_requested"))


async def выполнить_задачу_одной_сессии(
    job_id,
    модуль,
    api_id,
    api_hash,
    объект_аккаунта,
    список_целей,
    список_причин,
    текст_сообщения,
    режим_чекліста,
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
    отправлено = 0
    ошибок = 0
    подключено = False

    if задержка_старта_сек > 0 and not джоб_остановлен(job_id):
        обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Ожидание потока: {задержка_старта_сек}с"])
        await asyncio.sleep(задержка_старта_сек)

    if джоб_остановлен(job_id):
        return {"phone": телефон, "connected": False, "sent": 0, "failed": 0}

    if not строка_сессии:
        msg = f"[{телефон}] Не найдена строка сессии"
        ошибок = max(1, len(список_целей))
        обновить_состояние_джоба(job_id, new_logs=[msg], failed_delta=ошибок)
        return {"phone": телефон, "connected": False, "sent": 0, "failed": ошибок}

    if модуль == "session_tdata":
        экспорт = {
            "phone": телефон,
            "api_id": int(api_id),
            "api_hash": str(api_hash),
            "session_string": строка_сессии,
            "proxy": прокси,
        }
        обновить_состояние_джоба(
            job_id,
            new_logs=[
                f"[{телефон}] Экспорт сессии готов (длина: {len(строка_сессии)})",
                f"[{телефон}] DATA: {json.dumps(экспорт, ensure_ascii=False)}",
            ],
            sent_delta=1,
            connected_delta=1,
        )
        return {"phone": телефон, "connected": True, "sent": 1, "failed": 0}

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
            ошибок = max(1, len(список_целей))
            обновить_состояние_джоба(job_id, new_logs=[msg], failed_delta=ошибок)
            return {"phone": телефон, "connected": False, "sent": 0, "failed": ошибок}

        подключено = True
        режим_сети = f"прокси {прокси[0]}://{прокси[1]}:{прокси[2]}" if прокси else "прямое подключение"
        обновить_состояние_джоба(
            job_id,
            new_logs=[f"[{телефон}] Подключено ({режим_сети}) | модуль: {модуль}"],
            connected_delta=1,
        )

        if модуль == "check_accounts":
            me = await клиент.get_me()
            info_msg = f"[{телефон}] Валиден | ID={me.id} | username=@{me.username or 'нет'}"
            обновить_состояние_джоба(job_id, new_logs=[info_msg], sent_delta=1)
            return {"phone": телефон, "connected": True, "sent": 1, "failed": 0}

        if модуль == "spambot_check":
            await клиент.send_message("@SpamBot", "/start")
            await asyncio.sleep(2)
            msgs = await клиент.get_messages("@SpamBot", limit=1)
            reply_text = (msgs[0].message if msgs and msgs[0].message else "Ответ получен").replace("\n", " ")
            sb_msg = f"[{телефон}] @SpamBot: {reply_text[:220]}"
            обновить_состояние_джоба(job_id, new_logs=[sb_msg], sent_delta=1)
            return {"phone": телефон, "connected": True, "sent": 1, "failed": 0}

        if модуль == "dm_hub":
            dialogs = await клиент.get_dialogs(limit=10)
            lines = [f"[{телефон}] Диалог: {d.name} (ID={d.id})" for d in dialogs]
            обновить_состояние_джоба(job_id, new_logs=lines, sent_delta=len(dialogs))
            return {"phone": телефон, "connected": True, "sent": len(dialogs), "failed": 0}

        причины_задачи = список_причин if список_причин else ["I don't like it"]
        снят_из_за_флуда = False

        for индекс, цель in enumerate(список_целей, start=1):
            if джоб_остановлен(job_id) or снят_из_за_флуда:
                break

            цель_разобранная, msg_id_из_ссылки = разобрать_ссылку_или_цель(цель)
            обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] [{индекс}/{len(список_целей)}] {цель}"])

            try:
                if модуль in ("mass_dm_user", "mass_dm_id"):
                    сущность = await клиент.get_entity(цель_разобранная)
                    тип_отпр = await отправить_сообщение_или_чекліст(
                        клиент=клиент,
                        сущность=сущность,
                        базовый_текст=str(текст_сообщения or ""),
                        режим_чекліста=режим_чекліста,
                    )
                    отправлено += 1
                    метка = "Чек-лист отправлен" if тип_отпр == "checklist" else "Сообщение отправлено"
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] {метка} -> {цель}"], sent_delta=1)

                elif модуль == "mass_dm_phone":
                    тел_очищ = str(цель_разобранная)
                    тел_очищ = тел_очищ if тел_очищ.startswith("+") else f"+{тел_очищ.lstrip('+')}"
                    контакт = InputPhoneContact(client_id=индекс, phone=тел_очищ, first_name="User", last_name="")
                    res_imp = await клиент(ImportContactsRequest([контакт]))
                    if not res_imp.users:
                        raise ValueError(f"Номер {тел_очищ} не найден в Telegram")
                    тип_отпр = await отправить_сообщение_или_чекліст(
                        клиент=клиент,
                        сущность=res_imp.users[0],
                        базовый_текст=str(текст_сообщения or ""),
                        режим_чекліста=режим_чекліста,
                    )
                    отправлено += 1
                    метка = "Чек-лист отправлен по номеру" if тип_отпр == "checklist" else "Сообщение отправлено по номеру"
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] {метка} -> {тел_очищ}"], sent_delta=1)

                elif модуль == "join_groups":
                    if "joinchat/" in цель or "/+" in цель:
                        invite_hash = цель.rstrip("/").split("/")[-1].lstrip("+")
                        await клиент(ImportChatInviteRequest(invite_hash))
                    else:
                        сущность = await клиент.get_entity(цель_разобранная)
                        await клиент(JoinChannelRequest(сущность))
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Вступил -> {цель}"], sent_delta=1)

                elif модуль == "leave_groups":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент(LeaveChannelRequest(сущность))
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Вышел -> {цель}"], sent_delta=1)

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
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Контакт обработан -> {тел_очищ}"], sent_delta=1)

                elif модуль == "delete_contacts":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент(DeleteContactsRequest(id=[сущность]))
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Контакт удален -> {цель}"], sent_delta=1)

                elif модуль == "delete_messages":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент(DeleteHistoryRequest(peer=сущность, max_id=0, just_clear=True, revoke=True))
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] История очищена -> {цель}"], sent_delta=1)

                elif модуль == "member_add":
                    целевой_чат_raw = str(текст_сообщения or "").strip()
                    if not целевой_чат_raw:
                        raise ValueError("Укажите канал/группу в поле сообщения")
                    чат_цель, _ = разобрать_ссылку_или_цель(целевой_чат_raw)
                    канал = await клиент.get_entity(чат_цель)
                    пользователь = await клиент.get_entity(цель_разобранная)
                    await клиент(InviteToChannelRequest(channel=канал, users=[пользователь]))
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Приглашен {цель} в {целевой_чат_raw}"], sent_delta=1)

                elif модуль == "member_scraper":
                    сущность = await клиент.get_entity(цель_разобранная)
                    участники = await клиент.get_participants(сущность, limit=50)
                    lines = [f"[{телефон}] Участников в {цель}: {len(участники)}"]
                    for u in участники[:15]:
                        lines.append(f"  - id={u.id} | @{u.username or 'no_user'}")
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=lines, sent_delta=1)

                elif модуль in ("account_warmup", "tg_simulator"):
                    сущность = await клиент.get_entity(цель_разобранная)
                    сообщения = await клиент.get_messages(сущность, limit=3)
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Активность на {цель}: сообщений {len(сообщения)}"], sent_delta=1)

                elif модуль == "bot_block":
                    сущность = await клиент.get_entity(цель_разобранная)
                    await клиент.send_message(сущность, "/start")
                    отправлено += 1
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Отправлен /start боту {цель}"], sent_delta=1)

                else:
                    сущность = await клиент.get_entity(цель_разобранная)
                    msg_ids = []
                    if режим_сообщений in ("last_message", "all_messages") or msg_id_из_ссылки is not None:
                        try:
                            msg_ids = await получить_id_сообщений_для_жалобы(
                                клиент=клиент,
                                сущность=сущность,
                                указанный_msg_id=msg_id_из_ссылки,
                                режим_сообщений=режим_сообщений,
                                макс_сообщений=макс_сообщений,
                            )
                        except Exception:
                            msg_ids = []

                    for p_idx, текст_причины in enumerate(причины_задачи):
                        if джоб_остановлен(job_id):
                            break
                        объект_причины = сопоставить_причину(текст_причины)
                        текст_жалобы = применить_spintax(текст_сообщения, макс_длина=100)
                        await клиент(
                            ReportPeerRequest(
                                peer=сущность,
                                reason=объект_причины,
                                message=текст_жалобы,
                            )
                        )
                        отправлено += 1
                        доп_инфо = f" | msgs={len(msg_ids)}" if msg_ids else ""
                        ok_msg = f"[{телефон}] Жалоба отправлена ({текст_причины}){доп_инфо}"
                        обновить_состояние_джоба(job_id, new_logs=[ok_msg], sent_delta=1)

                        if p_idx < len(причины_задачи) - 1 and not джоб_остановлен(job_id):
                            пауза = случайная_задержка(задержка_мин, задержка_макс)
                            if пауза > 0:
                                await asyncio.sleep(пауза)

            except FloodWaitError as fw:
                ошибок += 1
                if fw.seconds > макс_флуд_ожидание:
                    снят_из_за_флуда = True
                    fw_msg = f"[{телефон}] FloodWait {fw.seconds}с > {макс_флуд_ожидание}с — аккаунт снят с задачи"
                    обновить_состояние_джоба(job_id, new_logs=[fw_msg], failed_delta=1)
                    break
                else:
                    fw_msg = f"[{телефон}] FloodWait {fw.seconds}с <= {макс_флуд_ожидание}с — ожидание"
                    обновить_состояние_джоба(job_id, new_logs=[fw_msg], failed_delta=1)
                    await asyncio.sleep(fw.seconds + 1)

            except Exception as ошибка:
                ошибок += 1
                err_msg = f"[{телефон}] Ошибка для {цель}: {type(ошибка).__name__}: {str(ошибка)}"
                обновить_состояние_джоба(job_id, new_logs=[err_msg], failed_delta=1)

            if not снят_из_за_флуда and not джоб_остановлен(job_id) and индекс < len(список_целей):
                пауза = случайная_задержка(задержка_мин, задержка_макс)
                if пауза > 0:
                    обновить_состояние_джоба(job_id, new_logs=[f"[{телефон}] Пауза: {пауза}с"])
                    await asyncio.sleep(пауза)

    except Exception as ошибка:
        err_cnt = max(1, len(список_целей))
        ошибок += err_cnt
        conn_msg = f"[{телефон}] Ошибка подключения: {type(ошибка).__name__}: {str(ошибка)}"
        обновить_состояние_джоба(job_id, new_logs=[conn_msg], failed_delta=err_cnt)
    finally:
        if клиент is not None:
            try:
                await клиент.disconnect()
            except Exception:
                pass

    return {"phone": телефон, "connected": подключено, "sent": отправлено, "failed": ошибок}


async def выполнить_пакет_сессий(
    job_id,
    модуль,
    api_id,
    api_hash,
    активные_аккаунты,
    список_целей,
    список_причин,
    текст_сообщения,
    режим_чекліста,
    задержка_мин,
    задержка_макс,
    макс_флуд_ожидание,
    режим_сообщений,
    макс_сообщений,
    задержка_потока_мин,
    задержка_потока_макс,
    размер_пакета=5,
):
    безопасный_пакет = max(1, min(30, int(размер_пакета or 5)))

    for i in range(0, len(активные_аккаунты), безопасный_пакет):
        if джоб_остановлен(job_id):
            break

        пакет = активные_аккаунты[i:i + безопасный_пакет]
        задачи = []
        накопленная_задержка_старта = 0.0

        for idx_в_пакете, аккаунт in enumerate(пакет):
            задачи.append(
                выполнить_задачу_одной_сессии(
                    job_id=job_id,
                    модуль=модуль,
                    api_id=api_id,
                    api_hash=api_hash,
                    объект_аккаунта=аккаунт,
                    список_целей=список_целей,
                    список_причин=список_причин,
                    текст_сообщения=текст_сообщения,
                    режим_чекліста=режим_чекліста,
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

        await asyncio.gather(*задачи)

        if i + безопасный_пакет < len(активные_аккаунты) and not джоб_остановлен(job_id):
            await asyncio.sleep(1.0)


def запустить_джоб_в_фоне(job_id, params):
    цикл_событий = asyncio.new_event_loop()
    asyncio.set_event_loop(цикл_событий)
    try:
        цикл_событий.run_until_complete(выполнить_пакет_сессий(job_id=job_id, **params))
        final_status = "stopped" if джоб_остановлен(job_id) else "completed"
        обновить_состояние_джоба(job_id, status=final_status)
    except Exception as ошибка:
        print(f"[JOB FATAL {job_id}] {type(ошибка).__name__}: {ошибка}", flush=True)
        обновить_состояние_джоба(job_id, new_logs=[f"[FATAL] {type(ошибка).__name__}: {ошибка}"], status="error", error=str(ошибка))
    finally:
        try:
            цикл_событий.close()
        except Exception:
            pass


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


@app.route("/api/job/<job_id>", methods=["GET"])
def статус_джоба(job_id):
    after = max(0, int(request.args.get("after", 0) or 0))
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"ok": False, "error": "Задача не найдена"}), 404
        all_logs = job["logs"]
        sliced_logs = all_logs[after:]
        return jsonify({
            "ok": True,
            "job_id": job_id,
            "status": job["status"],
            "total_accounts": job["total_accounts"],
            "connected_accounts": job["connected_accounts"],
            "total_sent": job["total_sent"],
            "total_failed": job["total_failed"],
            "error": job["error"],
            "logs": sliced_logs,
            "next_index": len(all_logs),
        })


@app.route("/api/job/<job_id>/stop", methods=["POST"])
def остановить_джоб(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"ok": False, "error": "Задача не найдена"}), 404
        job["stop_requested"] = True
        job["status"] = "stopping"
    return jsonify({"ok": True})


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

    режим_чекліста = bool(данные.get("checklist_mode", False))
    макс_символов = 2000 if режим_чекліста else 100
    сообщение = str(данные.get("message") or "")[:макс_символов]

    базовая_задержка = max(0.0, float(данные.get("delay", 1) or 0))
    задержка_мин = max(0.0, float(данные.get("delay_min", базовая_задержка) if данные.get("delay_min") is not None else базовая_задержка))
    задержка_макс = max(задержка_мин, float(данные.get("delay_max", задержка_мин) if данные.get("delay_max") is not None else задержка_мин))

    макс_флуд_ожидание = max(1, int(данные.get("max_flood_wait", 500) or 500))
    режим_сообщений = str(данные.get("message_mode") or "all_messages").strip()
    макс_сообщений = max(1, min(100, int(данные.get("max_messages", 20) or 20)))

    задержка_потока_мин = max(0.0, float(данные.get("thread_delay_min", 0) or 0))
    задержка_потока_макс = max(задержка_потока_мин, float(данные.get("thread_delay_max", задержка_потока_мин) if данные.get("thread_delay_max") is not None else задержка_потока_мин))
    макс_одновременно = max(1, min(30, int(данные.get("max_concurrent", 5) or 5)))

    job_id = str(uuid.uuid4())
    with JOBS_LOCK:
        JOBS[job_id] = {
            "status": "running",
            "stop_requested": False,
            "total_accounts": len(нормализованные_аккаунты),
            "connected_accounts": 0,
            "total_sent": 0,
            "total_failed": 0,
            "error": None,
            "logs": [],
            "updated_at": time.time(),
        }

    job_params = {
        "модуль": модуль,
        "api_id": api_id,
        "api_hash": api_hash,
        "активные_аккаунты": нормализованные_аккаунты,
        "список_целей": цели,
        "список_причин": список_причин,
        "текст_сообщения": сообщение,
        "режим_чекліста": режим_чекліста,
        "задержка_мин": задержка_мин,
        "задержка_макс": задержка_макс,
        "макс_флуд_ожидание": макс_флуд_ожидание,
        "режим_сообщений": режим_сообщений,
        "макс_сообщений": макс_сообщений,
        "задержка_потока_мин": задержка_потока_мин,
        "задержка_потока_макс": задержка_потока_макс,
        "размер_пакета": макс_одновременно,
    }

    threading.Thread(target=запустить_джоб_в_фоне, args=(job_id, job_params), daemon=True).start()
    return jsonify({"ok": True, "job_id": job_id})


if __name__ == "__main__":
    порт = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=порт)
