#!/usr/bin/env python3
"""Prepare and verify local offline ONNX weights for MacBERT4CSC (Layer 1.5).

Uses only the Python standard library at import and CLI time so it can be run
before installing optional dependencies or inside air-gapped LAN environments.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any

DEFAULT_OUT_DIR = "./data/models/macbert4csc"
DEFAULT_MODEL_ID = "shibing624/macbert4csc-base-chinese"
DEFAULT_MIRROR = "hf-mirror"

MIRROR_ENDPOINTS: dict[str, str] = {
    "hf": "https://huggingface.co",
    "hf-mirror": "https://hf-mirror.com",
    "modelscope": "https://www.modelscope.cn",
}

REQUIRED_MODEL_FILE = "model.onnx"
TOKENIZER_CANDIDATE_FILES: tuple[str, ...] = ("tokenizer.json", "vocab.txt")
OPTIONAL_ARTIFACT_FILES: tuple[str, ...] = (
    "config.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "model_config.json",
)
RUNTIME_CSC_PACKAGES: tuple[str, ...] = ("onnxruntime", "tokenizers", "numpy")
EXPORT_REQUIRED_PACKAGES: tuple[str, ...] = (
    "onnxruntime",
    "tokenizers",
    "numpy",
    "transformers",
    "optimum",
    "torch",
)

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


class ModelPreparationError(RuntimeError):
    """Raised when local/online CSC model preparation or verification fails."""


@dataclass(frozen=True)
class OnlineExportPlan:
    model_id: str
    mirror: str
    mirror_url: str
    out_dir: Path
    quantize_int8: bool
    env_overrides: dict[str, str]
    steps: list[str]
    commands: list[list[str]]


def _validate_safe_filename(name: str, *, context: str = "filename") -> str:
    if not isinstance(name, str) or not name or name != name.strip():
        raise ModelPreparationError(f"非法文件名（{context}）：{name!r}")
    if "\x00" in name or "/" in name or "\\" in name:
        raise ModelPreparationError(f"安全拦截：文件名不允许包含路径分隔符或空字节（{context}）：{name!r}")
    if name in {".", ".."}:
        raise ModelPreparationError(f"安全拦截：非法相对路径名（{context}）：{name!r}")
    if Path(name).is_absolute() or PureWindowsPath(name).is_absolute() or PureWindowsPath(name).drive:
        raise ModelPreparationError(f"安全拦截：不允许绝对路径或盘符前缀（{context}）：{name!r}")
    if Path(name).name != name:
        raise ModelPreparationError(f"安全拦截：必须为单层文件名（{context}）：{name!r}")
    return name


def _ensure_within_dir(base_dir: Path, filename: str, *, context: str = "模型文件") -> Path:
    safe_name = _validate_safe_filename(filename, context=context)
    base_resolved = base_dir.resolve()
    candidate = base_dir / safe_name
    if candidate.is_symlink():
        resolved = candidate.resolve()
        if not resolved.is_relative_to(base_resolved):
            raise ModelPreparationError(
                f"安全拦截：检测到越界软链接 {safe_name!r} -> {resolved}（超出目录 {base_resolved}）"
            )
    else:
        resolved = candidate.resolve()
        if not resolved.is_relative_to(base_resolved):
            raise ModelPreparationError(
                f"安全拦截：路径越界 {safe_name!r} -> {resolved}（超出目录 {base_resolved}）"
            )
    return resolved


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in _HEX_DIGITS for ch in value)


def _parse_sha256sums(sums_path: Path) -> dict[str, str]:
    expected: dict[str, str] = {}
    for line_no, raw_line in enumerate(sums_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise ModelPreparationError(
                f"sha256sums.txt 第 {line_no} 行格式无效：{raw_line!r}"
            )
        digest_str, raw_name = parts[0].strip(), parts[1].strip()
        if raw_name.startswith("*"):
            raw_name = raw_name[1:]
        if not _is_valid_sha256(digest_str):
            raise ModelPreparationError(
                f"sha256sums.txt 第 {line_no} 行 SHA-256 摘要格式无效：{digest_str!r}"
            )
        safe_name = _validate_safe_filename(raw_name, context=f"sha256sums.txt:{line_no}")
        expected[safe_name] = digest_str.lower()
    return expected


def _parse_manifest_checksums(manifest_path: Path) -> dict[str, tuple[str, int | None]]:
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelPreparationError(f"无法解析 manifest.json：{exc}") from exc

    if not isinstance(payload, dict):
        raise ModelPreparationError("manifest.json 顶层必须为 JSON 对象")

    files_node = payload.get("files")
    if files_node is None:
        return {}

    expected: dict[str, tuple[str, int | None]] = {}
    if isinstance(files_node, dict):
        for raw_name, meta in files_node.items():
            safe_name = _validate_safe_filename(str(raw_name), context="manifest.json")
            if isinstance(meta, str):
                digest_str = meta
                size_val = None
            elif isinstance(meta, dict):
                digest_str = meta.get("sha256")
                raw_size = meta.get("size")
                size_val = int(raw_size) if isinstance(raw_size, int) and not isinstance(raw_size, bool) else None
            else:
                raise ModelPreparationError(f"manifest.json 中文件条目无效：{safe_name!r}")
            if not _is_valid_sha256(digest_str):
                raise ModelPreparationError(f"manifest.json 中 {safe_name!r} 的 SHA-256 格式无效：{digest_str!r}")
            expected[safe_name] = (digest_str.lower(), size_val)
    elif isinstance(files_node, list):
        for entry in files_node:
            if not isinstance(entry, dict) or "name" not in entry:
                raise ModelPreparationError("manifest.json files 列表条目缺少 name 字段")
            safe_name = _validate_safe_filename(str(entry["name"]), context="manifest.json")
            digest_str = entry.get("sha256")
            raw_size = entry.get("size")
            size_val = int(raw_size) if isinstance(raw_size, int) and not isinstance(raw_size, bool) else None
            if not _is_valid_sha256(digest_str):
                raise ModelPreparationError(f"manifest.json 中 {safe_name!r} 的 SHA-256 格式无效：{digest_str!r}")
            expected[safe_name] = (digest_str.lower(), size_val)
    else:
        raise ModelPreparationError("manifest.json 的 files 字段必须为对象或列表")
    return expected


def _verify_declared_checksums(model_dir: Path) -> None:
    sums_candidate = model_dir / "sha256sums.txt"
    if sums_candidate.exists() or sums_candidate.is_symlink():
        sums_path = _ensure_within_dir(model_dir, "sha256sums.txt", context="sha256sums.txt")
        if not sums_path.is_file():
            raise ModelPreparationError("sha256sums.txt 必须为普通文件")
        for filename, expected_sha in _parse_sha256sums(sums_path).items():
            target = _ensure_within_dir(model_dir, filename, context="sha256sums.txt")
            if not target.is_file():
                raise ModelPreparationError(f"SHA-256 校验失败：缺少清单声明文件 {filename!r}")
            actual_sha = _sha256_file(target)
            if actual_sha != expected_sha:
                raise ModelPreparationError(
                    f"SHA-256 校验失败：{filename!r} 预期 {expected_sha}，实际 {actual_sha}"
                )

    manifest_candidate = model_dir / "manifest.json"
    if manifest_candidate.exists() or manifest_candidate.is_symlink():
        manifest_path = _ensure_within_dir(model_dir, "manifest.json", context="manifest.json")
        if not manifest_path.is_file():
            raise ModelPreparationError("manifest.json 必须为普通文件")
        for filename, (expected_sha, expected_size) in _parse_manifest_checksums(manifest_path).items():
            target = _ensure_within_dir(model_dir, filename, context="manifest.json")
            if not target.is_file():
                raise ModelPreparationError(f"manifest.json 校验失败：缺少文件 {filename!r}")
            actual_size = target.stat().st_size
            if expected_size is not None and actual_size != expected_size:
                raise ModelPreparationError(
                    f"文件大小校验失败：{filename!r} 预期 {expected_size} 字节，实际 {actual_size} 字节"
                )
            actual_sha = _sha256_file(target)
            if actual_sha != expected_sha:
                raise ModelPreparationError(
                    f"SHA-256 校验失败：{filename!r} 预期 {expected_sha}，实际 {actual_sha}"
                )


def verify_model_dir(
    model_dir: Path,
    *,
    check_checksums: bool = True,
) -> dict[str, dict[str, Any]]:
    """Verify that `model_dir` satisfies CscChecker requirements and checksums."""
    if not model_dir.exists() or not model_dir.is_dir():
        raise ModelPreparationError(f"模型目录不存在或不是目录：{model_dir}")

    # 1. Verify required model.onnx
    onnx_candidate = model_dir / REQUIRED_MODEL_FILE
    if not (onnx_candidate.exists() or onnx_candidate.is_symlink()):
        raise ModelPreparationError(
            f"模型目录 {model_dir} 缺少必需文件 {REQUIRED_MODEL_FILE!r}。"
            "请确认已导出或拷贝 ONNX 模型权重（model.onnx）。"
        )
    onnx_path = _ensure_within_dir(model_dir, REQUIRED_MODEL_FILE)
    if not onnx_path.is_file() or onnx_path.stat().st_size <= 0:
        raise ModelPreparationError(f"模型文件 {REQUIRED_MODEL_FILE!r} 无效或为空文件（0 字节）。")

    # 2. Verify at least one tokenizer artifact (tokenizer.json or vocab.txt)
    found_tokenizers: list[tuple[str, Path]] = []
    for tok_name in TOKENIZER_CANDIDATE_FILES:
        tok_candidate = model_dir / tok_name
        if tok_candidate.exists() or tok_candidate.is_symlink():
            tok_path = _ensure_within_dir(model_dir, tok_name)
            if not tok_path.is_file() or tok_path.stat().st_size <= 0:
                raise ModelPreparationError(f"分词器文件 {tok_name!r} 无效或为空文件（0 字节）。")
            found_tokenizers.append((tok_name, tok_path))

    if not found_tokenizers:
        raise ModelPreparationError(
            f"模型目录 {model_dir} 缺少分词器文件：至少需要 'tokenizer.json' 或 'vocab.txt' 之一。"
        )

    # 3. Verify optional metadata files if present
    found_optional: list[tuple[str, Path]] = []
    for opt_name in OPTIONAL_ARTIFACT_FILES:
        opt_candidate = model_dir / opt_name
        if opt_candidate.exists() or opt_candidate.is_symlink():
            opt_path = _ensure_within_dir(model_dir, opt_name)
            if not opt_path.is_file() or opt_path.stat().st_size <= 0:
                raise ModelPreparationError(f"模型配置文件 {opt_name!r} 无效或为空文件。")
            found_optional.append((opt_name, opt_path))

    # 4. Verify declared checksums (sha256sums.txt / manifest.json)
    if check_checksums:
        _verify_declared_checksums(model_dir)

    # 5. Build deterministic file inventory with SHA-256 digests
    inventory: dict[str, dict[str, Any]] = {}
    all_entries: list[tuple[str, Path]] = [(REQUIRED_MODEL_FILE, onnx_path), *found_tokenizers, *found_optional]
    for name, path in all_entries:
        inventory[name] = {
            "size": path.stat().st_size,
            "sha256": _sha256_file(path),
        }
    return inventory


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_fh, src.open("rb") as in_fh:
            shutil.copyfileobj(in_fh, out_fh, length=1024 * 1024)
        os.replace(tmp_path, dst)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _write_manifest(
    out_dir: Path,
    *,
    model_id: str,
    source: str,
    quantized_int8: bool,
    inventory: dict[str, dict[str, Any]],
) -> Path:
    manifest_payload = {
        "schema_version": 1,
        "model_id": model_id,
        "source": source,
        "quantized_int8": quantized_int8,
        "created_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": inventory,
    }
    manifest_bytes = (json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    manifest_path = out_dir / "manifest.json"
    fd, tmp_name = tempfile.mkstemp(prefix=".manifest.json.", suffix=".tmp", dir=str(out_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(manifest_bytes)
        os.replace(tmp_path, manifest_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return manifest_path


def _missing_packages(names: Sequence[str]) -> list[str]:
    return [pkg for pkg in names if importlib.util.find_spec(pkg) is None]


_MANAGED_CLEANUP_FILES: tuple[str, ...] = (
    "sha256sums.txt",
    *TOKENIZER_CANDIDATE_FILES,
    *OPTIONAL_ARTIFACT_FILES,
)


def _cleanup_stale_managed_files(out_dir: Path, keep_files: set[str]) -> list[str]:
    """Remove stale managed artifacts/checksum files in `out_dir` not in the new bundle."""
    removed: list[str] = []
    for name in _MANAGED_CLEANUP_FILES:
        if name in keep_files:
            continue
        candidate = out_dir / name
        if candidate.exists() or candidate.is_symlink():
            if candidate.is_dir() and not candidate.is_symlink():
                continue
            candidate.unlink()
            removed.append(name)
    return removed


def prepare_from_local_source(
    local_source: Path,
    out_dir: Path,
    *,
    model_id: str = DEFAULT_MODEL_ID,
    dry_run: bool = False,
) -> dict[str, dict[str, Any]]:
    """Validate an offline/LAN model directory, copy artifacts to `out_dir`, and write manifest.json."""
    inventory = verify_model_dir(local_source, check_checksums=True)
    source_resolved = local_source.resolve()
    out_resolved = out_dir.resolve()
    same_dir = source_resolved == out_resolved

    if dry_run:
        print("[DRY-RUN] 本地离线目录校验通过，计划执行以下操作（不修改文件系统）：")
        print(f"  源目录: {source_resolved}")
        print(f"  目标目录: {out_dir}")
        for filename, meta in inventory.items():
            action = "保留原位" if same_dir else "拷贝至目标目录"
            print(f"  - {filename} ({meta['size']} bytes, sha256={meta['sha256'][:12]}...) [{action}]")
        print(f"  - 生成校验清单: {out_dir / 'manifest.json'}")
        return inventory

    out_dir.mkdir(parents=True, exist_ok=True)
    if not same_dir:
        for filename in inventory:
            src_file = _ensure_within_dir(local_source, filename)
            dst_file = out_dir / filename
            _atomic_copy_file(src_file, dst_file)
        _cleanup_stale_managed_files(out_dir, set(inventory.keys()))

    _write_manifest(
        out_dir,
        model_id=model_id,
        source="local",
        quantized_int8=False,
        inventory=inventory,
    )
    # Re-verify output directory after writing manifest
    return verify_model_dir(out_dir, check_checksums=True)


def build_online_export_plan(
    *,
    out_dir: Path,
    mirror: str = DEFAULT_MIRROR,
    model_id: str = DEFAULT_MODEL_ID,
    quantize_int8: bool = True,
    python_exe: str | None = None,
) -> OnlineExportPlan:
    if mirror not in MIRROR_ENDPOINTS:
        raise ModelPreparationError(f"不支持的镜像源：{mirror!r}（可选：{', '.join(MIRROR_ENDPOINTS)}）")
    py = python_exe or sys.executable
    mirror_url = MIRROR_ENDPOINTS[mirror]
    env_overrides: dict[str, str] = {}
    steps: list[str] = []
    commands: list[list[str]] = []

    if mirror == "hf-mirror":
        env_overrides["HF_ENDPOINT"] = mirror_url
        steps.append(f"配置国内镜像环境变量 HF_ENDPOINT={mirror_url}")
        source_arg = model_id
    elif mirror == "hf":
        steps.append(f"从 HuggingFace Hub ({mirror_url}) 拉取模型 {model_id}")
        source_arg = model_id
    else:
        steps.append(f"通过 ModelScope ({mirror_url}) 下载模型快照 {model_id} 至临时目录")
        source_arg = "<modelscope_snapshot_dir>"

    export_cmd = [
        py,
        "-m",
        "optimum.exporters.onnx",
        "--model",
        source_arg,
        "--task",
        "fill-mask",
        str(out_dir),
    ]
    steps.append(f"使用 Optimum 将 {model_id} 导出为 CPU ONNX 模型（model.onnx + tokenizer）")
    commands.append(export_cmd)

    if quantize_int8:
        steps.append("使用 onnxruntime.quantization 对 model.onnx 执行动态 INT8 量化以减小体积并加速 CPU 推理")
    else:
        steps.append("跳过 INT8 量化（保留 FP32 ONNX 权重）")

    steps.append(f"生成 SHA-256 校验清单 manifest.json 并执行模型完整性自检：{out_dir}")
    return OnlineExportPlan(
        model_id=model_id,
        mirror=mirror,
        mirror_url=mirror_url,
        out_dir=out_dir,
        quantize_int8=quantize_int8,
        env_overrides=env_overrides,
        steps=steps,
        commands=commands,
    )


def prepare_from_online(
    *,
    out_dir: Path,
    mirror: str = DEFAULT_MIRROR,
    model_id: str = DEFAULT_MODEL_ID,
    quantize_int8: bool = True,
    dry_run: bool = False,
) -> dict[str, dict[str, Any]]:
    plan = build_online_export_plan(
        out_dir=out_dir,
        mirror=mirror,
        model_id=model_id,
        quantize_int8=quantize_int8,
    )
    if dry_run:
        print("[DRY-RUN] 离线 MacBERT4CSC ONNX 模型在线导出计划（不访问网络，不修改文件系统）：")
        print(f"  模型 ID:    {plan.model_id}")
        print(f"  镜像源:     {plan.mirror} ({plan.mirror_url})")
        print(f"  目标目录:   {plan.out_dir}")
        print(f"  INT8 量化:  {'启用' if plan.quantize_int8 else '关闭'}")
        if plan.env_overrides:
            env_str = " ".join(f"{k}={v}" for k, v in plan.env_overrides.items())
            print(f"  环境变量:   {env_str}")
        for idx, desc in enumerate(plan.steps, start=1):
            print(f"  步骤 {idx}: {desc}")
        for cmd in plan.commands:
            print(f"  计划命令:   {shlex.join(cmd)}")
        return {}

    required = list(EXPORT_REQUIRED_PACKAGES)
    if mirror == "modelscope":
        required.append("modelscope")
    missing = _missing_packages(required)
    if missing:
        install_hint = (
            f"{sys.executable} -m pip install -e '.[csc]' && "
            f"{sys.executable} -m pip install 'optimum[onnxruntime]' transformers torch"
        )
        if mirror == "modelscope":
            install_hint += " modelscope"
        raise ModelPreparationError(
            f"在线导出 ONNX 模型缺少以下 Python 依赖：{', '.join(missing)}。\n"
            f"请先在联网机器安装导出依赖：\n  {install_hint}\n"
            "或在完全离线/内网环境中提前准备好含 model.onnx + tokenizer.json/vocab.txt 的目录，并使用：\n"
            f"  {sys.executable} scripts/prepare_csc_model.py --local-source /path/to/offline_model --out-dir {out_dir}"
        )

    env = os.environ.copy()
    env.update(plan.env_overrides)

    with tempfile.TemporaryDirectory(prefix="wordcheck_csc_export_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        export_dir = tmp_dir / "onnx_stage"
        export_dir.mkdir(parents=True, exist_ok=True)

        source_ref = model_id
        if mirror == "modelscope":
            from modelscope.hub.snapshot_download import snapshot_download  # type: ignore[import-not-found]

            ms_cache = tmp_dir / "ms_snapshot"
            source_ref = str(snapshot_download(model_id, local_dir=str(ms_cache)))

        export_cmd = [
            sys.executable,
            "-m",
            "optimum.exporters.onnx",
            "--model",
            source_ref,
            "--task",
            "fill-mask",
            str(export_dir),
        ]
        print(f"正在导出 ONNX 模型：{shlex.join(export_cmd)}")
        proc = subprocess.run(export_cmd, env=env, check=False)
        if proc.returncode != 0:
            raise ModelPreparationError(
                f"ONNX 导出命令执行失败（退出码 {proc.returncode}），请检查网络连通性或尝试切换 --mirror 参数。"
            )

        if quantize_int8:
            from onnxruntime.quantization import QuantType, quantize_dynamic  # type: ignore[import-not-found]

            fp32_model = export_dir / REQUIRED_MODEL_FILE
            if not fp32_model.is_file():
                raise ModelPreparationError(f"导出目录未生成 {REQUIRED_MODEL_FILE}")
            int8_model = export_dir / "model_int8.onnx"
            print("正在执行动态 INT8 量化以优化 CPU 离线推理性能...")
            quantize_dynamic(
                model_input=str(fp32_model),
                model_output=str(int8_model),
                weight_type=QuantType.QInt8,
            )
            os.replace(int8_model, fp32_model)

        inventory = verify_model_dir(export_dir, check_checksums=False)
        out_dir.mkdir(parents=True, exist_ok=True)
        for filename in inventory:
            _atomic_copy_file(export_dir / filename, out_dir / filename)
        _cleanup_stale_managed_files(out_dir, set(inventory.keys()))

        _write_manifest(
            out_dir,
            model_id=model_id,
            source=mirror,
            quantized_int8=quantize_int8,
            inventory=inventory,
        )
        return verify_model_dir(out_dir, check_checksums=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="prepare_csc_model.py",
        description="准备并校验 MacBERT4CSC 离线中文拼写纠错 ONNX 模型权重",
    )
    parser.add_argument(
        "--out-dir",
        default=DEFAULT_OUT_DIR,
        help=f"模型输出目录（默认：{DEFAULT_OUT_DIR}）",
    )
    parser.add_argument(
        "--local-source",
        default=None,
        help="完全离线/局域网模型源目录（包含 model.onnx 及 tokenizer.json 或 vocab.txt）",
    )
    parser.add_argument(
        "--mirror",
        choices=tuple(MIRROR_ENDPOINTS.keys()),
        default=DEFAULT_MIRROR,
        help=f"在线拉取模型镜像源（默认：{DEFAULT_MIRROR}）",
    )
    parser.add_argument(
        "--model-id",
        default=DEFAULT_MODEL_ID,
        help=f"上游模型仓库 ID（默认：{DEFAULT_MODEL_ID}）",
    )
    parser.add_argument(
        "--quantize-int8",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="在线导出时是否启用 CPU 动态 INT8 量化（默认开启，可用 --no-quantize-int8 关闭）",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        default=False,
        help="仅校验 --out-dir 中的模型文件与 SHA-256 清单，不执行拷贝或下载",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="仅打印计划步骤，不访问网络且不修改文件系统",
    )
    return parser


def _print_runtime_hint() -> None:
    missing_runtime = _missing_packages(RUNTIME_CSC_PACKAGES)
    if missing_runtime:
        print(
            f"[提示] 当前 Python 环境尚未安装可选 CSC 运行时依赖（{', '.join(missing_runtime)}）。\n"
            f"       如需在服务端启用 MacBERT4CSC，请执行：{sys.executable} -m pip install -e '.[csc]'"
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.verify_only and args.local_source:
        parser.error("--verify-only 不能与 --local-source 同时使用")
    out_dir = Path(args.out_dir)

    try:
        if args.verify_only:
            inventory = verify_model_dir(out_dir, check_checksums=True)
            print(f"[OK] 模型目录自检通过：{out_dir}")
            for filename, meta in inventory.items():
                print(f"  - {filename}: {meta['size']} bytes (sha256={meta['sha256'][:16]}...)")
            _print_runtime_hint()
            return 0

        if args.local_source:
            inventory = prepare_from_local_source(
                Path(args.local_source),
                out_dir,
                model_id=str(args.model_id),
                dry_run=bool(args.dry_run),
            )
            if not args.dry_run:
                print(f"[OK] 离线模型已就绪并校验通过：{out_dir}")
                for filename, meta in inventory.items():
                    print(f"  - {filename}: {meta['size']} bytes (sha256={meta['sha256'][:16]}...)")
                _print_runtime_hint()
            return 0

        inventory = prepare_from_online(
            out_dir=out_dir,
            mirror=str(args.mirror),
            model_id=str(args.model_id),
            quantize_int8=bool(args.quantize_int8),
            dry_run=bool(args.dry_run),
        )
        if not args.dry_run:
            print(f"[OK] 在线导出并校验通过：{out_dir}")
            for filename, meta in inventory.items():
                print(f"  - {filename}: {meta['size']} bytes (sha256={meta['sha256'][:16]}...)")
            _print_runtime_hint()
        return 0
    except ModelPreparationError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
