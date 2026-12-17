# Changelog

本项目的所有显著变更都将记录在此文件中。

格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，并且本项目遵循 [语义化版本（Semantic Versioning）](https://semver.org/lang/zh-CN/)。

## [Unreleased]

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

<!--
项目关联 Git 仓库并创建版本标签后，可在此维护版本对比链接：
[Unreleased]: https://github.com/<owner>/<repo>/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/<owner>/<repo>/releases/tag/v1.0.0
-->
