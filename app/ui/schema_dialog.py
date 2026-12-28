"""Редактор формата записи (схемы): поля, типы, ограничения.

Диалог состоит из списка полей и панели свойств выбранного поля.
Кнопка «Применить» возвращает готовый RecordSchema; версия при
изменении формата увеличивается автоматически (см. Database.save_schema).
"""

from __future__ import annotations

import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from ..core.schema import FIELD_TYPES, FieldDef, RecordSchema

TYPE_LABELS = {
    "text": "Текст (одна строка)",
    "multiline": "Текст (многострочный)",
    "number": "Число",
    "date": "Дата",
    "bool": "Да/Нет",
    "enum": "Перечисление",
}


class NullableSpin(QWidget):
    """Числовое ограничение с возможностью «не задано»."""

    changed = Signal()

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.chk = QCheckBox(title)
        self.spin = QDoubleSpinBox()
        self.spin.setRange(-1e9, 1e9)
        self.spin.setEnabled(False)
        self.chk.toggled.connect(self.spin.setEnabled)
        self.chk.toggled.connect(self.changed)
        self.spin.valueChanged.connect(self.changed)
        lay.addWidget(self.chk)
        lay.addWidget(self.spin)

    def value(self):
        return self.spin.value() if self.chk.isChecked() else None

    def setValue(self, v):  # noqa: N802
        if v is None:
            self.chk.setChecked(False)
        else:
            self.chk.setChecked(True)
            self.spin.setValue(float(v))


class FieldEditor(QWidget):
    """Панель свойств одного поля схемы."""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loading = False
        self.error = ""

        form = QFormLayout(self)
        self.ed_key = QLineEdit()
        self.ed_key.setPlaceholderText("латиница/цифры/_")
        self.ed_label = QLineEdit()
        self.cb_type = QComboBox()
        for t in FIELD_TYPES:
            self.cb_type.addItem(TYPE_LABELS[t], t)
        self.chk_required = QCheckBox("обязательное поле")
        self.ed_options = QLineEdit()
        self.ed_options.setPlaceholderText("варианты через ; (для enum)")
        self.sp_min = NullableSpin("мин.")
        self.sp_max = NullableSpin("макс.")
        self.ed_pattern = QLineEdit()
        self.ed_pattern.setPlaceholderText("regex (для text)")
        self.ed_default = QLineEdit()

        bounds = QHBoxLayout()
        bounds.addWidget(self.sp_min)
        bounds.addWidget(self.sp_max)

        form.addRow("Ключ (колонка)", self.ed_key)
        form.addRow("Название", self.ed_label)
        form.addRow("Тип", self.cb_type)
        form.addRow("", self.chk_required)
        form.addRow("Варианты", self.ed_options)
        form.addRow("Границы", bounds)
        form.addRow("Шаблон", self.ed_pattern)
        form.addRow("По умолчанию", self.ed_default)

        for w in (self.ed_key, self.ed_label, self.ed_options,
                  self.ed_pattern, self.ed_default):
            w.textChanged.connect(self._emit)
        self.cb_type.currentIndexChanged.connect(self._on_type)
        self.chk_required.stateChanged.connect(self._emit)
        self.sp_min.changed.connect(self._emit)
        self.sp_max.changed.connect(self._emit)

        self._apply_type_visibility()

    # ------------------------------------------------------------------
    def _emit(self, *_):
        if not self._loading:
            self.changed.emit()

    def _on_type(self, *_):
        self._apply_type_visibility()
        self._emit()

    def _apply_type_visibility(self):
        t = self.cb_type.currentData() or "text"
        self.ed_options.setEnabled(t == "enum")
        self.sp_min.setEnabled(t == "number")
        self.sp_max.setEnabled(t == "number")
        self.ed_pattern.setEnabled(t == "text")
        self.ed_default.setEnabled(t != "bool")

    def load(self, f: FieldDef) -> None:
        self._loading = True
        self.ed_key.setText(f.key)
        self.ed_label.setText(f.label)
        self.cb_type.setCurrentIndex(max(self.cb_type.findData(f.type), 0))
        self.chk_required.setChecked(f.required)
        self.ed_options.setText("; ".join(f.options))
        self.sp_min.setValue(f.min)
        self.sp_max.setValue(f.max)
        self.ed_pattern.setText(f.pattern)
        self.ed_default.setText("" if f.default is None else str(f.default))
        self._apply_type_visibility()
        self._loading = False

    def build(self) -> FieldDef | None:
        """Собирает FieldDef из формы; при ошибке заполняет self.error."""
        key = self.ed_key.text().strip()
        if not key:
            self.error = "Ключ поля не может быть пустым."
            return None
        try:
            options = [o.strip() for o in self.ed_options.text().split(";") if o.strip()]
            default = self.ed_default.text().strip() or None
            f2 = FieldDef(
                key=key,
                label=self.ed_label.text().strip(),
                type=self.cb_type.currentData(),
                required=self.chk_required.isChecked(),
                options=options,
                min=self.sp_min.value(),
                max=self.sp_max.value(),
                pattern=self.ed_pattern.text().strip(),
                default=default,
            )
        except ValueError as e:
            self.error = str(e)
            return None
        self.error = ""
        return f2


class SchemaDialog(QDialog):
    """Диалог настройки формата записи (схемы)."""

    def __init__(self, schema: RecordSchema, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Формат записи (схема)")
        self.setMinimumSize(760, 480)
        obj = json.loads(schema.to_json())
        self._fields: list[FieldDef] = [FieldDef.from_dict(d) for d in obj["fields"]]
        self._current: int | None = None
        self.result_schema: RecordSchema | None = None

        root = QVBoxLayout(self)

        top = QFormLayout()
        self.ed_name = QLineEdit(schema.name)
        self.lb_version = QLabel(str(schema.version))
        top.addRow("Название формата:", self.ed_name)
        top.addRow("Текущая версия:", self.lb_version)
        root.addLayout(top)

        body = QHBoxLayout()
        root.addLayout(body, 1)

        left = QVBoxLayout()
        left.addWidget(QLabel("Поля:"))
        self.lst = QListWidget()
        self.lst.currentRowChanged.connect(self._on_select)
        left.addWidget(self.lst, 1)
        row = QHBoxLayout()
        for text, slot in (
            ("Добавить", self._add),
            ("Удалить", self._remove),
            ("↑ Выше", lambda: self._move(-1)),
            ("↓ Ниже", lambda: self._move(1)),
        ):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        left.addLayout(row)
        body.addLayout(left, 1)

        right = QVBoxLayout()
        right.addWidget(QLabel("Свойства поля:"))
        self.editor = FieldEditor()
        self.editor.changed.connect(self._commit_editor)
        right.addWidget(self.editor, 1)
        body.addLayout(right, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=self
        )
        buttons.button(QDialogButtonBox.Ok).setText("Применить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._reload_list(select=0 if self._fields else None)

    # ------------------------------------------------------------------
    def _reload_list(self, select: int | None = None) -> None:
        self.lst.blockSignals(True)
        self.lst.clear()
        for f in self._fields:
            self.lst.addItem(QListWidgetItem(f"{f.label}  [{TYPE_LABELS[f.type]}]"))
        self.lst.blockSignals(False)
        if select is not None and 0 <= select < len(self._fields):
            self._current = None
            self.lst.setCurrentRow(select)   # вызовет _on_select
        else:
            self._current = None
            self.editor.setEnabled(bool(self._fields))

    def _on_select(self, row: int) -> None:
        if self._current is not None and self._current != row:
            self._commit_editor()
        self._current = row
        if 0 <= row < len(self._fields):
            self.editor.load(self._fields[row])

    def _commit_editor(self) -> None:
        if self._current is None or not (0 <= self._current < len(self._fields)):
            return
        f2 = self.editor.build()
        if f2 is None:
            return  # некорректные значения будут показаны при «Применить»
        keys = [f.key for i, f in enumerate(self._fields) if i != self._current]
        if f2.key in keys:
            return  # дубликат — оставим старое значение до валидации
        self._fields[self._current] = f2
        item = self.lst.item(self._current)
        if item:
            item.setText(f"{f2.label}  [{TYPE_LABELS[f2.type]}]")

    def _add(self) -> None:
        n = len(self._fields) + 1
        while any(f.key == f"field_{n}" for f in self._fields):
            n += 1
        self._commit_editor()
        self._fields.append(FieldDef(key=f"field_{n}", label=f"Поле {n}"))
        self._reload_list(select=len(self._fields) - 1)

    def _remove(self) -> None:
        if self._current is None:
            return
        del self._fields[self._current]
        self._reload_list(select=min(self._current, len(self._fields) - 1)
                          if self._fields else None)

    def _move(self, delta: int) -> None:
        if self._current is None:
            return
        j = self._current + delta
        if 0 <= j < len(self._fields):
            self._commit_editor()
            self._fields[self._current], self._fields[j] = (
                self._fields[j], self._fields[self._current])
            self._reload_list(select=j)

    # ------------------------------------------------------------------
    def _on_accept(self) -> None:
        self._commit_editor()
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, "Ошибка", "Укажите название формата.")
            return
        if not self._fields:
            QMessageBox.warning(self, "Ошибка", "Формат должен содержать хотя бы одно поле.")
            return
        keys = [f.key for f in self._fields]
        dupes = {k for k in keys if keys.count(k) > 1}
        if dupes:
            QMessageBox.warning(
                self, "Ошибка",
                "Дублирующиеся ключи полей: " + ", ".join(sorted(dupes)))
            return
        for f in self._fields:
            if f.type == "enum" and not f.options:
                QMessageBox.warning(
                    self, "Ошибка",
                    f"Поле '{f.key}' типа «Перечисление» не имеет вариантов.")
                return
        self.result_schema = RecordSchema(
            name=self.ed_name.text().strip(),
            version=int(self.lb_version.text()),  # инкремент — в Database.save_schema
            fields=self._fields,
        )
        self.accept()
