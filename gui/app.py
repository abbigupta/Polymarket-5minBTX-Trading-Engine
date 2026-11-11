import argparse
import sys

from PySide6.QtWidgets import QApplication

from config import configure_environment, configure_logging

from .main_window import MainWindow


def main() -> int:
    parser = argparse.ArgumentParser(description="Polymarket BTC quantitative terminal")
    parser.add_argument("--mode", choices=("demo", "live"), default=None)
    parser.add_argument("--database", default="data/terminal.db")
    arguments = parser.parse_args()
    configure_environment()
    configure_logging()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("BTC Quant Terminal")
    window = MainWindow(arguments.mode, arguments.database)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
