#!/usr/bin/env python3
"""Interactive and non-interactive deployment wizard for Tech Report Workbench.

Uses only the Python standard library so it can be executed directly before
installing backend packages. Allows users to freely opt in or out of optional
local enhancements:
  1. LibreOffice 1:1 PDF print preview (`soffice`)
  2. Offline MacBERT4CSC ONNX homophone model (`pip install -e ".[csc]"` + model prep)
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DATA_DIR = "./data"
DEFAULT_MIRROR = "hf-mirror"
SUPPORTED_MIRRORS: tuple[str, ...] = ("hf", "hf-mirror", "modelscope")
CSC_ONLINE_EXPORT_PACKAGES: tuple[str, ...] = (
    "optimum[onnxruntime]",
    "transformers",
    "torch",
)

_MACOS_SOFFICE_FALLBACK = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
_WINDOWS_SOFFICE_FALLBACKS: tuple[Path, ...] = (
    Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
    Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
)


@dataclass(frozen=True)
class PlanStep:
    description: str
    command: list[str] | None = None
    cwd: Path | None = None
    note: str | None = None


CommandRunner = Callable[[list[str], Path | None], None]
IsFileFn = Callable[[Path], bool]


def _default_is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    if callable(geteuid):
        return int(geteuid()) == 0
    return False


def _default_runner(cmd: list[str], cwd: Path | None = None) -> None:
    subprocess.run(cmd, cwd=cwd, check=True)


def _resolve_caller_path(path: Path | str) -> Path:
    """Resolve a user-supplied path against caller CWD before running subcommands in repo_root."""
    return Path(path).expanduser().resolve()


def prompt_yes_no(
    question: str,
    *,
    default: bool = False,
    input_fn: Callable[[str], str] = input,
) -> bool:
    """Prompt the user for a yes/no choice with safe default and retry handling."""
    suffix = "[Y/n]" if default else "[y/N]"
    prompt_text = f"{question} {suffix}: "
    for _ in range(5):
        try:
            raw = input_fn(prompt_text)
        except EOFError:
            return default
        cleaned = raw.strip().lower()
        if not cleaned:
            return default
        if cleaned in {"y", "yes", "1", "true", "是"}:
            return True
        if cleaned in {"n", "no", "0", "false", "否"}:
            return False
        print("请输入 y（是）或 n（否），直接回车使用默认值。")
    return default


def _detect_existing_libreoffice(
    platform_name: str,
    which_fn: Callable[[str], str | None],
    is_file_fn: IsFileFn | None = None,
) -> str | None:
    for binary in ("soffice", "libreoffice"):
        found = which_fn(binary)
        if found:
            return found

    if is_file_fn is not None:
        check_file: IsFileFn = is_file_fn
    elif which_fn is shutil.which and platform_name == sys.platform:
        check_file = Path.is_file
    else:
        return None

    if platform_name == "darwin" and check_file(_MACOS_SOFFICE_FALLBACK):
        return str(_MACOS_SOFFICE_FALLBACK)
    if platform_name == "win32":
        for candidate in _WINDOWS_SOFFICE_FALLBACKS:
            if check_file(candidate):
                return str(candidate)
    return None


def build_libreoffice_steps(
    *,
    platform_name: str,
    which_fn: Callable[[str], str | None],
    is_root: bool,
    is_file_fn: IsFileFn | None = None,
) -> list[PlanStep]:
    existing = _detect_existing_libreoffice(platform_name, which_fn, is_file_fn=is_file_fn)
    if existing:
        return [
            PlanStep(
                description=f"已检测到本机 LibreOffice（{existing}），跳过安装",
                command=None,
                note="服务启动时将自动探测并解锁「1:1 打印版 (PDF)」视图。",
            )
        ]

    if platform_name.startswith("linux"):
        sudo_prefix: list[str] = [] if is_root else (["sudo"] if which_fn("sudo") else [])
        if which_fn("apt-get"):
            return [
                PlanStep(
                    description="更新 APT 软件源索引",
                    command=[*sudo_prefix, "apt-get", "update"],
                ),
                PlanStep(
                    description="通过 APT 安装 LibreOffice Writer 与 Noto CJK 中文字体",
                    command=[
                        *sudo_prefix,
                        "apt-get",
                        "install",
                        "-y",
                        "libreoffice-writer",
                        "fonts-noto-cjk",
                    ],
                ),
            ]
        if which_fn("dnf"):
            return [
                PlanStep(
                    description="通过 DNF 安装 LibreOffice Writer 与 Noto CJK 中文字体",
                    command=[
                        *sudo_prefix,
                        "dnf",
                        "install",
                        "-y",
                        "libreoffice-writer",
                        "google-noto-sans-cjk-sc-fonts",
                    ],
                )
            ]
        if which_fn("yum"):
            return [
                PlanStep(
                    description="通过 YUM 安装 LibreOffice Writer 与 Noto CJK 中文字体",
                    command=[
                        *sudo_prefix,
                        "yum",
                        "install",
                        "-y",
                        "libreoffice-writer",
                        "google-noto-sans-cjk-sc-fonts",
                    ],
                )
            ]
        return [
            PlanStep(
                description="Linux 环境未检测到 apt-get / dnf / yum，请手动安装 LibreOffice",
                command=None,
                note=(
                    "请使用系统包管理器安装 libreoffice-writer 与中文字体包（如 fonts-noto-cjk），"
                    "安装后确保 soffice 在 PATH 中或启动时通过 --libreoffice-bin 指定路径。"
                ),
            )
        ]

    if platform_name == "darwin":
        if which_fn("brew"):
            return [
                PlanStep(
                    description="通过 Homebrew Cask 安装 LibreOffice",
                    command=["brew", "install", "--cask", "libreoffice"],
                )
            ]
        return [
            PlanStep(
                description="macOS 环境未检测到 Homebrew，请手动安装 LibreOffice",
                command=None,
                note=(
                    "请访问 https://www.libreoffice.org/download/ 下载安装 LibreOffice.app，"
                    "或先安装 Homebrew 后执行 brew install --cask libreoffice。"
                ),
            )
        ]

    if platform_name == "win32":
        if which_fn("winget"):
            return [
                PlanStep(
                    description="通过 winget 安装 LibreOffice",
                    command=[
                        "winget",
                        "install",
                        "--id",
                        "TheDocumentFoundation.LibreOffice",
                        "-e",
                        "--accept-package-agreements",
                        "--accept-source-agreements",
                    ],
                )
            ]
        return [
            PlanStep(
                description="Windows 环境未检测到 winget，请手动安装 LibreOffice",
                command=None,
                note=(
                    "请访问 https://www.libreoffice.org/download/ 下载 Windows 安装包，"
                    "安装后将 LibreOffice\\program 加入 PATH 或设置 WORKBENCH_LIBREOFFICE_BIN。"
                ),
            )
        ]

    return [
        PlanStep(
            description=f"未知操作系统平台（{platform_name}），请手动安装 LibreOffice",
            command=None,
            note="请从 https://www.libreoffice.org/download/ 安装 LibreOffice 并配置 --libreoffice-bin。",
        )
    ]


def build_deployment_plan(
    *,
    repo_root: Path,
    data_dir: Path,
    with_libreoffice: bool,
    with_csc: bool,
    mirror: str,
    local_csc_source: Path | None,
    skip_base_install: bool,
    skip_frontend_build: bool,
    platform_name: str,
    which_fn: Callable[[str], str | None],
    is_root: bool,
    python_exe: str,
    skip_csc_install: bool = False,
    is_file_fn: IsFileFn | None = None,
) -> list[PlanStep]:
    steps: list[PlanStep] = []

    if not skip_base_install:
        steps.append(
            PlanStep(
                description="安装后端核心依赖及命令行入口（report-workbench）",
                command=[python_exe, "-m", "pip", "install", "-e", "."],
                cwd=repo_root,
            )
        )

    if not skip_frontend_build:
        frontend_dir = repo_root / "frontend"
        resolved_npm = which_fn("npm")
        npm_bin = (resolved_npm or "npm.cmd") if platform_name == "win32" else "npm"
        npm_note = (
            None
            if resolved_npm
            else "警告：未在 PATH 中检测到 npm，实际执行前请先安装 Node.js 18+。"
        )
        steps.append(
            PlanStep(
                description="安装前端依赖（frontend/）",
                command=[npm_bin, "install"],
                cwd=frontend_dir,
                note=npm_note,
            )
        )
        steps.append(
            PlanStep(
                description="构建零公网 CDN 的前端生产产物（frontend/dist/）",
                command=[npm_bin, "run", "build"],
                cwd=frontend_dir,
            )
        )

    if with_libreoffice:
        steps.extend(
            build_libreoffice_steps(
                platform_name=platform_name,
                which_fn=which_fn,
                is_root=is_root,
                is_file_fn=is_file_fn,
            )
        )

    if with_csc:
        resolved_data_dir = _resolve_caller_path(data_dir)
        resolved_local_csc_source = (
            _resolve_caller_path(local_csc_source)
            if local_csc_source is not None
            else None
        )
        csc_model_dir = resolved_data_dir / "models" / "macbert4csc"
        prepare_script = repo_root / "scripts" / "prepare_csc_model.py"
        if not skip_csc_install:
            steps.append(
                PlanStep(
                    description="安装可选离线谐音纠错运行时依赖（.[csc]：onnxruntime / tokenizers / numpy）",
                    command=[python_exe, "-m", "pip", "install", "-e", ".[csc]"],
                    cwd=repo_root,
                )
            )
            if resolved_local_csc_source is None:
                export_pkgs = list(CSC_ONLINE_EXPORT_PACKAGES)
                if mirror == "modelscope":
                    export_pkgs.append("modelscope")
                steps.append(
                    PlanStep(
                        description=(
                            "安装在线导出 ONNX 模型所需依赖（"
                            + " / ".join(export_pkgs)
                            + "）"
                        ),
                        command=[python_exe, "-m", "pip", "install", *export_pkgs],
                        cwd=repo_root,
                    )
                )
        prep_cmd = [
            python_exe,
            str(prepare_script),
            "--out-dir",
            str(csc_model_dir),
        ]
        if resolved_local_csc_source is not None:
            prep_cmd.extend(["--local-source", str(resolved_local_csc_source)])
            prep_desc = f"从本地离线目录拷贝并校验 MacBERT4CSC 模型至 {csc_model_dir}"
        else:
            prep_cmd.extend(["--mirror", mirror])
            prep_desc = f"通过镜像源 {mirror} 拉取/导出 INT8 ONNX MacBERT4CSC 模型至 {csc_model_dir}"
        steps.append(
            PlanStep(
                description=prep_desc,
                command=prep_cmd,
                cwd=repo_root,
            )
        )

    return steps


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deploy_setup.py",
        description="技术报告检验工作台部署向导（支持按需安装 LibreOffice 与离线 MacBERT4CSC 模型）",
    )

    lo_group = parser.add_mutually_exclusive_group()
    lo_group.add_argument(
        "--with-libreoffice",
        dest="with_libreoffice",
        action="store_true",
        default=None,
        help="安装可选的 LibreOffice 1:1 打印版 PDF 预览依赖",
    )
    lo_group.add_argument(
        "--without-libreoffice",
        dest="with_libreoffice",
        action="store_false",
        help="跳过 LibreOffice 安装（仍完整支持原版纸面与精简审校视图）",
    )

    csc_group = parser.add_mutually_exclusive_group()
    csc_group.add_argument(
        "--with-csc",
        dest="with_csc",
        action="store_true",
        default=None,
        help="安装可选 .[csc] 依赖并准备离线 MacBERT4CSC ONNX 模型",
    )
    csc_group.add_argument(
        "--without-csc",
        dest="with_csc",
        action="store_false",
        help="跳过离线 CSC 模型安装与下载（仅使用内置词库 + 拼音规则 + 句内自洽层）",
    )

    parser.add_argument(
        "--mirror",
        choices=SUPPORTED_MIRRORS,
        default=DEFAULT_MIRROR,
        help=f"准备 CSC 模型时使用的在线镜像源（默认：{DEFAULT_MIRROR}）",
    )
    parser.add_argument(
        "--data-dir",
        default=DEFAULT_DATA_DIR,
        help=f"工作台数据目录，CSC 模型将放置于 <data-dir>/models/macbert4csc（默认：{DEFAULT_DATA_DIR}）",
    )
    parser.add_argument(
        "--local-csc-source",
        default=None,
        help="可选：完全离线/局域网 MacBERT4CSC 模型源目录（透传给 prepare_csc_model.py --local-source）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="干跑模式：仅打印计划步骤与命令，不执行命令且不修改文件系统",
    )
    parser.add_argument(
        "--skip-base-install",
        action="store_true",
        default=False,
        help="跳过后端核心依赖安装（pip install -e .）",
    )
    parser.add_argument(
        "--skip-csc-install",
        action="store_true",
        default=False,
        help="跳过 .[csc] 运行时及在线 ONNX 导出依赖的 pip 安装（适用于已预装依赖的纯离线/局域网部署）",
    )
    parser.add_argument(
        "--skip-frontend-build",
        action="store_true",
        default=False,
        help="跳过前端依赖安装与生产构建（npm install && npm run build）",
    )
    return parser


def _format_cmd(cmd: Sequence[str]) -> str:
    return shlex.join(cmd)


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: CommandRunner | None = None,
    input_fn: Callable[[str], str] | None = None,
    which_fn: Callable[[str], str | None] | None = None,
    platform_name: str | None = None,
    is_root: bool | None = None,
    repo_root: Path | None = None,
    is_file_fn: IsFileFn | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.local_csc_source and args.with_csc is False:
        parser.error("--local-csc-source 不能与 --without-csc 同时使用")

    resolved_input = input_fn or input
    resolved_which = which_fn or shutil.which
    resolved_platform = platform_name or sys.platform
    resolved_is_root = _default_is_root() if is_root is None else is_root
    resolved_repo_root = (repo_root or Path(__file__).resolve().parents[1]).resolve()
    resolved_runner = runner or _default_runner

    with_libreoffice = args.with_libreoffice
    if with_libreoffice is None:
        with_libreoffice = prompt_yes_no(
            "是否安装可选的 LibreOffice（用于 1:1 打印版 PDF 预览）？",
            default=False,
            input_fn=resolved_input,
        )

    with_csc = args.with_csc
    if with_csc is None:
        if args.local_csc_source:
            with_csc = True
        else:
            with_csc = prompt_yes_no(
                "是否安装可选的离线谐音纠错模型 MacBERT4CSC（安装 .[csc] 并准备本地 ONNX 权重）？",
                default=False,
                input_fn=resolved_input,
            )

    data_dir = _resolve_caller_path(args.data_dir)
    local_csc_source = (
        _resolve_caller_path(args.local_csc_source) if args.local_csc_source else None
    )

    plan = build_deployment_plan(
        repo_root=resolved_repo_root,
        data_dir=data_dir,
        with_libreoffice=bool(with_libreoffice),
        with_csc=bool(with_csc),
        mirror=str(args.mirror),
        local_csc_source=local_csc_source,
        skip_base_install=bool(args.skip_base_install),
        skip_csc_install=bool(args.skip_csc_install),
        skip_frontend_build=bool(args.skip_frontend_build),
        platform_name=resolved_platform,
        which_fn=resolved_which,
        is_root=resolved_is_root,
        python_exe=sys.executable,
        is_file_fn=is_file_fn,
    )

    mode_banner = "[DRY-RUN] " if args.dry_run else ""
    print(f"=== {mode_banner}技术报告检验工作台部署配置 ===")
    print(f"  目标平台:       {resolved_platform}")
    print(f"  数据目录:       {data_dir}")
    print(f"  LibreOffice:    {'安装（可选 1:1 PDF 预览）' if with_libreoffice else '跳过'}")
    print(f"  离线 CSC 模型:  {'安装并准备 MacBERT4CSC' if with_csc else '跳过'}")
    if with_csc:
        if local_csc_source is not None:
            print(f"  CSC 模型来源:   本地离线目录 ({local_csc_source})")
        else:
            print(f"  CSC 镜像源:     {args.mirror}")

    if not plan:
        print("当前选择无需执行任何安装步骤。")
        return 0

    print("\n部署步骤清单：")
    for idx, step in enumerate(plan, start=1):
        print(f"  [{idx}/{len(plan)}] {step.description}")
        if step.command is not None:
            cwd_tag = f" (cwd: {step.cwd})" if step.cwd is not None else ""
            prefix = "[DRY-RUN] " if args.dry_run else "  $ "
            print(f"       {prefix}{_format_cmd(step.command)}{cwd_tag}")
        if step.note:
            print(f"       说明: {step.note}")

    if args.dry_run:
        print("\n[DRY-RUN] 干跑模式完成，未执行任何命令，未修改任何文件。")
        return 0

    for idx, step in enumerate(plan, start=1):
        if step.command is None:
            continue
        if Path(step.command[0]).stem.lower() == "npm" and not resolved_which("npm"):
            print(
                "[ERROR] 未在 PATH 中检测到 npm，无法构建前端产物。"
                "请先安装 Node.js 18+，或传入 --skip-frontend-build 跳过前端构建。",
                file=sys.stderr,
            )
            return 1
        print(f"\n>>> 执行 [{idx}/{len(plan)}]：{step.description}")
        try:
            resolved_runner(step.command, step.cwd)
        except subprocess.CalledProcessError as exc:
            print(
                f"[ERROR] 步骤执行失败（退出码 {exc.returncode}）：{_format_cmd(step.command)}",
                file=sys.stderr,
            )
            return exc.returncode or 1
        except OSError as exc:
            print(
                f"[ERROR] 无法启动命令 {_format_cmd(step.command)}：{exc}",
                file=sys.stderr,
            )
            return 1

    print("\n=== 部署完成 ===")
    print("推荐启动命令：")
    print(f"  python -m app --data-dir {shlex.quote(str(data_dir))}")
    print("涉密/纯离线硬锁模式：")
    print(f"  python -m app --offline-only --data-dir {shlex.quote(str(data_dir))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
