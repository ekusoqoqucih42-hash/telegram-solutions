import os
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


class SelectAccountsDialog(QDialog):
    def __init__(self, sessions_dir: str, selected_names: List[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Выберите аккаунты")
        self.resize(1120, 620)
        self.sessions_dir = sessions_dir
        self.selected_set = set(selected_names)

        self.setStyleSheet(
            """
            QDialog {
                background-color: #0d1110;
                color: #d8e2df;
                font-family: 'Segoe UI', sans-serif;
                font-size: 12px;
            }
            QLineEdit, QSpinBox {
                background-color: #141a18;
                border: 1px solid #26332f;
                border-radius: 4px;
                padding: 5px 8px;
                color: #e4ecea;
            }
            QPushButton {
                background-color: #18201e;
                border: 1px solid #283834;
                border-radius: 4px;
                padding: 5px 12px;
                color: #dce6e3;
            }
            QPushButton:hover {
                border-color: #00b87c;
            }
            QPushButton#ApplyBtn {
                background-color: #00b87c;
                color: #07110d;
                font-weight: 700;
                border: none;
                padding: 7px 28px;
            }
            QTableWidget {
                background-color: #111615;
                gridline-color: #1e2926;
                border: 1px solid #222e2b;
                color: #d5dfdc;
            }
            QHeaderView::section {
                background-color: #161d1b;
                color: #8ea39d;
                padding: 6px;
                border: none;
                border-bottom: 1px solid #23302c;
            }
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        top_apply = QHBoxLayout()
        top_apply.addStretch()
        self.btn_apply = QPushButton("Применить")
        self.btn_apply.setObjectName("ApplyBtn")
        self.btn_apply.clicked.connect(self.accept)
        top_apply.addWidget(self.btn_apply)
        top_apply.addStretch()
        layout.addLayout(top_apply)

        filter_row = QHBoxLayout()
        btn_filter = QPushButton("Фильтр")
        btn_filter.clicked.connect(self._reset_filter)
        filter_row.addWidget(btn_filter)
        filter_row.addStretch()
        layout.addLayout(filter_row)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("From:"))
        self.spin_from = QSpinBox()
        self.spin_from.setRange(1, 99999)
        self.spin_from.setValue(1)
        toolbar.addWidget(self.spin_from)

        toolbar.addWidget(QLabel("To:"))
        self.spin_to = QSpinBox()
        self.spin_to.setRange(1, 99999)
        self.spin_to.setValue(30)
        toolbar.addWidget(self.spin_to)

        btn_select = QPushButton("Select")
        btn_select.clicked.connect(self._select_range)
        toolbar.addWidget(btn_select)

        btn_choose_all = QPushButton("Choose all")
        btn_choose_all.clicked.connect(self._choose_all)
        toolbar.addWidget(btn_choose_all)

        toolbar.addStretch()
        toolbar.addWidget(QLabel("Search:"))
        self.search_input = QLineEdit()
        self.search_input.setFixedWidth(180)
        self.search_input.setPlaceholderText("50")
        self.search_input.textChanged.connect(self._populate_table)
        toolbar.addWidget(self.search_input)
        layout.addLayout(toolbar)

        headers = [
            "#",
            "Avatar",
            "Phone",
            "Username",
            "Name",
            "Age",
            "AppVersion",
            "Mobile",
            "Ping",
            "Proxy",
            "Status",
            "Region",
            "Alive",
            "Activities",
        ]
        self.table = QTableWidget(0, len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.itemChanged.connect(self._sync_selection_from_table)
        layout.addWidget(self.table)

        self._populate_table()

    def _reset_filter(self):
        self.search_input.clear()
        self._populate_table()

    def _get_sessions(self) -> List[str]:
        os.makedirs(self.sessions_dir, exist_ok=True)
        return sorted(f[:-8] for f in os.listdir(self.sessions_dir) if f.endswith(".session"))

    def _sync_selection_from_table(self, item: QTableWidgetItem):
        if item.column() != 0:
            return
        session_name = item.data(Qt.UserRole)
        if not session_name:
            return
        if item.checkState() == Qt.Checked:
            self.selected_set.add(session_name)
        else:
            self.selected_set.discard(session_name)

    def _populate_table(self):
        query = self.search_input.text().strip().lower()
        sessions = [s for s in self._get_sessions() if not query or query in s.lower()]

        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(sessions))
            for idx, name in enumerate(sessions, start=1):
                chk_item = QTableWidgetItem(str(idx))
                chk_item.setFlags(chk_item.flags() | Qt.ItemIsUserCheckable)
                chk_item.setCheckState(Qt.Checked if name in self.selected_set else Qt.Unchecked)
                chk_item.setData(Qt.UserRole, name)
                self.table.setItem(idx - 1, 0, chk_item)

                self.table.setItem(idx - 1, 1, QTableWidgetItem(""))
                self.table.setItem(idx - 1, 2, QTableWidgetItem(name))
                self.table.setItem(idx - 1, 3, QTableWidgetItem(""))
                self.table.setItem(idx - 1, 4, QTableWidgetItem(name))
                self.table.setItem(idx - 1, 5, QTableWidgetItem(""))
                self.table.setItem(idx - 1, 6, QTableWidgetItem("11.3.3 (54162)"))
                self.table.setItem(idx - 1, 7, QTableWidgetItem("Phone: SDK 33"))
                self.table.setItem(idx - 1, 8, QTableWidgetItem("100 ms"))
                self.table.setItem(idx - 1, 9, QTableWidgetItem("Free"))
                self.table.setItem(idx - 1, 10, QTableWidgetItem("Alive"))
                self.table.setItem(idx - 1, 11, QTableWidgetItem(""))
                self.table.setItem(idx - 1, 12, QTableWidgetItem("✓"))
                self.table.setItem(idx - 1, 13, QTableWidgetItem(""))
        finally:
            self.table.blockSignals(False)

    def _select_range(self):
        f_idx = self.spin_from.value() - 1
        t_idx = self.spin_to.value() - 1
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if f_idx <= r <= t_idx:
                item.setCheckState(Qt.Checked)

    def _choose_all(self):
        for r in range(self.table.rowCount()):
            self.table.item(r, 0).setCheckState(Qt.Checked)

    def get_selected_sessions(self) -> List[str]:
        return sorted(self.selected_set)
