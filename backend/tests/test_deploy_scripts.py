from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from app.config import RuntimeConfig
from app.documents.numbering import W_NS, _make_xml_parser
from app.engine.csc_checker import CscChecker
from app.main import create_app
from fastapi.testclient import TestClient
from lxml import etree

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
DEPLOY_SETUP_SCRIPT = SCRIPTS_DIR / "deploy_setup.py"
PREPARE_CSC_SCRIPT = SCRIPTS_DIR / "prepare_csc_model.py"

R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
V_NS = "urn:schemas-microsoft-com:vml"
O_NS = "urn:schemas-microsoft-com:office:office"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# Minimal valid 1x1 transparent PNG and JPEG byte payloads
SAMPLE_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
SAMPLE_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _load_script_module(script_path: Path, module_name: str) -> ModuleType:
    if not script_path.is_file():
        raise FileNotFoundError(f"Expected script not found: {script_path}")
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


# ---------------------------------------------------------------------------
# 1. deploy_setup.py tests
# ---------------------------------------------------------------------------


def test_deploy_setup_without_optional_dry_run_makes_zero_mutations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_mod")
    data_dir = tmp_path / "fresh_data"
    executed: list[tuple[list[str], Path | None]] = []

    def _forbid_runner(cmd: list[str], cwd: Path | None = None) -> None:
        executed.append((cmd, cwd))
        raise AssertionError(f"dry-run must not execute commands, got: {cmd}")

    rc = mod.main(
        [
            "--without-libreoffice",
            "--without-csc",
            "--data-dir",
            str(data_dir),
            "--dry-run",
        ],
        runner=_forbid_runner,
        which_fn=lambda name: f"/usr/bin/{name}" if name in {"npm", "apt-get"} else None,
        platform_name="linux",
        is_file_fn=lambda _p: False,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert executed == []
    assert not data_dir.exists()
    assert "DRY-RUN" in out
    assert "pip" in out
    assert "npm" in out
    assert ".[csc]" not in out
    assert "prepare_csc_model.py" not in out
    assert "libreoffice-writer" not in out


@pytest.mark.parametrize(
    ("platform_name", "available_bins", "is_root", "expected_substrings"),
    [
        (
            "linux",
            {"apt-get", "sudo", "npm"},
            False,
            [["sudo", "apt-get", "update"], ["sudo", "apt-get", "install", "-y", "libreoffice-writer", "fonts-noto-cjk"]],
        ),
        (
            "linux",
            {"apt-get", "npm"},
            True,
            [["apt-get", "update"], ["apt-get", "install", "-y", "libreoffice-writer", "fonts-noto-cjk"]],
        ),
        (
            "linux",
            {"dnf", "sudo", "npm"},
            False,
            [["sudo", "dnf", "install", "-y", "libreoffice-writer", "google-noto-sans-cjk-sc-fonts"]],
        ),
        (
            "linux",
            {"yum", "npm"},
            True,
            [["yum", "install", "-y", "libreoffice-writer", "google-noto-sans-cjk-sc-fonts"]],
        ),
        (
            "darwin",
            {"brew", "npm"},
            False,
            [["brew", "install", "--cask", "libreoffice"]],
        ),
        (
            "win32",
            {"winget", "npm"},
            False,
            [["winget", "install", "--id", "TheDocumentFoundation.LibreOffice", "-e"]],
        ),
    ],
)
def test_deploy_setup_with_libreoffice_dry_run_os_detection(
    tmp_path: Path,
    platform_name: str,
    available_bins: set[str],
    is_root: bool,
    expected_substrings: list[list[str]],
) -> None:
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_os_mod")

    def _which(name: str) -> str | None:
        return f"/fake/bin/{name}" if name in available_bins else None

    plan = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        with_libreoffice=True,
        with_csc=False,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name=platform_name,
        which_fn=_which,
        is_root=is_root,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    planned_cmds = [step.command for step in plan if step.command is not None]
    assert len(planned_cmds) == len(expected_substrings)
    for actual_cmd, expected_prefix in zip(planned_cmds, expected_substrings, strict=True):
        assert actual_cmd[: len(expected_prefix)] == expected_prefix


def test_deploy_setup_libreoffice_already_installed_and_manual_guidance(tmp_path: Path) -> None:
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_lo_edge_mod")

    # Already installed -> zero install commands, informative skip step
    installed_plan = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        with_libreoffice=True,
        with_csc=False,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="linux",
        which_fn=lambda name: "/usr/bin/soffice" if name == "soffice" else None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    assert all(step.command is None for step in installed_plan)
    assert any("已检测到" in step.description or "soffice" in step.description for step in installed_plan)

    # No package manager on Windows -> manual guidance step, zero commands
    manual_plan = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        with_libreoffice=True,
        with_csc=False,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="win32",
        which_fn=lambda _name: None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    assert all(step.command is None for step in manual_plan)
    assert any("libreoffice" in (step.note or "").lower() for step in manual_plan)


def test_deploy_setup_libreoffice_detection_hermetic_against_host_filesystem(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix Round 1 (Finding 4): mocked which_fn / is_file_fn must never read real host fallback paths."""
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_hermetic_mod")

    # Simulate running on macOS where real Path.is_file() would say LibreOffice.app exists on host
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "is_file", lambda _self: True)

    # 1. Explicit is_file_fn=lambda _p: False -> completely ignores host fallback path & schedules brew install
    plan_hermetic = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        with_libreoffice=True,
        with_csc=False,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="darwin",
        which_fn=lambda name: "/opt/homebrew/bin/brew" if name == "brew" else None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    assert [s.command for s in plan_hermetic if s.command] == [["brew", "install", "--cask", "libreoffice"]]

    # 2. Even when is_file_fn is omitted alongside a mocked which_fn, host filesystem is NOT probed
    plan_mocked_which = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        with_libreoffice=True,
        with_csc=False,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="darwin",
        which_fn=lambda name: "/opt/homebrew/bin/brew" if name == "brew" else None,
        is_root=False,
        python_exe=sys.executable,
    )
    assert [s.command for s in plan_mocked_which if s.command] == [["brew", "install", "--cask", "libreoffice"]]

    # 3. Explicit is_file_fn returning True for macOS fallback -> detects installed LibreOffice & skips install
    plan_macos_found = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        with_libreoffice=True,
        with_csc=False,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="darwin",
        which_fn=lambda _name: None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda p: p == mod._MACOS_SOFFICE_FALLBACK,
    )
    assert all(s.command is None for s in plan_macos_found)
    assert any("LibreOffice.app" in s.description for s in plan_macos_found)

    # 4. Explicit is_file_fn returning True for Windows fallback -> detects installed LibreOffice & skips install
    plan_win_found = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        with_libreoffice=True,
        with_csc=False,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="win32",
        which_fn=lambda _name: None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda p: p == mod._WINDOWS_SOFFICE_FALLBACKS[0],
    )
    assert all(s.command is None for s in plan_win_found)
    assert any("soffice.exe" in s.description for s in plan_win_found)


def test_deploy_setup_with_csc_dry_run_mirror_and_local_source(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_csc_mod")
    data_dir = tmp_path / "data"

    # Online hf-mirror dry-run: schedules .[csc] + ONNX export deps + prepare_csc_model.py
    rc = mod.main(
        [
            "--without-libreoffice",
            "--with-csc",
            "--mirror",
            "hf-mirror",
            "--data-dir",
            str(data_dir),
            "--skip-base-install",
            "--skip-frontend-build",
            "--dry-run",
        ],
        platform_name="linux",
        which_fn=lambda _name: None,
        is_file_fn=lambda _p: False,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert ".[csc]" in out
    assert "optimum[onnxruntime]" in out
    assert "transformers" in out
    assert "torch" in out
    assert "prepare_csc_model.py" in out
    assert "--mirror" in out
    assert "hf-mirror" in out
    assert str(data_dir / "models" / "macbert4csc") in out

    # Online modelscope plan: includes modelscope in export pip install step (Finding 1)
    ms_plan = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=data_dir,
        with_libreoffice=False,
        with_csc=True,
        mirror="modelscope",
        local_csc_source=None,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="linux",
        which_fn=lambda _name: None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    ms_cmds = [step.command for step in ms_plan if step.command is not None]
    assert ms_cmds[0] == [sys.executable, "-m", "pip", "install", "-e", ".[csc]"]
    assert ms_cmds[1] == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "optimum[onnxruntime]",
        "transformers",
        "torch",
        "modelscope",
    ]
    assert ms_cmds[2] == [
        sys.executable,
        str(PREPARE_CSC_SCRIPT),
        "--out-dir",
        str(data_dir / "models" / "macbert4csc"),
        "--mirror",
        "modelscope",
    ]

    # Local offline CSC source pass-through: does NOT install online export deps
    local_dir = tmp_path / "lan_csc"
    plan = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=data_dir,
        with_libreoffice=False,
        with_csc=True,
        mirror="modelscope",
        local_csc_source=local_dir,
        skip_base_install=True,
        skip_frontend_build=True,
        platform_name="linux",
        which_fn=lambda _name: None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    cmds = [step.command for step in plan if step.command is not None]
    assert len(cmds) == 2
    assert cmds[0] == [sys.executable, "-m", "pip", "install", "-e", ".[csc]"]
    assert cmds[1][:4] == [
        sys.executable,
        str(PREPARE_CSC_SCRIPT),
        "--out-dir",
        str(data_dir / "models" / "macbert4csc"),
    ]
    assert "--local-source" in cmds[1]
    assert str(local_dir) in cmds[1]
    assert "--mirror" not in cmds[1]


def test_deploy_setup_airgapped_skip_csc_install_runs_zero_pip_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix Round 1 (Finding 2): air-gapped --skip-csc-install schedules ZERO pip commands."""
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_airgap_mod")
    data_dir = tmp_path / "airgap_data"
    local_src = tmp_path / "lan_model"
    recorded_cmds: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs.get("shell", False) is False
        recorded_cmds.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(mod.subprocess, "run", _fake_run)

    rc = mod.main(
        [
            "--without-libreoffice",
            "--with-csc",
            "--local-csc-source",
            str(local_src),
            "--data-dir",
            str(data_dir),
            "--skip-base-install",
            "--skip-csc-install",
            "--skip-frontend-build",
        ],
        platform_name="linux",
        which_fn=lambda _name: None,
        is_file_fn=lambda _p: False,
    )
    assert rc == 0
    assert len(recorded_cmds) == 1
    assert all("pip" not in cmd for cmd in recorded_cmds)
    assert recorded_cmds[0] == [
        sys.executable,
        str(PREPARE_CSC_SCRIPT),
        "--out-dir",
        str(data_dir / "models" / "macbert4csc"),
        "--local-source",
        str(local_src),
    ]

    # Also skips both .[csc] and online export deps when combined with online --mirror
    online_skip_plan = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=data_dir,
        with_libreoffice=False,
        with_csc=True,
        mirror="hf-mirror",
        local_csc_source=None,
        skip_base_install=True,
        skip_csc_install=True,
        skip_frontend_build=True,
        platform_name="linux",
        which_fn=lambda _name: None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    online_skip_cmds = [step.command for step in online_skip_plan if step.command is not None]
    assert len(online_skip_cmds) == 1
    assert all("pip" not in cmd for cmd in online_skip_cmds)
    assert online_skip_cmds[0] == [
        sys.executable,
        str(PREPARE_CSC_SCRIPT),
        "--out-dir",
        str(data_dir / "models" / "macbert4csc"),
        "--mirror",
        "hf-mirror",
    ]


def test_deploy_setup_mutually_exclusive_and_conflicting_flags() -> None:
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_flags_mod")

    with pytest.raises(SystemExit) as exc_lo:
        mod.main(["--with-libreoffice", "--without-libreoffice", "--dry-run"])
    assert exc_lo.value.code == 2

    with pytest.raises(SystemExit) as exc_csc:
        mod.main(["--with-csc", "--without-csc", "--dry-run"])
    assert exc_csc.value.code == 2

    with pytest.raises(SystemExit) as exc_conflict:
        mod.main(["--without-csc", "--local-csc-source", "/tmp/model", "--dry-run"])
    assert exc_conflict.value.code == 2


def test_deploy_setup_interactive_prompts_with_simulated_stdin(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_interactive_mod")

    # 1. Invalid answer then 'y' for LibreOffice, 'n' for CSC
    answers = iter(["invalid", "y", "n"])
    rc1 = mod.main(
        [
            "--data-dir",
            str(tmp_path / "d1"),
            "--skip-base-install",
            "--skip-frontend-build",
            "--dry-run",
        ],
        input_fn=lambda _prompt: next(answers),
        platform_name="darwin",
        which_fn=lambda name: "/opt/homebrew/bin/brew" if name == "brew" else None,
        is_file_fn=lambda _p: False,
    )
    out1 = capsys.readouterr().out
    assert rc1 == 0
    assert "brew install --cask libreoffice" in out1
    assert ".[csc]" not in out1

    # 2. Default empty answers ('', '') -> skip both optional components
    empty_answers = iter(["", ""])
    rc2 = mod.main(
        [
            "--data-dir",
            str(tmp_path / "d2"),
            "--skip-base-install",
            "--skip-frontend-build",
            "--dry-run",
        ],
        input_fn=lambda _prompt: next(empty_answers),
        platform_name="darwin",
        which_fn=lambda name: "/opt/homebrew/bin/brew" if name == "brew" else None,
        is_file_fn=lambda _p: False,
    )
    out2 = capsys.readouterr().out
    assert rc2 == 0
    assert "brew install --cask libreoffice" not in out2
    assert ".[csc]" not in out2

    # 3. 'n' for LibreOffice, 'y' for CSC
    csc_answers = iter(["n", "y"])
    rc3 = mod.main(
        [
            "--data-dir",
            str(tmp_path / "d3"),
            "--mirror",
            "modelscope",
            "--skip-base-install",
            "--skip-frontend-build",
            "--dry-run",
        ],
        input_fn=lambda _prompt: next(csc_answers),
        platform_name="linux",
        which_fn=lambda _name: None,
        is_file_fn=lambda _p: False,
    )
    out3 = capsys.readouterr().out
    assert rc3 == 0
    assert ".[csc]" in out3
    assert "modelscope" in out3


def test_deploy_setup_real_execution_uses_explicit_argv_and_never_shell_true(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_exec_mod")
    recorded_calls: list[tuple[Any, dict[str, Any]]] = []

    def _fake_subprocess_run(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert isinstance(cmd, list), f"Command must be explicit argv list, got {type(cmd)}"
        assert all(isinstance(part, str) for part in cmd)
        assert kwargs.get("shell", False) is False, "shell=True is strictly forbidden"
        recorded_calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(mod.subprocess, "run", _fake_subprocess_run)

    data_dir = tmp_path / "exec_data"
    rc = mod.main(
        [
            "--with-libreoffice",
            "--with-csc",
            "--mirror",
            "hf-mirror",
            "--data-dir",
            str(data_dir),
        ],
        platform_name="linux",
        which_fn=lambda name: f"/usr/bin/{name}" if name in {"npm", "apt-get", "sudo"} else None,
        is_root=False,
        is_file_fn=lambda _p: False,
    )
    assert rc == 0

    cmds = [call[0] for call in recorded_calls]
    assert cmds[0] == [sys.executable, "-m", "pip", "install", "-e", "."]
    assert cmds[1] == ["npm", "install"]
    assert recorded_calls[1][1]["cwd"] == REPO_ROOT / "frontend"
    assert cmds[2] == ["npm", "run", "build"]
    assert recorded_calls[2][1]["cwd"] == REPO_ROOT / "frontend"
    assert cmds[3] == ["sudo", "apt-get", "update"]
    assert cmds[4] == ["sudo", "apt-get", "install", "-y", "libreoffice-writer", "fonts-noto-cjk"]
    assert cmds[5] == [sys.executable, "-m", "pip", "install", "-e", ".[csc]"]
    assert cmds[6] == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "optimum[onnxruntime]",
        "transformers",
        "torch",
    ]
    assert cmds[7] == [
        sys.executable,
        str(PREPARE_CSC_SCRIPT),
        "--out-dir",
        str(data_dir / "models" / "macbert4csc"),
        "--mirror",
        "hf-mirror",
    ]


def test_deploy_setup_cli_subprocess_dry_run(tmp_path: Path) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(DEPLOY_SETUP_SCRIPT),
            "--without-libreoffice",
            "--without-csc",
            "--data-dir",
            str(tmp_path / "cli_data"),
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "DRY-RUN" in proc.stdout


def test_deploy_setup_resolves_relative_paths_against_caller_cwd_outside_repo_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Final review Finding 5: invoking deploy_setup.py from outside repo_root with relative
    --data-dir and --local-csc-source must resolve both against caller CWD before executing
    prepare_csc_model.py with cwd=repo_root."""
    mod = _load_script_module(DEPLOY_SETUP_SCRIPT, "deploy_setup_relpath_mod")

    caller_dir = (tmp_path / "outside_caller").resolve()
    offline_src = caller_dir / "offline_model"
    offline_src.mkdir(parents=True)

    onnx_bytes = b"\x08\x07ONNX-CALLER-CWD-MODEL"
    tok_bytes = json.dumps({"version": "1.0", "model": {"type": "WordPiece"}}).encode("utf-8")
    (offline_src / "model.onnx").write_bytes(onnx_bytes)
    (offline_src / "tokenizer.json").write_bytes(tok_bytes)
    (offline_src / "sha256sums.txt").write_text(
        f"{_sha256_bytes(onnx_bytes)}  model.onnx\n"
        f"{_sha256_bytes(tok_bytes)}  tokenizer.json\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(caller_dir)

    expected_data_dir = caller_dir / "custom_data"
    expected_model_dir = expected_data_dir / "models" / "macbert4csc"

    # 1. build_deployment_plan directly resolves relative caller paths
    plan = mod.build_deployment_plan(
        repo_root=REPO_ROOT,
        data_dir=Path("./custom_data"),
        with_libreoffice=False,
        with_csc=True,
        mirror="hf-mirror",
        local_csc_source=Path("./offline_model"),
        skip_base_install=True,
        skip_csc_install=True,
        skip_frontend_build=True,
        platform_name="linux",
        which_fn=lambda _name: None,
        is_root=False,
        python_exe=sys.executable,
        is_file_fn=lambda _p: False,
    )
    assert len(plan) == 1
    assert plan[0].cwd == REPO_ROOT
    assert plan[0].command == [
        sys.executable,
        str(PREPARE_CSC_SCRIPT),
        "--out-dir",
        str(expected_model_dir),
        "--local-source",
        str(offline_src),
    ]

    # 2. Real execution via main() (spawning prepare_csc_model.py with cwd=REPO_ROOT) copies cleanly
    rc = mod.main(
        [
            "--without-libreoffice",
            "--with-csc",
            "--skip-base-install",
            "--skip-csc-install",
            "--skip-frontend-build",
            "--data-dir",
            "./custom_data",
            "--local-csc-source",
            "./offline_model",
        ],
        platform_name="linux",
        which_fn=lambda _name: None,
        is_file_fn=lambda _p: False,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert (expected_model_dir / "model.onnx").read_bytes() == onnx_bytes
    assert (expected_model_dir / "tokenizer.json").read_bytes() == tok_bytes
    assert (expected_model_dir / "manifest.json").is_file()
    assert not (REPO_ROOT / "custom_data").exists()
    assert f"--data-dir {expected_data_dir}" in out


# ---------------------------------------------------------------------------
# 2. prepare_csc_model.py tests
# ---------------------------------------------------------------------------


def test_prepare_csc_model_local_source_success_and_csc_checker_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_script_module(PREPARE_CSC_SCRIPT, "prepare_csc_ok_mod")
    src_dir = tmp_path / "offline_src"
    src_dir.mkdir()
    onnx_bytes = b"\x08\x07ONNX-FAKE-MODEL-PAYLOAD"
    tok_bytes = json.dumps({"version": "1.0", "model": {"type": "WordPiece"}}).encode("utf-8")
    cfg_bytes = json.dumps({"architectures": ["BertForMaskedLM"]}).encode("utf-8")
    (src_dir / "model.onnx").write_bytes(onnx_bytes)
    (src_dir / "tokenizer.json").write_bytes(tok_bytes)
    (src_dir / "config.json").write_bytes(cfg_bytes)
    (src_dir / "sha256sums.txt").write_text(
        f"{_sha256_bytes(onnx_bytes)}  model.onnx\n"
        f"{_sha256_bytes(tok_bytes)}  tokenizer.json\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "data" / "models" / "macbert4csc"
    rc = mod.main(["--local-source", str(src_dir), "--out-dir", str(out_dir)])
    assert rc == 0

    assert (out_dir / "model.onnx").read_bytes() == onnx_bytes
    assert (out_dir / "tokenizer.json").read_bytes() == tok_bytes
    assert (out_dir / "config.json").read_bytes() == cfg_bytes

    manifest_path = out_dir / "manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["source"] == "local"
    assert manifest["files"]["model.onnx"]["sha256"] == _sha256_bytes(onnx_bytes)
    assert manifest["files"]["model.onnx"]["size"] == len(onnx_bytes)
    assert manifest["files"]["tokenizer.json"]["sha256"] == _sha256_bytes(tok_bytes)

    # Verify compatibility with CscChecker local artifact detection
    cfg = RuntimeConfig(data_dir=tmp_path / "data", csc_enabled=True, csc_model_dir=out_dir)
    checker = CscChecker(cfg)
    assert checker._has_local_model_files() is True
    monkeypatch.setattr("app.engine.csc_checker._check_onnx_deps_available", lambda: True)
    assert checker.is_ready() is True

    # --verify-only must succeed on the prepared directory
    assert mod.main(["--verify-only", "--out-dir", str(out_dir)]) == 0

    # Also test vocab.txt-only tokenizer layout + in-place local-source == out-dir
    vocab_dir = tmp_path / "vocab_only_src"
    vocab_dir.mkdir()
    (vocab_dir / "model.onnx").write_bytes(onnx_bytes)
    (vocab_dir / "vocab.txt").write_text("[PAD]\n[UNK]\n[CLS]\n[SEP]\n涂\n敷\n", encoding="utf-8")
    rc_vocab = mod.main(["--local-source", str(vocab_dir), "--out-dir", str(vocab_dir)])
    assert rc_vocab == 0
    assert (vocab_dir / "model.onnx").read_bytes() == onnx_bytes
    assert CscChecker(RuntimeConfig(data_dir=tmp_path / "data", csc_model_dir=vocab_dir))._has_local_model_files() is True


def test_prepare_csc_model_local_source_validation_failures_and_security(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_script_module(PREPARE_CSC_SCRIPT, "prepare_csc_fail_mod")

    # 1. Missing model.onnx
    no_onnx = tmp_path / "no_onnx"
    no_onnx.mkdir()
    (no_onnx / "tokenizer.json").write_text("{}", encoding="utf-8")
    rc1 = mod.main(["--local-source", str(no_onnx), "--out-dir", str(tmp_path / "out1")])
    err1 = capsys.readouterr().err
    assert rc1 != 0
    assert "model.onnx" in err1

    # 2. Missing tokenizer.json AND vocab.txt
    no_tok = tmp_path / "no_tok"
    no_tok.mkdir()
    (no_tok / "model.onnx").write_bytes(b"FAKE-ONNX")
    rc2 = mod.main(["--local-source", str(no_tok), "--out-dir", str(tmp_path / "out2")])
    err2 = capsys.readouterr().err
    assert rc2 != 0
    assert "tokenizer.json" in err2 or "vocab.txt" in err2

    # 3. SHA-256 mismatch in sha256sums.txt
    bad_sha = tmp_path / "bad_sha"
    bad_sha.mkdir()
    (bad_sha / "model.onnx").write_bytes(b"REAL-BYTES")
    (bad_sha / "vocab.txt").write_text("[PAD]\n", encoding="utf-8")
    (bad_sha / "sha256sums.txt").write_text(f"{'0' * 64}  model.onnx\n", encoding="utf-8")
    rc3 = mod.main(["--local-source", str(bad_sha), "--out-dir", str(tmp_path / "out3")])
    err3 = capsys.readouterr().err
    assert rc3 != 0
    assert "SHA-256" in err3 or "校验失败" in err3
    assert not (tmp_path / "out3" / "manifest.json").exists()

    # 4. SHA-256 mismatch in manifest.json
    bad_manifest = tmp_path / "bad_manifest"
    bad_manifest.mkdir()
    (bad_manifest / "model.onnx").write_bytes(b"REAL-BYTES")
    (bad_manifest / "vocab.txt").write_text("[PAD]\n", encoding="utf-8")
    (bad_manifest / "manifest.json").write_text(
        json.dumps({"files": {"model.onnx": {"sha256": "f" * 64}}}),
        encoding="utf-8",
    )
    rc4 = mod.main(["--local-source", str(bad_manifest), "--out-dir", str(tmp_path / "out4")])
    err4 = capsys.readouterr().err
    assert rc4 != 0
    assert "SHA-256" in err4 or "校验失败" in err4

    # 5. Symlink escape pointing outside local_source
    outside_secret = tmp_path / "outside_secret.bin"
    outside_secret.write_bytes(b"SECRET")
    sym_src = tmp_path / "sym_src"
    sym_src.mkdir()
    (sym_src / "model.onnx").symlink_to(outside_secret)
    (sym_src / "vocab.txt").write_text("[PAD]\n", encoding="utf-8")
    rc5 = mod.main(["--local-source", str(sym_src), "--out-dir", str(tmp_path / "out5")])
    err5 = capsys.readouterr().err
    assert rc5 != 0
    assert "软链接" in err5 or "越界" in err5

    # 6. Path traversal inside sha256sums.txt
    trav_src = tmp_path / "trav_src"
    trav_src.mkdir()
    (trav_src / "model.onnx").write_bytes(b"DATA")
    (trav_src / "vocab.txt").write_text("[PAD]\n", encoding="utf-8")
    (trav_src / "sha256sums.txt").write_text(
        f"{_sha256_bytes(b'SECRET')}  ../outside_secret.bin\n",
        encoding="utf-8",
    )
    rc6 = mod.main(["--local-source", str(trav_src), "--out-dir", str(tmp_path / "out6")])
    assert rc6 != 0

    # 7. --verify-only detects tampered file after manifest generation
    tamper_src = tmp_path / "tamper_src"
    tamper_src.mkdir()
    (tamper_src / "model.onnx").write_bytes(b"GOOD-MODEL")
    (tamper_src / "vocab.txt").write_text("[PAD]\n", encoding="utf-8")
    tamper_out = tmp_path / "tamper_out"
    assert mod.main(["--local-source", str(tamper_src), "--out-dir", str(tamper_out)]) == 0
    (tamper_out / "model.onnx").write_bytes(b"CORRUPTED-MODEL")
    rc7 = mod.main(["--verify-only", "--out-dir", str(tamper_out)])
    assert rc7 != 0

    # 8. 0-byte model.onnx rejected cleanly
    empty_onnx = tmp_path / "empty_onnx"
    empty_onnx.mkdir()
    (empty_onnx / "model.onnx").write_bytes(b"")
    (empty_onnx / "vocab.txt").write_text("[PAD]\n", encoding="utf-8")
    rc8 = mod.main(["--local-source", str(empty_onnx), "--out-dir", str(tmp_path / "out8")])
    err8 = capsys.readouterr().err
    assert rc8 != 0
    assert "空文件" in err8 or "model.onnx" in err8

    # 9. Conflicting --verify-only and --local-source rejected by argparse
    with pytest.raises(SystemExit) as exc_conflict:
        mod.main(["--verify-only", "--local-source", str(tamper_src), "--out-dir", str(tamper_out)])
    assert exc_conflict.value.code == 2


def test_prepare_csc_model_overwrite_removes_stale_checksums_and_tokenizers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix Round 1 (Finding 3): overwriting an existing out_dir removes stale sha256sums.txt and unused tokenizers."""
    mod = _load_script_module(PREPARE_CSC_SCRIPT, "prepare_csc_overwrite_mod")

    # 1. Seed existing out_dir with stale model, stale tokenizer.json, stale config.json, and stale sha256sums.txt
    out_dir = tmp_path / "existing_model_dir"
    out_dir.mkdir()
    old_onnx = b"OLD-ONNX-WEIGHTS-V1"
    old_tok = b'{"version":"old-v1"}'
    (out_dir / "model.onnx").write_bytes(old_onnx)
    (out_dir / "tokenizer.json").write_bytes(old_tok)
    (out_dir / "config.json").write_text('{"old": true}', encoding="utf-8")
    (out_dir / "sha256sums.txt").write_text(
        f"{_sha256_bytes(old_onnx)}  model.onnx\n"
        f"{_sha256_bytes(old_tok)}  tokenizer.json\n",
        encoding="utf-8",
    )

    # 2. Overwrite via --local-source with a fresh vocab.txt-only bundle (no tokenizer.json, no config.json)
    new_src = tmp_path / "fresh_vocab_bundle"
    new_src.mkdir()
    new_onnx = b"FRESH-ONNX-WEIGHTS-V2"
    new_vocab = "[PAD]\n[UNK]\n[CLS]\n[SEP]\n涂\n敷\n"
    (new_src / "model.onnx").write_bytes(new_onnx)
    (new_src / "vocab.txt").write_text(new_vocab, encoding="utf-8")

    rc_local = mod.main(["--local-source", str(new_src), "--out-dir", str(out_dir)])
    assert rc_local == 0
    assert (out_dir / "model.onnx").read_bytes() == new_onnx
    assert (out_dir / "vocab.txt").read_text(encoding="utf-8") == new_vocab
    assert not (out_dir / "sha256sums.txt").exists(), "stale sha256sums.txt must be removed"
    assert not (out_dir / "tokenizer.json").exists(), "stale tokenizer.json must be removed"
    assert not (out_dir / "config.json").exists(), "stale config.json must be removed"
    assert mod.main(["--verify-only", "--out-dir", str(out_dir)]) == 0

    # 3. Also verify prepare_from_online removes stale sha256sums.txt and unused vocab.txt when exporting tokenizer.json
    online_out = tmp_path / "existing_online_out"
    online_out.mkdir()
    (online_out / "model.onnx").write_bytes(old_onnx)
    (online_out / "vocab.txt").write_text("[PAD]\nOLD\n", encoding="utf-8")
    (online_out / "sha256sums.txt").write_text(f"{_sha256_bytes(old_onnx)}  model.onnx\n", encoding="utf-8")

    exported_onnx = b"EXPORTED-ONLINE-ONNX-V3"
    exported_tok = b'{"version":"exported-v3"}'

    def _fake_export_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs.get("shell", False) is False
        stage_dir = Path(cmd[-1])
        (stage_dir / "model.onnx").write_bytes(exported_onnx)
        (stage_dir / "tokenizer.json").write_bytes(exported_tok)
        return subprocess.CompletedProcess(args=cmd, returncode=0)

    monkeypatch.setattr(mod, "_missing_packages", lambda _names: [])
    monkeypatch.setattr(mod.subprocess, "run", _fake_export_run)

    rc_online = mod.main(
        [
            "--out-dir",
            str(online_out),
            "--mirror",
            "hf-mirror",
            "--no-quantize-int8",
        ]
    )
    assert rc_online == 0
    assert (online_out / "model.onnx").read_bytes() == exported_onnx
    assert (online_out / "tokenizer.json").read_bytes() == exported_tok
    assert not (online_out / "sha256sums.txt").exists()
    assert not (online_out / "vocab.txt").exists()
    assert mod.main(["--verify-only", "--out-dir", str(online_out)]) == 0


def test_prepare_csc_model_online_missing_deps_gives_actionable_chinese_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_script_module(PREPARE_CSC_SCRIPT, "prepare_csc_missing_deps_mod")
    monkeypatch.setattr(mod, "_missing_packages", lambda names: ["onnxruntime", "optimum"])
    rc = mod.main(["--out-dir", str(tmp_path / "online_fail"), "--mirror", "hf-mirror"])
    err = capsys.readouterr().err
    assert rc == 1
    assert ".[csc]" in err
    assert "--local-source" in err


@pytest.mark.parametrize(
    ("mirror", "expected_marker"),
    [
        ("hf", "https://huggingface.co"),
        ("hf-mirror", "https://hf-mirror.com"),
        ("modelscope", "modelscope"),
    ],
)
def test_prepare_csc_model_online_dry_run_mirrors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mirror: str,
    expected_marker: str,
) -> None:
    mod = _load_script_module(PREPARE_CSC_SCRIPT, "prepare_csc_online_mod")
    out_dir = tmp_path / f"dry_{mirror}"
    rc = mod.main(
        [
            "--out-dir",
            str(out_dir),
            "--mirror",
            mirror,
            "--dry-run",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert not out_dir.exists()
    assert "DRY-RUN" in out
    assert expected_marker.lower() in out.lower()
    assert "shibing624/macbert4csc-base-chinese" in out


def test_prepare_csc_model_cli_subprocess_dry_run(tmp_path: Path) -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(PREPARE_CSC_SCRIPT),
            "--out-dir",
            str(tmp_path / "sub_dry"),
            "--mirror",
            "hf-mirror",
            "--no-quantize-int8",
            "--dry-run",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "DRY-RUN" in proc.stdout
    assert "hf-mirror" in proc.stdout


# ---------------------------------------------------------------------------
# 3. Synthetic 现状A(1).docx End-to-End Smoke Test (All 5 Step 4 Bullets)
# ---------------------------------------------------------------------------


def _build_synthetic_xianzhuang_docx(path: Path) -> Path:
    """Build a faithful synthetic replica of 现状A(1).docx exercising all 5 E2E checks."""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Default Extension="png" ContentType="image/png"/>
  <Default Extension="jpeg" ContentType="image/jpeg"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""
    root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""
    doc_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/arch.png"/>
  <Relationship Id="rIdImg2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/flow.jpeg"/>
</Relationships>
"""
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:pPr><w:outlineLvl w:val="0"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading2">
    <w:name w:val="heading 2"/>
    <w:pPr><w:outlineLvl w:val="1"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading3">
    <w:name w:val="heading 3"/>
    <w:pPr><w:outlineLvl w:val="2"/></w:pPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="TOC1">
    <w:name w:val="toc 1"/>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Caption">
    <w:name w:val="caption"/>
  </w:style>
</w:styles>
"""
    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}"
            xmlns:r="{R_NS}"
            xmlns:a="{A_NS}"
            xmlns:wp="{WP_NS}"
            xmlns:pic="{PIC_NS}"
            xmlns:v="{V_NS}"
            xmlns:o="{O_NS}">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="TOC1"/></w:pPr>
      <w:r><w:t>15 附表</w:t></w:r>
      <w:r><w:tab/></w:r>
      <w:fldSimple w:instr=" PAGEREF _Toc15 \\h "><w:r><w:t>90</w:t></w:r></w:fldSimple>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第1章 工艺与设备概述</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading3"/></w:pPr>
      <w:r><w:t>（2）电极涂敷及喷砂</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>电极屠夫工艺目的是将中子灵敏物质均匀涂敷在探测器电极上，完善涂敷工艺流程。</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第2章 区域与系统概况</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading2"/></w:pPr>
      <w:r><w:t>2.1 基本情况</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading2"/></w:pPr>
      <w:r><w:t>2.2 系统架构与工艺流程</w:t></w:r>
    </w:p>
    <w:p>
      <w:r>
        <w:drawing>
          <wp:inline distT="0" distB="0" distL="0" distR="0">
            <wp:extent cx="2540000" cy="1270000"/>
            <a:graphic>
              <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
                <pic:pic>
                  <pic:blipFill>
                    <a:blip r:embed="rIdImg1"/>
                  </pic:blipFill>
                </pic:pic>
              </a:graphicData>
            </a:graphic>
          </wp:inline>
        </w:drawing>
      </w:r>
    </w:p>
    <w:p>
      <w:pPr><w:jc w:val="center"/></w:pPr>
      <w:r><w:t xml:space="preserve">图2.2-1  系统总体架构图</w:t></w:r>
    </w:p>
    <w:p>
      <w:r>
        <w:pict>
          <v:shape id="_x0000_i1025" style="width:240pt;height:120pt">
            <v:imagedata r:id="rIdImg2"/>
          </v:shape>
        </w:pict>
      </w:r>
    </w:p>
    <w:p>
      <w:pPr><w:jc w:val="center"/></w:pPr>
      <w:r><w:t xml:space="preserve">图 2.2-2  工艺流程图</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第3章 探测器结构设计</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading2"/></w:pPr>
      <w:r><w:t>3.1 探测器组件</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Caption"/></w:pPr>
      <w:r><w:t xml:space="preserve">图 3.1-1  探测器结构示意图</w:t></w:r>
    </w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第4章 环境现状监测</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第5章 工艺安全分析</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第6章 污染防治措施</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第7章 辐射防护评价</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第8章 应急响应方案</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>第9章 质量保证体系</w:t></w:r></w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>第10章 主要技术参数</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading2"/></w:pPr>
      <w:r><w:t>10.1 参数汇总</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Caption"/></w:pPr>
      <w:r><w:t xml:space="preserve">表 10.1-1  主要技术参数汇总</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>系统整体布置如图2.2-1所示，核心工艺流程如图2.2-2所示，探测器结构参见图 3.1-1，关键指标详见表 10.1-1。</w:t></w:r>
    </w:p>
  </w:body>
</w:document>
"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("word/media/arch.png", SAMPLE_PNG_BYTES)
        zf.writestr("word/media/flow.jpeg", SAMPLE_JPEG_BYTES)
    return path


def _make_mock_soffice(tmp_path: Path) -> Path:
    script = tmp_path / "mock_soffice.py"
    script.write_text(
        f"""#!{sys.executable}
import sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("LibreOffice 24.8.4.2 480(Build:2)")
    sys.exit(0)
if "--convert-to" in args:
    out_fmt = args[args.index("--convert-to") + 1]
    out_dir = Path(args[args.index("--outdir") + 1])
    src_path = Path(args[-1])
    if out_fmt == "pdf":
        (out_dir / f"{{src_path.stem}}.pdf").write_bytes(
            b"%PDF-1.4\\n%SYNTHETIC-XIANZHUANG-PDF\\n1 0 obj<<>>endobj\\ntrailer<<>>\\n%%EOF\\n"
        )
        sys.exit(0)
sys.exit(1)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def _poll_review_until_done(
    client: TestClient,
    session_id: str,
    job_id: str,
    timeout_sec: float = 10.0,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    deadline = time.monotonic() + timeout_sec
    cursor = 0
    events: list[dict[str, Any]] = []
    last_data: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(
            f"/api/v1/sessions/{session_id}/review/status",
            params={"job_id": job_id, "after": cursor},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("x-wordcheck-api") == "1"
        data = resp.json()
        last_data = data
        events.extend(data["events"])
        cursor = int(data["next_cursor"])
        if data["done"]:
            return last_data, events
        time.sleep(0.02)
    raise AssertionError(f"Review polling timed out; last={last_data}")


def test_e2e_synthetic_xianzhuang_docx_all_five_verification_bullets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docx_path = _build_synthetic_xianzhuang_docx(tmp_path / "现状A(1).docx")
    docx_bytes = docx_path.read_bytes()

    # Bullet 5 (part A): LibreOffice absent -> health reports libreoffice_available=False & /preview.pdf returns 503
    monkeypatch.setattr("app.documents.libreoffice_converter.shutil.which", lambda _name: None)
    monkeypatch.setattr(
        "app.documents.libreoffice_converter._MACOS_SOFFICE_PATHS",
        (),
    )
    monkeypatch.setattr(
        "app.documents.libreoffice_converter._WINDOWS_SOFFICE_PATHS",
        (),
    )

    data_dir_no_lo = tmp_path / "data_no_lo"
    app_no_lo = create_app(
        RuntimeConfig(
            data_dir=data_dir_no_lo,
            offline_only=True,
            enable_libreoffice_preview=True,
            libreoffice_bin=None,
        )
    )

    with TestClient(app_no_lo) as client:
        # Verify fresh empty DB (zero historical terms/confusions/collocations)
        with app_no_lo.state.db.connect() as conn:
            for table in ("lexicon_terms", "confusion_rules", "term_collocations"):
                cnt = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                assert cnt == 0, f"Expected empty {table} table, found {cnt}"

        health_no_lo = client.get("/api/v1/health")
        assert health_no_lo.status_code == 200
        assert health_no_lo.headers.get("x-wordcheck-api") == "1"
        assert health_no_lo.json()["libreoffice_available"] is False

        # Bullet 1: Upload synthetic 现状A(1).docx and run pure offline review via JSON polling
        upload_resp = client.post(
            "/api/v1/sessions/upload",
            files={"file": ("现状A(1).docx", docx_bytes, DOCX_MIME)},
        )
        assert upload_resp.status_code == 200, upload_resp.text
        assert upload_resp.headers.get("x-wordcheck-api") == "1"
        session_id = str(upload_resp.json()["id"])

        with app_no_lo.state.db.connect() as conn:
            source_path = Path(
                conn.execute("SELECT source_path FROM review_sessions WHERE id = ?", (session_id,)).fetchone()[0]
            )
        original_sha256 = _sha256_file(source_path)

        start_resp = client.post(
            f"/api/v1/sessions/{session_id}/review/start",
            json={"profile_id": "default", "mode": "offline"},
        )
        assert start_resp.status_code == 200, start_resp.text
        assert start_resp.headers.get("x-wordcheck-api") == "1"
        job_id = str(start_resp.json()["job_id"])

        final_status, polled_events = _poll_review_until_done(client, session_id, job_id)
        assert final_status["done"] is True
        assert final_status["status"] == "reviewed"
        assert any(ev.get("type") == "done" for ev in polled_events)

        detail_resp = client.get(f"/api/v1/sessions/{session_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.headers.get("x-wordcheck-api") == "1"
        detail = detail_resp.json()
        issues: list[dict[str, Any]] = detail["issues"]
        blocks: list[dict[str, Any]] = detail["blocks"]

        # Bullet 2: ZERO hard_rule false positives on 图2.2-1, 图 3.1-1, 表 10.1-1, 15 附表\t90, 图2.2-2
        hard_rule_issues = [item for item in issues if item["source"] == "hard_rule"]
        assert hard_rule_issues == [], f"Unexpected hard_rule false positives: {hard_rule_issues}"

        # Bullet 3: Pure offline + empty DB detects 屠夫 -> 涂敷 (or 电极屠夫 -> 电极涂敷)
        homophone_hits = [
            item
            for item in issues
            if "屠夫" in item["original_text"] and "涂敷" in item["suggested_text"]
        ]
        assert len(homophone_hits) >= 1, f"Expected 屠夫->涂敷 issue, got issues={issues}"

        # Bullet 4: preview.docx normalizes VML to DrawingML, original source_path byte-identical,
        # /media/* serves images, and session.blocks exposes source_meta.images for simplified view
        preview_docx_resp = client.get(f"/api/v1/sessions/{session_id}/preview.docx")
        assert preview_docx_resp.status_code == 200, preview_docx_resp.text
        assert preview_docx_resp.headers.get("x-wordcheck-api") == "1"

        with zipfile.ZipFile(io.BytesIO(preview_docx_resp.content), "r") as zf:
            doc_root = etree.fromstring(zf.read("word/document.xml"), parser=_make_xml_parser())
            blips = doc_root.findall(f".//{{{W_NS}}}drawing//{{{A_NS}}}blip")
            vml_imagedata = doc_root.findall(f".//{{{V_NS}}}imagedata")
            assert len(blips) == 2, f"Expected 2 DrawingML <a:blip> images (orig + normalized VML), got {len(blips)}"
            assert vml_imagedata == [], "Legacy VML <v:imagedata> should be normalized in preview.docx"

        # Original uploaded DOCX must remain byte-for-byte untouched
        assert _sha256_file(source_path) == original_sha256

        # Media endpoints return original PNG and JPEG bytes
        png_resp = client.get(f"/api/v1/sessions/{session_id}/media/arch.png")
        assert png_resp.status_code == 200
        assert png_resp.content == SAMPLE_PNG_BYTES

        jpeg_resp = client.get(f"/api/v1/sessions/{session_id}/media/flow.jpeg")
        assert jpeg_resp.status_code == 200
        assert jpeg_resp.content == SAMPLE_JPEG_BYTES

        # Simplified view relies on block.source_meta.images
        image_metas = [
            img
            for blk in blocks
            for img in (blk.get("source_meta") or {}).get("images", [])
        ]
        media_names = {img["media_name"] for img in image_metas}
        assert {"arch.png", "flow.jpeg"}.issubset(media_names)
        assert all(img["renderable"] is True for img in image_metas if img["media_name"] in {"arch.png", "flow.jpeg"})

        # Bullet 5 (part A cont.): /preview.pdf returns HTTP 503 when LibreOffice is unavailable
        pdf_503 = client.get(f"/api/v1/sessions/{session_id}/preview.pdf")
        assert pdf_503.status_code == 503
        assert pdf_503.headers.get("x-wordcheck-api") == "1"

    # Bullet 5 (part B): Simulated LibreOffice binary configured -> libreoffice_available=True & /preview.pdf returns %PDF-
    fake_soffice = _make_mock_soffice(tmp_path)
    app_with_lo = create_app(
        RuntimeConfig(
            data_dir=tmp_path / "data_with_lo",
            offline_only=True,
            enable_libreoffice_preview=True,
            libreoffice_bin=str(fake_soffice),
        )
    )
    with TestClient(app_with_lo) as client_lo:
        health_lo = client_lo.get("/api/v1/health")
        assert health_lo.status_code == 200
        health_json = health_lo.json()
        assert health_json["libreoffice_available"] is True
        assert "24.8.4.2" in (health_json["libreoffice_version"] or "")

        up_lo = client_lo.post(
            "/api/v1/sessions/upload",
            files={"file": ("现状A(1).docx", docx_bytes, DOCX_MIME)},
        )
        assert up_lo.status_code == 200
        sid_lo = str(up_lo.json()["id"])

        pdf_ok = client_lo.get(f"/api/v1/sessions/{sid_lo}/preview.pdf")
        assert pdf_ok.status_code == 200, pdf_ok.text
        assert pdf_ok.headers.get("x-wordcheck-api") == "1"
        assert pdf_ok.headers.get("content-type", "").startswith("application/pdf")
        assert pdf_ok.content.startswith(b"%PDF-")
