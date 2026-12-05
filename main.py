import asyncio
import json
import os
import random
import re
import sys
from datetime import datetime
from typing import List, Optional, Tuple

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from qasync import QEventLoop, asyncSlot
from telethon import TelegramClient, functions
from telethon.errors import FloodWaitError, RPCError

from account_dialog import SelectAccountsDialog
from reasons_data import build_reasons


LINK_PLACEHOLDER = (
    "Формат для жалобы на сообщение в канале, группе, чате:\n"
    "Публичный:\n"
    "https://t.me/username/1230\n"
    "Приватный:\n"
    "https://t.me/c/1655880033/1260\n"
    "* Для жалоб в приватный канал аккаунты должны быть на него подписаны.\n\n"
    "Формат для жалобы на юзера, пользователя, канал, группу:\n"
    "https://t.me/username\n\n"
    "Образец:\n"
    "https://t.me/username\n"
    "https://t.me/username/1230\n"
    "https://t.me/c/1655880033/1260"
)

IMPORTANT_INFO_TEXT = (
    "ВАЖНАЯ ИНФОРМАЦИЯ:\n\n"
    "Режим «Последнее сообщение»\n"
    "- Если в списке ссылок встречается ссылка на канал(группу) без сообщения, то жалоба отправляется на\n"
    "последнее сообщение в канале.\n\n"
    "Режим «Все сообщения»\n"
    "- Если в списке ссылок встречается ссылка на канал(группу) без сообщения, то жалоба отправляется на\n"
    "первые сообщения в канале (группе).\n\n"
    "Режим «Прямая жалоба»"
)


def parse_spintax(text: str) -> str:
    pattern = re.compile(r"\{([^{}]+)\}")
    while True:
        match = pattern.search(text)
        if not match:
            break
        choices = match.group(1).split("|")
        text = text[: match.start()] + random.choice(choices) + text[match.end() :]
    return text.strip()[:100]


def parse_target_line(line: str) -> Optional[Tuple[object, Optional[int], str]]:
    line = line.strip()
    if not line:
        return None

    m_priv = re.match(r"^https?://t\.me/c/(\d+)/(\d+)/?$", line)
    if m_priv:
        return (int(f"-100{m_priv.group(1)}"), int(m_priv.group(2)), line)

    m_pub_msg = re.match(r"^https?://t\.me/([A-Za-z0-9_]+)/(\d+)/?$", line)
    if m_pub_msg:
        return (m_pub_msg.group(1), int(m_pub_msg.group(2)), line)

    m_peer = re.match(r"^(?:https?://t\.me/|@)?([A-Za-z0-9_]{4,})/?$", line)
    if m_peer:
        return (m_peer.group(1), None, line)

    return None


class LogEmitter(QObject):
    log_event = Signal(str, str, str)  # account, message, level


class TelegramExpertReporter(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Telegram Expert")
        self.resize(1540, 900)

        self.sessions_dir = "sessions"
        self.selected_accounts: List[str] = []
        self.reason_items: List[Tuple[str, QCheckBox, object]] = []
        self.api_id, self.api_hash = self._load_api_credentials()

        self.emitter = LogEmitter()
        self.emitter.log_event.connect(self._on_log_event)

        self.setStyleSheet(self._stylesheet())
        self._build_ui()

    def _load_api_credentials(self) -> Tuple[int, str]:
        cfg_path = "api_config.json"
        if os.path.exists(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return int(data.get("api_id", 0)), str(data.get("api_hash", ""))
            except Exception:
                pass
        env_id = os.environ.get("TG_API_ID", "")
        env_hash = os.environ.get("TG_API_HASH", "")
        if env_id.isdigit() and env_hash:
            return int(env_id), env_hash
        return 0, ""

    def _stylesheet(self) -> str:
        return """
            QMainWindow, QWidget {
                background-color: #0c100f;
                color: #cfd8d5;
                font-family: 'Segoe UI', sans-serif;
                font-size: 12px;
            }
            QFrame#TopBar {
                background-color: #101514;
                border-bottom: 1px solid #1d2724;
            }
            QFrame#Sidebar {
                background-color: #0e1312;
                border-right: 1px solid #1b2421;
            }
            QFrame#Card {
                background-color: #111615;
                border: 1px solid #1c2623;
                border-radius: 5px;
            }
            QFrame#ThreadBox {
                background-color: #141b19;
                border: 1px solid #212e2a;
                border-radius: 5px;
            }
            QLabel#MutedTitle {
                color: #829690;
                font-size: 11px;
                font-weight: 600;
            }
            QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {
                background-color: #151c1a;
                border: 1px solid #222e2b;
                border-radius: 4px;
                padding: 5px 8px;
                color: #dce6e3;
            }
            QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {
                border: 1px solid #00b87c;
            }
            QPushButton#GreenBtn {
                background-color: #00b87c;
                border: none;
                border-radius: 4px;
                color: #06100c;
                font-weight: 700;
                padding: 6px 14px;
            }
            QPushButton#GreenBtn:hover {
                background-color: #00cf8c;
            }
            QPushButton#DarkBtn {
                background-color: #18201e;
                border: 1px solid #273531;
                border-radius: 4px;
                color: #d3ddd9;
                padding: 5px 12px;
            }
            QPushButton#DarkBtn:hover {
                border-color: #00b87c;
            }
            QPushButton#StepBtn {
                background-color: #1a2321;
                border: 1px solid #293834;
                border-radius: 3px;
                color: #dce6e3;
                padding: 2px 7px;
                font-weight: bold;
            }
            QCheckBox::indicator {
                width: 14px;
                height: 14px;
                border-radius: 3px;
                border: 1px solid #30413c;
                background-color: #141b19;
            }
            QCheckBox::indicator:checked {
                background-color: #00b87c;
                border-color: #00b87c;
            }
            QScrollArea {
                border: none;
                background-color: transparent;
            }
        """

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_v = QVBoxLayout(central)
        root_v.setContentsMargins(0, 0, 0, 0)
        root_v.setSpacing(0)

        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(78)
        top_h = QHBoxLayout(top_bar)
        top_h.setContentsMargins(12, 8, 12, 8)
        top_h.setSpacing(10)

        brand_lbl = QLabel("[777] Telegram Expert")
        brand_lbl.setStyleSheet("color: #00b87c; font-weight: 700; font-size: 13px;")
        brand_lbl.setFixedWidth(185)
        top_h.addWidget(brand_lbl)

        stats = [
            ("52", "#00b87c"),
            ("0", "#f59e0b"),
            ("4", "#eab308"),
            ("2", "#3b82f6"),
            ("5", "#ef4444"),
            ("2", "#a855f7"),
        ]
        for val, color in stats:
            card = QFrame()
            card.setFixedSize(110, 52)
            card.setStyleSheet(
                f"background-color: #151c1a; border: 1px solid #222e2b; "
                f"border-bottom: 2px solid {color}; border-radius: 4px;"
            )
            c_lay = QHBoxLayout(card)
            c_lay.setContentsMargins(10, 4, 10, 4)
            num_lbl = QLabel(val)
            num_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #e2ebe8;")
            c_lay.addWidget(num_lbl)
            c_lay.addStretch()
            top_h.addWidget(card)

        top_h.addStretch()
        btn_help = QPushButton("Помощь")
        btn_help.setObjectName("DarkBtn")
        top_h.addWidget(btn_help)
        root_v.addWidget(top_bar)

        body_h = QHBoxLayout()
        body_h.setContentsMargins(0, 0, 0, 0)
        body_h.setSpacing(8)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(196)
        side_v = QVBoxLayout(sidebar)
        side_v.setContentsMargins(8, 10, 8, 10)
        side_v.setSpacing(4)

        btn_tasks = QPushButton("Диспетчер задач")
        btn_tasks.setObjectName("DarkBtn")
        side_v.addWidget(btn_tasks)

        menu_entries = [
            "ГЛАВНАЯ",
            "Панель аккаунтов",
            "Действия с аккаунтами",
            "АВТО-РЕГИСТРАЦИЯ",
            "СБОР АУДИТОРИИ",
            "РАССЫЛКА СМС",
            "КОНТАКТЫ",
            "ИНВАЙТИНГ",
            "КЛОН КОНТАКТОВ",
            "КЛОН КАНАЛОВ",
            "СТОРИС",
            "ОТЧЕТЫ",
            "СПЕЦИАЛЬНЫЕ МОДУЛИ",
            "Репортер",
        ]
        for entry in menu_entries:
            is_active = entry == "Репортер"
            item_lbl = QLabel(f"  {entry}")
            item_lbl.setFixedHeight(26)
            if is_active:
                item_lbl.setStyleSheet(
                    "background-color: #132821; color: #00d48f; font-weight: 700; border-radius: 4px;"
                )
            elif entry.isupper():
                item_lbl.setStyleSheet("color: #6f827c; font-size: 10px; font-weight: 700; margin-top: 4px;")
            else:
                item_lbl.setStyleSheet("color: #b7c4c0; font-size: 11px;")
            side_v.addWidget(item_lbl)

        side_v.addStretch()
        body_h.addWidget(sidebar)

        mid_card = QFrame()
        mid_card.setObjectName("Card")
        mid_v = QVBoxLayout(mid_card)
        mid_v.setContentsMargins(12, 10, 12, 10)
        mid_v.setSpacing(8)

        lbl_nast = QLabel("НАСТРОЙКИ")
        lbl_nast.setObjectName("MutedTitle")
        mid_v.addWidget(lbl_nast)

        mid_v.addWidget(QLabel("Причины"))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(215)
        scroll_inner = QWidget()
        scroll_v = QVBoxLayout(scroll_inner)
        scroll_v.setContentsMargins(2, 2, 6, 2)
        scroll_v.setSpacing(4)

        for key, label_text, reason_obj in build_reasons():
            cb = QCheckBox(label_text)
            scroll_v.addWidget(cb)
            self.reason_items.append((key, cb, reason_obj))

        scroll.setWidget(scroll_inner)
        mid_v.addWidget(scroll)

        btn_clear_reasons = QPushButton("Отменить выбор")
        btn_clear_reasons.setObjectName("GreenBtn")
        btn_clear_reasons.setFixedWidth(120)
        btn_clear_reasons.clicked.connect(self._clear_reasons)
        mid_v.addWidget(btn_clear_reasons)

        mid_v.addWidget(QLabel("Сообщение (необязательно)"))
        self.msg_input = QLineEdit()
        self.msg_input.setMaxLength(100)
        self.msg_input.setPlaceholderText("Поддерживается spintax, одно сообщение ограничено 100 символами")
        mid_v.addWidget(self.msg_input)

        row_url_cfg = QHBoxLayout()
        col_mode = QVBoxLayout()
        col_mode.addWidget(QLabel("Количество на урле, отправлять жалобу на"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Все сообщения", "Последнее сообщение"])
        col_mode.addWidget(self.mode_combo)

        col_max_m = QVBoxLayout()
        col_max_m.addWidget(QLabel("Максимальное количество сообщений"))
        self.max_msgs_spin = QSpinBox()
        self.max_msgs_spin.setRange(1, 500)
        self.max_msgs_spin.setValue(20)
        col_max_m.addWidget(self.max_msgs_spin)

        row_url_cfg.addLayout(col_mode)
        row_url_cfg.addLayout(col_max_m)
        mid_v.addLayout(row_url_cfg)

        mid_v.addWidget(QLabel("Выберите аккаунты"))
        row_acc = QHBoxLayout()
        self.acc_display = QLineEdit()
        self.acc_display.setReadOnly(True)
        self.acc_display.setPlaceholderText("0")
        btn_pick_acc = QPushButton("Выбрать аккаунты")
        btn_pick_acc.setObjectName("GreenBtn")
        btn_pick_acc.clicked.connect(self._open_account_modal)
        row_acc.addWidget(self.acc_display)
        row_acc.addWidget(btn_pick_acc)
        mid_v.addLayout(row_acc)

        mid_v.addWidget(QLabel("Задержка между репортами"))
        row_delay = QHBoxLayout()
        self.min_delay = QSpinBox()
        self.min_delay.setRange(0, 86400)
        self.min_delay.setPrefix("Мин: ")
        self.min_delay.setSuffix("   сек")
        self.min_delay.setValue(0)

        self.max_delay = QSpinBox()
        self.max_delay.setRange(0, 86400)
        self.max_delay.setPrefix("Макс: ")
        self.max_delay.setSuffix("   сек")
        self.max_delay.setValue(10)
        row_delay.addWidget(self.min_delay)
        row_delay.addWidget(self.max_delay)
        mid_v.addLayout(row_delay)

        row_fw_th = QHBoxLayout()
        col_fw = QVBoxLayout()
        col_fw.addWidget(QLabel("Максимальное время ожидания (FloodWait)"))
        row_fw_val = QHBoxLayout()
        self.flood_spin = QSpinBox()
        self.flood_spin.setRange(1, 86400)
        self.flood_spin.setValue(300)
        row_fw_val.addWidget(self.flood_spin)
        row_fw_val.addWidget(QLabel("сек"))
        col_fw.addLayout(row_fw_val)

        col_th = QVBoxLayout()
        col_th.addWidget(QLabel("Управление потоками"))
        row_th_toggle = QHBoxLayout()
        self.btn_th_on = QPushButton("✓")
        self.btn_th_on.setCheckable(True)
        self.btn_th_on.setChecked(True)
        self.btn_th_off = QPushButton("✕")
        self.btn_th_off.setCheckable(True)
        self.btn_th_on.clicked.connect(lambda: self._set_threads_enabled(True))
        self.btn_th_off.clicked.connect(lambda: self._set_threads_enabled(False))
        row_th_toggle.addWidget(self.btn_th_on)
        row_th_toggle.addWidget(self.btn_th_off)
        col_th.addLayout(row_th_toggle)

        row_fw_th.addLayout(col_fw)
        row_fw_th.addLayout(col_th)
        mid_v.addLayout(row_fw_th)

        self.thread_panel = QFrame()
        self.thread_panel.setObjectName("ThreadBox")
        th_v = QVBoxLayout(self.thread_panel)
        th_v.setContentsMargins(10, 8, 10, 8)
        th_v.setSpacing(6)

        th_v.addWidget(QLabel("Управление потоками"))
        th_v.addWidget(QLabel("Количество потоков"))

        row_th_cnt = QHBoxLayout()
        self.threads_count_spin = QSpinBox()
        self.threads_count_spin.setRange(1, 100)
        self.threads_count_spin.setValue(1)
        btn_th_minus = QPushButton("-")
        btn_th_minus.setObjectName("StepBtn")
        btn_th_minus.clicked.connect(self.threads_count_spin.stepDown)
        btn_th_plus = QPushButton("+")
        btn_th_plus.setObjectName("StepBtn")
        btn_th_plus.clicked.connect(self.threads_count_spin.stepUp)
        row_th_cnt.addWidget(self.threads_count_spin)
        row_th_cnt.addWidget(btn_th_minus)
        row_th_cnt.addWidget(btn_th_plus)
        th_v.addLayout(row_th_cnt)

        th_v.addWidget(QLabel("Задержки"))
        row_th_delay = QHBoxLayout()

        self.th_min_spin = QSpinBox()
        self.th_min_spin.setRange(0, 86400)
        self.th_min_spin.setPrefix("Мин: ")
        self.th_min_spin.setSuffix("  сек")
        self.th_min_spin.setValue(1)
        btn_tmin_dec = QPushButton("-")
        btn_tmin_dec.setObjectName("StepBtn")
        btn_tmin_dec.clicked.connect(self.th_min_spin.stepDown)
        btn_tmin_inc = QPushButton("+")
        btn_tmin_inc.setObjectName("StepBtn")
        btn_tmin_inc.clicked.connect(self.th_min_spin.stepUp)

        self.th_max_spin = QSpinBox()
        self.th_max_spin.setRange(0, 86400)
        self.th_max_spin.setPrefix("Макс: ")
        self.th_max_spin.setSuffix("  сек")
        self.th_max_spin.setValue(10)
        btn_tmax_dec = QPushButton("-")
        btn_tmax_dec.setObjectName("StepBtn")
        btn_tmax_dec.clicked.connect(self.th_max_spin.stepDown)
        btn_tmax_inc = QPushButton("+")
        btn_tmax_inc.setObjectName("StepBtn")
        btn_tmax_inc.clicked.connect(self.th_max_spin.stepUp)

        row_th_delay.addWidget(self.th_min_spin)
        row_th_delay.addWidget(btn_tmin_dec)
        row_th_delay.addWidget(btn_tmin_inc)
        row_th_delay.addWidget(self.th_max_spin)
        row_th_delay.addWidget(btn_tmax_dec)
        row_th_delay.addWidget(btn_tmax_inc)
        th_v.addLayout(row_th_delay)

        mid_v.addWidget(self.thread_panel)

        row_launch = QHBoxLayout()
        row_launch.addStretch()
        self.btn_start = QPushButton("▶  Запустить")
        self.btn_start.setObjectName("GreenBtn")
        self.btn_start.setFixedWidth(135)
        self.btn_start.clicked.connect(self.on_start_clicked)
        row_launch.addWidget(self.btn_start)
        row_launch.addStretch()
        mid_v.addLayout(row_launch)

        body_h.addWidget(mid_card, stretch=1)

        right_card = QFrame()
        right_card.setObjectName("Card")
        right_v = QVBoxLayout(right_card)
        right_v.setContentsMargins(12, 10, 12, 10)
        right_v.setSpacing(8)

        top_right_hdr = QHBoxLayout()
        lbl_rep_hdr = QLabel("Репортер")
        lbl_rep_hdr.setStyleSheet("font-size: 13px; font-weight: 700; color: #e2ebe8;")
        btn_clear_top = QPushButton("Очистить")
        btn_clear_top.setObjectName("GreenBtn")
        btn_clear_top.clicked.connect(self._clear_all_right)
        self.lbl_count = QLabel("КОЛИЧЕСТВО : 0")
        self.lbl_count.setObjectName("MutedTitle")

        top_right_hdr.addWidget(lbl_rep_hdr)
        top_right_hdr.addWidget(btn_clear_top)
        top_right_hdr.addWidget(self.lbl_count)
        top_right_hdr.addStretch()
        right_v.addLayout(top_right_hdr)

        self.links_box = QPlainTextEdit()
        self.links_box.setPlaceholderText(LINK_PLACEHOLDER)
        self.links_box.textChanged.connect(self._refresh_link_count)
        right_v.addWidget(self.links_box, stretch=2)

        res_hdr = QHBoxLayout()
        lbl_res = QLabel("РЕЗУЛЬТАТЫ")
        lbl_res.setObjectName("MutedTitle")
        btn_clear_res = QPushButton("Очистить")
        btn_clear_res.setObjectName("GreenBtn")
        btn_clear_res.clicked.connect(self._clear_results)
        res_hdr.addWidget(lbl_res)
        res_hdr.addWidget(btn_clear_res)
        res_hdr.addStretch()
        right_v.addLayout(res_hdr)

        self.results_box = QPlainTextEdit()
        self.results_box.setReadOnly(True)
        self.results_box.setMaximumHeight(95)
        right_v.addWidget(self.results_box)

        act_hdr = QHBoxLayout()
        lbl_act = QLabel("ДЕЙСТВИЯ ПРОГРАММЫ")
        lbl_act.setObjectName("MutedTitle")
        act_hdr.addWidget(lbl_act)
        act_hdr.addStretch()
        btn_act_down = QPushButton("↓")
        btn_act_down.setObjectName("GreenBtn")
        btn_act_down.setFixedWidth(30)
        btn_act_down.clicked.connect(self._scroll_logs_to_bottom)
        btn_act_clr = QPushButton("✕")
        btn_act_clr.setObjectName("GreenBtn")
        btn_act_clr.setFixedWidth(30)
        btn_act_clr.clicked.connect(self._clear_actions)
        act_hdr.addWidget(btn_act_down)
        act_hdr.addWidget(btn_act_clr)
        right_v.addLayout(act_hdr)

        act_grid = QGridLayout()
        act_grid.addWidget(QLabel("Время"), 0, 0)
        act_grid.addWidget(QLabel("Аккаунт"), 0, 1)
        act_grid.addWidget(QLabel("Сообщение"), 0, 2)

        self.col_time = QPlainTextEdit()
        self.col_time.setReadOnly(True)
        self.col_time.setMaximumHeight(95)

        self.col_acc = QPlainTextEdit()
        self.col_acc.setReadOnly(True)
        self.col_acc.setMaximumHeight(95)

        self.col_msg = QPlainTextEdit()
        self.col_msg.setReadOnly(True)
        self.col_msg.setMaximumHeight(95)

        act_grid.addWidget(self.col_time, 1, 0)
        act_grid.addWidget(self.col_acc, 1, 1)
        act_grid.addWidget(self.col_msg, 1, 2)
        right_v.addLayout(act_grid)

        info_box = QPlainTextEdit()
        info_box.setReadOnly(True)
        info_box.setPlainText(IMPORTANT_INFO_TEXT)
        info_box.setMaximumHeight(130)
        info_box.setStyleSheet("color: #8ea39d; font-size: 11px;")
        right_v.addWidget(info_box)

        body_h.addWidget(right_card, stretch=1)
        root_v.addLayout(body_h)

    def _clear_reasons(self):
        for _, cb, _ in self.reason_items:
            cb.setChecked(False)

    def _set_threads_enabled(self, enabled: bool):
        self.btn_th_on.setChecked(enabled)
        self.btn_th_off.setChecked(not enabled)
        self.thread_panel.setVisible(enabled)

    def _open_account_modal(self):
        dlg = SelectAccountsDialog(self.sessions_dir, self.selected_accounts, self)
        if dlg.exec() == QDialog.Accepted:
            self.selected_accounts = dlg.get_selected_sessions()
            self.acc_display.setText(str(len(self.selected_accounts)))

    def _refresh_link_count(self):
        valid = [
            line
            for line in self.links_box.toPlainText().splitlines()
            if parse_target_line(line) is not None
        ]
        self.lbl_count.setText(f"КОЛИЧЕСТВО : {len(valid)}")

    def _clear_all_right(self):
        self.links_box.clear()
        self._clear_results()

    def _clear_results(self):
        self.results_box.clear()
        self._clear_actions()

    def _clear_actions(self):
        self.col_time.clear()
        self.col_acc.clear()
        self.col_msg.clear()

    def _scroll_logs_to_bottom(self):
        for box in (self.results_box, self.col_time, self.col_acc, self.col_msg):
            sb = box.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_log_event(self, account: str, message: str, level: str):
        now_t = datetime.now().strftime("%H:%M:%S")
        self.results_box.appendPlainText(f"[{now_t}] [{level}] {account} — {message}")
        self.col_time.appendPlainText(now_t)
        self.col_acc.appendPlainText(account)
        self.col_msg.appendPlainText(message)

    @asyncSlot()
    async def on_start_clicked(self):
        if not self.api_id or not self.api_hash:
            self._on_log_event("SYSTEM", "Set api_config.json or TG_API_ID / TG_API_HASH.", "ERR")
            return

        selected_reasons = [(k, r_obj) for k, cb, r_obj in self.reason_items if cb.isChecked()]
        if not selected_reasons:
            self._on_log_event("SYSTEM", "Select at least one reason in Причины.", "ERR")
            return

        targets = [
            t
            for line in self.links_box.toPlainText().splitlines()
            if (t := parse_target_line(line)) is not None
        ]
        if not targets:
            self._on_log_event("SYSTEM", "Provide at least one valid target link.", "ERR")
            return

        accounts = list(self.selected_accounts)
        if not accounts:
            os.makedirs(self.sessions_dir, exist_ok=True)
            accounts = sorted(
                f[:-8] for f in os.listdir(self.sessions_dir) if f.endswith(".session")
            )
        if not accounts:
            self._on_log_event("SYSTEM", "No .session accounts found in sessions/.", "ERR")
            return

        threads_enabled = self.btn_th_on.isChecked()
        concurrency = self.threads_count_spin.value() if threads_enabled else 1
        semaphore = asyncio.Semaphore(max(1, concurrency))

        self.btn_start.setEnabled(False)
        self.btn_start.setText("Выполняется...")

        try:
            await asyncio.gather(
                *(
                    self._worker(acc, targets, selected_reasons, semaphore, threads_enabled)
                    for acc in accounts
                )
            )
        finally:
            self.btn_start.setEnabled(True)
            self.btn_start.setText("▶  Запустить")

    async def _worker(
        self,
        account_name: str,
        targets: List[Tuple[object, Optional[int], str]],
        selected_reasons: List[Tuple[str, object]],
        semaphore: asyncio.Semaphore,
        threads_enabled: bool,
    ):
        async with semaphore:
            session_path = os.path.join(self.sessions_dir, account_name)
            client = TelegramClient(session_path, self.api_id, self.api_hash)
            try:
                await client.connect()
                if not await client.is_user_authorized():
                    self.emitter.log_event.emit(account_name, "Session not authorized", "SKIP")
                    return

                for peer_raw, msg_id, raw_line in targets:
                    try:
                        entity = await client.get_entity(peer_raw)
                        input_peer = await client.get_input_entity(entity)
                    except Exception as exc:
                        self.emitter.log_event.emit(account_name, f"{raw_line}: {exc}", "ERR")
                        continue

                    if msg_id is not None:
                        msg_ids = [msg_id]
                    else:
                        if self.mode_combo.currentText() == "Последнее сообщение":
                            msgs = await client.get_messages(entity, limit=1)
                        else:
                            msgs = await client.get_messages(
                                entity, limit=self.max_msgs_spin.value(), reverse=True
                            )
                        msg_ids = [m.id for m in msgs if getattr(m, "id", None)] or [None]

                    for reason_key, reason_obj in selected_reasons:
                        for t_msg_id in msg_ids:
                            comment_txt = parse_spintax(self.msg_input.text())
                            try:
                                if t_msg_id is not None:
                                    await client(
                                        functions.messages.ReportRequest(
                                            peer=input_peer,
                                            id=[t_msg_id],
                                            reason=reason_obj,
                                            message=comment_txt,
                                        )
                                    )
                                else:
                                    await client(
                                        functions.account.ReportPeerRequest(
                                            peer=input_peer,
                                            reason=reason_obj,
                                            message=comment_txt,
                                        )
                                    )

                                self.emitter.log_event.emit(
                                    account_name,
                                    f"Reported {raw_line} [{reason_key}] msg={t_msg_id}",
                                    "OK",
                                )

                                d_min = self.min_delay.value()
                                d_max = max(d_min, self.max_delay.value())
                                await asyncio.sleep(random.uniform(d_min, d_max))

                                if threads_enabled:
                                    th_min = self.th_min_spin.value()
                                    th_max = max(th_min, self.th_max_spin.value())
                                    await asyncio.sleep(random.uniform(th_min, th_max))

                            except FloodWaitError as fw:
                                if fw.seconds > self.flood_spin.value():
                                    self.emitter.log_event.emit(
                                        account_name,
                                        f"FloodWait {fw.seconds}s > limit, skipped",
                                        "DROP",
                                    )
                                    return
                                self.emitter.log_event.emit(
                                    account_name,
                                    f"FloodWait {fw.seconds}s, waiting...",
                                    "WAIT",
                                )
                                await asyncio.sleep(fw.seconds + 1)

                            except RPCError as rpc_err:
                                self.emitter.log_event.emit(account_name, str(rpc_err), "ERR")
            finally:
                await client.disconnect()


def main():
    app = QApplication(sys.argv)
    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)

    window = TelegramExpertReporter()
    window.show()

    with loop:
        loop.run_forever()


if __name__ == "__main__":
    main()
