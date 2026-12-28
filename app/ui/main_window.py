"""Главное окно комплекса ведения записей."""

from __future__ import annotations

import json
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPushButton, QSortFilterProxyModel, QTableView, QVBoxLayout,
    QWidget,
)

from ..core.db import Database, DatabaseError, default_db_path
from ..core.schema import RecordSchema, demo_schema
from .models import RecordsModel
from .record_dialog import RecordDialog
from .schema_dialog import SchemaDialog


class MainWindow(QMainWindow):
    def __init__(self, db: Database | None = None):
        super().__init__()
        self.db = db or Database()
        self.schema: RecordSchema | None = self.db.current_schema()
        self._search_text = ""
        self._sort_key: str | None = None
        self._sort_desc = False

        self.setWindowTitle("Комплекс ведения записей — RecordKeeper")
        self.resize(1080, 640)

        self._build_menu()
        self._build_central()
        self.model = RecordsModel(self.schema or demo_schema(), self)
        self.tbl.setModel(self.model)

        if self.schema is None:
            # Первая запущенная база: предлагаем стартовый формат
            ret = QMessageBox.question(
                self, "Формат не задан",
                "В базе ещё не определён формат записи.\n"
                "Создать демонстрационный формат «Заявка»?",
                QMessageBox.Yes | QMessageBox.No,
            )
            schema = demo_schema() if ret == QMessageBox.Yes else None
            if schema is not None:
                self.db.save_schema(schema)
                self.schema = self.db.current_schema()
                self.model.set_schema(self.schema)
        self.refresh()

    # ------------------------------------------------------------------
    def _build_menu(self) -> None:
        mb = self.menuBar()

        m_file = mb.addMenu("&Файл")
        self._act(m_file, "Открыть базу…", QKeySequence("Ctrl+O"), self.open_db)
        self._act(m_file, "Сменить базу…", None, self.open_db)
        m_file.addSeparator()
        self._act(m_file, "&Экспорт в JSON…", QKeySequence("Ctrl+E"), self.export_json)
        self._act(m_file, "&Импорт из JSON…", QKeySequence("Ctrl+I"), self.import_json)
        m_file.addSeparator()
        self._act(m_file, "Вы&ход", QKeySequence.Quit, self.close)

        m_rec = mb.addMenu("&Записи")
        self._act(m_rec, "&Новая запись", QKeySequence("Ctrl+N"), self.new_record)
        self._act(m_rec, "&Изменить", QKeySequence("Return"), self.edit_selected)
        self._act(m_rec, "&Удалить", QKeySequence.Delete, self.delete_selected)

        m_fmt = mb.addMenu("&Формат")
        self._act(m_fmt, "Настроить схему…", QKeySequence("Ctrl+F"), self.edit_schema)
        self._act(m_fmt, "Демо-формат «Заявка»", None, self.load_demo_schema)

    def _act(self, menu, text, seq, slot):
        a = QAction(text, self)
        if seq:
            a.setShortcut(seq)
        a.triggered.connect(slot)
        menu.addAction(a)
        return a

    # ------------------------------------------------------------------
    def _build_central(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)

        bar = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("Поиск по всем полям…")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(self._on_search)
        btn_new = QPushButton("＋ Новая")
        btn_new.clicked.connect(self.new_record)
        btn_edit = QPushButton("✎ Изменить")
        btn_edit.clicked.connect(self.edit_selected)
        btn_del = QPushButton("🗑 Удалить")
        btn_del.clicked.connect(self.delete_selected)
        btn_schema = QPushButton("Формат…")
        btn_schema.clicked.connect(self.edit_schema)
        for w in (self.ed_search, btn_new, btn_edit, btn_del, btn_schema):
            bar.addWidget(w)
        root.addLayout(bar)

        self.tbl = QTableView()
        self.tbl.setSelectionBehavior(QTableView.SelectRows)
        self.tbl.setSelectionMode(QTableView.SingleSelection)
        self.tbl.setSortingEnabled(False)  # сортируем на стороне SQL
        self.tbl.horizontalHeader().setStretchLastSection(True)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.doubleClicked.connect(lambda _i: self.edit_selected())
        root.addWidget(self.tbl, 1)

        self.lb_status = QLabel("")
        root.addWidget(self.lb_status)
        self.setCentralWidget(central)

    # ------------------------------------------------------------------
    # Данные
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        if self.schema is None:
            self.model.set_rows([])
            self.lb_status.setText("Формат записи не задан. Меню «Формат» → настроить.")
            return
        rows = self.db.list(
            search=self._search_text,
            sort_key=self._sort_key,
            sort_desc=self._sort_desc,
            schema=self.schema,
        )
        self.model.set_rows(rows)
        total = self.db.count()
        path = self.db.path
        self.lb_status.setText(
            f"Показано: {len(rows)} из {total} | БД: {path} | "
            f"Формат: «{self.schema.name}» v{self.schema.version}"
        )

    def _on_search(self, text: str) -> None:
        self._search_text = text
        self.refresh()

    # ------------------------------------------------------------------
    # CRUD действия
    # ------------------------------------------------------------------
    def _require_schema(self) -> bool:
        if self.schema is None:
            QMessageBox.information(
                self, "Нет формата",
                "Сначала определите формат записи (меню «Формат»).")
            return False
        return True

    def new_record(self) -> None:
        if not self._require_schema():
            return
        data = {"created": date.today().isoformat()}
        dlg = RecordDialog(self.schema, data, self)
        if dlg.exec():
            try:
                self.db.create(self.schema, dlg.values())
                self.refresh()
            except DatabaseError as e:
                QMessageBox.warning(self, "Ошибка ввода", str(e))

    def selected_row(self) -> int | None:
        idx = self.tbl.currentIndex()
        return idx.row() if idx.isValid() else None

    def edit_selected(self) -> None:
        if not self._require_schema():
            return
        row = self.selected_row()
        rec = self.model.record_at(row) if row is not None else None
        if rec is None:
            QMessageBox.information(self, "Не выбрано", "Выберите запись в таблице.")
            return
        payload = json.loads(rec["json_data"])
        dlg = RecordDialog(self.schema, payload, self)
        if dlg.exec():
            try:
                self.db.update(self.schema, int(rec["id"]), dlg.values())
                self.refresh()
            except DatabaseError as e:
                QMessageBox.warning(self, "Ошибка ввода", str(e))

    def delete_selected(self) -> None:
        row = self.selected_row()
        rid = self.model.record_id(row) if row is not None else None
        if rid is None:
            QMessageBox.information(self, "Не выбрано", "Выберите запись в таблице.")
            return
        label = json.loads(self.model.record_at(row)["json_data"]).get("title", f"id={rid}")
        if QMessageBox.question(
            self, "Удаление",
            f"Удалить запись «{label}»?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes:
            self.db.delete(rid)
            self.refresh()

    # ------------------------------------------------------------------
    # Схема
    # ------------------------------------------------------------------
    def edit_schema(self) -> None:
        base = self.schema or demo_schema()
        dlg = SchemaDialog(base, self)
        if dlg.exec() and dlg.result_schema is not None:
            n = self.db.count()
            if n and self.schema and dlg.result_schema.to_json() != self.schema.to_json():
                if QMessageBox.question(
                    self, "Изменение формата",
                    f"Формат изменён. В базе {n} записей — они будут "
                    "переведены в новую версию (неподходящие значения "
                    "обнуляются). Продолжить?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                ) != QMessageBox.Yes:
                    return
            try:
                self.db.save_schema(dlg.result_schema)
                self.schema = self.db.current_schema()
                self.model.set_schema(self.schema)
                self.refresh()
            except Exception as e:  # noqa: BLE001
                QMessageBox.critical(self, "Ошибка", str(e))

    def load_demo_schema(self) -> None:
        self.db.save_schema(demo_schema())
        self.schema = self.db.current_schema()
        self.model.set_schema(self.schema)
        self.refresh()

    # ------------------------------------------------------------------
    # Файловые операции
    # ------------------------------------------------------------------
    def open_db(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Открыть базу SQLite", str(default_db_path().parent),
            "Базы SQLite (*.db *.sqlite *.db3);;Все файлы (*)")
        if not path:
            return
        try:
            new = Database(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Ошибка", f"Не удалось открыть базу:\n{e}")
            return
        self.db.close()
        self.db = new
        self.schema = self.db.current_schema()
        if self.schema:
            self.model.set_schema(self.schema)
        self.refresh()

    def export_json(self) -> None:
        if not self._require_schema():
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт в JSON", str(default_db_path().with_suffix(".json")),
            "JSON (*.json)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.db.export_json(self.schema))
        QMessageBox.information(self, "Экспорт", f"Сохранено: {path}")

    def import_json(self) -> None:
        if not self._require_schema():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Импорт из JSON", str(default_db_path().with_suffix(".json")),
            "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as fh:
                ok, errs = self.db.import_json(self.schema, fh.read())
        except (OSError, ValueError, DatabaseError) as e:
            QMessageBox.critical(self, "Импорт", f"Ошибка: {e}")
            return
        self.refresh()
        msg = f"Импортировано записей: {ok}."
        if errs:
            msg += "\nПропущено с ошибками:\n" + "\n".join(errs[:10])
        QMessageBox.information(self, "Импорт", msg)

    # ------------------------------------------------------------------
    def closeEvent(self, event):  # noqa: N802
        self.db.close()
        super().closeEvent(event)
