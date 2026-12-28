"""Тесты ядра: схема, валидация, CRUD SQLite, миграция версии, импорт/экспорт."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import Database, DatabaseError  # noqa: E402
from app.core.schema import FieldDef, RecordSchema, demo_schema  # noqa: E402


class TestSchemaValidation(unittest.TestCase):
    def setUp(self):
        self.s = demo_schema()

    def test_required_missing(self):
        _, errs = self.s.validate_record({"category": "Прочее", "created": "2026-12-28"})
        self.assertTrue(any("Название" in e for e in errs))

    def test_number_bounds(self):
        _, errs = self.s.validate_record({
            "title": "abc", "category": "Прочее", "created": "2026-12-28",
            "amount": -5})
        self.assertTrue(any("Сумма" in e for e in errs))

    def test_enum_invalid(self):
        _, errs = self.s.validate_record({
            "title": "abc", "category": "Несуществующая", "created": "2026-12-28"})
        self.assertTrue(errs)

    def test_date_format(self):
        _, errs = self.s.validate_record({
            "title": "abc", "category": "Прочее", "created": "28.12.2026"})
        self.assertTrue(any("дата" in e.lower() for e in errs))

    def test_pattern(self):
        _, errs = self.s.validate_record({
            "title": "ab", "category": "Прочее", "created": "2026-12-28"})
        self.assertTrue(any("шаблон" in e for e in errs))

    def test_bool_coercion(self):
        clean, errs = self.s.validate_record({
            "title": "хорошо", "category": "Прочее", "created": "2026-12-28", "done": "да"})
        self.assertEqual(errs, [])
        self.assertIs(clean["done"], True)

    def test_defaults(self):
        clean, errs = self.s.validate_record({
            "title": "хорошо", "category": "Прочее", "created": "2026-12-28"})
        self.assertEqual(errs, [])
        self.assertEqual(clean["priority"], "средний")

    def test_bad_field_key(self):
        with self.assertRaises(ValueError):
            FieldDef(key="плохой ключ!")

    def test_roundtrip_json(self):
        text = self.s.to_json()
        s2 = RecordSchema.from_json(text)
        self.assertEqual(s2.keys(), self.s.keys())
        self.assertEqual(s2.name, self.s.name)


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.schema = demo_schema()
        self.db.save_schema(self.schema)
        self.schema = self.db.current_schema()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _rec(self, title, **kw):
        data = {"title": title, "category": "Прочее",
                "created": "2026-12-28", **kw}
        return self.db.create(self.schema, data)

    def test_create_read_update_delete(self):
        rid = self._rec("Первая", amount=100.5, done=True)
        row = self.db.read(rid)
        self.assertIsNotNone(row)
        data = json.loads(row["json_data"])
        self.assertEqual(data["title"], "Первая")
        self.assertEqual(data["amount"], 100.5)

        data["title"] = "Обновлённая"
        self.db.update(self.schema, rid, data)
        self.assertEqual(json.loads(self.db.read(rid)["json_data"])["title"],
                         "Обновлённая")

        self.assertTrue(self.db.delete(rid))
        self.assertIsNone(self.db.read(rid))

    def test_validation_rejects(self):
        with self.assertRaises(DatabaseError):
            self.db.create(self.schema, {"category": "Прочее"})

    def test_generated_columns_and_indexes(self):
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(records)")}
        self.assertIn("title", cols)
        self.assertIn("amount", cols)
        idx = {r[1] for r in self.db.conn.execute(
            "SELECT * FROM sqlite_master WHERE type='index' AND tbl_name='records'")}
        self.assertTrue(any("idx_title" == i for i in idx))
        # сгенерированная колонка действительно содержит данные
        v = self.db.conn.execute(
            "SELECT title FROM records ORDER BY id DESC LIMIT 1").fetchone()
        self._rec("Проверка колонок")
        v = self.db.conn.execute(
            "SELECT title FROM records ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(v[0], "Проверка колонок")

    def test_search(self):
        self._rec("Нужное слово тут")
        self._rec("Другая запись")
        rows = self.db.list(search="Нужное", schema=self.schema)
        self.assertEqual(len(rows), 1)

    def test_sort(self):
        self._rec("Запись Б", amount=30)
        self._rec("Запись А", amount=10)
        rows = self.db.list(sort_key="amount", schema=self.schema)
        self.assertEqual([json.loads(r["json_data"])["amount"] for r in rows],
                         [10, 30])
        rows = self.db.list(sort_key="amount", sort_desc=True, schema=self.schema)
        self.assertEqual(rows[0]["amount"], 30)

    def test_schema_version_migration(self):
        rid = self._rec("Сохранится")
        # меняем формат: добавляем поле, убираем amount
        new = RecordSchema(name="Заявка", version=self.schema.version, fields=[
            FieldDef(key="title", label="Название", type="text", required=True),
            FieldDef(key="created", label="Дата", type="date", required=True),
            FieldDef(key="extra", label="Доп", type="number"),
        ])
        self.db.save_schema(new)
        self.schema = self.db.current_schema()
        self.assertEqual(self.schema.version, 2)
        row = self.db.read(rid)
        data = json.loads(row["json_data"])
        self.assertEqual(data["title"], "Сохранится")
        self.assertNotIn("amount", data)   # удалённое поле исчезло из данных
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(records)")}
        self.assertIn("extra", cols)
        self.assertNotIn("amount", cols)

    def test_export_import(self):
        self._rec("Экспортируемая", amount=7)
        text = self.db.export_json(self.schema)
        obj = json.loads(text)
        self.assertEqual(len(obj["records"]), 1)

        db2 = Database(Path(self.tmp.name) / "second.db")
        db2.save_schema(demo_schema())
        sch2 = db2.current_schema()
        ok, errs = db2.import_json(sch2, text)
        self.assertEqual(ok, 1)
        self.assertEqual(errs, [])
        self.assertEqual(db2.count(), 1)
        db2.close()

    def test_import_bad_records_reported(self):
        bad = json.dumps({"records": [
            {"title": "нет обязательных полей"},
            {"title": "корректная", "category": "Прочее", "created": "2026-01-01"},
        ]})
        ok, errs = self.db.import_json(self.schema, bad)
        self.assertEqual(ok, 1)
        self.assertEqual(len(errs), 1)

    def test_sqlite_file_created(self):
        self.assertTrue(self.db.path.exists())
        # файл действительно формата SQLite
        with open(self.db.path, "rb") as fh:
            self.assertEqual(fh.read(16), b"SQLite format 3\x00")


if __name__ == "__main__":
    unittest.main(verbosity=2)
