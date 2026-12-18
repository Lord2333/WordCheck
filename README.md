# WordCheck（技术报告检验工作台）

**WordCheck（Tech Report Workbench）** 是一款本地优先（Local-First）的技术报告智能审校与无损回写工作台（当前版本 **`v1.1.1`**）。项目面向方案设计、评价评估、测试验证与项目交付等工程及研发技术报告，支持在普通无独显电脑上纯离线完成专业术语、谐音错字与格式规范校验，也支持经本地可逆脱敏后安全接入 OpenAI v1 兼容大模型进行深度语义审校。

> 详细部署选项、离线局域网 CSC 模型准备、CLI 参数/环境变量对照、反向代理配置与排查指南请参阅 [docs/USAGE.md](docs/USAGE.md)。

## 核心特性

- **多层次离线与混合审校管线**：
  - **Layer 1 · 词库、语料与冷启动自洽引擎（离线）**：内置 300+ 高置信度技术/工程易错词表，支持导入历史定稿报告按行业标签沉淀专业术语与搭配；即使在空历史词库冷启动下，仍可通过「A+B 双轨门控」自洽挖掘文档高频术语并检出真词同音错字，同时严格压降跨词界误报。
  - **Layer 1.5 · 可选离线 ONNX `MacBERT4CSC` 谐音引擎（纯 CPU）**：显式安装 `.[csc]` 并准备本地权重后启用（运行期零联网下载），内置音形校验与白名单/领域词/标准号盾牌；未安装或未启用时自动平滑降级。
  - **Layer 2 · 工程硬规范引擎（离线）**：自动解析 `.docx` 多级编号，校验章节与图表编号连贯性、空格分隔题注与正文交叉引用（自动豁免 `TOC` 目录与受保护域）、表格单元格级跨段落括号平衡、全篇术语一致性、工程单位大小写与中英文标点规范。
  - **Layer 3 · OpenAI v1 兼容大模型语义审校（可选）**：支持本机/内网 Ollama、vLLM 及云端兼容端点，自动跳过目录块并注入脱敏后的文档核心术语摘要，支持跨章节指标一致性核查。
- **三模式文档审校视图与 WPS 风格联动**：
  - **原版纸面**（`.docx` 默认）：通过无损预览流（原稿零改动，旧版 VML 图片自动归一化）结合本地 `docx-preview` 还原排版，支持跨 Run 波浪线高亮、缩放感知零漂移定位、宽表完整滚动与单块局部刷新。
  - **精简审校**（全格式通用）：结构化正文/表格与内联图片展示，支持双坐标系手工改写、单段重检、前后端同源的高置信安全一键采纳、加白反馈沉淀及完整 Undo/Redo。
  - **1:1 打印版 (PDF)**（可选增强）：本机检测到 LibreOffice 时自动解锁，使用本地打包 PDF.js Worker 零外链渲染；未安装时自动隐藏。
- **多格式支持与 4 类交付导出**：完整支持 `.docx`（Run 级 XML 保真回写）、`.md`、`.txt` 及文本层 `.pdf`（只读）；支持导出修改版 `.docx`、修改版含待处理批注 `.docx`、原稿一字不动加全量批注 `.docx`、`.xlsx`/`.md` 审校意见汇总表及纯文本修改版。
- **反向代理容错与双轨离线安全**：所有 `/api/*` 响应携带 `X-WordCheck-API: 1` 标识头，SSE 审校流遇代理拦截或缓冲时自动降级为短连接 JSON 轮询；提供 `--offline-only`（涉密纯离线硬锁）与 `--lan-llm-only`（仅回环/内网地址）双轨隔离、本地可逆脱敏网关（防四级章号/版本号误脱敏）、Fernet 密钥加密存储 API Key，且前端按需拆包构建、零公网 CDN 依赖。

## 技术栈

- **后端**：Python 3.11+、FastAPI、SQLite (WAL)、`python-docx` / `lxml` / `pymupdf` / `openpyxl`、`jieba` / `pypinyin` / `pyahocorasick`；可选 `[csc]`（`onnxruntime`、`tokenizers`、`numpy`）；可选系统组件 LibreOffice (`soffice`)
- **前端**：React 19、TypeScript、Vite 6、Tailwind CSS v4、`docx-preview`、`jszip`、`pdfjs-dist`（本地 Worker 打包）

## 快速开始

### 方式 0：Windows 桌面版（安装版 & 免安装便携版，开箱即用）

仓库已集成 GitHub Actions 自动构建工作流（`.github/workflows/build-windows.yml`），推送 `v*` 标签或在 GitHub Actions 手动触发后，会自动产出 **2 种功能版本 × 2 种分发形态 = 共 4 个** Windows 64 位分发包（启动后均为**系统托盘 + 自动打开浏览器**）：

| 分发包命名 | 形态与特点 |
| --- | --- |
| `WordCheck-<版本>-win64-standard-setup.exe` | **标准离线版 · 安装版**：标准安装向导（支持无管理员权限），不含本地 ONNX 谐音模型，数据存于 `%LOCALAPPDATA%\WordCheck\data` |
| `WordCheck-<版本>-win64-standard-portable.zip` | **标准离线版 · 免安装便携版**：解压后双击 `WordCheck.exe` 直接运行，所有运行产生的文件均保存在 exe 根目录 `data\` 下 |
| `WordCheck-<版本>-win64-full-csc-setup.exe` | **完整离线版（含 CSC 模型）· 安装版**：额外内置 CPU 版 ONNX Runtime 与 INT8 量化 `MacBERT4CSC` 权重，纯离线即启用 Layer 1.5 神经谐音引擎 |
| `WordCheck-<版本>-win64-full-csc-portable.zip` | **完整离线版（含 CSC 模型）· 免安装便携版**：内置 `MacBERT4CSC` 模型的免安装绿色版，解压即用且数据与临时缓存全部保存在 exe 根目录 `data\` 下 |

> 便携版内置 `portable.flag` 标记文件，完整支持 U 盘随身携带；安装版之间覆盖升级或切换版本均无损保留审校历史与词库。详见 [docs/USAGE.md](docs/USAGE.md#10-windows-桌面安装包与免安装便携版构建与使用)。

### 方式 A：部署向导（源码部署推荐）

内置纯标准库脚本 `scripts/deploy_setup.py`，可按需自由选择是否安装 LibreOffice 与离线 CSC 模型：

```bash
# 交互式向导（依次询问是否安装 LibreOffice 与离线 CSC 模型，默认均跳过）
python3 scripts/deploy_setup.py

# 非交互最小化安装（不安装 LibreOffice 与离线 CSC 模型）
python3 scripts/deploy_setup.py --without-libreoffice --without-csc --data-dir ./data
```

### 方式 B：手动最小化安装

```bash
# 1. 安装核心后端与命令行入口（如需离线 CSC 可额外执行 pip install -e ".[csc]"）
pip install -e .

# 2. 构建前端生产静态包（零外链 CDN）
cd frontend && npm install && npm run build && cd ..
```

### 启动服务

```bash
# 标准模式（启动后访问 http://127.0.0.1:8000）
report-workbench --host 127.0.0.1 --port 8000 --data-dir ./data

# 涉密纯离线模式（强制拦截一切大模型调用与测试）
report-workbench --offline-only --port 8000 --data-dir ./data

# 验证当前版本（预期输出：report-workbench 1.1.1）
report-workbench --version
```

## 目录结构

```text
WordCheck/
├── README.md              # 项目简介与快速开始（本文件）
├── CHANGELOG.md           # 版本更新日志（遵循 Keep a Changelog & SemVer）
├── LICENSE                # MIT 开源许可证
├── pyproject.toml         # Python 依赖、可选 [csc] 依赖与 report-workbench CLI 入口
├── backend/               # FastAPI 后端服务、多层审校引擎、文档解析回写与自动化测试
├── frontend/              # React 19 + TypeScript + Vite 三模式工作台前端与单测
├── packaging/
│   └── windows/           # Windows 托盘应用图标、PyInstaller 规格与 Inno Setup 6 双版本安装脚本
├── scripts/
│   ├── build_windows.ps1  # Windows 本机/CI 一键构建脚本（标准版 & 完整离线版）
│   ├── deploy_setup.py    # 交互式/非交互式部署向导（可选 LibreOffice & 离线 CSC）
│   └── prepare_csc_model.py # MacBERT4CSC ONNX 模型在线导出与离线 SHA-256 校验脚本
├── .github/workflows/
│   └── build-windows.yml  # GitHub Actions 自动构建并发布 Windows 双版本安装包工作流
└── docs/
    └── USAGE.md           # 完整使用手册（离线模型准备、CLI/环境变量、反代与排查）
```

## 更多文档

- 完整部署向导、离线 CSC 模型准备、全量 CLI/环境变量对照、Ollama/云端大模型接入与 Nginx 反向代理配置：[docs/USAGE.md](docs/USAGE.md)
- 版本演进与变更记录：[CHANGELOG.md](CHANGELOG.md)

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
