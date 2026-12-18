from __future__ import annotations

import contextlib
import ctypes
import multiprocessing
import os
import sys
import tempfile
import traceback
from pathlib import Path


def _resolve_fatal_log_path() -> Path:
    argv = sys.argv[1:]
    for idx, token in enumerate(argv):
        if token == "--data-dir" and idx + 1 < len(argv):
            return Path(argv[idx + 1]) / "logs" / "fatal.log"
        if token.startswith("--data-dir="):
            return Path(token.split("=", 1)[1]) / "logs" / "fatal.log"
    return Path(tempfile.gettempdir()) / "wordcheck_fatal.log"


def _write_fatal_traceback(tb_text: str) -> Path | None:
    candidates = [
        _resolve_fatal_log_path(),
        Path(tempfile.gettempdir()) / "wordcheck_fatal.log",
    ]
    for path in candidates:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(tb_text, encoding="utf-8")
            return path
        except OSError:
            continue
    return None


def _is_headless_invocation() -> bool:
    return (
        "--smoke-test" in sys.argv
        or "--no-tray" in sys.argv
        or os.environ.get("CI", "").strip().lower() == "true"
    )


if __name__ == "__main__":
    multiprocessing.freeze_support()
    try:
        from app.desktop import main

        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        tb_text = traceback.format_exc()
        saved = _write_fatal_traceback(tb_text)
        if not _is_headless_invocation() and sys.platform == "win32":
            with contextlib.suppress(Exception):
                ctypes.windll.user32.MessageBoxW(
                    None,
                    f"WordCheck 启动时发生未预期异常，详细堆栈已写入：\n{saved}\n\n{tb_text[-800:]}",
                    "WordCheck 启动异常",
                    0x00000010,
                )
        raise SystemExit(1)
