from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SUPPORTED_VECTOR_EXTS: frozenset[str] = frozenset({".emf", ".wmf"})

_MACOS_SOFFICE_PATHS: tuple[str, ...] = (
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
)
_WINDOWS_SOFFICE_PATHS: tuple[str, ...] = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
)


class LibreOfficeUnavailableError(RuntimeError):
    """Raised when LibreOffice 1:1 PDF rendering is requested but unavailable or disabled."""


class LibreOfficeConversionError(RuntimeError):
    """Raised when LibreOffice fails, times out, or produces no valid PDF output."""


def _windows_subprocess_kwargs() -> dict[str, Any]:
    """Prevent flashing console windows when spawning soffice from Windows GUI/tray apps."""
    if sys.platform == "win32":
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            return {"creationflags": create_no_window}
    return {}


def _kill_process_group(pid: int | None, fallback_kill: Callable[[], None]) -> None:
    """Terminate an isolated POSIX process group (wrapper + child soffice.bin), falling back to proc.kill()."""
    if os.name == "posix" and pid is not None:
        try:
            os.killpg(pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    with contextlib.suppress(ProcessLookupError, OSError):
        fallback_kill()


async def _terminate_and_reap(proc: asyncio.subprocess.Process) -> None:
    """Force-terminate an asyncio subprocess (and its POSIX process group), reap it, and close pipe transports."""
    try:
        if proc.returncode is None:
            _kill_process_group(proc.pid, proc.kill)
        elif os.name == "posix" and proc.pid is not None:
            # Ensure any lingering child processes in the isolated process group are also terminated.
            with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=5.0)
    finally:
        # Drain/close pipe transports cleanly so Python -W error never emits ResourceWarning.
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()


class LibreOfficeConverter:
    """Startup-probed, profile-isolated async LibreOffice headless converter."""

    def __init__(
        self,
        enabled: bool = True,
        binary_path: str | None = None,
        timeout_sec: int = 60,
        *,
        probe_timeout_sec: float = 10.0,
    ) -> None:
        if isinstance(timeout_sec, bool) or int(timeout_sec) <= 0:
            raise ValueError("timeout_sec must be a positive integer")
        self.enabled: bool = bool(enabled)
        self.configured_binary: str | None = (
            binary_path.strip()
            if isinstance(binary_path, str) and binary_path.strip()
            else None
        )
        self.timeout_sec: int = int(timeout_sec)
        self._probe_timeout_sec: float = float(probe_timeout_sec)

        self._available: bool = False
        self._version: str | None = None
        self._resolved_binary: str | None = None
        self._locks_by_loop: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, weakref.WeakValueDictionary[str, asyncio.Lock]
        ] = weakref.WeakKeyDictionary()

        if self.enabled:
            self._probe_once()

    @property
    def available(self) -> bool:
        return self._available

    @property
    def version(self) -> str | None:
        return self._version

    @property
    def binary_path(self) -> str | None:
        return self._resolved_binary

    def ensure_available(self) -> None:
        """Raise LibreOfficeUnavailableError with Chinese guidance if converter is unavailable."""
        if not self._available or not self._resolved_binary:
            raise LibreOfficeUnavailableError(self._unavailable_message())

    def _unavailable_message(self) -> str:
        if not self.enabled:
            return (
                "当前服务已禁用 LibreOffice 1:1 预览（--no-libreoffice-preview / "
                "WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW=0）。如需启用 1:1 PDF 预览，"
                "请移除该禁用项并安装 LibreOffice 后重启服务。"
            )
        return (
            "当前环境未检测到可用的 LibreOffice（soffice），无法进行 1:1 PDF 预览转换。"
            "请安装 LibreOffice（Ubuntu/Debian: sudo apt-get install -y libreoffice-writer "
            "fonts-noto-cjk；macOS: brew install --cask libreoffice；Windows: 安装 "
            "LibreOffice 并将 program 目录加入 PATH 或通过 --libreoffice-bin 指定可执行路径）"
            "后重启服务。"
        )

    def _resolve_binary(self) -> str | None:
        if self.configured_binary:
            found = shutil.which(self.configured_binary)
            if found:
                return found
            candidate = Path(self.configured_binary)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate.resolve())
            return None

        for name in ("soffice", "libreoffice"):
            found = shutil.which(name)
            if found:
                return found

        fallbacks: tuple[str, ...] = ()
        if sys.platform == "darwin":
            fallbacks = _MACOS_SOFFICE_PATHS
        elif sys.platform == "win32":
            fallbacks = _WINDOWS_SOFFICE_PATHS
        for fallback in fallbacks:
            candidate = Path(fallback)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def _probe_once(self) -> None:
        resolved = self._resolve_binary()
        if not resolved:
            return
        try:
            proc = subprocess.run(
                [resolved, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._probe_timeout_sec,
                check=False,
                **_windows_subprocess_kwargs(),
            )
        except (OSError, subprocess.SubprocessError):
            return

        if proc.returncode != 0:
            return

        raw_output = proc.stdout or proc.stderr or ""
        version_line: str | None = None
        for line in raw_output.splitlines():
            stripped = line.strip()
            if stripped:
                version_line = stripped
                break

        self._resolved_binary = resolved
        self._available = True
        self._version = version_line

    def _get_lock(self, key: str) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        loop_locks = self._locks_by_loop.get(loop)
        if loop_locks is None:
            loop_locks = weakref.WeakValueDictionary()
            self._locks_by_loop[loop] = loop_locks
        lock = loop_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            loop_locks[key] = lock
        return lock

    async def convert_docx_to_pdf(
        self,
        docx_path: Path,
        out_pdf_path: Path,
        session_key: str | None = None,
        *,
        reuse_existing: bool = False,
    ) -> Path:
        """Convert a `.docx` file to `.pdf` using an isolated LibreOffice profile."""
        self.ensure_available()
        assert self._resolved_binary is not None

        src = Path(docx_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source .docx file not found: {src}")

        dst = Path(out_pdf_path)
        lock_key = session_key or str(dst.resolve())

        async with self._get_lock(lock_key):
            if reuse_existing and dst.is_file() and dst.stat().st_size > 0:
                return dst

            with tempfile.TemporaryDirectory(prefix="wordcheck_lo_") as tmp_dir_str:
                tmp_dir = Path(tmp_dir_str)
                profile_dir = tmp_dir / "profile"
                out_dir = tmp_dir / "out"
                profile_dir.mkdir(parents=True, exist_ok=True)
                out_dir.mkdir(parents=True, exist_ok=True)

                profile_uri = profile_dir.resolve().as_uri()
                cmd = [
                    self._resolved_binary,
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--nofirststartwizard",
                    "--norestore",
                    f"-env:UserInstallation={profile_uri}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(out_dir),
                    str(src.resolve()),
                ]

                try:
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        start_new_session=(os.name == "posix"),
                        **_windows_subprocess_kwargs(),
                    )
                except OSError as exc:
                    raise LibreOfficeConversionError(
                        f"无法启动 LibreOffice 进程：{exc}"
                    ) from exc

                try:
                    stdout_bytes, stderr_bytes = await asyncio.wait_for(
                        proc.communicate(),
                        timeout=self.timeout_sec,
                    )
                except TimeoutError as exc:
                    await _terminate_and_reap(proc)
                    raise LibreOfficeConversionError(
                        f"LibreOffice 1:1 PDF 转换超时（超过 {self.timeout_sec} 秒）。"
                    ) from exc
                except asyncio.CancelledError:
                    await _terminate_and_reap(proc)
                    raise

                if proc.returncode != 0:
                    err_text = (stderr_bytes or stdout_bytes).decode(
                        "utf-8", errors="replace"
                    ).strip()
                    snippet = err_text[:300] if err_text else "无错误输出"
                    raise LibreOfficeConversionError(
                        f"LibreOffice 1:1 PDF 转换失败（退出码 {proc.returncode}）：{snippet}"
                    )

                expected_pdf = out_dir / f"{src.stem}.pdf"
                if expected_pdf.is_file() and expected_pdf.stat().st_size > 0:
                    produced_pdf = expected_pdf
                else:
                    candidates = sorted(
                        p
                        for p in out_dir.glob("*.pdf")
                        if p.is_file() and p.stat().st_size > 0
                    )
                    if not candidates:
                        raise LibreOfficeConversionError(
                            "LibreOffice 转换执行完成但未生成有效的 PDF 文件。"
                        )
                    produced_pdf = candidates[0]

                with produced_pdf.open("rb") as pdf_fh:
                    header = pdf_fh.read(5)
                if header != b"%PDF-":
                    raise LibreOfficeConversionError(
                        "LibreOffice 输出文件不是有效的 PDF 文档。"
                    )

                dst.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{dst.name}.",
                    suffix=".tmp",
                    dir=str(dst.parent),
                )
                os.close(fd)
                tmp_dst = Path(tmp_name)
                try:
                    shutil.copyfile(produced_pdf, tmp_dst)
                    tmp_dst.replace(dst)
                except Exception:
                    if tmp_dst.exists():
                        tmp_dst.unlink()
                    raise

            return dst

    def convert_vector_image_to_png(self, image_bytes: bytes, ext: str) -> bytes | None:
        """Optionally convert legacy `.emf`/`.wmf` image bytes into `.png` via LibreOffice.

        Degrades gracefully by returning ``None`` whenever LibreOffice is unavailable or
        conversion fails.
        """
        if not self._available or not self._resolved_binary or not image_bytes:
            return None
        norm_ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        if norm_ext not in _SUPPORTED_VECTOR_EXTS:
            return None

        try:
            with tempfile.TemporaryDirectory(prefix="wordcheck_lo_img_") as tmp_dir_str:
                tmp_dir = Path(tmp_dir_str)
                profile_dir = tmp_dir / "profile"
                out_dir = tmp_dir / "out"
                profile_dir.mkdir(parents=True, exist_ok=True)
                out_dir.mkdir(parents=True, exist_ok=True)

                src_file = tmp_dir / f"vector{norm_ext}"
                src_file.write_bytes(image_bytes)

                cmd = [
                    self._resolved_binary,
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--nofirststartwizard",
                    "--norestore",
                    f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
                    "--convert-to",
                    "png",
                    "--outdir",
                    str(out_dir),
                    str(src_file),
                ]
                with subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    start_new_session=(os.name == "posix"),
                    **_windows_subprocess_kwargs(),
                ) as proc:
                    try:
                        proc.communicate(timeout=min(self.timeout_sec, 30))
                    except subprocess.TimeoutExpired:
                        _kill_process_group(proc.pid, proc.kill)
                        with contextlib.suppress(subprocess.SubprocessError, OSError):
                            proc.communicate(timeout=5.0)
                        with contextlib.suppress(subprocess.SubprocessError, OSError):
                            proc.wait(timeout=5.0)
                        return None
                    if proc.returncode != 0:
                        return None
                png_path = out_dir / "vector.png"
                if not png_path.is_file():
                    candidates = sorted(out_dir.glob("*.png"))
                    if not candidates:
                        return None
                    png_path = candidates[0]
                png_data = png_path.read_bytes()
                if not png_data.startswith(_PNG_SIGNATURE):
                    return None
                return png_data
        except (OSError, subprocess.SubprocessError):
            return None
