"""Слой хранения: SQLite + CRUD над записями, описываемыми схемой.

Структура БД:
  * ``meta``    — служебные пары ключ/значение;
  * ``schema``  — версии формата записи (JSON-описание);
  * ``records`` — сами записи: id, schema_version, created_at, updated_at,
                  данные в JSON + сгенерированные STORED-колонки под поля
                  схемы (для индексов, сортировки и быстрого поиска).

Файл базы по умолчанию лежит в каталоге данных пользователя
(%APPDATA% на Windows, ~/.local/share на Linux).
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import re as _re
from .schema import RecordSchema


def _safe_key(key: str) -> str:
    if not _re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        raise DatabaseError(f"Недопустимое имя поля для SQLite: {key!r}")
    return key

APP_NAME = "RecordKeeper"
SCHEMA_TABLE = "schema"
RECORDS_TABLE = "records"
BASE_COLS = {"id", "schema_version", "created_at", "updated_at", "json_data"}


def default_db_path() -> Path:
    """Путь к базе по умолчанию, зависящий от ОС."""
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / APP_NAME / "records.db"




class DatabaseError(RuntimeError):
    pass




class Database:
    """Тонкая обёртка над SQLite с CRUD для записей произвольной схемы."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._init_base_tables()

    # ------------------------------------------------------------------
    # Служебное
    # ------------------------------------------------------------------
    def _init_base_tables(self) -> None:
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schema (
                    version     INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT NOT NULL,
                    json        TEXT NOT NULL,
                    created_at  TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------
    # Схема
    # ------------------------------------------------------------------
    def current_schema(self) -> RecordSchema | None:
        row = self.conn.execute(
            f"SELECT version, json FROM {SCHEMA_TABLE} ORDER BY version DESC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        schema = RecordSchema.from_json(row["json"])
        schema.version = int(row["version"])
        return schema

    @staticmethod
    def _fields_signature(schema: RecordSchema) -> str:
        return json.dumps(json.loads(schema.to_json())["fields"], sort_keys=True)

    def save_schema(self, schema: RecordSchema) -> int:
        """Сохраняет схему. Если формат полей изменился — увеличивает версию
        и перестраивает таблицу records (миграция существующих данных)."""
        old = self.current_schema()
        if old is not None and self._fields_signature(old) == self._fields_signature(schema):
            return old.version  # формат не менялся — новая версия не нужна

        with self.conn:
            cur = self.conn.execute(
                f"INSERT INTO {SCHEMA_TABLE}(name, json, created_at) VALUES (?,?,?)",
                (schema.name or "Запись", schema.to_json(), self._now()),
            )
            version = int(cur.lastrowid)
        schema.version = version
        self._rebuild_records_table(schema)
        return version

    def _rebuild_records_table(self, schema: RecordSchema) -> None:
        """Пересоздаёт таблицу records и переносит/валидирует данные.

        Данные хранятся в json_data; под каждое поле схемы создаётся
        обычная колонка, значение в которую вносится при записи
        (см. _pack_row). Такой подход совместим с любой версией SQLite
        (генерируемые STORED-колонки old sqlite не отображаются в
        PRAGMA table_info корректно) и даёт индексы + быструю сортировку.
        """
        exists = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (RECORDS_TABLE,),
        ).fetchone() is not None
        old_rows: list[dict[str, Any]] = []
        if exists:
            old_rows = [
                dict(r) for r in self.conn.execute(
                    f"SELECT id, schema_version, created_at, updated_at, json_data "
                    f"FROM {RECORDS_TABLE}"
                )
            ]

        cols_sql = "".join(
            f',\n  "{_safe_key(f.key).lower()}"' for f in schema.fields
        )
        with self.conn:
            if exists:
                self.conn.execute(f"DROP TABLE IF EXISTS {RECORDS_TABLE}_old")
                self.conn.execute(
                    f"ALTER TABLE {RECORDS_TABLE} RENAME TO {RECORDS_TABLE}_old")
            self.conn.execute(
                f"""CREATE TABLE {RECORDS_TABLE} (
  id             INTEGER PRIMARY KEY,
  schema_version INTEGER NOT NULL,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL,
  json_data      TEXT NOT NULL{cols_sql}
)""")
            for r in old_rows:
                data = json.loads(r["json_data"])
                clean, _errs = schema.validate_record(data)
                self._insert_row(int(r["id"]), schema, clean,
                                 r["created_at"], self._now())
            if exists:
                self.conn.execute(f"DROP TABLE {RECORDS_TABLE}_old")
            for f in schema.fields:
                k = _safe_key(f.key).lower()
                self.conn.execute(
                    f'CREATE INDEX IF NOT EXISTS idx_{k} '
                    f'ON {RECORDS_TABLE}("{k}")')

    def _pack_row(self, schema: RecordSchema, clean: dict[str, Any]) -> tuple[list, list]:
        """Готовит значения для колонок-полей из валидированного словаря."""
        names, values = [], []
        for f in schema.fields:
            k = _safe_key(f.key).lower()
            v = clean.get(f.key)
            if isinstance(v, bool):
                v = int(v)
            names.append(f'"{k}"')
            values.append(v)
        return names, values

    def _insert_row(self, record_id: int | None, schema: RecordSchema,
                    clean: dict[str, Any], created_at: str, updated_at: str) -> int:
        names, values = self._pack_row(schema, clean)
        head = "id, " if record_id is not None else ""
        params = ([record_id] if record_id is not None else []) + [
            schema.version, created_at, updated_at,
            json.dumps(clean, ensure_ascii=False)] + values
        sql = (f"INSERT INTO {RECORDS_TABLE}({head}schema_version, created_at, "
               f"updated_at, json_data{', ' + ', '.join(names) if names else ''}) "
               f"VALUES ({', '.join(['?'] * len(params))})")
        cur = self.conn.execute(sql, params)
        return record_id if record_id is not None else int(cur.lastrowid)

    def _ensure_records_table(self, schema: RecordSchema) -> None:
        cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({RECORDS_TABLE})")}
        want = BASE_COLS | {f.key for f in schema.fields}
        if cols != want:
            self._rebuild_records_table(schema)

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    def create(self, schema: RecordSchema, data: dict[str, Any]) -> int:
        clean, errors = schema.validate_record(data)
        if errors:
            raise DatabaseError("\n".join(errors))
        self._ensure_records_table(schema)
        now = self._now()
        with self.conn:
            return self._insert_row(None, schema, clean, now, now)

    def read(self, record_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            f"SELECT * FROM {RECORDS_TABLE} WHERE id = ?", (record_id,)
        ).fetchone()
        return dict(row) if row else None

    def update(self, schema: RecordSchema, record_id: int, data: dict[str, Any]) -> None:
        clean, errors = schema.validate_record(data)
        if errors:
            raise DatabaseError("\n".join(errors))
        self._ensure_records_table(schema)
        if self.read(record_id) is None:
            raise DatabaseError(f"Запись id={record_id} не найдена.")
        now = self._now()
        names, values = self._pack_row(schema, clean)
        set_sql = ", ".join(f"{n}=?" for n in names)
        with self.conn:
            self.conn.execute(
                f"UPDATE {RECORDS_TABLE} SET schema_version=?, updated_at=?, "
                f"json_data=?{', ' + set_sql if set_sql else ''} WHERE id=?",
                [schema.version, now, json.dumps(clean, ensure_ascii=False)]
                + values + [record_id],
            )

    def delete(self, record_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                f"DELETE FROM {RECORDS_TABLE} WHERE id = ?", (record_id,)
            )
        return cur.rowcount > 0

    def list(
        self,
        search: str = "",
        sort_key: str | None = None,
        sort_desc: bool = False,
        limit: int | None = None,
        offset: int = 0,
        schema: RecordSchema | None = None,
    ) -> list[dict[str, Any]]:
        """Выборка с поиском по всем полям и сортировкой по полю схемы.

        Имена колонок берутся только из валидированной схемы (regex-guard в
        FieldDef) и дополнительно экранируются — SQL-инъекция исключена.
        """
        self._ensure_records_table(schema) if schema else None
        sql = f"SELECT * FROM {RECORDS_TABLE}"
        params: list[Any] = []
        if search and schema:
            parts = " || ' ' || ".join(
                f"COALESCE(CAST(\"{_safe_key(f.key).lower()}\" AS TEXT), '')"
                for f in schema.fields
            )
            sql += f" WHERE ({parts}) LIKE ? COLLATE NOCASE"
            params.append(f"%{search}%")
        elif search:
            sql += " WHERE json_data LIKE ? COLLATE NOCASE"
            params.append(f"%{search}%")
        if sort_key and schema and schema.field(sort_key):
            sk = _safe_key(sort_key).lower()
            sql += (f' ORDER BY "{sk}" IS NULL, "{sk}" '
                    + ("DESC" if sort_desc else "ASC"))
        else:
            sql += " ORDER BY id " + ("DESC" if sort_desc else "ASC")
        if limit:
            sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
        return [dict(r) for r in self.conn.execute(sql, params)]

    def count(self) -> int:
        exists = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (RECORDS_TABLE,)).fetchone()
        if not exists:
            return 0
        return self.conn.execute(
            f"SELECT COUNT(*) AS c FROM {RECORDS_TABLE}").fetchone()["c"]

    # ------------------------------------------------------------------
    # Импорт / экспорт
    # ------------------------------------------------------------------
    def export_json(self, schema: RecordSchema) -> str:
        payload = {
            "app": APP_NAME,
            "format_version": schema.version,
            "schema": json.loads(schema.to_json()),
            "records": [
                {"id": r["id"], "created_at": r["created_at"],
                 "updated_at": r["updated_at"], **json.loads(r["json_data"])}
                for r in self.list(schema=schema)
            ],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def import_json(self, schema: RecordSchema, text: str) -> tuple[int, list[str]]:
        obj = json.loads(text)
        recs = obj.get("records", []) if isinstance(obj, dict) else obj
        if not isinstance(recs, list):
            raise DatabaseError("Некорректный файл импорта: ожидался список records.")
        ok, errs = 0, []
        for i, data in enumerate(recs, 1):
            if not isinstance(data, dict):
                errs.append(f"Запись #{i}: ожидался объект JSON.")
                continue
            try:
                self.create(schema, data)
                ok += 1
            except DatabaseError as e:
                errs.append(f"Запись #{i}: {e}")
        return ok, errs
