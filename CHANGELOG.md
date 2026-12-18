# Changelog

本项目的所有显著变更都将记录在此文件中。

格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，并且本项目遵循 [语义化版本（Semantic Versioning）](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## [1.1.1] - 2026-12-18

### Changed

- **大模型审校分块与核心术语优化**：`build_review_chunks` 自动跳过 `is_toc` 目录块以减少无效 Token 消耗与审校耗时；复用碎片包含剪枝算法净化注入提示词的 Top-30 核心领域术语列表。
- **前端预览组件按需懒加载与构建分包**：使用 `React.lazy` 按需加载原版 `.docx` 与 PDF 预览组件，并在 Vite/Rollup 配置中通过 `manualChunks` 拆分 `docx-viewer`、`pdf-viewer` 与 `vendor` 产物，消除生产构建 `> 500 kB` 主包体积告警，同时保持零公网 CDN 外链依赖。
- **全栈版本号统一升级至 `1.1.1`**：同步更新 `pyproject.toml`、`backend/app/__init__.py`、`backend/app/models/schemas.py`、`frontend/package.json`、`frontend/package-lock.json`、`frontend/src/App.tsx` 及 `report-workbench --version` / `/api/v1/health` 输出。

### Fixed

- **冷启动词库引擎 A+B 双轨门控重构**：将文档内高频词覆盖层拆分为「上下文强门控通道（双字/真词及 2 字 OOV 同音）」与「高纯度领域长词零切界 OOV 通道（3~6 字）」，引入碎片包含剪枝、复合词合法同音对差异保护、高频真词单证据护栏及数据库词库 `k=2/3` 边界切词与虚词阻断，大幅压降冷启动跨词界误报并稳定保留真实同音错字召回。
- **一键采纳高置信规则项安全契约**：建立前后端严格对称的批量采纳白名单/黑名单契约，将 `confused_concept` 及单源启发式 `lexicon_indoc_*` / 非双源高置信规则移出自动批量采纳范围，并在前端展示可采纳分类汇总与提示，防止批量采纳误改正常正文。
- **原版纸面超长文档定位零漂移**：移除 `.docx` 纸面视图中破坏滚动高度计算的 `content-visibility: auto`，改用缩放感知两段校准容器滚动（`scrollHelper`）与落位脉冲高亮，解决超长多页文档在不同缩放比例下点击问题卡片定位偏移的问题。
- **IPv4 脱敏防四级章号与版本号误杀**：为内置 `builtin_ipv4` 脱敏规则补充块级标题结构与数值/网络语境双重校验，避免 `1.2.4.1`~`1.8.4.3` 等四级章号与版本号被误替换为 IP 占位符，保持真实 IPv4 100% 脱敏还原并平滑兼容既有 SQLite 数据库而不覆盖用户自定义规则。
- **表格跨段括号平衡与行业标准前缀统一**：将硬规范表格括号配对检查升级为按 `(table_idx, row_idx, col_idx)` 聚合的单元格级跨段落括号栈，消除同单元格跨行括号误报并保留真实未闭合错误；抽离共享国内行业标准前缀常量模块（`standard_prefixes.py`）供硬规范、语料挖掘与 CSC 引擎统一复用。
- **原版纸面宽表裁切与历史会话徽章折行**：放宽原版纸面视图横向滚动以完整展示超宽多列表格最右列；为历史会话列表的状态徽章、格式列与时间列补充 `whitespace-nowrap` 单行约束，消除窄屏折行错位。

## [1.1.0] - 2026-12-18

### Added

- **反向代理 SSE/JSON 轮询双通道自动降级**：后端新增 `POST /api/v1/sessions/{session_id}/review/start` 与 `GET /api/v1/sessions/{session_id}/review/status` 后台任务增量游标轮询接口，所有 `/api/*` 响应统一注入 `X-WordCheck-API: 1` 身份头；前端在代理拦截、篡改响应类型或流异常中断时自动平滑降级为短连接 JSON 轮询，并准确区分后端真实 4xx 业务错误（如 `--offline-only` 403）避免误重试。
- **三模式文档审校视图与图片媒体渲染**：
  - **原版纸面视图（`.docx` 默认）**：新增无损预览副本接口 `/preview.docx`（不修改原稿 `source_path`，自动将旧版 VML 图片规范化为标准 DrawingML，检测到 LibreOffice 时可选将 EMF/WMF 矢量图转为 PNG），前端基于本地打包 `docx-preview` 还原纸面排版并叠加跨 Run 三色波浪线高亮与单块局部刷新。
  - **精简审校视图图片支持**：`.docx` 解析器支持提取 DrawingML/VML 图片元数据（含 `<mc:AlternateContent>` 去重）、居中/题注/TOC 样式并保留纯图段落，新增 `/media/{media_name}` 只读流接口与内联图片放大预览。
  - **可选 1:1 打印版（PDF）对照视图**：新增基于本机 LibreOffice（独立临时 `UserInstallation` 目录隔离）的 `/preview.pdf` 转换与缓存服务及本地打包 `pdfjs-dist` Worker 渲染；未安装 LibreOffice 时自动隐藏标签页并优雅降级。
- **离线与混合谐音错别字检测全面升级**：
  - Layer 1 新增空历史词库冷启动下的**文档内高频术语自洽挖掘**与**上下文门控真词谐音检测**通道，内置技术/工程/公文高置信度易错词库扩充至 300+ 条。
  - 新增可选 **Layer 1.5 纯 CPU 离线 ONNX `MacBERT4CSC` 神经谐音纠错引擎**（可选依赖组 `.[csc]`：`onnxruntime` / `tokenizers` / `numpy`），运行期零联网下载，内置置信度与边际概率差值、音形校验及白名单/领域词/标准号/域/目录保护门控，未安装或权重未就绪时自动优雅降级。
  - 强化 Layer 3 大模型默认提示词与审校清单的谐音真词排查要求，并支持在脱敏后注入文档高频核心术语摘要上下文。
- **交互式/非交互式部署向导与离线模型准备工具**：新增零第三方依赖的 `scripts/deploy_setup.py`（自由选择是否安装 LibreOffice 与离线 CSC 模型，支持 `--dry-run`、国内镜像及局域网零 `pip` 离线拷贝）与 `scripts/prepare_csc_model.py`（支持 `hf` / `hf-mirror` / `modelscope` 导出、CPU INT8 量化与离线目录 SHA-256 完整性校验）。
- **新增 CLI/环境变量参数与引擎状态看板**：新增 `--no-libreoffice-preview`、`--libreoffice-bin`、`--libreoffice-timeout`、`--disable-csc`、`--csc-model-dir` 及对应 `WORKBENCH_*` 环境变量；`/api/v1/health` 与「模型与历史记录」页面新增可选本地引擎就绪状态展示。

### Fixed

- **空白分隔图/表题注误杀与目录页码误判**：修复中文图/表题注在空白分隔后首字命中正文动词正则（如 `图2.2-1  中核...`、`图 3.1-1\t  中核...`、`表 10.1-1\t  个人...`）导致的题注漏识及级联悬空/跳号误报；引入图片/表格/居中结构信号并折叠宽空格长度校验；交叉引用扫描自动豁免 `TOC` 目录块与 `PAGEREF` 等受保护域，消除目录页码误报。

## [1.0.0] - 2026-12-17

### Added

- **WPS 风格左右联动审校工作台**：基于 React 19、TypeScript 与 Tailwind CSS v4 的本地 Web 界面，提供左侧文档高亮视图与右侧可筛选问题清单联动，内置「检验工作台」「历史语料与词库」「规则包与脱敏」「模型与历史记录」4 个主视图。
- **多格式文档解析**：完整支持 `.docx`（解析 `numbering.xml` / `styles.xml` 多级自动编号、表格单元格、Word 域保护与已有修订痕迹只读识别）、`.md` / `.markdown`、`.txt`（自动识别 UTF-8 与 GB18030），以及文本层 `.pdf` 只读审校（含疑似扫描件提示）；上传旧版 `.doc` / `.wps` 时提供明确转换引导。
- **双坐标系原位编辑与撤销/重做**：维护块级实时坐标与原稿不可变双坐标映射，支持逐条采纳/忽略/加入白名单、高置信度批量采纳、双击手工修改、单段重检及完整 Undo/Redo 历史，避免同段多次修改导致高亮偏移漂移。
- **三层渐进式审校引擎**：
  - **Layer 1（本地离线词库与历史语料引擎）**：内置技术文档高频易错词基线，支持导入历史定稿报告自动挖掘专业术语与二元搭配（Aho-Corasick + `jieba` + `pypinyin` 拼音与编辑距离检测），支持多对多词库分组标签（Tag）、CSV/JSON 批量导入导出及审校反馈闭环沉淀。
  - **Layer 2（离线工程硬规范引擎）**：检测章节与图表编号跳号/重号、正文交叉引用断链、全篇术语与英文缩写一致性、SI/工程单位大小写规范，以及中英文标点与全半角混用。
  - **Layer 3（可选 OpenAI v1 兼容大模型语义审校）**：兼容云端 OpenAI 接口及本机/内网 Ollama、vLLM 等端点，按章节智能分块并通过 SSE 流式推送进度与审核意见，支持中途取消、多引擎结果去重合并及跨章节摘要指标一致性核查。
- **场景规则包（Review Profiles）**：支持按报告类型独立配置硬规则开关、多对多关联词库分组（含默认反哺主分组）及自定义大模型审核提示词清单。
- **多模式交付导出**：支持导出修改版 `.docx`（`modified_docx`，Run 级 XML 无损回写保护排版与域结构）、修改版含剩余待处理问题原生 Word 批注（`commented_edited_docx`）、原稿一字不改加全量问题批注（`commented_original_docx`）、审校意见汇总表（`summary_xlsx` / `summary_md`）及纯文本修改版（`modified_text`）。
- **单端口本地交付与持久化**：FastAPI 后端自动托管前端生产静态产物，提供 `report-workbench` CLI 与 `python -m app` 两种启动入口及 `/api/v1/health` 健康检查；会话、词库、规则包与操作历史持久化至本地 SQLite（WAL 模式）。

### Security

- **双轨离线硬隔离**：支持 `--offline-only`（`WORKBENCH_OFFLINE_ONLY`）涉密纯离线硬锁，代码层强制拦截一切大模型调用与连通性测试（HTTP `403`）；支持 `--lan-llm-only`（`WORKBENCH_LAN_LLM_ONLY`）限制仅可访问回环与 RFC1918/ULA 内网地址，并在 DNS 解析后逐一校验全部返回 IP 以拦截公网及云元数据地址。
- **本地可逆脱敏网关**：发送至大模型前按内置正则（IPv4、电子邮箱、中国大陆手机号）与自定义精确词/正则规则替换为占位符，返回建议后在本地按会话映射表无损还原，支持发送前脱敏预览。
- **凭据加密与文件边界防护**：大模型 API Key 使用本地 Fernet 密钥（`<data-dir>/secret.key`）加密落盘，接口响应仅返回脱敏掩码；上传文件实施路径穿越校验与单文件大小上限控制（默认 20 MiB）；前端构建产物零公网 CDN 外链依赖。

[Unreleased]: https://github.com/Lord2333/WordCheck/compare/v1.1.1...HEAD
[1.1.1]: https://github.com/Lord2333/WordCheck/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/Lord2333/WordCheck/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/Lord2333/WordCheck/releases/tag/v1.0.0
