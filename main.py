from __future__ import annotations

import sys

# 显式引入底层网络与证书依赖，防止 PyInstaller 打包时遗漏 select.pyd / ssl / certifi
for _mod in ("select", "selectors", "ssl", "certifi", "httpcore", "h11"):
    try:
        __import__(_mod)
    except Exception:
        pass

from PySide6.QtWidgets import QApplication

from ui.branding import make_app_icon
from ui.main_window import MainWindow
from ui.theme import apply_fluent_theme


def main() -> int:
    app = QApplication(sys.argv)
    apply_fluent_theme(app)
    app.setWindowIcon(make_app_icon())
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
