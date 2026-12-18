# 技术报告检验工作台 (Tech Report Workbench) v1.1.1 使用与部署手册

本文档提供 WordCheck `v1.1.1` 从环境初始化、按需启用可选增强组件（LibreOffice 1:1 打印版预览、离线 ONNX `MacBERT4CSC` 谐音纠错模型）、大模型接入与本地脱敏、反向代理部署到日常审校、交付导出、开发测试与常见排查的完整操作指引。

---

## 1. 快速部署向导（`scripts/deploy_setup.py`）

仓库内置纯 Python 标准库部署向导 `scripts/deploy_setup.py`（无需提前 `pip install` 即可直接执行），允许根据机器环境与网络合规要求自由选择是否安装 **LibreOffice** 与 **离线 CSC 模型**。

### 1.1 交互式部署

```bash
python3 scripts/deploy_setup.py
```

向导会依次询问：
1. 是否安装可选的 LibreOffice（用于「1:1 打印版 (PDF)」视图，默认跳过 `[y/N]`）；
2. 是否安装可选的离线谐音纠错模型 `MacBERT4CSC`（安装 `.[csc]` 并准备本地 ONNX 权重，默认跳过 `[y/N]`）。

### 1.2 非交互式部署示例

```bash
# 1. 仅安装核心后端与前端（零可选依赖，推荐最小化/快速体验）
python3 scripts/deploy_setup.py --without-libreoffice --without-csc --data-dir ./data

# 2. 先预览完整计划命令（干跑模式，不执行任何命令、不修改文件系统）
python3 scripts/deploy_setup.py --with-libreoffice --with-csc --mirror hf-mirror --data-dir ./data --dry-run

# 3. 启用 LibreOffice（自动识别 Linux apt/dnf/yum、macOS brew、Windows winget 或打印手动指引）
python3 scripts/deploy_setup.py --with-libreoffice --without-csc

# 4. 联网环境启用国内镜像准备离线 MacBERT4CSC ONNX 模型
#    （自动安装 .[csc] 运行时依赖及 optimum[onnxruntime]/transformers/torch 导出依赖，
#     若指定 --mirror modelscope 还会自动安装 modelscope）
python3 scripts/deploy_setup.py --without-libreoffice --with-csc --mirror hf-mirror --data-dir ./data

# 5. 物理断网/内网环境（已通过内网 wheel 预装依赖）：零 pip、零公网访问，仅拷贝并校验本地 CSC 模型
python3 scripts/deploy_setup.py \
  --without-libreoffice \
  --with-csc \
  --local-csc-source /mnt/lan-share/macbert4csc-onnx \
  --data-dir ./data \
  --skip-base-install \
  --skip-csc-install \
  --skip-frontend-build

# 若已提前安装好 .[csc] 运行时依赖，也可直接调用模型准备脚本完成离线拷贝与自检：
python3 scripts/prepare_csc_model.py \
  --local-source /mnt/lan-share/macbert4csc-onnx \
  --out-dir ./data/models/macbert4csc
```

### 1.3 `deploy_setup.py` 参数一览

| 参数 | 说明 |
| --- | --- |
| `--with-libreoffice` / `--without-libreoffice` | 互斥开关：是否安装可选 LibreOffice 1:1 PDF 预览依赖；省略时进入交互问答 |
| `--with-csc` / `--without-csc` | 互斥开关：是否安装 `.[csc]`（在线导出时一并安装 `optimum[onnxruntime]`/`transformers`/`torch`，使用 `modelscope` 镜像时额外安装 `modelscope`）并调用 `prepare_csc_model.py` 准备模型；省略时进入交互问答 |
| `--mirror {hf,hf-mirror,modelscope}` | 在线准备 CSC 模型使用的镜像源（默认 `hf-mirror`） |
| `--data-dir <PATH>` | 工作台数据目录（默认 `./data`），CSC 模型默认输出至 `<data-dir>/models/macbert4csc` |
| `--local-csc-source <DIR>` | 局域网/离线 CSC 模型源目录，透传给 `prepare_csc_model.py --local-source`（不可与 `--without-csc` 共用） |
| `--dry-run` | 仅打印计划步骤与命令，不执行子进程且不创建/修改任何文件 |
| `--skip-base-install` | 跳过 `pip install -e .` |
| `--skip-csc-install` | 跳过 `.[csc]` 运行时与在线 ONNX 导出依赖的 `pip install`（配合 `--local-csc-source` 可实现零 `pip`/零联网拷贝） |
| `--skip-frontend-build` | 跳过 `frontend/` 下的 `npm install && npm run build` |

---

## 2. 离线 CSC 谐音模型准备（`scripts/prepare_csc_model.py`）

后端 Layer 1.5（`CscChecker`）在运行时**绝不发起任何网络请求或自动下载权重**。仅当以下两项同时满足且未禁用 CSC 时，离线神经谐音引擎自动激活：
1. 已安装可选运行时依赖：`pip install -e ".[csc]"`（包含 `onnxruntime>=1.18`、`tokenizers>=0.19`、`numpy>=1.26`）；
2. 模型目录（默认 `<data-dir>/models/macbert4csc` 或通过 `--csc-model-dir` / `WORKBENCH_CSC_MODEL_DIR` 指定）中存在非空的 `model.onnx` 以及 `tokenizer.json` 或 `vocab.txt`。

### 2.1 在线导出（支持国内镜像 + CPU INT8 量化）

在可联网机器上提前安装导出依赖（`optimum[onnxruntime]`、`transformers`、`torch`；如使用 ModelScope 另需 `modelscope`）：

```bash
# 查看在线导出计划（不访问网络、不写磁盘）
python3 scripts/prepare_csc_model.py --out-dir ./data/models/macbert4csc --mirror hf-mirror --dry-run

# 通过国内镜像 hf-mirror 导出并执行 CPU 动态 INT8 量化
python3 scripts/prepare_csc_model.py \
  --out-dir ./data/models/macbert4csc \
  --mirror hf-mirror \
  --model-id shibing624/macbert4csc-base-chinese

# 或通过 ModelScope / 官方 HuggingFace 导出
python3 scripts/prepare_csc_model.py --out-dir ./data/models/macbert4csc --mirror modelscope
python3 scripts/prepare_csc_model.py --out-dir ./data/models/macbert4csc --mirror hf --no-quantize-int8
```

### 2.2 完全离线 / 局域网目录拷贝与 SHA-256 自检

在联网机器导出完成后，将整个目录（含 `model.onnx`、`tokenizer.json`/`vocab.txt` 及自动生成的 `manifest.json` 或自定义 `sha256sums.txt`）拷入内网介质，在目标离线机器执行：

```bash
# 离线拷贝、校验 SHA-256 并生成/更新目标目录 manifest.json
python3 scripts/prepare_csc_model.py \
  --local-source /path/to/offline_macbert4csc \
  --out-dir ./data/models/macbert4csc

# 仅执行文件完整性与 SHA-256 复验（不修改任何文件）
python3 scripts/prepare_csc_model.py --verify-only --out-dir ./data/models/macbert4csc
```

安全与校验行为：
- 若缺少 `model.onnx` 或同时缺少 `tokenizer.json` 与 `vocab.txt`，或文件大小为 0 字节，立即报错并以非零状态退出；
- 若源目录包含 `sha256sums.txt` 或 `manifest.json`，脚本在拷贝前先完成全量 SHA-256 校验，任何哈希不匹配均会中止并避免写入损坏文件；
- 自动拦截越界软链接与 `../` 路径穿越。

---

## 3. 服务启动方式、CLI 参数与环境变量完整对照

完成前端构建后，FastAPI 会自动检测并托管 `frontend/dist/`，单命令启动后访问 `http://127.0.0.1:8000` 即可使用（支持 `python -m app` 与 `report-workbench` 两种等价入口）。

### 3.1 常用运行模式

```bash
# 1. 标准模式（离线审校 + 可选云端/本地大模型）
report-workbench --host 127.0.0.1 --port 8000 --data-dir ./data

# 2. 涉密纯离线模式（代码层强制拦截一切 LLM 调用与连通性测试，返回 HTTP 403）
report-workbench --offline-only --port 8000 --data-dir ./data
# 或通过环境变量：WORKBENCH_OFFLINE_ONLY=1 report-workbench

# 3. 仅本机/内网大模型模式（放行回环与 RFC1918/ULA 地址，DNS 解析后逐一校验全部 IP，拦截公网与云元数据地址）
report-workbench --lan-llm-only --port 8000 --data-dir ./data
# 或通过环境变量：WORKBENCH_LAN_LLM_ONLY=1 report-workbench
```

### 3.2 CLI 参数与环境变量完整对照

所有参数与 `backend/app/__main__.py` 保持 1:1 一致：

| CLI 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--host` | `WORKBENCH_HOST` | `127.0.0.1` | 服务监听地址 |
| `--port` | `WORKBENCH_PORT` | `8000` | 服务监听端口（`1`–`65535`） |
| `--data-dir` | `WORKBENCH_DATA_DIR` | `./data` | 本地数据目录（`workbench.db`、`secret.key`、`uploads/`、`exports/`、`models/`） |
| `--offline-only` | `WORKBENCH_OFFLINE_ONLY` | `false` | 涉密纯离线硬锁；代码层强制拒绝一切 LLM 请求与连通性测试（HTTP `403`） |
| `--lan-llm-only` | `WORKBENCH_LAN_LLM_ONLY` | `false` | 限制 LLM 端点仅可访问回环与 RFC1918/ULA 内网地址（校验全部 DNS 解析结果 IP） |
| `--max-upload-mb` | `WORKBENCH_MAX_UPLOAD_MB` | `20` | 单文件上传大小上限（单位 MiB，默认 `20971520` 字节） |
| `--static-dir` | `WORKBENCH_STATIC_DIR` | 自动检测 `frontend/dist` | 指定前端静态产物目录 |
| `--no-libreoffice-preview` | `WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW` | `true`（默认开启探测） | 禁用 LibreOffice 1:1 PDF 预览探测与转换；环境变量设 `0/false/off` 同样禁用 |
| `--libreoffice-bin` | `WORKBENCH_LIBREOFFICE_BIN` | 自动探测 PATH 与常见安装路径 | 显式指定 `soffice` 可执行文件路径 |
| `--libreoffice-timeout` | `WORKBENCH_LIBREOFFICE_TIMEOUT` | `60` | LibreOffice 单次转换超时时间（正整数，单位秒） |
| `--disable-csc` | `WORKBENCH_CSC_ENABLED` | `true`（有权重时自动激活） | 禁用本地离线 ONNX `MacBERT4CSC` 引擎；环境变量设 `0/false/off` 同样禁用 |
| `--csc-model-dir` | `WORKBENCH_CSC_MODEL_DIR` | `<data-dir>/models/macbert4csc` | 指定本地 MacBERT4CSC ONNX 模型权重目录 |
| `--version` | — | — | 打印 `report-workbench 1.1.1` 并退出 |

> 布尔环境变量严格接受 `1/true/yes/y/on` 与 `0/false/no/n/off`，非法值将立即报错退出，防止安全配置静默失效。

### 3.3 启动后健康检查

```bash
curl -i http://127.0.0.1:8000/api/v1/health
```

响应头包含 `X-WordCheck-API: 1`，响应体示例：

```json
{
  "status": "ok",
  "version": "1.1.1",
  "offline_only": false,
  "lan_llm_only": false,
  "max_upload_bytes": 20971520,
  "libreoffice_available": false,
  "libreoffice_version": null,
  "csc_enabled": true,
  "csc_model_ready": false,
  "csc_model_dir": "data/models/macbert4csc"
}
```

也可在 Web 界面 **「模型与历史记录」→「可选本地引擎状态」** 卡片中实时查看 LibreOffice 与 `MacBERT4CSC` 就绪状态及排错提示。

---

## 4. OpenAI v1 大模型接入与本地可逆脱敏

可在 Web 界面 **「模型与历史记录」** 页面或通过 REST API 配置任意兼容 OpenAI Chat Completions v1 协议的模型端点。API Key 使用本地 Fernet 密钥（`<data-dir>/secret.key`）加密存储于 SQLite，接口响应仅返回脱敏掩码 `api_key_masked`。

### 4.1 示例 A：接入本机 Ollama（推荐配合 `--lan-llm-only` 与本地脱敏）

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

### 4.2 示例 B：接入云端 OpenAI 兼容服务（标准模式）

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

### 4.3 本地可逆脱敏机制

- 发起混合审校（`mode: "hybrid"`）时默认开启 `use_desensitize: true`。
- 内置 3 条常用正则规则（IPv4 地址 `IP`、电子邮箱 `EMAIL`、中国大陆手机号 `PHONE`），可在 **「规则包与脱敏」** 页面新增客户名称、项目代号、设备型号等精确词或正则规则，并支持实时测试「脱敏 → 还原」效果。
- **IPv4 防四级章号与版本号误杀（`v1.1.1`）**：内置 `builtin_ipv4` 规则结合块级标题结构与数值/网络语境双重校验，自动豁免 `1.2.4.1`~`1.8.4.3` 等四级章节号和版本号，保持真实 IPv4 100% 脱敏还原；升级已有 `workbench.db` 时平滑生效且不覆盖用户手动修改的规则。
- 送往大模型前敏感文本被替换为可逆占位符（如 `[[ORG_01]]`、`[[IP_01]]`），模型返回意见后在本地按会话映射表无损还原；审校前可调用 `POST /api/v1/sessions/{session_id}/desensitize-preview` 预览脱敏前后对比。

---

## 5. 三模式文档审校视图与高置信一键采纳

工作台主区域根据文档格式与本机能力提供最多三种视图，按需懒加载分包且与右侧问题列表双向联动：

1. **「原版纸面」**（`.docx` 默认视图）
   - 后端通过 `GET /api/v1/sessions/{session_id}/preview.docx` 生成无损预览副本，**始终保持用户上传原稿 `source_path` 一字不动**；
   - 自动将旧版 Word VML 嵌入图（`<w:pict><v:shape><v:imagedata>`）规范化为标准 DrawingML（`<w:drawing>/<a:blip>`），并在检测到 LibreOffice 时可将 EMF/WMF 矢量元文件转换为 PNG 以提升浏览器还原度；
   - 前端基于本地打包的 `docx-preview` 呈现纸面排版并叠加跨 Run 可点击三色波浪线；采用缩放感知两段校准容器滚动（`scrollHelper`）与落位脉冲高亮，确保数十页超长文档在任意缩放下定位零漂移，并支持超宽多列表格完整横向滚动与单块局部刷新。
2. **「精简审校」**（`.docx` / `.md` / `.txt` / `.pdf` 全格式通用）
   - 按结构化段落、标题、表格单元格呈现文档，内联显示从 `GET /api/v1/sessions/{session_id}/media/{media_name}` 加载的文档图片并支持点击放大；
   - 支持直接采纳/忽略/加白、双坐标系手工改写、单段即时重检及完整 Undo/Redo。
3. **「1:1 打印版 (PDF)」**（`.docx` 可选增强；`.pdf` 原文件则始终显示「原版 PDF」）
   - 当本机未安装 LibreOffice 或传入 `--no-libreoffice-preview` 时，`/api/v1/health` 返回 `libreoffice_available: false`，前端自动隐藏该标签页（直接请求 `/preview.pdf` 返回 HTTP `503`），不影响其他视图；
   - 安装 LibreOffice 并重启服务后自动解锁该标签页，通过独立临时用户目录（`-env:UserInstallation=...`）与按编辑游标缓存机制调用 `soffice --headless --convert-to pdf`，并使用本地打包 PDF.js Worker 零外链渲染。

### 一键采纳高置信规则项安全契约（`v1.1.1`）

- 前后端共用严格对称的批量采纳判定规则，仅对确定性高置信规则（如硬规范单位/标点、显式易错词规则、双来源合并项及双证据真词同音 `confidence >= 0.90`）开放一键批量采纳；
- 自动排除易混概念（`confused_concept`）以及单源启发式词库/模型猜测（`lexicon_indoc_homophone`、`lexicon_indoc_fuzzy_pinyin`、`lexicon_fuzzy_pinyin`、`lexicon_edit_distance`、`offline_csc_homophone` 及单证据 `0.86` 项），这些条目仍会在右侧列表高亮保留供人工确认；
- 前端按钮展示准确的可采纳条数与分类汇总提示，防止批量操作误改正常正文。

---

## 6. 四级离线与混合审校引擎说明

1. **Layer 1 · 本地词库、内置易错表与冷启动 A+B 双轨自洽挖掘（毫秒级离线）**
   - 内置 300+ 高置信度技术/工程/公文易错词库（规避高频正常词冲突）；
   - 支持导入历史优秀报告按行业标签（Tag）沉淀专业术语、易错规则与固定搭配，数据库词库对 `k=2/3` 词条启用边界切词与虚词阻断护栏；
   - **冷启动 A+B 双轨门控（`v1.1.1`）**：即使在全新空历史词库下，文档内高频词覆盖层也分为「轨道 B：上下文强门控通道（双字/真词及 2 字 OOV 同音，如由上下文高频词「涂敷」稳定捕获「电极屠夫工艺」→「涂敷」）」与「轨道 A：高纯度领域长词零切界 OOV 通道（3~6 字）」，配合碎片包含剪枝、复合词合法同音对差异保护与高频真词单证据护栏，大幅压降跨词界误报。
2. **Layer 1.5 · 本地离线 ONNX `MacBERT4CSC`（可选纯 CPU 增强）**
   - 仅当安装 `.[csc]` 且权重目录校验就绪时参与离线/混合审校；
   - 通过四重门控（高置信概率与边际差值、同音/近音/形近字校验、专业术语/白名单/共享行业标准号/受保护域/目录屏蔽、置信度分级）严格抑制过度改写。
3. **Layer 2 · 工程硬规范引擎（离线）**
   - 多级标题自动编号与显式章节编号连续性检查；
   - 兼容中文报告常见的空格分隔图/表题注与正文引用（如 `图2.2-1`、`图 2.2-2`、`图 3.1-1`、`表 10.1-1`），并自动豁免目录项（如 `TOC` 样式 / `PAGEREF` 域生成的 `15 附表\t90`）；
   - **表格单元格级跨段落括号平衡（`v1.1.1`）**：按 `(table_idx, row_idx, col_idx)` 聚合单元格内多段落检查成对括号，消除跨行误报同时保留真实未闭合错误；复用共享国内行业标准前缀常量模块（`standard_prefixes.py`）；
   - 全篇术语一致性、SI/工程单位大小写（如 `Mpa` → `MPa`）与中英文标点规范校验。
4. **Layer 3 · OpenAI v1 兼容大模型深度语义审校（可选）**
   - 支持本机 Ollama、内网 vLLM/OneAPI 或云端兼容端点，默认开启本地可逆脱敏；
   - 分块审校自动跳过 `is_toc` 目录块以节省 Token 与耗时，并在脱敏后注入经碎片剪枝净化的文档 Top-30 核心领域术语上下文，同时支持跨章节摘要指标一致性核查。

---

## 7. 交付导出模式与支持文档格式对照

### 7.1 4 种核心导出模式 + 纯文本回写

所有导出统一通过界面导出菜单或接口 `GET /api/v1/sessions/{session_id}/export?mode=<mode>` 触发：

| 模式 | `mode` 查询参数 | 输出文件命名 | 适用输入格式 | 正文改动 | Word 批注范围 | 典型交付场景 |
| --- | --- | --- | --- | --- | --- | --- |
| **Mode 1 · 修改版 Word** | `modified_docx` | `<文件名>_修改版.docx` | `.docx` | 应用所有已采纳与手工编辑（Run 级无损回写，保护域与样式） | 不新增批注 | 审校确认完毕，直接输出终稿 |
| **Mode 2 · 修改版含批注** | `commented_edited_docx` | `<文件名>_修改版含批注.docx` | `.docx` | 应用 Mode 1 全部正文修改 | 仅对剩余 **待处理（`pending`）** 问题在当前位置插入原生 Word 批注 | 先修明显错误，疑难/待讨论项留批注交作者复核 |
| **Mode 3 · 原稿批注版** | `commented_original_docx` | `<文件名>_原稿批注版.docx` | `.docx` | **保持原稿一字不动** | 在原稿坐标上对全部 **待处理（`pending`）与已采纳（`accepted`）** 问题插入批注（含处理状态标记） | 严格留痕复审、第三方评审反馈，不直接改动作者原稿 |
| **Mode 4 · 审校意见汇总** | `summary_xlsx` / `summary_md` | `<文件名>_审校意见汇总.xlsx` / `.md` | `.docx` / `.md` / `.txt` / `.pdf` | 不修改原文件 | —（输出结构化意见清单：章节位置、原文、建议、分类、级别、来源、理由、状态） | 归档审查记录、PDF 只读审校交付、跨团队问题跟踪 |
| **纯文本修改版**（补充） | `modified_text` | `<文件名>_修改版.md` / `.txt` | `.md` / `.txt` / `.docx`（不支持 `.pdf`） | 输出当前已修改的纯文本 / Markdown 内容 | — | Markdown 或纯文本技术报告回写交付 |

### 7.2 支持文档格式说明

| 格式 | 支持状态 | 说明 |
| --- | --- | --- |
| `.docx` | 完整支持 | 支持段落、多级标题自动编号解析（`numbering.xml` / `styles.xml`）、DrawingML/VML 图片预览与提取、表格单元格、Word 域/修订保护、三模式视图与 Mode 1/2/3/4 全部导出 |
| `.md` / `.markdown` | 完整支持 | 自动识别 ATX 标题、段落与代码块围栏；支持在线编辑、`modified_text` 与 Mode 4 汇总导出 |
| `.txt` | 完整支持 | 自动识别 UTF-8（含 BOM）与 GB18030 编码；支持在线编辑、`modified_text` 与 Mode 4 汇总导出 |
| `.pdf` | 只读审校 | 基于 PyMuPDF 提取文本层并按页建块，支持本地 PDF.js 原版预览、审校与 Mode 4（`.xlsx`/`.md`）导出；若平均每页有效字符少于 15 字将自动提示疑似扫描件（当前版本不含 OCR） |
| `.doc` / `.wps` | 暂不支持 | 旧版二进制格式会返回明确提示，请先在 Microsoft Word 或 WPS Office 中另存为 `.docx` 后导入 |

---

## 8. 反向代理与 SSE / JSON 轮询兼容性

在企业内网 Nginx、宝塔、WAF 或网关后部署时，部分代理默认缓冲或阻断 `text/event-stream` 长连接。工作台内置了双通道自动容错机制：

- **统一身份响应头 `X-WordCheck-API: 1`**：所有 `/api` 与 `/api/*` 响应（含正常响应、SSE 流与 4xx/5xx 业务错误）均携带该响应头；前端可据此准确区分“真实后端返回的 403/404 业务错误”与“反向代理/网关拦截的 HTML 错误页”。
- **SSE → JSON 轮询无缝自动降级**：
  - 发起审校时，前端首先尝试 `POST /api/v1/sessions/{session_id}/review/stream`（后端附带 `Cache-Control: no-cache` 与 `X-Accel-Buffering: no`）；
  - 若代理不支持流式输出、返回网关拦截状态码或缺少 `X-WordCheck-API: 1`，前端立即平滑切换至普通短连接 JSON 任务模式：`POST /api/v1/sessions/{session_id}/review/start` 启动后台任务，并通过 `GET /api/v1/sessions/{session_id}/review/status?job_id=<id>&after=<cursor>` 增量拉取进度与问题，且在当前页面会话内自动锁存轮询模式，避免重复探测失败。
- **可选 Nginx 原生透传 SSE 配置片段**（推荐同时调大上传体积以匹配 `--max-upload-mb`）：

```nginx
server {
    listen 80;
    server_name wordcheck.internal;

    client_max_body_size 50m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";

        # 关闭响应缓冲以原生透传 SSE 实时进度（即便未配置，前端也会自动降级为 JSON 轮询）
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 300s;
    }
}
```

---

## 9. 开发调试、自动化测试与零 CDN 校验

### 9.1 前后端分离开发模式

```bash
# 安装开发依赖（pytest、httpx）
pip install -e ".[dev]"

# 终端 1：启动后端 API（默认允许 localhost:5173 / 127.0.0.1:5173 CORS）
python -m app --port 8000

# 终端 2：启动 Vite 前端热更新服务器
cd frontend && npm run dev
```

### 9.2 运行全量测试、分包构建与零 CDN 校验

```bash
# 后端全量测试（含严格警告检查）
pytest -W error backend/tests -v

# 前端 TypeScript 类型检查、单测与按需分包生产构建（无 > 500 kB 主包告警）
cd frontend
npx tsc --noEmit
npx vitest run
npm run build
cd ..

# 校验构建产物零公网 CDN 外链（预期输出 ZERO_CDN_OK）
rg -n "https?://(cdn|fonts\.googleapis|unpkg|jsdelivr)" frontend/dist || echo "ZERO_CDN_OK"
```

---

## 10. Windows 桌面安装包与免安装便携版构建与使用

项目支持打包为 Windows 64 位**安装版（`.exe` 安装向导）**与**免安装便携版（`.zip` 解压即用）**，均无需在目标 Windows 电脑预先安装 Python 或 Node.js。启动后统一通过**系统托盘 + 自动打开默认浏览器**运行。

### 10.1 四种分发包命名与选型对照

| 分发包文件名 | 版本与形态 | 数据保存位置与适用场景 |
| --- | --- | --- |
| `WordCheck-<版本>-win64-standard-setup.exe` | 标准离线版 · 安装版 | `%LOCALAPPDATA%\WordCheck\data`；不含 ONNX/CSC 模型，轻量安装、带开始菜单/桌面快捷方式及「涉密纯离线模式」入口 |
| `WordCheck-<版本>-win64-standard-portable.zip` | 标准离线版 · 免安装便携版 | `WordCheck.exe` 所在根目录下的 `data\`；解压双击 `WordCheck.exe` 即用（根目录附 `WordCheck-OfflineOnly.bat`） |
| `WordCheck-<版本>-win64-full-csc-setup.exe` | 完整离线版（含 CSC）· 安装版 | `%LOCALAPPDATA%\WordCheck\data`；内置 CPU 版 `onnxruntime` + INT8 量化 `MacBERT4CSC` 权重，纯断网即启用 Layer 1.5 谐音引擎 |
| `WordCheck-<版本>-win64-full-csc-portable.zip` | 完整离线版（含 CSC）· 免安装便携版 | `WordCheck.exe` 所在根目录下的 `data\`；免安装绿色完整离线版，数据库、上传/导出、日志与临时缓存全部随目录保存 |

> **便携版数据隔离机制**：便携版根目录包含 `portable.flag` 标记文件。`WordCheck.exe` 检测到该文件后，自动将 SQLite 数据库（`workbench.db`）、`secret.key`、上传文档（`uploads/`）、导出文件（`exports/`）、运行日志（`logs/wordcheck.log`）以及 Python/`jieba` 临时缓存（`tmp/`）全部保存在 `WordCheck.exe` 所在根目录的 `data\` 文件夹中，不写入系统 `AppData`。请将便携版解压至具备写入权限的目录（如桌面、D 盘或 U 盘），勿放在 `Program Files` 只读目录。
>
> **安装版升级与切换**：标准安装版与完整离线安装版共享同一 `AppId` 与 `%LOCALAPPDATA%\WordCheck\data`，覆盖安装或相互切换版本时自动清理旧版程序文件与旧模型，**绝不删除用户本地数据**。

### 10.2 使用 GitHub Actions 自动构建（推荐）

工作流文件位于 `.github/workflows/build-windows.yml`，支持两种触发方式：

1. **推送版本标签自动构建并发布 Release**：
   ```bash
   git tag v1.1.1
   git push origin v1.1.1
   ```
   工作流将依次完成：① 后端单测 + 前端类型检查/单测/零 CDN 生产构建；② 导出并缓存 INT8 量化 `MacBERT4CSC` ONNX 模型；③ 在 `windows-latest` 上并行打包 `standard` 与 `full-csc` 两个版本，分别对安装版与便携版执行真实 `--smoke-test` 校验（含验证便携版自动写入 exe 根目录 `data/workbench.db`），同时产出 `.exe` 安装包与 `.zip` 免安装便携包；④ 自动创建 GitHub Release 并上传全部 4 个分发包与 `SHA256SUMS.txt`。
2. **GitHub 页面手动触发（`workflow_dispatch`）**：
   在仓库 **Actions → Build Windows Packages → Run workflow** 中可自由勾选是否构建标准版、完整离线版、安装版（`.exe`）、便携版（`.zip`），以及是否自动创建/更新 GitHub Release；即使不发布 Release，也可直接在当次运行的 **Artifacts** 中下载全部产物。

### 10.3 在 Windows 本机手动一键构建

在已安装 Python 3.11+、Node.js 20+ 与 Inno Setup 6（若仅打便携版可加 `-SkipInstaller` 无需 Inno Setup）的 Windows 电脑上：

```powershell
# 1. 构建标准离线版（同步产出安装版 .exe + 便携版 .zip）
pwsh -File scripts/build_windows.ps1 -Edition standard

# 2. 仅构建便携版（无需 Inno Setup）
pwsh -File scripts/build_windows.ps1 -Edition standard -SkipInstaller

# 3. 使用已导出的离线 CSC 模型构建完整离线版（安装版 + 便携版）
pwsh -File scripts/build_windows.ps1 -Edition full-csc -CscModelDir .\data\models\macbert4csc

# 4. 一次性构建全部 4 个包（自动经 hf-mirror 在线导出 INT8 CSC 模型）
pwsh -File scripts/build_windows.ps1 -Edition both -ExportCscOnline -CscMirror hf-mirror
```

产物输出至 `packaging\windows\out\`，同时生成对应的 `.sha256` 校验文件。

---

## 11. 常见排查指引

| 现象 | 排查方式与解决方法 |
| --- | --- |
| 工作台未显示「1:1 打印版 (PDF)」标签页 | 访问 `GET /api/v1/health` 检查 `libreoffice_available`。若为 `false`，请安装 LibreOffice（或运行 `python3 scripts/deploy_setup.py --with-libreoffice --without-csc --skip-base-install --skip-frontend-build`），并确认未设置 `--no-libreoffice-preview` / `WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW=0`，必要时通过 `--libreoffice-bin` 指定 `soffice` 路径后重启服务。 |
| 「模型与历史记录」提示 CSC「已启用 · 模型未就绪」 | 检查是否已安装 `pip install -e ".[csc]"`，并运行 `python3 scripts/prepare_csc_model.py --verify-only --out-dir <model_dir>` 校验 `model.onnx` 与 `tokenizer.json`/`vocab.txt` 完整性。若暂不需要离线 CSC 模型，可直接忽略（引擎会自动平滑退化）或启动时加上 `--disable-csc`。 |
| 「一键采纳高置信规则项」可采纳数量少于待处理总数 | 属于安全设计：为防止批量操作误改正常正文，易混概念（`confused_concept`）及单源启发式规则（如冷启动词库 `lexicon_indoc_*`、模糊音/编辑距离、离线 CSC 及单证据真词同音）不会纳入自动批量采纳，请在右侧列表中逐条审阅确认。 |
| 反向代理后点击审校卡住或报网络错误 | 检查网关是否拦截了 `/api/v1/*` 路径或超时时间过短；可在浏览器开发者工具确认 `/api/v1/health` 响应头包含 `X-WordCheck-API: 1`，并参考第 8 节为 Nginx 关闭 `proxy_buffering` 或确认允许 `/review/start` 与 `/review/status` 请求通过。 |
| 涉密环境下需要确保零外网访问 | 使用 `python -m app --offline-only --data-dir ./data` 启动，并在部署时通过 `--local-csc-source` 或 `--without-csc` 准备环境；验证构建产物零公网 CDN：`rg -n "https?://(cdn\|fonts\.googleapis\|unpkg\|jsdelivr)" frontend/dist \|\| echo "ZERO_CDN_OK"`。 |
