"""Qt-модель таблицы записей поверх SQLite-выборки."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

HIDDEN_COLUMNS = {"schema_version", "json_data"}


class RecordsModel(QAbstractTableModel):
    """Отображает записи согласно полям схемы (плюз служебные id/даты)."""

    def __init__(self, schema, parent=None) -> None:
        super().__init__(parent)
        self._schema = schema
        self._rows: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    def set_schema(self, schema) -> None:
        self.beginResetModel()
        self._schema = schema
        self.endResetModel()

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def record_at(self, row: int) -> dict[str, Any] | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def record_id(self, row: int) -> int | None:
        r = self.record_at(row)
        return int(r["id"]) if r else None

    @property
    def columns(self) -> list[str]:
        return ["id"] + self._schema.keys() + ["created_at", "updated_at"]

    # ------------------------------------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if role != Qt.DisplayRole or orientation != Qt.Horizontal:
            return None
        col = self.columns[section]
        if col == "id":
            return "№"
        f = self._schema.field(col)
        return f.label if f else col.replace("_", " ").capitalize()

    def _display(self, value: Any, field_def) -> str:
        if value is None:
            return ""
        if field_def and field_def.type == "bool":
            return "✔" if value in (1, True, "1", "true") else "—"
        return str(value)

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        row = self._rows[index.row()]
        col = self.columns[index.column()]
        if role == Qt.ToolTipRole and col == "json_data":
            return row.get("json_data")
        raw = row.get(col)
        if raw is None:
            raw = json.loads(row.get("json_data", "{}")).get(col)
        return self._display(raw, self._schema.field(col))
