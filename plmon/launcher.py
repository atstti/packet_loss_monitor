"""起動処理。インストール時のコマンド（packet-loss-monitor）もここから入る。"""

import importlib.util
import sys


def main():
    if sys.version_info < (3, 9):
        raise SystemExit("Python 3.9 以上が必要です")
    if importlib.util.find_spec("tkinter") is None:
        raise SystemExit(
            "Tkinter が見つかりません。\n"
            "  Windows/macOS: python.org のインストーラ版 Python を使ってください\n"
            "  Debian/Ubuntu: sudo apt install python3-tk\n"
            "  macOS(Homebrew): brew install python-tk"
        )
    from .gui import main as gui_main
    gui_main()


if __name__ == "__main__":
    main()
