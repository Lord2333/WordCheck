from __future__ import annotations

import json
import socket
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app import __version__, desktop
from app.db import database as db_module
from app.documents import libreoffice_converter as lo_module

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGING_WIN_DIR = REPO_ROOT / "packaging" / "windows"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-windows.yml"


def _write_dummy_csc_model(model_dir: Path) -> None:
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "model.onnx").write_bytes(b"FAKE-ONNX-WEIGHTS")
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")


def test_default_desktop_data_dir_per_platform(tmp_path: Path) -> None:
    win_dir = desktop.default_desktop_data_dir(
        platform_name="win32",
        env={"LOCALAPPDATA": r"C:\Users\Alice\AppData\Local"},
        home_dir=tmp_path,
    )
    assert str(win_dir).replace("/", "\\").endswith(r"Users\Alice\AppData\Local\WordCheck\data")

    win_fallback = desktop.default_desktop_data_dir(
        platform_name="win32",
        env={},
        home_dir=tmp_path,
    )
    assert win_fallback == tmp_path / "AppData" / "Local" / "WordCheck" / "data"

    linux_dir = desktop.default_desktop_data_dir(
        platform_name="linux",
        env={"XDG_DATA_HOME": str(tmp_path / "xdg")},
        home_dir=tmp_path,
    )
    assert linux_dir == tmp_path / "xdg" / "WordCheck" / "data"


def test_edition_info_loading_and_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WORKBENCH_EDITION", raising=False)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "edition.json").write_text(
        json.dumps({"edition": "full-csc", "version": __version__, "bundles_csc": True}),
        encoding="utf-8",
    )

    loaded = desktop.load_edition_info(search_roots=[bundle])
    assert loaded.key == "full-csc"
    assert loaded.bundles_csc is True

    explicit_override = desktop.load_edition_info("standard", search_roots=[bundle])
    assert explicit_override.key == "standard"
    assert explicit_override.bundles_csc is False

    default_loaded = desktop.load_edition_info(search_roots=[tmp_path / "empty"])
    assert default_loaded.key == "standard"


def test_csc_model_dir_resolution_precedence(tmp_path: Path) -> None:
    data_dir = tmp_path / "user_data"
    bundle_dir = tmp_path / "install_dir"
    explicit_dir = tmp_path / "explicit_model"

    # 1. Nothing present -> None (falls back to RuntimeConfig default)
    assert desktop.resolve_desktop_csc_model_dir(None, data_dir, search_roots=[bundle_dir]) is None

    # 2. Bundled model in install directory -> picked up automatically (Full-CSC edition)
    bundled_model = bundle_dir / "models" / "macbert4csc"
    _write_dummy_csc_model(bundled_model)
    assert (
        desktop.resolve_desktop_csc_model_dir(None, data_dir, search_roots=[bundle_dir])
        == bundled_model
    )

    # 3. User-placed model in data_dir overrides bundled model
    user_model = data_dir / "models" / "macbert4csc"
    _write_dummy_csc_model(user_model)
    assert (
        desktop.resolve_desktop_csc_model_dir(None, data_dir, search_roots=[bundle_dir])
        == user_model
    )

    # 4. Explicit CLI/env path always wins
    assert (
        desktop.resolve_desktop_csc_model_dir(explicit_dir, data_dir, search_roots=[bundle_dir])
        == explicit_dir
    )


def test_static_dir_resolution(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    dist_dir = bundle / "frontend_dist"
    dist_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><div id=\"root\"></div></html>", encoding="utf-8")

    assert desktop.resolve_desktop_static_dir(None, search_roots=[bundle]) == dist_dir
    custom = tmp_path / "custom_static"
    assert desktop.resolve_desktop_static_dir(custom, search_roots=[bundle]) == custom


def test_acquire_listen_socket_fallback_and_strict_mode() -> None:
    # Occupy an ephemeral port first
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = int(blocker.getsockname()[1])

        # Non-strict mode should automatically pick another port
        sock, actual_port = desktop.acquire_listen_socket("127.0.0.1", busy_port, strict_port=False)
        try:
            assert actual_port != busy_port
            assert 1 <= actual_port <= 65535
        finally:
            sock.close()

        # Strict mode must fail when the port is occupied
        with pytest.raises(OSError):
            desktop.acquire_listen_socket("127.0.0.1", busy_port, strict_port=True)
    finally:
        blocker.close()


def test_runtime_state_and_existing_instance_activation(tmp_path: Path) -> None:
    ed = desktop.normalize_edition("full-csc")
    state_file = desktop.write_runtime_state(tmp_path, host="127.0.0.1", port=18123, edition=ed)
    assert state_file.is_file()

    state = desktop.read_runtime_state(tmp_path)
    assert state is not None
    assert state["url"] == "http://127.0.0.1:18123"
    assert state["edition"] == "full-csc"
    assert state["version"] == __version__

    opened: list[str] = []
    activated = desktop.activate_existing_instance(
        tmp_path,
        open_browser_fn=opened.append,
        probe_fn=lambda url: {"status": "ok"} if url == "http://127.0.0.1:18123" else None,
        wait_sec=0.5,
    )
    assert activated == "http://127.0.0.1:18123"
    assert opened == ["http://127.0.0.1:18123"]

    desktop.clear_runtime_state(tmp_path)
    assert not state_file.exists()


def test_portable_mode_detection_and_root_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WORKBENCH_PORTABLE", raising=False)
    monkeypatch.delenv("WORKBENCH_DATA_DIR", raising=False)

    portable_root = tmp_path / "WordCheck-Portable"
    portable_root.mkdir()

    # Without portable.flag -> installed mode
    assert desktop.detect_portable_mode(portable_root=portable_root) is False
    installed_mutex = desktop.resolve_singleton_mutex_name(tmp_path / "appdata", portable=False)
    assert installed_mutex == desktop.WINDOWS_SINGLETON_MUTEX_NAME

    # With portable.flag next to executable -> portable mode auto-activated
    (portable_root / desktop.PORTABLE_MARKER_FILENAME).write_text("# portable\n", encoding="utf-8")
    assert desktop.detect_portable_mode(portable_root=portable_root) is True

    _, cfg, edition = desktop.parse_desktop_args([], portable_root=portable_root)
    assert edition.portable is True
    assert "[便携版]" in edition.display_title
    assert cfg.data_dir == portable_root / "data"

    # Explicit --no-portable overrides portable.flag
    _, cfg_non_portable, ed_non_portable = desktop.parse_desktop_args(
        ["--no-portable", "--data-dir", str(tmp_path / "custom")],
        portable_root=portable_root,
    )
    assert ed_non_portable.portable is False
    assert cfg_non_portable.data_dir == tmp_path / "custom"

    # Portable mutex is scoped to data_dir so installed & portable instances don't clash
    p_mutex_1 = desktop.resolve_singleton_mutex_name(portable_root / "data", portable=True)
    p_mutex_2 = desktop.resolve_singleton_mutex_name(tmp_path / "other" / "data", portable=True)
    assert p_mutex_1.startswith("WordCheckDesktopPortable_")
    assert p_mutex_1 != installed_mutex
    assert p_mutex_1 != p_mutex_2


def test_desktop_portable_smoke_test_writes_under_exe_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tempfile

    monkeypatch.delenv("WORKBENCH_PORTABLE", raising=False)
    monkeypatch.delenv("WORKBENCH_DATA_DIR", raising=False)

    portable_root = tmp_path / "WordCheck-Portable-Run"
    static_dir = portable_root / "frontend_dist"
    static_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div></body></html>',
        encoding="utf-8",
    )
    (portable_root / desktop.PORTABLE_MARKER_FILENAME).write_text("portable\n", encoding="utf-8")

    # Simulate running from the portable root without passing --data-dir
    monkeypatch.setattr(desktop, "get_portable_root", lambda: portable_root)
    prev_tempdir = tempfile.tempdir

    rc = desktop.main(
        [
            "--smoke-test",
            "--static-dir",
            str(static_dir),
            "--port",
            "18322",
            "--no-libreoffice-preview",
            "--no-expect-csc-ready",
            "--expect-frontend",
            "--expect-portable",
        ]
    )
    assert rc == 0
    assert tempfile.tempdir == prev_tempdir
    assert (portable_root / "data" / "workbench.db").is_file()
    assert (portable_root / "data" / "logs" / "wordcheck.log").is_file()
    assert (portable_root / "data" / "tmp").is_dir()
    assert not desktop.runtime_state_path(portable_root / "data").exists()


def test_desktop_smoke_test_end_to_end(tmp_path: Path) -> None:
    data_dir = tmp_path / "desktop_data"
    static_dir = tmp_path / "static_spa"
    static_dir.mkdir()
    (static_dir / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div></body></html>',
        encoding="utf-8",
    )

    rc = desktop.main(
        [
            "--smoke-test",
            "--data-dir",
            str(data_dir),
            "--static-dir",
            str(static_dir),
            "--port",
            "18321",
            "--no-libreoffice-preview",
            "--no-expect-csc-ready",
            "--expect-frontend",
        ]
    )
    assert rc == 0
    assert (data_dir / "workbench.db").is_file()
    assert (data_dir / "logs" / "wordcheck.log").is_file()
    # Smoke test should not leave runtime.json behind
    assert not desktop.runtime_state_path(data_dir).exists()


def test_database_schema_meipass_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_meipass = tmp_path / "meipass"
    bundled_schema = fake_meipass / "app" / "db" / "schema.sql"
    bundled_schema.parent.mkdir(parents=True)
    bundled_schema.write_text("-- schema", encoding="utf-8")

    monkeypatch.setattr(db_module, "__file__", str(tmp_path / "nonexistent" / "database.py"))
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_meipass), raising=False)

    assert db_module._resolve_schema_sql_path() == bundled_schema


def test_libreoffice_windows_create_no_window_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    assert lo_module._windows_subprocess_kwargs() == {"creationflags": 0x08000000}

    monkeypatch.setattr(sys, "platform", "linux")
    assert lo_module._windows_subprocess_kwargs() == {}


def test_windows_packaging_assets_and_scripts_integrity() -> None:
    ico_path = PACKAGING_WIN_DIR / "assets" / "wordcheck.ico"
    png_path = PACKAGING_WIN_DIR / "assets" / "wordcheck.png"
    iss_path = PACKAGING_WIN_DIR / "wordcheck.iss"
    isl_path = PACKAGING_WIN_DIR / "inno" / "ChineseSimplified.isl"
    spec_path = PACKAGING_WIN_DIR / "wordcheck.spec"
    ps1_path = REPO_ROOT / "scripts" / "build_windows.ps1"

    for required in (ico_path, png_path, iss_path, isl_path, spec_path, ps1_path, WORKFLOW_PATH):
        assert required.is_file(), f"Missing packaging file: {required}"

    # Validate multi-resolution ICO binary header
    ico_bytes = ico_path.read_bytes()
    reserved, ico_type, count = struct.unpack("<HHH", ico_bytes[:6])
    assert reserved == 0
    assert ico_type == 1
    assert count >= 6

    # Validate 256x256 PNG signature and IHDR dimensions
    png_bytes = png_path.read_bytes()
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png_bytes[16:24])
    assert (width, height) == (256, 256)

    # Inno Setup scripts with Chinese text MUST carry UTF-8 BOM for US-English Windows CI runners
    assert iss_path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert isl_path.read_bytes().startswith(b"\xef\xbb\xbf")

    iss_text = iss_path.read_text(encoding="utf-8-sig")
    isl_text = isl_path.read_text(encoding="utf-8-sig")
    assert f"AppMutex={desktop.WINDOWS_SINGLETON_MUTEX_NAME}" in iss_text
    assert 'EditionKey == "full-csc"' in iss_text
    assert "compiler:Default.isl,inno\\ChineseSimplified.isl" in iss_text
    assert "%%LOCALAPPDATA%%" in isl_text

    # Validate PyInstaller spec has valid Python syntax (ast.parse)
    compile(spec_path.read_text(encoding="utf-8"), str(spec_path), "exec")

    ps1_text = ps1_path.read_text(encoding="utf-8")
    assert "portable.flag" in ps1_text
    assert "-win64-$Ed-portable" in ps1_text
    assert "WordCheck-OfflineOnly.bat" in ps1_text

    # Validate GitHub Actions workflow YAML structure
    yaml_mod: Any = pytest.importorskip("yaml")
    workflow = yaml_mod.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(workflow, dict)
    jobs = workflow.get("jobs", {})
    assert {
        "verify-and-build-frontend",
        "prepare-csc-model",
        "package-windows",
        "publish-release",
    }.issubset(jobs.keys())
    assert jobs["package-windows"]["runs-on"] == "windows-latest"
    workflow_raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "-portable.zip" in workflow_raw
    assert "-setup.exe" in workflow_raw
