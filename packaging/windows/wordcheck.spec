# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for WordCheck Windows Desktop (standard & full-csc editions)."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
REPO_ROOT = SPEC_DIR.parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
ASSETS_DIR = SPEC_DIR / "assets"

EDITION = os.environ.get("WORDCHECK_EDITION", "standard").strip().lower()
if EDITION not in {"standard", "full-csc"}:
    raise SystemExit(f"Unsupported WORDCHECK_EDITION={EDITION!r}; expected 'standard' or 'full-csc'")


def _read_app_version() -> str:
    init_py = (BACKEND_DIR / "app" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', init_py, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Unable to parse __version__ from {BACKEND_DIR / 'app' / '__init__.py'}")
    return match.group(1)


APP_VERSION = os.environ.get("WORDCHECK_APP_VERSION", "").strip() or _read_app_version()


def _parse_version_tuple(version_str: str) -> tuple[int, int, int, int]:
    nums = [int(part) for part in re.findall(r"\d+", version_str)[:4]]
    while len(nums) < 4:
        nums.append(0)
    return (nums[0], nums[1], nums[2], nums[3])


FRONTEND_DIST = Path(
    os.environ.get("WORDCHECK_FRONTEND_DIST", str(REPO_ROOT / "frontend" / "dist"))
).resolve()
if not (FRONTEND_DIST / "index.html").is_file():
    raise SystemExit(
        f"Frontend dist missing index.html: {FRONTEND_DIST}. Build frontend first."
    )

STAGE_DIR = Path(
    os.environ.get("WORDCHECK_STAGE_DIR", str(SPEC_DIR / "stage" / EDITION))
).resolve()
STAGE_DIR.mkdir(parents=True, exist_ok=True)

EDITION_JSON = STAGE_DIR / "edition.json"
EDITION_JSON.write_text(
    json.dumps(
        {
            "edition": EDITION,
            "version": APP_VERSION,
            "bundles_csc": EDITION == "full-csc",
        },
        ensure_ascii=False,
        indent=2,
    )
    + "\n",
    encoding="utf-8",
)

datas: list[tuple[str, str]] = [
    (str(BACKEND_DIR / "app" / "db" / "schema.sql"), "app/db"),
    (str(FRONTEND_DIST), "frontend_dist"),
    (str(ASSETS_DIR / "wordcheck.ico"), "assets"),
    (str(ASSETS_DIR / "wordcheck.png"), "assets"),
    (str(EDITION_JSON), "."),
]
binaries: list[tuple[str, str]] = []
hiddenimports: list[str] = [
    "app",
    "app.desktop",
    "app.main",
    "app.config",
    "app.api.router",
    "app.api.sessions",
    "app.api.corpus",
    "app.api.profiles",
    "app.api.settings",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.wsproto_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "anyio._backends._asyncio",
    "multipart",
    "python_multipart",
    "ahocorasick",
    "lxml._elementpath",
    "lxml.etree",
    "_cffi_backend",
    "cryptography.fernet",
    "pystray._win32",
    "PIL.Image",
    "PIL.ImageDraw",
    "PIL.IcoImagePlugin",
    "PIL.PngImagePlugin",
]

# Package data required at runtime
for pkg in ("docx", "jieba", "pypinyin", "certifi"):
    datas += collect_data_files(pkg)

hiddenimports += collect_submodules("pypinyin")

# PyMuPDF native libraries and modules
for pkg in ("pymupdf",):
    pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_bins
    hiddenimports += pkg_hidden

excludes: list[str] = [
    "pkg_resources",
    "pytest",
    "_pytest",
    "tkinter",
    "_tkinter",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "IPython",
    "jupyter",
    "notebook",
    "matplotlib",
    "scipy",
    "torch",
    "transformers",
    "optimum",
    "modelscope",
]

if EDITION == "full-csc":
    for pkg in ("onnxruntime", "tokenizers"):
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
        datas += pkg_datas
        binaries += pkg_bins
        hiddenimports += pkg_hidden
    hiddenimports += ["numpy"]
else:
    excludes += [
        "onnxruntime",
        "tokenizers",
        "numpy",
    ]

version_info = None
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

    ver_tuple = _parse_version_tuple(APP_VERSION)
    edition_label = (
        "完整离线版 (含CSC模型)" if EDITION == "full-csc" else "标准离线版"
    )
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=ver_tuple,
            prodvers=ver_tuple,
            mask=0x3F,
            flags=0x0,
            OS=0x40004,
            fileType=0x1,
            subtype=0x0,
            date=(0, 0),
        ),
        kids=[
            StringFileInfo(
                [
                    StringTable(
                        "080404B0",
                        [
                            StringStruct("CompanyName", "WordCheck"),
                            StringStruct(
                                "FileDescription",
                                f"WordCheck 技术报告检验工作台 ({edition_label})",
                            ),
                            StringStruct("FileVersion", APP_VERSION),
                            StringStruct("InternalName", "WordCheck"),
                            StringStruct("LegalCopyright", "MIT License"),
                            StringStruct("OriginalFilename", "WordCheck.exe"),
                            StringStruct(
                                "ProductName",
                                f"WordCheck 技术报告检验工作台 ({edition_label})",
                            ),
                            StringStruct("ProductVersion", APP_VERSION),
                        ],
                    )
                ]
            ),
            VarFileInfo([VarStruct("Translation", [2052, 1200])]),
        ],
    )

a = Analysis(
    [str(SPEC_DIR / "launcher_entry.py")],
    pathex=[str(BACKEND_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="WordCheck",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=True,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ASSETS_DIR / "wordcheck.ico"),
    version=version_info,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=f"WordCheck-{EDITION}",
)
