"""Точка входа толстого клиента RecordKeeper.

Запуск:  python main.py [путь_к_базе.db]
Кроссплатформенно: Windows / Linux (Qt через PySide6, БД — SQLite).
"""

from __future__ import annotations

import sys


def main() -> int:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app.core.db import Database
    from app.ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("RecordKeeper")
    app.setOrganizationName("RecordKeeper")

    db_path = sys.argv[1] if len(sys.argv) > 1 else None
    try:
        db = Database(db_path)
    except Exception as e:  # noqa: BLE001
        # QMessageBox требует существующего приложения
        QMessageBox.critical(None, "Ошибка", f"Не удалось открыть базу:\n{e}")
        return 2

    win = MainWindow(db)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
