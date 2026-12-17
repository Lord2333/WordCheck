# 技术报告检验工作台 (Tech Report Workbench) v1.0.0

本地优先（Local-First）的技术报告智能审校与无损回写工作台。提供单端口单命令启动、零公网 CDN 依赖的 Web 界面，内置三层渐进式审校管线（离线词库/历史语料沉淀 + 工程硬规范引擎 + 可选 OpenAI v1 兼容大模型语义审校）以及 4 种交付导出模式。

---

## 核心特性与架构概览

- **三层审校引擎**
  - **Layer 1 · 本地词库与历史语料引擎（离线）**：内置高频工程/软件技术报告易错词表，支持导入历史优质报告自动挖掘专业术语与固定搭配（Aho-Corasick + `jieba` + `pypinyin` 拼音/编辑距离检测），支持按行业标签（Tag）隔离词库并沉淀审校反馈。
  - **Layer 2 · 工程硬规范引擎（离线）**：自动解析 `.docx` 多级自动编号（`styles.xml` / `numbering.xml`）与显式章节编号，检测章节跳号/重号、图表题注与正文交叉引用断链、全篇术语一致性、SI/工程单位大小写（如 `Mpa` → `MPa`）、中英文标点与全半角混用。
  - **Layer 3 · 大模型深度语义审校（可选）**：兼容标准 OpenAI v1 接口（支持云端 API 及本机/内网 Ollama 等），支持按章节智能切分与并发 SSE 流式推送、内置本地可逆脱敏（`[[IP_01]]` / `[[EMAIL_01]]` / `[[PHONE_01]]` 及自定义精确/正则规则）与跨章节摘要指标一致性核查。
- **双轨安全隔离策略**
  - `--offline-only`（涉密/纯离线硬锁）：在代码层强制拒绝一切 LLM 连通性测试与调用请求（返回 HTTP `403`），前端自动锁定为纯离线模式。
  - `--lan-llm-only`（仅本机/内网大模型）：放行回环与 RFC1918/ULA 内网地址（并在 DNS 解析后逐一校验全部返回 IP），拦截公网及云元数据地址（返回 HTTP `403`）。
- **无损 `.docx` 回写与双坐标系编辑**
  - 维护原文与当前文本双偏移量映射，支持逐条采纳/忽略/加白、高置信度批量采纳、手工修改、单段重检与完整 Undo/Redo 历史。
  - Run 级 XML 精准回写保护原文档排版、图片、表格、自动编号、Word 域（TOC/REF/SEQ 等）及修订记录，并支持写入原生 Word 批注（`word/comments.xml`）。
- **单端口本地交付与数据落盘**
  - FastAPI 后端自动托管 `frontend/dist` 生产构建产物（零外链 CDN/字体/脚本），所有会话、词库、规则包与加密密钥保存在本地 `--data-dir` 目录下的 SQLite（WAL 模式）与 Fernet 密钥文件中。

---

## 环境要求与安装

### 前置依赖

- **Python 3.11+**（后端服务与文档引擎，`requires-python >= 3.11`）
- **Node.js 18+ / npm**（仅在构建前端静态产物 `frontend/dist/` 或运行前端测试时需要）

### 安装后端与构建前端

```bash
# 1. 安装后端及命令行入口（report-workbench）
pip install -e .

# 如需运行自动化测试，安装开发依赖（pytest、httpx）
pip install -e ".[dev]"

# 2. 构建前端生产包（生成 frontend/dist/，零公网 CDN 依赖）
cd frontend
npm install
npm run build
cd ..
```

验证安装版本：

```bash
report-workbench --version
# 或
python -m app --version
# 输出：report-workbench 1.0.0
```

---

## 单命令启动方式

完成前端构建后，FastAPI 会自动检测并托管 `frontend/dist/`，单命令启动后直接访问 `http://127.0.0.1:8000` 即可使用完整 Web 工作台（支持 `python -m app` 与 `report-workbench` 两种等价入口）。

### 1. 标准模式（离线审校 + 可选云端/本地大模型）

```bash
python -m app
# 或
report-workbench --host 127.0.0.1 --port 8000 --data-dir ./data
```

### 2. 涉密纯离线模式（`--offline-only`）

强制硬锁系统为纯离线运行，拒绝所有大模型调用与端点连通性测试（HTTP `403`），适合涉密或物理断网环境：

```bash
python -m app --offline-only --port 8000 --data-dir ./data

# 或通过环境变量启用
WORKBENCH_OFFLINE_ONLY=1 report-workbench
```

### 3. 仅本机/内网大模型模式（`--lan-llm-only`）

仅允许连接本机回环或局域网私有地址的大模型服务（`127.0.0.0/8`、`::1/128`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`fc00::/7` 及其 IPv4-mapped IPv6），对域名执行 DNS 解析并校验全部结果 IP，严格拦截公网、链路本地与云元数据地址（如 `169.254.169.254`）：

```bash
python -m app --lan-llm-only --port 8000 --data-dir ./data

# 或通过环境变量启用
WORKBENCH_LAN_LLM_ONLY=1 report-workbench
```

### CLI 参数与环境变量完整对照

数值与路径类 CLI 参数（`--host`、`--port`、`--data-dir`、`--max-upload-mb`、`--static-dir`）可覆盖对应环境变量；安全开关 `--offline-only` 与 `--lan-llm-only` 为开启型开关，通过 CLI 传入或将对应环境变量设为真值均可启用。布尔环境变量支持 `1/true/yes/y/on` 与 `0/false/no/n/off`（非法值将立即报错退出，避免静默降级安全策略）。

| CLI 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--host` | `WORKBENCH_HOST` | `127.0.0.1` | 服务监听地址 |
| `--port` | `WORKBENCH_PORT` | `8000` | 服务监听端口（`1`–`65535`） |
| `--data-dir` | `WORKBENCH_DATA_DIR` | `./data` | 本地数据目录（存放 `workbench.db`、`secret.key`、`uploads/`、`exports/`） |
| `--offline-only` | `WORKBENCH_OFFLINE_ONLY` | `false` | 涉密纯离线硬锁；禁止所有 LLM 请求与连通性测试 |
| `--lan-llm-only` | `WORKBENCH_LAN_LLM_ONLY` | `false` | 限制 LLM 端点仅可访问回环与 RFC1918/ULA 内网地址 |
| `--max-upload-mb` | `WORKBENCH_MAX_UPLOAD_MB` | `20` | 单文件上传大小上限（单位 MiB，默认 `20971520` 字节） |
| `--static-dir` | `WORKBENCH_STATIC_DIR` | 自动检测 `frontend/dist` | 指定前端静态构建产物目录 |
| `--version` | — | — | 打印版本号（`report-workbench 1.0.0`）并退出 |

启动后可通过健康检查接口确认运行时策略：

```bash
curl -s http://127.0.0.1:8000/api/v1/health
# {"status":"ok","version":"1.0.0","offline_only":false,"lan_llm_only":false,"max_upload_bytes":20971520}
```

---

## OpenAI v1 大模型接入与脱敏示例

可在 Web 界面 **「模型与历史记录」** 页面或通过 REST API 配置任意兼容 OpenAI Chat Completions v1 协议的模型端点。API Key 使用本地 Fernet 密钥（`<data-dir>/secret.key`）加密存储于 SQLite，接口响应仅返回脱敏掩码 `api_key_masked`。

### 示例 A：接入本机 Ollama（推荐配合 `--lan-llm-only` 与本地脱敏）

假设本机已运行 Ollama（默认监听 `http://127.0.0.1:11434/v1`）并拉取了模型（如 `qwen2.5:14b`）：

```bash
# 1. 添加本机 Ollama 端点（本地无需 API Key 时可留空）
curl -X POST http://127.0.0.1:8000/api/v1/settings/endpoints \
  -H "Content-Type: application/json" \
  -d '{
    "name": "本机 Ollama Qwen2.5",
    "base_url": "http://127.0.0.1:11434/v1",
    "api_key": "",
    "model": "qwen2.5:14b",
    "temperature": 0.1,
    "max_chunk_chars": 3000,
    "concurrency": 2,
    "timeout_sec": 60,
    "is_default": true
  }'

# 2. 测试端点连通性（将 <endpoint_id> 替换为上一步返回的 id）
curl -X POST http://127.0.0.1:8000/api/v1/settings/endpoints/<endpoint_id>/test
```

### 示例 B：接入云端 OpenAI 兼容服务（标准模式）

适用于 OpenAI、DeepSeek、通义千问（DashScope 兼容模式）、自建 vLLM / OneAPI 等端点：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/settings/endpoints \
  -H "Content-Type: application/json" \
  -d '{
    "name": "云端 OpenAI 兼容接口",
    "base_url": "https://api.openai.com/v1",
    "api_key": "sk-your-api-key",
    "model": "gpt-4o-mini",
    "temperature": 0.1,
    "max_chunk_chars": 3000,
    "concurrency": 2,
    "timeout_sec": 60,
    "is_default": false
  }'
```

### 本地可逆脱敏机制

- 发起混合审校（`mode: "hybrid"`）时默认开启 `use_desensitize: true`。
- 内置 3 条常用正则规则（IPv4 地址 `IP`、电子邮箱 `EMAIL`、中国大陆手机号 `PHONE`），可在 **「规则包与脱敏」** 页面新增客户名称、项目代号、设备型号等精确词或正则规则。
- 送往大模型前敏感文本被替换为可逆占位符（如 `[[ORG_01]]`、`[[IP_01]]`），模型返回建议后在本地按会话映射表无损还原；审校前可调用 `POST /api/v1/sessions/{session_id}/desensitize-preview` 预览脱敏前后对比。

---

## 4 种导出模式对照

所有导出统一通过界面导出菜单或接口 `GET /api/v1/sessions/{session_id}/export?mode=<mode>` 触发：

| 模式 | `mode` 查询参数 | 输出文件命名 | 适用输入格式 | 正文改动 | Word 批注范围 | 典型交付场景 |
| --- | --- | --- | --- | --- | --- | --- |
| **Mode 1 · 修改版 Word** | `modified_docx` | `<文件名>_修改版.docx` | `.docx` | 应用所有已采纳与手工编辑（Run 级无损回写，保护域与样式） | 不新增批注 | 审校确认完毕，直接输出终稿 |
| **Mode 2 · 修改版含批注** | `commented_edited_docx` | `<文件名>_修改版含批注.docx` | `.docx` | 应用 Mode 1 全部正文修改 | 仅对剩余 **待处理（`pending`）** 问题在当前位置插入原生 Word 批注 | 先修明显错误，疑难/待讨论项留批注交作者复核 |
| **Mode 3 · 原稿批注版** | `commented_original_docx` | `<文件名>_原稿批注版.docx` | `.docx` | **保持原稿一字不动** | 在原稿坐标上对全部 **待处理（`pending`）与已采纳（`accepted`）** 问题插入批注（含处理状态标记） | 严格留痕复审、第三方评审反馈，不直接改动作者原稿 |
| **Mode 4 · 审校意见汇总** | `summary_xlsx` / `summary_md` | `<文件名>_审校意见汇总.xlsx` / `.md` | `.docx` / `.md` / `.txt` / `.pdf` | 不修改原文件 | —（输出结构化意见清单：章节位置、原文、建议、分类、级别、来源、理由、状态） | 归档审查记录、PDF 只读审校交付、跨团队问题跟踪 |
| **纯文本修改版**（补充） | `modified_text` | `<文件名>_修改版.md` / `.txt` | `.md` / `.txt` / `.docx`（不支持 `.pdf`） | 输出当前已修改的纯文本 / Markdown 内容 | — | Markdown 或纯文本技术报告回写交付 |

---

## 支持文档格式说明

| 格式 | 支持状态 | 说明 |
| --- | --- | --- |
| `.docx` | 完整支持 | 支持段落、多级标题自动编号解析（`numbering.xml` / `styles.xml`）、表格单元格、Word 域/修订保护、Mode 1/2/3/4 全部导出 |
| `.md` / `.markdown` | 完整支持 | 自动识别 ATX 标题、段落与代码块围栏；支持在线编辑、`modified_text` 与 Mode 4 汇总导出 |
| `.txt` | 完整支持 | 自动识别 UTF-8（含 BOM）与 GB18030 编码；支持在线编辑、`modified_text` 与 Mode 4 汇总导出 |
| `.pdf` | 只读审校 | 基于 PyMuPDF 提取文本层并按页建块，支持审校与 Mode 4（`.xlsx`/`.md`）导出；若平均每页有效字符少于 15 字将自动提示疑似扫描件（v1.0.0 不含 OCR） |
| `.doc` / `.wps` | 暂不支持 | 旧版二进制格式会返回明确提示，请先在 Microsoft Word 或 WPS Office 中另存为 `.docx` 后导入 |

---

## 开发调试与自动化测试

### 前后端分离开发模式

```bash
# 终端 1：启动后端 API（默认允许 localhost:5173 / 127.0.0.1:5173 CORS）
python -m app --port 8000

# 终端 2：启动 Vite 前端热更新服务器
cd frontend && npm run dev
```

### 运行全量测试与零 CDN 校验

```bash
# 后端全量测试（含严格警告检查）
pytest -W error backend/tests -v

# 前端 TypeScript 类型检查、单测与生产构建
cd frontend
npx tsc --noEmit
npx vitest run
npm run build
cd ..

# 校验构建产物零公网 CDN 外链（预期输出 ZERO_CDN_OK）
rg -n "https?://(cdn|fonts\.googleapis|unpkg|jsdelivr)" frontend/dist || echo "ZERO_CDN_OK"
```

---

## 目录结构

```text
report-workbench/
├── backend/
│   ├── app/
│   │   ├── __main__.py        # CLI 入口（python -m app / report-workbench）
│   │   ├── main.py            # FastAPI 应用装配、异常处理与单端口 SPA 托管
│   │   ├── config.py          # RuntimeConfig 与路径安全边界
│   │   ├── api/               # REST & SSE 路由（sessions / corpus / profiles / settings）
│   │   ├── db/                # SQLite WAL 连接管理、schema.sql 与 Fernet 加密
│   │   ├── documents/         # .docx/.md/.txt/.pdf 解析、无损回写与批注/汇总导出
│   │   ├── corpus/            # 历史语料入库挖掘与词库/规则包仓储
│   │   ├── engine/            # Layer 1 词库、Layer 2 硬规范、脱敏与 Layer 3 LLM 引擎
│   │   └── services/          # 双坐标系偏移引擎、会话服务与 SSE 审校编排
│   └── tests/                 # 后端单元与端到端集成测试
├── frontend/
│   ├── src/                   # React 19 + TypeScript + Tailwind CSS v4 工作台前端
│   └── dist/                  # Vite 生产构建产物（默认忽略于 Git，构建后由后端托管）
├── pyproject.toml
└── README.md
```
