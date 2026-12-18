from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from app import __version__
from app.config import RuntimeConfig
from app.main import create_app


def _env_bool(name: str, default: bool, parser: argparse.ArgumentParser) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().lower()
    if cleaned in {"1", "true", "yes", "y", "on"}:
        return True
    if cleaned in {"0", "false", "no", "n", "off"}:
        return False
    parser.error(
        f"Environment variable {name} must be a boolean "
        f"(1/true/yes/on or 0/false/no/off), got {raw!r}"
    )
    raise AssertionError("unreachable")


def _env_int(name: str, default: int, parser: argparse.ArgumentParser) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        parser.error(f"Environment variable {name} must be an integer, got {raw!r}")
        raise AssertionError("unreachable")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report-workbench",
        description="Tech Report Workbench — local-first technical report proofreading server",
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
        help="Bind TCP port (default: 8000, env: WORKBENCH_PORT)",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("WORKBENCH_DATA_DIR", "./data"),
        help="Local data directory for SQLite DB, uploads, and exports (default: ./data, env: WORKBENCH_DATA_DIR)",
    )
    parser.add_argument(
        "--offline-only",
        action="store_true",
        default=_env_bool("WORKBENCH_OFFLINE_ONLY", False, parser),
        help="Hard-lock service to pure offline mode; reject all LLM calls and tests (env: WORKBENCH_OFFLINE_ONLY)",
    )
    parser.add_argument(
        "--lan-llm-only",
        action="store_true",
        default=_env_bool("WORKBENCH_LAN_LLM_ONLY", False, parser),
        help="Restrict LLM endpoints strictly to loopback/RFC1918 LAN addresses (env: WORKBENCH_LAN_LLM_ONLY)",
    )
    parser.add_argument(
        "--max-upload-mb",
        type=int,
        default=_env_int("WORKBENCH_MAX_UPLOAD_MB", 20, parser),
        help="Maximum allowed upload file size in MiB (default: 20, env: WORKBENCH_MAX_UPLOAD_MB)",
    )
    parser.add_argument(
        "--static-dir",
        default=os.environ.get("WORKBENCH_STATIC_DIR") or None,
        help="Optional static SPA directory (defaults to frontend/dist when present)",
    )
    parser.add_argument(
        "--no-libreoffice-preview",
        dest="enable_libreoffice_preview",
        action="store_false",
        default=_env_bool("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW", True, parser),
        help=(
            "Disable optional LibreOffice 1:1 PDF preview probing and conversion "
            "(env: WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW)"
        ),
    )
    parser.add_argument(
        "--libreoffice-bin",
        default=os.environ.get("WORKBENCH_LIBREOFFICE_BIN") or None,
        help="Optional explicit path to LibreOffice soffice executable (env: WORKBENCH_LIBREOFFICE_BIN)",
    )
    parser.add_argument(
        "--libreoffice-timeout",
        type=int,
        default=_env_int("WORKBENCH_LIBREOFFICE_TIMEOUT", 60, parser),
        help="Timeout in seconds for LibreOffice 1:1 PDF conversion (default: 60, env: WORKBENCH_LIBREOFFICE_TIMEOUT)",
    )
    parser.add_argument(
        "--disable-csc",
        dest="csc_enabled",
        action="store_false",
        default=_env_bool("WORKBENCH_CSC_ENABLED", True, parser),
        help=(
            "Disable optional local offline ONNX MacBERT4CSC homophone checker "
            "(env: WORKBENCH_CSC_ENABLED)"
        ),
    )
    parser.add_argument(
        "--csc-model-dir",
        default=os.environ.get("WORKBENCH_CSC_MODEL_DIR") or None,
        help=(
            "Optional local directory containing MacBERT4CSC ONNX weights and tokenizer "
            "(default: <data-dir>/models/macbert4csc, env: WORKBENCH_CSC_MODEL_DIR)"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def parse_cli_args(argv: Sequence[str] | None = None) -> tuple[RuntimeConfig, str, int]:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.max_upload_mb <= 0:
        parser.error("--max-upload-mb must be a positive integer")
    if not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535")
    if args.libreoffice_timeout <= 0:
        parser.error("--libreoffice-timeout must be a positive integer")

    csc_model_dir_raw = args.csc_model_dir.strip() if isinstance(args.csc_model_dir, str) else None
    cfg = RuntimeConfig(
        data_dir=Path(args.data_dir),
        offline_only=bool(args.offline_only),
        lan_llm_only=bool(args.lan_llm_only),
        max_upload_bytes=int(args.max_upload_mb) * 1024 * 1024,
        static_dir=Path(args.static_dir) if args.static_dir else None,
        enable_libreoffice_preview=bool(args.enable_libreoffice_preview),
        libreoffice_bin=args.libreoffice_bin,
        libreoffice_timeout_sec=int(args.libreoffice_timeout),
        csc_enabled=bool(args.csc_enabled),
        csc_model_dir=Path(csc_model_dir_raw) if csc_model_dir_raw else None,
    )
    return cfg, str(args.host), int(args.port)


def main(argv: Sequence[str] | None = None) -> None:
    cfg, host, port = parse_cli_args(argv)
    app = create_app(cfg)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
