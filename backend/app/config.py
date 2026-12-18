from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

DEFAULT_MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _validate_path_segment(value: str, field_name: str, *, allow_edge_spaces: bool = False) -> None:
    if not isinstance(value, str) or not value or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    if not allow_edge_spaces and value != value.strip():
        raise ValueError(f"{field_name} must not have leading or trailing whitespace")
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain null bytes")
    if "/" in value or "\\" in value:
        raise ValueError(f"{field_name} must not contain path separators")
    if value.strip() in {".", ".."}:
        raise ValueError(f"{field_name} must not be a dot directory name")
    if Path(value).is_absolute() or PureWindowsPath(value).is_absolute() or PureWindowsPath(value).drive:
        raise ValueError(f"{field_name} must be a relative filename without drive prefix")
    if Path(value).name != value:
        raise ValueError(f"{field_name} must be a single path segment")


@dataclass
class RuntimeConfig:
    data_dir: Path
    offline_only: bool = False
    lan_llm_only: bool = False
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    static_dir: Path | None = None
    enable_libreoffice_preview: bool = True
    libreoffice_bin: str | None = None
    libreoffice_timeout_sec: int = 60
    csc_enabled: bool = True
    csc_model_dir: Path | None = None
    csc_min_prob: float = 0.85
    csc_min_margin: float = 0.50

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        if self.static_dir is not None:
            self.static_dir = Path(self.static_dir)
        if self.max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be a positive integer")
        self.enable_libreoffice_preview = bool(self.enable_libreoffice_preview)
        if self.libreoffice_bin is not None:
            cleaned_bin = str(self.libreoffice_bin).strip()
            self.libreoffice_bin = cleaned_bin or None
        if isinstance(self.libreoffice_timeout_sec, bool) or int(self.libreoffice_timeout_sec) <= 0:
            raise ValueError("libreoffice_timeout_sec must be a positive integer")
        self.libreoffice_timeout_sec = int(self.libreoffice_timeout_sec)

        self.csc_enabled = bool(self.csc_enabled)
        if self.csc_model_dir is not None:
            cleaned_dir = str(self.csc_model_dir).strip()
            self.csc_model_dir = Path(cleaned_dir) if cleaned_dir else None

        if isinstance(self.csc_min_prob, bool):
            raise ValueError("csc_min_prob must be a finite float in (0.0, 1.0]")
        min_prob = float(self.csc_min_prob)
        if not math.isfinite(min_prob) or not (0.0 < min_prob <= 1.0):
            raise ValueError("csc_min_prob must be a finite float in (0.0, 1.0]")
        self.csc_min_prob = min_prob

        if isinstance(self.csc_min_margin, bool):
            raise ValueError("csc_min_margin must be a finite float in [0.0, 1.0]")
        min_margin = float(self.csc_min_margin)
        if not math.isfinite(min_margin) or not (0.0 <= min_margin <= 1.0):
            raise ValueError("csc_min_margin must be a finite float in [0.0, 1.0]")
        self.csc_min_margin = min_margin

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "workbench.db"

    @property
    def secret_key_path(self) -> Path:
        return self.data_dir / "secret.key"

    @property
    def default_csc_model_dir(self) -> Path:
        return self.data_dir / "models" / "macbert4csc"

    @property
    def resolved_csc_model_dir(self) -> Path:
        return self.csc_model_dir if self.csc_model_dir is not None else self.default_csc_model_dir

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

    def safe_upload_path(self, session_id: str, filename: str) -> Path:
        _validate_path_segment(session_id, "session_id", allow_edge_spaces=False)
        _validate_path_segment(filename, "filename", allow_edge_spaces=True)

        uploads_dir = self.uploads_dir
        uploads_root = uploads_dir.resolve()
        session_dir_resolved = (uploads_root / session_id).resolve()
        if not session_dir_resolved.is_relative_to(uploads_root) or session_dir_resolved == uploads_root:
            raise ValueError("Upload session directory escapes uploads root")

        candidate_resolved = (session_dir_resolved / filename).resolve()
        if (
            not candidate_resolved.is_relative_to(uploads_root)
            or candidate_resolved == uploads_root
            or candidate_resolved == session_dir_resolved
        ):
            raise ValueError("Upload file path escapes uploads root")

        return uploads_dir / candidate_resolved.relative_to(uploads_root)
