"""Диалог редактирования одной записи: виджет создаётся под тип поля."""

from __future__ import annotations

import json
from datetime import date

from PySide6.QtCore import Qt, QDate
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QPlainTextEdit,
    QCheckBox, QComboBox, QDateEdit, QDoubleSpinBox, QVBoxLayout, QLabel,
)

from ..core.schema import FieldDef, RecordSchema


class RecordDialog(QDialog):
    """Форма ввода/редактирования записи по схеме."""

    def __init__(self, schema: RecordSchema, data: dict | None = None, parent=None):
        super().__init__(parent)
        self._schema = schema
        self.setWindowTitle(
            f"{'Изменение' if data else 'Новая'} записи — {schema.name}"
        )
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        layout.addLayout(form)

        self._widgets: dict[str, tuple[FieldDef, object]] = {}
        src = data or {}
        for f in schema.fields:
            w = self._make_widget(f, src.get(f.key, f.empty_value()))
            self._widgets[f.key] = (f, w)
            mark = " *" if f.required else ""
            form.addRow(f.label + mark, w)

        hint = QLabel("Поля, отмеченные *, обязательны.")
        hint.setStyleSheet("color: gray;")
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=self
        )
        buttons.button(QDialogButtonBox.Ok).setText("Сохранить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------
    def _make_widget(self, f: FieldDef, value):
        if f.type == "multiline":
            w = QPlainTextEdit()
            w.setFixedHeight(120)
            if value:
                w.setPlainText(str(value))
            return w

        if f.type == "bool":
            w = QCheckBox()
            w.setChecked(bool(value))
            return w

        if f.type == "enum":
            w = QComboBox()
            w.addItem("")  # не выбрано
            w.addItems(f.options)
            idx = w.findText(str(value)) if value is not None else -1
            w.setCurrentIndex(max(idx, 0))
            return w

        if f.type == "date":
            w = QDateEdit()
            w.setCalendarPopup(True)
            w.setDisplayFormat("yyyy-MM-dd")
            if isinstance(value, str) and len(value) == 10:
                y, m, d = map(int, value.split("-"))
                w.setDate(QDate(y, m, d))
                w.setEnabled(True)
            else:
                w.setDate(QDate.currentDate())
            w.setProperty("_nullable", value is None)
            chk = QCheckBox("указана")
            chk.setChecked(value is not None)
            w.setEnabled(chk.isChecked())
            chk.toggled.connect(w.setEnabled)
            from PySide6.QtWidgets import QWidget, QHBoxLayout
            holder = QWidget()
            hb = QHBoxLayout(holder)
            hb.setContentsMargins(0, 0, 0, 0)
            hb.addWidget(chk)
            hb.addWidget(w)
            holder._check = chk  # type: ignore[attr-defined]
            holder._edit = w      # type: ignore[attr-defined]
            return holder

        if f.type == "number":
            w = QDoubleSpinBox()
            w.setDecimals(2)
            w.setRange(
                f.min if f.min is not None else -1e12,
                f.max if f.max is not None else 1e12,
            )
            if isinstance(value, (int, float)):
                w.setValue(float(value))
            return w

        # text
        w = QLineEdit(str(value) if value is not None else "")
        if f.pattern:
            w.setPlaceholderText(f"шаблон: {f.pattern}")
        return w

    # ------------------------------------------------------------------
    def values(self) -> dict:
        out: dict = {}
        for key, (f, w) in self._widgets.items():
            if f.type == "multiline":
                out[key] = w.toPlainText()
            elif f.type == "bool":
                out[key] = w.isChecked()
            elif f.type == "enum":
                out[key] = w.currentText()
            elif f.type == "date":
                out[key] = (
                    w._edit.date().toString("yyyy-MM-dd")
                    if w._check.isChecked() else None
                )
            elif f.type == "number":
                out[key] = w.value()
            else:
                out[key] = w.text()
        return out

    def as_json(self) -> str:
        return json.dumps(self.values(), ensure_ascii=False, indent=2)
