from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import uvicorn

from app import __version__
from app.__main__ import _env_bool, _env_int
from app.config import RuntimeConfig
from app.main import create_app

logger = logging.getLogger("app.desktop")

WINDOWS_SINGLETON_MUTEX_NAME = "WordCheckDesktopSingleton"
PORTABLE_MARKER_FILENAME = "portable.flag"
_ERROR_ALREADY_EXISTS = 183
_MB_OK = 0x00000000
_MB_ICONINFORMATION = 0x00000040
_MB_ICONERROR = 0x00000010
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002

EDITION_LABELS: dict[str, str] = {
    "standard": "标准离线版",
    "full-csc": "完整离线版（含CSC模型）",
}


@dataclass(frozen=True)
class EditionInfo:
    key: str
    display_name: str
    bundles_csc: bool
    portable: bool = False

    @property
    def display_title(self) -> str:
        return f"{self.display_name} [便携版]" if self.portable else self.display_name


def normalize_edition(raw: str | None, *, portable: bool = False) -> EditionInfo:
    cleaned = (raw or "").strip().lower()
    if cleaned in {"full-csc", "full", "csc"}:
        return EditionInfo(
            key="full-csc",
            display_name=EDITION_LABELS["full-csc"],
            bundles_csc=True,
            portable=portable,
        )
    return EditionInfo(
        key="standard",
        display_name=EDITION_LABELS["standard"],
        bundles_csc=False,
        portable=portable,
    )


def get_portable_root() -> Path:
    """Return the executable directory when frozen, or current working directory otherwise."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd().resolve()


def detect_portable_mode(
    *,
    explicit: bool | None = None,
    portable_root: Path | None = None,
    env: dict[str, str] | None = None,
) -> bool:
    """Determine whether portable mode is active (explicit flag > env var > portable.flag)."""
    if explicit is not None:
        return bool(explicit)
    env_map = env if env is not None else os.environ
    raw_env = (env_map.get("WORKBENCH_PORTABLE") or "").strip().lower()
    if raw_env in {"1", "true", "yes", "y", "on"}:
        return True
    if raw_env in {"0", "false", "no", "n", "off"}:
        return False

    root = portable_root if portable_root is not None else get_portable_root()
    return (root / PORTABLE_MARKER_FILENAME).is_file()


def resolve_desktop_data_dir(
    explicit: str | Path | None,
    *,
    portable: bool,
    portable_root: Path | None = None,
    platform_name: str | None = None,
    env: dict[str, str] | None = None,
    home_dir: Path | None = None,
) -> Path:
    """Resolve data directory: explicit > <exe_dir>/data (portable) > OS user appdata."""
    if explicit is not None and str(explicit).strip():
        return Path(str(explicit).strip())
    if portable:
        root = portable_root if portable_root is not None else get_portable_root()
        return root / "data"
    return default_desktop_data_dir(
        platform_name=platform_name,
        env=env,
        home_dir=home_dir,
    )


def resolve_singleton_mutex_name(data_dir: Path, *, portable: bool) -> str:
    """Return Windows mutex name: global for installed edition, path-scoped for portable."""
    if not portable:
        return WINDOWS_SINGLETON_MUTEX_NAME
    try:
        norm = str(data_dir.resolve()).lower()
    except OSError:
        norm = str(data_dir).lower()
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return f"WordCheckDesktopPortable_{digest}"


def configure_portable_runtime_dirs(data_dir: Path) -> tuple[Path, str | None]:
    """Redirect Python/jieba temporary caches into <data_dir>/tmp for portable isolation."""
    tmp_dir = data_dir / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    prev_tempdir = tempfile.tempdir
    tempfile.tempdir = str(tmp_dir)
    try:
        import jieba

        jieba.setLogLevel(logging.ERROR)
        jieba.dt.tmp_dir = str(tmp_dir)
    except Exception:  # noqa: BLE001
        pass
    return tmp_dir, prev_tempdir


def get_bundle_search_roots() -> list[Path]:
    """Return candidate directories for bundled assets in priority order."""
    roots: list[Path] = []
    seen: set[str] = set()

    def _add(candidate: Path | None) -> None:
        if candidate is None:
            return
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)

    if getattr(sys, "frozen", False):
        _add(Path(sys.executable).parent)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            _add(Path(meipass))
    else:
        here = Path(__file__).resolve()
        if len(here.parents) > 2:
            _add(here.parents[2])
        _add(here.parent)
    return roots


def load_edition_info(
    explicit: str | None = None,
    *,
    search_roots: Sequence[Path] | None = None,
) -> EditionInfo:
    if explicit and explicit.strip():
        return normalize_edition(explicit)
    env_val = os.environ.get("WORKBENCH_EDITION")
    if env_val and env_val.strip():
        return normalize_edition(env_val)

    roots = list(search_roots) if search_roots is not None else get_bundle_search_roots()
    for root in roots:
        meta_path = root / "edition.json"
        if meta_path.is_file():
            try:
                payload = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(payload, dict) and isinstance(payload.get("edition"), str):
                    return normalize_edition(payload["edition"])
            except (OSError, json.JSONDecodeError):
                pass
    return normalize_edition("standard")


def default_desktop_data_dir(
    *,
    platform_name: str | None = None,
    env: dict[str, str] | None = None,
    home_dir: Path | None = None,
) -> Path:
    """Return the default user-writable data directory for desktop installations."""
    plat = platform_name or sys.platform
    env_map = env if env is not None else os.environ
    home = home_dir if home_dir is not None else Path.home()

    if plat == "win32":
        local_app_data = (env_map.get("LOCALAPPDATA") or "").strip()
        base = Path(local_app_data) if local_app_data else (home / "AppData" / "Local")
        return base / "WordCheck" / "data"
    if plat == "darwin":
        return home / "Library" / "Application Support" / "WordCheck" / "data"
    xdg_data = (env_map.get("XDG_DATA_HOME") or "").strip()
    base = Path(xdg_data) if xdg_data else (home / ".local" / "share")
    return base / "WordCheck" / "data"


def _has_csc_model_artifacts(model_dir: Path) -> bool:
    if not model_dir.is_dir():
        return False
    onnx_file = model_dir / "model.onnx"
    if not (onnx_file.is_file() and onnx_file.stat().st_size > 0):
        return False
    for tok_name in ("tokenizer.json", "vocab.txt"):
        tok = model_dir / tok_name
        if tok.is_file() and tok.stat().st_size > 0:
            return True
    return False


def resolve_desktop_static_dir(
    explicit: str | Path | None = None,
    *,
    search_roots: Sequence[Path] | None = None,
) -> Path | None:
    if explicit is not None and str(explicit).strip():
        return Path(str(explicit).strip())

    roots = list(search_roots) if search_roots is not None else get_bundle_search_roots()
    for root in roots:
        for rel in ("frontend_dist", Path("frontend") / "dist"):
            candidate = root / rel
            if (candidate / "index.html").is_file():
                return candidate
    return None


def resolve_desktop_csc_model_dir(
    explicit: str | Path | None,
    data_dir: Path,
    *,
    search_roots: Sequence[Path] | None = None,
) -> Path | None:
    """Resolve CSC model directory: explicit > user data_dir > bundled install dir > default."""
    if explicit is not None and str(explicit).strip():
        return Path(str(explicit).strip())

    user_model_dir = data_dir / "models" / "macbert4csc"
    if _has_csc_model_artifacts(user_model_dir):
        return user_model_dir

    roots = list(search_roots) if search_roots is not None else get_bundle_search_roots()
    for root in roots:
        bundled = root / "models" / "macbert4csc"
        if _has_csc_model_artifacts(bundled):
            return bundled

    return None


def resolve_icon_path(*, search_roots: Sequence[Path] | None = None) -> Path | None:
    roots = list(search_roots) if search_roots is not None else get_bundle_search_roots()
    rel_candidates = (
        Path("assets") / "wordcheck.ico",
        Path("assets") / "wordcheck.png",
        Path("wordcheck.ico"),
        Path("wordcheck.png"),
        Path("packaging") / "windows" / "assets" / "wordcheck.ico",
        Path("packaging") / "windows" / "assets" / "wordcheck.png",
    )
    for root in roots:
        for rel in rel_candidates:
            candidate = root / rel
            if candidate.is_file():
                return candidate
    return None


def _ensure_safe_stdio() -> None:
    """Guard against sys.stdout/sys.stderr being None in Windows --noconsole builds."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def configure_desktop_logging(
    data_dir: Path, *, verbose_console: bool = False
) -> tuple[Path, list[logging.Handler]]:
    """Configure UTF-8 rotating file logging safe for Windows GUI/tray executables."""
    _ensure_safe_stdio()
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "wordcheck.log"

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    attached: list[logging.Handler] = [file_handler]
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    for existing in list(root_logger.handlers):
        root_logger.removeHandler(existing)
    root_logger.addHandler(file_handler)

    if verbose_console and sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        root_logger.addHandler(stream_handler)
        attached.append(stream_handler)

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "app"):
        sub = logging.getLogger(name)
        sub.handlers.clear()
        sub.propagate = True
        sub.setLevel(logging.INFO)

    return log_file, attached


def acquire_listen_socket(
    host: str,
    preferred_port: int,
    *,
    strict_port: bool = False,
    max_attempts: int = 50,
) -> tuple[socket.socket, int]:
    """Bind a TCP listen socket safely without Windows SO_REUSEADDR port hijacking."""
    candidate_ports: list[int] = [preferred_port]
    if not strict_port:
        candidate_ports.extend(
            p for p in range(preferred_port + 1, min(65536, preferred_port + max_attempts))
        )
        candidate_ports.append(0)

    last_error: OSError | None = None
    for port in candidate_ports:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "posix":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((host, port))
            sock.listen(128)
            sock.setblocking(False)
            actual_port = int(sock.getsockname()[1])
            return sock, actual_port
        except OSError as exc:
            last_error = exc
            sock.close()
            if strict_port:
                break

    raise OSError(
        f"无法在 {host}:{preferred_port} 绑定监听端口：{last_error}"
    ) from last_error


def runtime_state_path(data_dir: Path) -> Path:
    return data_dir / "runtime.json"


def write_runtime_state(
    data_dir: Path,
    *,
    host: str,
    port: int,
    edition: EditionInfo,
) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    target = runtime_state_path(data_dir)
    browse_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    payload = {
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "url": f"http://{browse_host}:{port}",
        "version": __version__,
        "edition": edition.key,
        "portable": edition.portable,
    }
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".runtime.", suffix=".tmp", dir=str(data_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def read_runtime_state(data_dir: Path) -> dict[str, Any] | None:
    target = runtime_state_path(data_dir)
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def clear_runtime_state(data_dir: Path, *, only_own_pid: bool = True) -> None:
    target = runtime_state_path(data_dir)
    if not target.is_file():
        return
    if only_own_pid:
        state = read_runtime_state(data_dir)
        if state is not None and state.get("pid") not in {None, os.getpid()}:
            return
    with contextlib.suppress(OSError):
        target.unlink()


def probe_health(url: str, *, timeout_sec: float = 1.5) -> dict[str, Any] | None:
    """Probe /api/v1/health and verify the X-WordCheck-API identity header."""
    endpoint = url.rstrip("/") + "/api/v1/health"
    req = urllib.request.Request(endpoint, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            if resp.status != 200:
                return None
            if resp.headers.get("X-WordCheck-API") != "1":
                return None
            payload = json.loads(resp.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("status") == "ok":
                return payload
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return None
    return None


def wait_for_server_health(
    url: str,
    server_thread: threading.Thread,
    server_errors: list[BaseException],
    *,
    timeout_sec: float = 30.0,
    poll_interval: float = 0.15,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if server_errors:
            raise RuntimeError(f"后台服务启动异常：{server_errors[0]}") from server_errors[0]
        health = probe_health(url, timeout_sec=1.0)
        if health is not None:
            return health
        if not server_thread.is_alive():
            if server_errors:
                raise RuntimeError(f"后台服务提前退出：{server_errors[0]}") from server_errors[0]
            raise RuntimeError("后台服务线程已提前退出，未能通过健康检查。")
        time.sleep(poll_interval)
    raise TimeoutError(f"等待本地服务启动超时（超过 {timeout_sec:.0f} 秒）：{url}")


class WindowsSingleInstance:
    """Named-mutex singleton guard on Windows (no-op on non-Windows)."""

    def __init__(self, mutex_name: str = WINDOWS_SINGLETON_MUTEX_NAME) -> None:
        self.mutex_name = mutex_name
        self._handle: int | None = None
        self.already_running: bool = False

    def acquire(self) -> bool:
        """Acquire the singleton mutex. Returns True if this is the primary instance."""
        if sys.platform != "win32":
            return True
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, self.mutex_name)
        last_err = ctypes.get_last_error()
        if not handle:
            logger.warning("CreateMutexW failed with error=%s; continuing without mutex.", last_err)
            return True
        self._handle = int(handle)
        if last_err == _ERROR_ALREADY_EXISTS:
            self.already_running = True
            return False
        return True

    def release(self) -> None:
        if sys.platform != "win32" or self._handle is None:
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        with contextlib.suppress(Exception):
            kernel32.CloseHandle(ctypes.c_void_p(self._handle))
        self._handle = None


def activate_existing_instance(
    data_dir: Path,
    *,
    open_browser_fn: Callable[[str], Any] = webbrowser.open,
    probe_fn: Callable[[str], dict[str, Any] | None] = probe_health,
    open_browser: bool = True,
    wait_sec: float = 4.0,
) -> str | None:
    """Locate an already-running local WordCheck server and open it in the browser."""
    deadline = time.monotonic() + max(0.0, wait_sec)
    while True:
        state = read_runtime_state(data_dir)
        url = str(state.get("url", "")).strip() if isinstance(state, dict) else ""
        if url and probe_fn(url) is not None:
            if open_browser:
                open_browser_fn(url)
            return url
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def show_message_box(title: str, message: str, *, error: bool = False) -> None:
    if sys.platform == "win32":
        flags = _MB_OK | (_MB_ICONERROR if error else _MB_ICONINFORMATION)
        with contextlib.suppress(Exception):
            ctypes.windll.user32.MessageBoxW(None, message, title, flags)
            return
    stream = sys.stderr if error else sys.stdout
    if stream is not None:
        with contextlib.suppress(Exception):
            print(f"[{title}] {message}", file=stream)


def copy_text_to_clipboard(text: str) -> bool:
    """Copy Unicode text to the Windows clipboard using Win32 APIs (zero extra deps)."""
    if sys.platform != "win32":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = ctypes.c_bool
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    encoded = (text + "\x00").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(encoded))
    if not hmem:
        return False
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return False
    try:
        ctypes.memmove(ptr, encoded, len(encoded))
    finally:
        kernel32.GlobalUnlock(hmem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(hmem)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        # Clipboard now owns hmem.
        return True
    finally:
        user32.CloseClipboard()


def open_path_in_explorer(target: Path, *, ensure_dir: bool = False) -> None:
    if ensure_dir:
        target.mkdir(parents=True, exist_ok=True)
    elif not target.exists():
        target = target.parent
        target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(target)])
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _load_tray_image(icon_path: Path | None) -> Any:
    from PIL import Image, ImageDraw

    if icon_path is not None and icon_path.is_file():
        try:
            with Image.open(icon_path) as img:
                return img.convert("RGBA").resize((64, 64))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to load icon from %s: %s", icon_path, exc)

    img = Image.new("RGBA", (64, 64), (37, 99, 235, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=12, fill=(37, 99, 235, 255))
    draw.line((18, 34, 28, 44, 47, 22), fill=(255, 255, 255, 255), width=6)
    return img


def _format_security_mode(cfg: RuntimeConfig) -> str:
    if cfg.offline_only:
        return "涉密纯离线模式"
    if cfg.lan_llm_only:
        return "仅内网大模型模式"
    return "标准模式（离线 + 可选大模型）"


def run_system_tray(
    *,
    url: str,
    cfg: RuntimeConfig,
    edition: EditionInfo,
    health: dict[str, Any],
    log_file: Path,
    on_quit: Callable[[], None],
    icon_path: Path | None = None,
) -> None:
    import pystray

    csc_ready = bool(health.get("csc_model_ready", False))
    lo_ready = bool(health.get("libreoffice_available", False))
    mode_label = _format_security_mode(cfg)
    csc_label = (
        "离线 CSC 谐音引擎：已就绪"
        if csc_ready
        else ("离线 CSC 谐音引擎：已禁用" if not cfg.csc_enabled else "离线 CSC 谐音引擎：未内置（标准版）")
    )
    lo_label = (
        "1:1 PDF 预览：已就绪 (LibreOffice)"
        if lo_ready
        else "1:1 PDF 预览：未检测到 LibreOffice"
    )

    def _open_ui(_icon: Any, _item: Any) -> None:
        webbrowser.open(url)

    def _copy_url(icon: Any, _item: Any) -> None:
        if copy_text_to_clipboard(url):
            with contextlib.suppress(Exception):
                icon.notify(f"已复制地址：{url}", "WordCheck")

    def _open_data(_icon: Any, _item: Any) -> None:
        with contextlib.suppress(Exception):
            open_path_in_explorer(cfg.data_dir, ensure_dir=True)

    def _open_logs(_icon: Any, _item: Any) -> None:
        with contextlib.suppress(Exception):
            target = log_file if log_file.is_file() else log_file.parent
            open_path_in_explorer(target)

    def _exit_app(icon: Any, _item: Any) -> None:
        try:
            on_quit()
        finally:
            icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("打开工作台", _open_ui, default=True),
        pystray.MenuItem("复制访问地址", _copy_url),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(f"WordCheck v{__version__} · {edition.display_title}", None, enabled=False),
        pystray.MenuItem(f"访问地址：{url}", None, enabled=False),
        pystray.MenuItem(f"数据目录：{cfg.data_dir}", None, enabled=False),
        pystray.MenuItem(f"运行模式：{mode_label}", None, enabled=False),
        pystray.MenuItem(csc_label, None, enabled=False),
        pystray.MenuItem(lo_label, None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("打开数据目录", _open_data),
        pystray.MenuItem("查看运行日志", _open_logs),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出 WordCheck", _exit_app),
    )

    tooltip = f"WordCheck {edition.display_title}\n{url}"[:120]
    icon = pystray.Icon(
        name="WordCheck",
        icon=_load_tray_image(icon_path),
        title=tooltip,
        menu=menu,
    )

    def _setup(tray_icon: Any) -> None:
        tray_icon.visible = True
        with contextlib.suppress(Exception):
            tray_icon.notify(
                f"工作台已在后台启动（{url}），点击托盘图标可随时打开或退出。",
                f"WordCheck {edition.display_title}",
            )

    icon.run(setup=_setup)


def run_smoke_verification(
    *,
    url: str,
    app: Any,
    health: dict[str, Any],
    expect_csc_ready: bool | None = None,
    expect_frontend: bool = True,
) -> None:
    """Verify frozen/desktop build health, SQLite API, static frontend, and optional CSC inference."""
    if health.get("status") != "ok":
        raise RuntimeError(f"Smoke test failed: unexpected health status {health!r}")
    if health.get("version") != __version__:
        raise RuntimeError(
            f"Smoke test failed: version mismatch {health.get('version')!r} != {__version__!r}"
        )

    # 1. Verify SQLite-backed API endpoint
    profiles_url = url.rstrip("/") + "/api/v1/profiles"
    with urllib.request.urlopen(profiles_url, timeout=5.0) as resp:
        if resp.status != 200 or resp.headers.get("X-WordCheck-API") != "1":
            raise RuntimeError(f"Smoke test failed on /api/v1/profiles: status={resp.status}")
        profiles = json.loads(resp.read().decode("utf-8"))
        if not isinstance(profiles, list) or not profiles:
            raise RuntimeError("Smoke test failed: default review profiles not seeded")

    # 2. Verify bundled frontend SPA if expected
    if expect_frontend:
        with urllib.request.urlopen(url.rstrip("/") + "/", timeout=5.0) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Smoke test failed on /: status={resp.status}")
            html = resp.read().decode("utf-8", errors="replace")
            if '<div id="root">' not in html:
                raise RuntimeError("Smoke test failed: bundled SPA index.html missing #root")

    # 3. Verify CSC readiness and real ONNX inference when requested
    csc_ready = bool(health.get("csc_model_ready", False))
    if expect_csc_ready is True:
        if not csc_ready:
            raise RuntimeError(
                f"Smoke test failed: expected csc_model_ready=True, got False "
                f"(csc_model_dir={health.get('csc_model_dir')!r})"
            )
        checker = getattr(app.state, "csc_checker", None)
        if checker is None:
            raise RuntimeError("Smoke test failed: app.state.csc_checker missing")
        runner = checker._get_or_load_runner()
        if runner is None:
            raise RuntimeError("Smoke test failed: failed to load ONNX MacBERT4CSC runner")
        preds = runner(["系统运行状态正常，满足设计要求。"])
        if not isinstance(preds, list) or len(preds) != 1:
            raise RuntimeError(f"Smoke test failed: unexpected CSC inference output {preds!r}")
    elif expect_csc_ready is False and csc_ready:
        raise RuntimeError("Smoke test failed: expected csc_model_ready=False in standard edition")


def build_desktop_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wordcheck-desktop",
        description="WordCheck 技术报告检验工作台 — Windows 后台托盘桌面启动器",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("WORKBENCH_HOST", "127.0.0.1"),
        help="Bind host address (default: 127.0.0.1, env: WORKBENCH_HOST)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=_env_int("WORKBENCH_PORT", 8000, parser),
        help="Preferred TCP port; auto-falls back if busy unless --strict-port is set (default: 8000)",
    )
    parser.add_argument(
        "--strict-port",
        action="store_true",
        default=_env_bool("WORKBENCH_STRICT_PORT", False, parser),
        help="Fail instead of auto-selecting an alternative port if --port is occupied",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("WORKBENCH_DATA_DIR") or None,
        help="Local data directory (default on Windows: %%LOCALAPPDATA%%\\WordCheck\\data)",
    )
    parser.add_argument(
        "--offline-only",
        action="store_true",
        default=_env_bool("WORKBENCH_OFFLINE_ONLY", False, parser),
        help="Hard-lock service to pure offline mode; reject all LLM calls and tests",
    )
    parser.add_argument(
        "--lan-llm-only",
        action="store_true",
        default=_env_bool("WORKBENCH_LAN_LLM_ONLY", False, parser),
        help="Restrict LLM endpoints strictly to loopback/RFC1918 LAN addresses",
    )
    parser.add_argument(
        "--max-upload-mb",
        type=int,
        default=_env_int("WORKBENCH_MAX_UPLOAD_MB", 20, parser),
        help="Maximum allowed upload file size in MiB (default: 20)",
    )
    parser.add_argument(
        "--static-dir",
        default=os.environ.get("WORKBENCH_STATIC_DIR") or None,
        help="Optional static SPA directory (auto-detected from bundle or frontend/dist)",
    )
    parser.add_argument(
        "--no-libreoffice-preview",
        dest="enable_libreoffice_preview",
        action="store_false",
        default=_env_bool("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW", True, parser),
        help="Disable optional LibreOffice 1:1 PDF preview probing and conversion",
    )
    parser.add_argument(
        "--libreoffice-bin",
        default=os.environ.get("WORKBENCH_LIBREOFFICE_BIN") or None,
        help="Optional explicit path to LibreOffice soffice executable",
    )
    parser.add_argument(
        "--libreoffice-timeout",
        type=int,
        default=_env_int("WORKBENCH_LIBREOFFICE_TIMEOUT", 60, parser),
        help="Timeout in seconds for LibreOffice 1:1 PDF conversion (default: 60)",
    )
    parser.add_argument(
        "--disable-csc",
        dest="csc_enabled",
        action="store_false",
        default=_env_bool("WORKBENCH_CSC_ENABLED", True, parser),
        help="Disable optional local offline ONNX MacBERT4CSC homophone checker",
    )
    parser.add_argument(
        "--csc-model-dir",
        default=os.environ.get("WORKBENCH_CSC_MODEL_DIR") or None,
        help="Optional local directory containing MacBERT4CSC ONNX weights and tokenizer",
    )
    parser.add_argument(
        "--edition",
        default=None,
        help="Desktop edition label override (standard or full-csc)",
    )
    parser.add_argument(
        "--portable",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Store runtime data under <exe_dir>/data instead of OS AppData "
            "(auto-enabled when portable.flag exists next to WordCheck.exe; env: WORKBENCH_PORTABLE)"
        ),
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        default=False,
        help="Do not open the system web browser automatically on startup",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        default=False,
        help="Run without the system tray icon (wait until Ctrl+C)",
    )
    parser.add_argument(
        "--allow-multiple",
        action="store_true",
        default=False,
        help="Bypass Windows single-instance mutex check",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        default=False,
        help="Start server, verify health/API/frontend/(optional CSC), then exit cleanly",
    )
    parser.add_argument(
        "--expect-csc-ready",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="With --smoke-test, assert whether csc_model_ready must be True or False",
    )
    parser.add_argument(
        "--expect-frontend",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="With --smoke-test, assert that bundled frontend index.html is served (default: true)",
    )
    parser.add_argument(
        "--expect-portable",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="With --smoke-test, assert whether portable mode is active",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"WordCheck {__version__}",
    )
    return parser


def parse_desktop_args(
    argv: Sequence[str] | None = None,
    *,
    search_roots: Sequence[Path] | None = None,
    portable_root: Path | None = None,
) -> tuple[argparse.Namespace, RuntimeConfig, EditionInfo]:
    parser = build_desktop_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.max_upload_mb <= 0:
        parser.error("--max-upload-mb must be a positive integer")
    if not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535")
    if args.libreoffice_timeout <= 0:
        parser.error("--libreoffice-timeout must be a positive integer")

    resolved_portable_root = portable_root if portable_root is not None else get_portable_root()
    is_portable = detect_portable_mode(
        explicit=args.portable,
        portable_root=resolved_portable_root,
    )
    data_dir = resolve_desktop_data_dir(
        args.data_dir,
        portable=is_portable,
        portable_root=resolved_portable_root,
    )
    static_dir = resolve_desktop_static_dir(args.static_dir, search_roots=search_roots)
    csc_model_dir = resolve_desktop_csc_model_dir(
        args.csc_model_dir,
        data_dir,
        search_roots=search_roots,
    )
    base_edition = load_edition_info(args.edition, search_roots=search_roots)
    edition = replace(base_edition, portable=is_portable)

    cfg = RuntimeConfig(
        data_dir=data_dir,
        offline_only=bool(args.offline_only),
        lan_llm_only=bool(args.lan_llm_only),
        max_upload_bytes=int(args.max_upload_mb) * 1024 * 1024,
        static_dir=static_dir,
        enable_libreoffice_preview=bool(args.enable_libreoffice_preview),
        libreoffice_bin=args.libreoffice_bin,
        libreoffice_timeout_sec=int(args.libreoffice_timeout),
        csc_enabled=bool(args.csc_enabled),
        csc_model_dir=csc_model_dir,
    )
    return args, cfg, edition


def main(argv: Sequence[str] | None = None) -> int:
    args, cfg, edition = parse_desktop_args(argv)
    prev_tempdir: str | None = None
    tempdir_overridden = False
    log_file: Path = cfg.data_dir / "logs" / "wordcheck.log"
    log_handlers: list[logging.Handler] = []
    singleton: WindowsSingleInstance | None = None
    sock: socket.socket | None = None
    server: uvicorn.Server | None = None
    server_thread: threading.Thread | None = None
    server_errors: list[BaseException] = []

    try:
        if edition.portable:
            _, prev_tempdir = configure_portable_runtime_dirs(cfg.data_dir)
            tempdir_overridden = True

        log_file, log_handlers = configure_desktop_logging(
            cfg.data_dir,
            verbose_console=bool(args.smoke_test or args.no_tray),
        )

        if not args.smoke_test and not args.allow_multiple:
            mutex_name = resolve_singleton_mutex_name(cfg.data_dir, portable=edition.portable)
            singleton = WindowsSingleInstance(mutex_name=mutex_name)
            if not singleton.acquire():
                logger.info("Existing WordCheck instance detected; delegating browser open.")
                existing_url = activate_existing_instance(
                    cfg.data_dir,
                    open_browser=not args.no_browser,
                )
                if existing_url is None:
                    show_message_box(
                        "WordCheck 已在运行",
                        "WordCheck 技术报告检验工作台已在系统托盘中运行。\n"
                        "请点击屏幕右下角托盘图标打开工作台。",
                    )
                return 0

        logger.info(
            "Starting WordCheck Desktop v%s (%s, portable=%s), data_dir=%s, static_dir=%s, csc_model_dir=%s",
            __version__,
            edition.key,
            edition.portable,
            cfg.data_dir,
            cfg.static_dir,
            cfg.resolved_csc_model_dir,
        )
        if args.smoke_test and args.expect_portable is not None:
            if edition.portable != bool(args.expect_portable):
                raise RuntimeError(
                    f"Smoke test failed: expected portable={args.expect_portable}, got {edition.portable}"
                )
        sock, actual_port = acquire_listen_socket(
            str(args.host),
            int(args.port),
            strict_port=bool(args.strict_port),
        )
        browse_host = "127.0.0.1" if str(args.host) in {"0.0.0.0", "::", ""} else str(args.host)
        url = f"http://{browse_host}:{actual_port}"

        app = create_app(cfg)
        uv_config = uvicorn.Config(
            app=app,
            host=str(args.host),
            port=actual_port,
            log_config=None,
            access_log=True,
        )
        server = uvicorn.Server(uv_config)
        # Uvicorn runs inside a background thread; signal handlers must not be registered there.
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        def _serve() -> None:
            try:
                assert server is not None and sock is not None
                server.run(sockets=[sock])
            except BaseException as exc:  # noqa: BLE001
                logger.exception("Background uvicorn server terminated with error: %s", exc)
                server_errors.append(exc)

        server_thread = threading.Thread(
            target=_serve,
            name="wordcheck-uvicorn",
            daemon=True,
        )
        server_thread.start()

        health = wait_for_server_health(url, server_thread, server_errors)
        if not args.smoke_test:
            write_runtime_state(cfg.data_dir, host=str(args.host), port=actual_port, edition=edition)

        logger.info(
            "WordCheck server ready at %s (csc_ready=%s, libreoffice=%s)",
            url,
            health.get("csc_model_ready"),
            health.get("libreoffice_available"),
        )

        if args.smoke_test:
            run_smoke_verification(
                url=url,
                app=app,
                health=health,
                expect_csc_ready=args.expect_csc_ready,
                expect_frontend=bool(args.expect_frontend),
            )
            logger.info("Smoke test passed successfully at %s", url)
            return 0

        if not args.no_browser:
            webbrowser.open(url)

        def _request_shutdown() -> None:
            if server is not None:
                server.should_exit = True

        if args.no_tray:
            try:
                while server_thread.is_alive():
                    server_thread.join(timeout=0.5)
            except KeyboardInterrupt:
                _request_shutdown()
        else:
            run_system_tray(
                url=url,
                cfg=cfg,
                edition=edition,
                health=health,
                log_file=log_file,
                on_quit=_request_shutdown,
                icon_path=resolve_icon_path(),
            )
        return 0
    except Exception as exc:  # noqa: BLE001
        logger.exception("WordCheck Desktop failed to start: %s", exc)
        if not args.smoke_test and not args.no_tray:
            extra_hint = (
                "\n\n提示：便携版会将运行数据写入程序所在目录的 data 文件夹，"
                "请确保放在具有写入权限的位置（请勿放在 Program Files 等只读目录）。"
                if edition.portable and isinstance(exc, PermissionError)
                else ""
            )
            show_message_box(
                "WordCheck 启动失败",
                f"无法启动 WordCheck 本地服务：\n{exc}{extra_hint}\n\n日志文件：{log_file}",
                error=True,
            )
        return 1
    finally:
        if server is not None:
            server.should_exit = True
        if server_thread is not None and server_thread.is_alive():
            server_thread.join(timeout=8.0)
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()
        if not args.smoke_test:
            clear_runtime_state(cfg.data_dir)
        if singleton is not None:
            singleton.release()
        if tempdir_overridden:
            tempfile.tempdir = prev_tempdir
        root_logger = logging.getLogger()
        for handler in log_handlers:
            with contextlib.suppress(Exception):
                root_logger.removeHandler(handler)
                handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
