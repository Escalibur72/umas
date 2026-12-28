"""Описание формата записи (схемы) и валидация значений полей.

Формат записи задаётся списком полей. Каждое поле имеет:
  * ``key``        — машинное имя (колонка в SQLite);
  * ``label``      — отображаемое имя;
  * ``type``       — тип значения: text / multiline / number / date / bool / enum;
  * ``required``   — обязательно ли поле;
  * ``options``    — список допустимых значений (для enum);
  * ``min``/``max`` — границы (для number);
  * ``pattern``    — регулярное выражение (для text);
  * ``default``    — значение по умолчанию.

Схема сериализуется в JSON и хранится в таблице ``schema`` вместе с версией,
поэтому база понимает, записи какого формата в ней лежат.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from typing import Any

FIELD_TYPES = ("text", "multiline", "number", "date", "bool", "enum")


@dataclass
class FieldDef:
    key: str
    label: str = ""
    type: str = "text"
    required: bool = False
    options: list[str] = field(default_factory=list)
    min: float | None = None
    max: float | None = None
    pattern: str = ""
    default: Any = None

    def __post_init__(self) -> None:
        if not self.key or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.key):
            raise ValueError(
                f"Недопустимое имя поля: {self.key!r}. "
                "Разрешены буквы, цифры и подчёркивание, первый символ — не цифра."
            )
        if self.type not in FIELD_TYPES:
            raise ValueError(f"Неизвестный тип поля {self.type!r} (ключ {self.key!r})")
        if not self.label:
            self.label = self.key.replace("_", " ").capitalize()
        if self.type == "enum" and not self.options:
            raise ValueError(f"Поле-перечисление '{self.key}' должно иметь непустой список options")

    # ------------------------------------------------------------------
    def validate(self, value: Any) -> tuple[Any, list[str]]:
        """Проверяет и приводит значение. Возвращает (значение, список ошибок)."""
        errors: list[str] = []

        # Пустое значение
        if value is None or (isinstance(value, str) and not value.strip()):
            if self.required:
                errors.append(f"Поле «{self.label}» обязательно для заполнения.")
            return (self.default if self.default is not None else None), errors

        if self.type == "bool":
            if isinstance(value, bool):
                return value, errors
            s = str(value).strip().lower()
            if s in ("1", "true", "да", "yes", "on"):
                return True, errors
            if s in ("0", "false", "нет", "no", "off", ""):
                return False, errors
            errors.append(f"Поле «{self.label}»: ожидалось логическое значение.")
            return None, errors

        if self.type == "number":
            try:
                num = float(value)
            except (TypeError, ValueError):
                errors.append(f"Поле «{self.label}»: ожидалось число, получено {value!r}.")
                return None, errors
            if num == int(num):
                num = int(num)
            if self.min is not None and num < self.min:
                errors.append(f"Поле «{self.label}»: значение не может быть меньше {self.min}.")
            if self.max is not None and num > self.max:
                errors.append(f"Поле «{self.label}»: значение не может быть больше {self.max}.")
            return num, errors

        if self.type == "date":
            s = str(value).strip()
            m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
            if not m:
                errors.append(f"Поле «{self.label}»: дата должна быть в формате ГГГГ-ММ-ДД.")
                return None, errors
            y, mo, d = (int(x) for x in m.groups())
            # поверхностная проверка календаря
            if not (1 <= mo <= 12 and 1 <= d <= 31):
                errors.append(f"Поле «{self.label}»: несуществующая дата {s}.")
                return None, errors
            return s, errors

        if self.type == "enum":
            s = str(value).strip()
            if s not in self.options:
                errors.append(
                    f"Поле «{self.label}»: недопустимое значение {s!r}. "
                    f"Допустимо: {', '.join(map(repr, self.options))}."
                )
                return None, errors
            return s, errors

        # text / multiline
        s = str(value)
        if self.type == "text" and "\n" in s:
            errors.append(f"Поле «{self.label}»: однострочный текст не должен содержать перенос строк.")
        if self.pattern:
            if not re.search(self.pattern, s):
                errors.append(f"Поле «{self.label}»: значение не соответствует шаблону {self.pattern!r}.")
                return None, errors
        return s.strip() if self.type == "text" else s, errors

    def empty_value(self) -> Any:
        if self.default is not None:
            return self.default
        return False if self.type == "bool" else (None if self.type in ("number", "date") else "")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "FieldDef":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class RecordSchema:
    """Полное описание формата записи."""

    name: str = "Запись"
    version: int = 1
    fields: list[FieldDef] = field(default_factory=list)

    # ------------------------------------------------------------------
    def keys(self) -> list[str]:
        return [f.key for f in self.fields]

    def field(self, key: str) -> FieldDef | None:
        return next((f for f in self.fields if f.key == key), None)

    def validate_record(self, data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Валидирует словарь записи целиком. Лишние ключи игнорируются."""
        clean: dict[str, Any] = {}
        errors: list[str] = []
        for f in self.fields:
            value, errs = f.validate(data.get(f.key))
            errors.extend(errs)
            clean[f.key] = value
        return clean, errors

    # ------------------------------------------------------------------
    def to_json(self) -> str:
        return json.dumps(
            {"name": self.name, "version": self.version,
             "fields": [f.to_dict() for f in self.fields]},
            ensure_ascii=False, indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> "RecordSchema":
        obj = json.loads(text)
        return cls(
            name=obj.get("name", "Запись"),
            version=int(obj.get("version", 1)),
            fields=[FieldDef.from_dict(fd) for fd in obj.get("fields", [])],
        )


# ----------------------------------------------------------------------
def demo_schema() -> RecordSchema:
    """Демонстрационный формат записи: учёт обращений/заявок."""
    return RecordSchema(
        name="Заявка",
        version=1,
        fields=[
            FieldDef(key="title", label="Название", type="text", required=True,
                     pattern=r".{3,}"),
            FieldDef(key="category", label="Категория", type="enum", required=True,
                     options=["Техподдержка", "Бухгалтерия", "Логистика", "Прочее"]),
            FieldDef(key="priority", label="Приоритет", type="enum",
                     options=["низкий", "средний", "высокий"], default="средний"),
            FieldDef(key="created", label="Дата создания", type="date", required=True),
            FieldDef(key="amount", label="Сумма", type="number", min=0),
            FieldDef(key="done", label="Выполнено", type="bool"),
            FieldDef(key="description", label="Описание", type="multiline"),
        ],
    )
