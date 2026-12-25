"""python -m img2roller.gui [IMAGE] : start the window (used by the launcher .bat)"""
from __future__ import annotations

import sys
import traceback


def _alert(text: str) -> None:
    """Modal error box on Windows; stderr elsewhere.  Imports nothing heavy."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, text, "img2roller 图形界面", 0x10)
    elif sys.stderr is not None:
        print(text, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        from img2roller.gui import main as _main  # the package init imports no tkinter
    except BaseException as exc:
        _alert(
            "图形界面无法启动：程序文件或依赖没有装好。\n\n请重新运行 setup_env.bat。\n\n"
            + "".join(traceback.format_exception_only(exc))
        )
        return 1
    try:
        return int(_main(args))
    except BaseException:
        try:
            from img2roller.gui import _log_error

            _log_error(traceback.format_exc())
        except Exception:
            pass
        _alert("图形界面遇到错误退出。详情见系统临时目录里的 img2roller_gui_error.log。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
