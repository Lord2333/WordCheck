# WordCheck（技术报告检验工作台）

**WordCheck（Tech Report Workbench）** 是一款本地优先（Local-First）的技术报告智能审校与无损回写工作台（当前版本 `v1.0.0`）。项目面向方案设计、测试验证、项目交付等工程与研发技术报告，支持在普通无独显电脑上纯离线完成专业术语与格式规范校验，也支持经本地可逆脱敏后安全接入 OpenAI v1 兼容大模型进行深度语义审校。

## 核心特性

- **三层渐进式审校管线**：融合离线历史语料词库（自动挖掘领域术语、拼音/编辑距离纠错与易混概念表）、离线工程硬规范检查（章节与图表编号、交叉引用、单位、标点、术语一致性），以及可选的 OpenAI v1 兼容大模型语义审校（支持云端 API 与本机/内网 Ollama、vLLM）。
- **WPS 风格左右联动工作台**：左侧展示带自动编号的正文与表格高亮视图，右侧提供可筛选的问题清单，支持点击定位、原位替换、手工微调、加入白名单与完整 Undo/Redo，审核反馈自动反哺本地词库。
- **多格式支持与无损导出**：完整支持 `.docx`、`.md`、`.txt` 及文本层 `.pdf`（只读）；提供修改版 `.docx`（Run 级保真回写）、修改版+剩余问题批注、未改动原稿+全量批注，以及 `.xlsx`/`.md` 审校意见汇总表等多种交付方式。
- **严格离线与隐私保护**：提供 `--offline-only`（涉密纯离线硬锁）与 `--lan-llm-only`（仅允许本机/内网模型）双轨隔离策略，内置本地可逆脱敏网关、API Key 本地加密存储与零公网 CDN 前端打包。
- **单命令轻量运行**：由 Python FastAPI 单端口托管静态前端与本地 SQLite 数据库，无需额外数据库或容器依赖。

## 技术栈

- **后端**：Python 3.11+、FastAPI、SQLite (WAL)、`python-docx` / `lxml` / `pymupdf` / `openpyxl`、`jieba` / `pypinyin` / `pyahocorasick`
- **前端**：React 19、TypeScript、Vite、Tailwind CSS v4

## 快速开始

```bash
# 1. 安装后端与命令行入口
pip install -e .

# 2. 构建前端生产静态包（零外链 CDN）
cd frontend && npm install && npm run build && cd ..

# 3. 启动本地服务（纯离线涉密环境可追加 --offline-only）
report-workbench --host 127.0.0.1 --port 8000 --data-dir ./data
```

启动后在浏览器打开 `http://127.0.0.1:8000` 即可使用。

## 目录说明

```text
WordCheck/
├── README.md        # 项目简介（本文件）
├── CHANGELOG.md     # 版本更新日志（遵循 Keep a Changelog & SemVer）
├── LICENSE          # MIT 开源许可证
├── pyproject.toml   # Python 依赖与 report-workbench CLI 入口
├── backend/         # FastAPI 后端服务、三层审校引擎与自动化测试
├── frontend/        # React 19 + TypeScript + Vite Web 工作台前端
└── docs/
    └── USAGE.md     # 详细使用手册（CLI 参数、大模型接入、导出对照与测试）
```

## 更多文档

- 详细 CLI 参数、环境变量、Ollama/云端大模型接入示例、导出模式对照与测试命令：请查看 `docs/USAGE.md`
- 版本演进记录：请查看 `CHANGELOG.md`

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
