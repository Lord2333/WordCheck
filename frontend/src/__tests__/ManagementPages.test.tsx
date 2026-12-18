import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DocxOriginalPaneProps } from "../components/DocxOriginalPane";
import type { PdfPreviewPaneProps } from "../components/PdfPreviewPane";

vi.mock("../components/DocxOriginalPane", () => ({
  DocxOriginalPane: (props: DocxOriginalPaneProps) => (
    <div data-testid="mock-docx-original-pane" data-session-id={props.sessionId}>
      原版纸面预览 ({props.sessionId})
    </div>
  ),
}));

vi.mock("../components/PdfPreviewPane", () => ({
  PdfPreviewPane: (props: PdfPreviewPaneProps) => (
    <div data-testid="mock-pdf-preview-pane" data-session-id={props.sessionId}>
      PDF 预览 ({props.sessionId})
    </div>
  ),
}));

import App from "../App";
import { ApiError, apiClient } from "../api/client";
import type {
  ConfusionRule,
  CorpusDocument,
  DesensitizeRule,
  LexiconTag,
  LexiconTerm,
  LlmEndpoint,
  ReviewProfile,
  RuntimeStatus,
  SessionDetail,
  SessionSummary,
  TermCollocation,
} from "../api/types";
import { CorpusLexiconPage } from "../pages/CorpusLexiconPage";
import { ProfilesDesensitizePage } from "../pages/ProfilesDesensitizePage";
import { SettingsHistoryPage } from "../pages/SettingsHistoryPage";

const MOCK_TAGS: LexiconTag[] = [
  {
    id: "global",
    name: "全局通用",
    description: "内置全局词库",
    is_builtin_global: true,
    created_at: "2026-12-17T00:00:00Z",
  },
  {
    id: "tag_power",
    name: "电力工程",
    description: "变电站与配网专业术语",
    is_builtin_global: false,
    created_at: "2026-12-17T00:01:00Z",
  },
];

const MOCK_TERMS: LexiconTerm[] = [
  {
    id: "term_1",
    term: "绝缘配合",
    pinyin_full: "jueyuanpeihe",
    pinyin_initials: "jyph",
    term_type: "manual_standard",
    frequency: 18,
    doc_frequency: 4,
    tag_id: "tag_power",
    note: "标准电力术语",
    is_active: true,
    updated_at: "2026-12-17T00:02:00Z",
  },
  {
    id: "term_noise",
    term: "详见附图",
    pinyin_full: "xiangjianfutu",
    pinyin_initials: "xjft",
    term_type: "auto_mined",
    frequency: 5,
    doc_frequency: 2,
    tag_id: "tag_power",
    note: "",
    is_active: true,
    updated_at: "2026-12-17T00:03:00Z",
  },
];

const MOCK_CONFUSIONS: ConfusionRule[] = [
  {
    id: "conf_1",
    wrong_text: "组健",
    canonical_text: "组件",
    rule_kind: "typo",
    context_keywords: ["系统", "核心"],
    explanation: "常见同音错别字",
    severity: "error",
    tag_id: "global",
    source: "manual",
    is_active: true,
    updated_at: "2026-12-17T00:04:00Z",
  },
];

const MOCK_COLLOCATIONS: TermCollocation[] = [
  {
    id: "col_1",
    left_term: "绝缘",
    right_term: "配合",
    frequency: 12,
    tag_id: "tag_power",
    updated_at: "2026-12-17T00:05:00Z",
  },
];

const MOCK_DOCUMENTS: CorpusDocument[] = [
  {
    id: "doc_1",
    filename: "2025年变电站可研报告.docx",
    file_hash_sha256: "a1b2c3d4e5f67890abcdef1234567890",
    tag_id: "tag_power",
    char_count: 15200,
    term_extracted_count: 34,
    created_at: "2026-12-17T00:06:00Z",
  },
];

const MOCK_PROFILES: ReviewProfile[] = [
  {
    id: "default",
    name: "默认技术报告规则包",
    description: "适用于通用技术方案与交付报告",
    enabled_rules: {
      numbering_and_refs: true,
      term_consistency: true,
      undefined_acronym: false,
      unit_casing: true,
      punctuation_and_width: true,
    },
    llm_system_prompt: "请严谨检查技术报告中的语病与逻辑问题。",
    llm_checklist: ["语病与指代检查", "术语一致性检查"],
    is_default: true,
    tag_ids: ["global"],
    primary_tag_id: "global",
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
  },
  {
    id: "prof_power",
    name: "电力专项规则包",
    description: "电力系统可研报告专项审校",
    enabled_rules: {
      numbering_and_refs: true,
      term_consistency: true,
      undefined_acronym: true,
      unit_casing: true,
      punctuation_and_width: true,
    },
    llm_system_prompt: "重点审核电力参数与单位。",
    llm_checklist: ["电压等级与单位核对"],
    is_default: false,
    tag_ids: ["global", "tag_power"],
    primary_tag_id: "tag_power",
    created_at: "2026-12-17T00:01:00Z",
    updated_at: "2026-12-17T00:01:00Z",
  },
];

const MOCK_DESENSITIZE_RULES: DesensitizeRule[] = [
  {
    id: "des_1",
    name: "客户单位名称",
    match_type: "exact",
    pattern: "星辰科技",
    category: "CLIENT",
    is_active: true,
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
  },
  {
    id: "builtin_ipv4",
    name: "IPv4 地址",
    match_type: "regex",
    pattern: "\\b(?:\\d{1,3}\\.){3}\\d{1,3}\\b",
    category: "IP",
    is_active: true,
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
  },
];

const MOCK_ENDPOINTS: LlmEndpoint[] = [
  {
    id: "ep_1",
    name: "内网 DeepSeek 网关",
    base_url: "http://192.168.10.20:8000/v1",
    api_key_masked: "sk-****9f3a",
    model: "deepseek-chat",
    temperature: 0.1,
    max_chunk_chars: 3000,
    concurrency: 2,
    timeout_sec: 60,
    is_default: true,
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
  },
];

const MOCK_SESSIONS: SessionSummary[] = [
  {
    id: "sess_docx_1",
    title: "电网架构评审报告",
    filename: "电网架构评审报告.docx",
    file_format: "docx",
    profile_id: "default",
    mode: "offline",
    status: "reviewed",
    has_tracked_changes: false,
    warnings: [],
    block_count: 42,
    issue_count: 9,
    pending_issue_count: 3,
    created_at: "2026-12-17T01:00:00Z",
    updated_at: "2026-12-17T02:30:00Z",
  },
  {
    id: "sess_pdf_2",
    title: "测试记录只读稿",
    filename: "测试记录只读稿.pdf",
    file_format: "pdf",
    profile_id: "default",
    mode: "offline",
    status: "reviewed",
    has_tracked_changes: false,
    warnings: [],
    block_count: 10,
    issue_count: 2,
    pending_issue_count: 2,
    created_at: "2026-12-17T01:10:00Z",
    updated_at: "2026-12-17T02:40:00Z",
  },
];

const OFFLINE_STATUS: RuntimeStatus = {
  status: "ok",
  version: "1.1.1",
  offline_only: true,
  lan_llm_only: false,
  max_upload_bytes: 20 * 1024 * 1024,
};

const LAN_ONLY_STATUS: RuntimeStatus = {
  status: "ok",
  version: "1.1.1",
  offline_only: false,
  lan_llm_only: true,
  max_upload_bytes: 20 * 1024 * 1024,
};

function buildSessionDetail(id: string): SessionDetail {
  return {
    id,
    title: "电网架构评审报告",
    filename: "电网架构评审报告.docx",
    file_format: "docx",
    profile_id: "default",
    mode: "offline",
    status: "reviewed",
    has_tracked_changes: false,
    warnings: [],
    tables: [],
    blocks: [
      {
        block_id: "b0",
        block_type: "paragraph",
        order_index: 0,
        heading_level: null,
        auto_number_prefix: null,
        original_text: "变电站系统运行稳定。",
        text: "变电站系统运行稳定。",
        editable: true,
        protected_spans: [],
        source_meta: {},
        page_number: null,
      },
    ],
    issues: [],
    can_undo: false,
    can_redo: false,
    edit_cursor: 0,
    failed_chunks: [],
    created_at: "2026-12-17T01:00:00Z",
    updated_at: "2026-12-17T02:30:00Z",
  };
}

describe("Management Pages & App Shell (Task 11)", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(apiClient, "listTags").mockResolvedValue(MOCK_TAGS);
    vi.spyOn(apiClient, "listTerms").mockResolvedValue(MOCK_TERMS);
    vi.spyOn(apiClient, "listConfusions").mockResolvedValue(MOCK_CONFUSIONS);
    vi.spyOn(apiClient, "listCollocations").mockResolvedValue(MOCK_COLLOCATIONS);
    vi.spyOn(apiClient, "listCorpusDocuments").mockResolvedValue(MOCK_DOCUMENTS);
    vi.spyOn(apiClient, "listProfiles").mockResolvedValue(MOCK_PROFILES);
    vi.spyOn(apiClient, "listDesensitizeRules").mockResolvedValue(MOCK_DESENSITIZE_RULES);
    vi.spyOn(apiClient, "listEndpoints").mockResolvedValue(MOCK_ENDPOINTS);
    vi.spyOn(apiClient, "listSessions").mockResolvedValue(MOCK_SESSIONS);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("supports 5 corpus tabs, profile M:N tag binding, live desensitize test, and offline_only lockout in settings", async () => {
    const user = userEvent.setup();

    // 1. CorpusLexiconPage renders and switches across all 5 tabs
    const { unmount: unmountCorpus } = render(<CorpusLexiconPage />);

    const tabNames = [
      "词库分组",
      "专业术语与白名单",
      "易错词与易混概念表",
      "高频搭配统计",
      "已入库历史报告",
    ];
    for (const name of tabNames) {
      expect(await screen.findByRole("tab", { name: new RegExp(name) })).toBeInTheDocument();
    }

    // Tab 1: 词库分组 (default or clicked)
    await user.click(screen.getByRole("tab", { name: /词库分组/ }));
    expect(await screen.findByRole("heading", { name: "全局通用" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "电力工程" })).toBeInTheDocument();
    expect(screen.getByText("受保护不可删")).toBeInTheDocument();

    // Tab 2: 专业术语与白名单
    await user.click(screen.getByRole("tab", { name: /专业术语与白名单/ }));
    expect(await screen.findByText("绝缘配合")).toBeInTheDocument();

    // Tab 3: 易错词与易混概念表
    await user.click(screen.getByRole("tab", { name: /易错词与易混概念表/ }));
    expect(await screen.findByText("组健")).toBeInTheDocument();
    expect(screen.getByText("组件")).toBeInTheDocument();

    // Tab 4: 高频搭配统计
    await user.click(screen.getByRole("tab", { name: /高频搭配统计/ }));
    expect(await screen.findByText("绝缘")).toBeInTheDocument();
    expect(screen.getByText("配合")).toBeInTheDocument();

    // Tab 5: 已入库历史报告
    await user.click(screen.getByRole("tab", { name: /已入库历史报告/ }));
    expect(await screen.findByText("2025年变电站可研报告.docx")).toBeInTheDocument();

    unmountCorpus();

    // 2. ProfilesDesensitizePage supports M:N tag binding + primary tag + live desensitize test
    const updateProfileSpy = vi
      .spyOn(apiClient, "updateProfile")
      .mockResolvedValue({
        ...MOCK_PROFILES[0],
        tag_ids: ["global", "tag_power"],
        primary_tag_id: "tag_power",
      });

    const testDesensitizeSpy = vi
      .spyOn(apiClient, "testDesensitizeRules")
      .mockResolvedValue({
        masked_text: "[[CLIENT_01]]服务器 [[IP_01]] 运行正常。",
        restored_text: "星辰科技服务器 10.20.30.40 运行正常。",
        mappings: [
          { placeholder: "[[CLIENT_01]]", original: "星辰科技", category: "CLIENT" },
          { placeholder: "[[IP_01]]", original: "10.20.30.40", category: "IP" },
        ],
        total_hits: 2,
      });

    const { unmount: unmountProfiles } = render(<ProfilesDesensitizePage />);

    // Default profile is selected initially; bind second tag "电力工程" and set as primary
    const powerTagCheckbox = await screen.findByLabelText("关联词库分组 电力工程");
    await user.click(powerTagCheckbox);
    const powerPrimaryRadio = screen.getByLabelText("设 电力工程 为默认反哺主分组");
    await user.click(powerPrimaryRadio);
    await user.click(screen.getByRole("button", { name: /保存规则包/ }));

    await waitFor(() => {
      expect(updateProfileSpy).toHaveBeenCalledWith(
        "default",
        expect.objectContaining({
          tag_ids: ["global", "tag_power"],
          primary_tag_id: "tag_power",
        })
      );
    });

    // Live desensitize & restore sandbox
    const testInput = screen.getByLabelText("测试输入文本");
    await user.clear(testInput);
    await user.type(testInput, "星辰科技服务器 10.20.30.40 运行正常。");
    await user.click(screen.getByRole("button", { name: /执行脱敏\/还原测试/ }));

    await waitFor(() => {
      expect(testDesensitizeSpy).toHaveBeenCalledWith({
        text: "星辰科技服务器 10.20.30.40 运行正常。",
      });
    });

    const maskedBox = await screen.findByTestId("desensitize-masked-output");
    expect(maskedBox).toHaveTextContent("[[CLIENT_01]]服务器 [[IP_01]] 运行正常。");
    const restoredBox = screen.getByTestId("desensitize-restored-output");
    expect(restoredBox).toHaveTextContent("星辰科技服务器 10.20.30.40 运行正常。");

    unmountProfiles();

    // 3. SettingsHistoryPage shows only api_key_masked, locks connectivity test under offline_only, and opens session
    const onOpenSession = vi.fn();
    render(
      <SettingsHistoryPage
        runtimeStatus={OFFLINE_STATUS}
        onOpenSession={onOpenSession}
      />
    );

    expect(await screen.findByText("sk-****9f3a")).toBeInTheDocument();
    const testConnBtn = screen.getByRole("button", { name: /测试连通性/ });
    expect(testConnBtn).toBeDisabled();

    const sessionRow = await screen.findByText("电网架构评审报告.docx");
    expect(sessionRow).toBeInTheDocument();

    const openButtons = screen.getAllByRole("button", { name: /打开继续审校/ });
    await user.click(openButtons[0]);
    expect(onOpenSession).toHaveBeenCalledWith("sess_docx_1");
  });

  it("handles historical report ingestion with mined terms preview modal and noise removal", async () => {
    const user = userEvent.setup();

    const ingestSpy = vi.spyOn(apiClient, "ingestCorpus").mockResolvedValue({
      tag_id: "tag_power",
      ingested_count: 1,
      duplicate_count: 0,
      results: [
        {
          duplicate: false,
          document_id: "doc_2",
          filename: "历史方案.docx",
          tag_id: "tag_power",
          char_count: 5000,
          term_extracted_count: 2,
          mined_terms: [
            {
              term: "绝缘配合",
              pinyin_full: "jueyuanpeihe",
              pinyin_initials: "jyph",
              frequency: 12,
            },
            {
              term: "详见附图",
              pinyin_full: "xiangjianfutu",
              pinyin_initials: "xjft",
              frequency: 5,
            },
          ],
        },
      ],
      mined_terms: [
        {
          term: "绝缘配合",
          pinyin_full: "jueyuanpeihe",
          pinyin_initials: "jyph",
          frequency: 12,
        },
        {
          term: "详见附图",
          pinyin_full: "xiangjianfutu",
          pinyin_initials: "xjft",
          frequency: 5,
        },
      ],
    });

    const deleteTermSpy = vi
      .spyOn(apiClient, "deleteTerm")
      .mockResolvedValue({ deleted: true, term_id: "term_noise" });

    render(<CorpusLexiconPage />);

    // Choose target tag "电力工程" and upload a historical report
    const tagSelect = await screen.findByLabelText("目标词库分组");
    await user.selectOptions(tagSelect, "tag_power");

    const fileInput = screen.getByLabelText("选择历史报告文件");
    const sampleFile = new File(["绝缘配合 详见附图"], "历史方案.docx", {
      type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    });
    await user.upload(fileInput, sampleFile);

    await waitFor(() => {
      expect(ingestSpy).toHaveBeenCalledWith([sampleFile], {
        tag_id: "tag_power",
        min_freq: 2,
      });
    });

    // Preview modal displays mined terms
    const dialog = await screen.findByRole("dialog", { name: "新发现高频术语预览" });
    expect(within(dialog).getByText("绝缘配合")).toBeInTheDocument();
    expect(within(dialog).getByText("详见附图")).toBeInTheDocument();

    // Remove noise term "详见附图"
    const noiseRow = within(dialog).getByTestId("mined-term-详见附图");
    await user.click(within(noiseRow).getByRole("button", { name: /剔除噪声词/ }));

    await waitFor(() => {
      expect(deleteTermSpy).toHaveBeenCalledWith("term_noise");
    });

    // Confirm remaining mined terms
    await user.click(within(dialog).getByRole("button", { name: /全部启用保留/ }));
    expect(screen.queryByRole("dialog", { name: "新发现高频术语预览" })).not.toBeInTheDocument();
  });

  it("supports Ollama preset, preserves API key on edit, tests connectivity when unlocked, and guards export formats", async () => {
    const user = userEvent.setup();

    const createEpSpy = vi.spyOn(apiClient, "createEndpoint").mockResolvedValue({
      id: "ep_ollama",
      name: "本地 Ollama",
      base_url: "http://127.0.0.1:11434/v1",
      api_key_masked: "",
      model: "qwen2.5:7b",
      temperature: 0.1,
      max_chunk_chars: 3000,
      concurrency: 2,
      timeout_sec: 60,
      is_default: false,
      created_at: "2026-12-17T03:00:00Z",
      updated_at: "2026-12-17T03:00:00Z",
    });

    const updateEpSpy = vi.spyOn(apiClient, "updateEndpoint").mockResolvedValue({
      ...MOCK_ENDPOINTS[0],
      model: "deepseek-reasoner",
    });

    const testEpSpy = vi.spyOn(apiClient, "testEndpoint").mockResolvedValue({
      ok: true,
      model: "deepseek-chat",
      base_url: "http://192.168.10.20:8000/v1",
      latency_ms: 148,
      reply_preview: "pong",
      error: null,
    });

    render(
      <SettingsHistoryPage
        runtimeStatus={LAN_ONLY_STATUS}
        onOpenSession={vi.fn()}
      />
    );

    // 1. Connectivity test is enabled when offline_only=false and displays latency/preview
    const testBtn = await screen.findByRole("button", { name: /测试连通性/ });
    expect(testBtn).toBeEnabled();
    await user.click(testBtn);
    await waitFor(() => {
      expect(testEpSpy).toHaveBeenCalledWith("ep_1");
    });
    expect(await screen.findByText(/148\s*ms/)).toBeInTheDocument();
    expect(screen.getByText(/pong/)).toBeInTheDocument();

    // 2. Edit existing endpoint leaving API key empty does NOT send masked key
    await user.click(screen.getByRole("button", { name: "编辑端点" }));
    const modelInput = screen.getByLabelText("模型名称");
    await user.clear(modelInput);
    await user.type(modelInput, "deepseek-reasoner");
    await user.click(screen.getByRole("button", { name: /保存修改/ }));

    await waitFor(() => {
      expect(updateEpSpy).toHaveBeenCalledWith(
        "ep_1",
        expect.not.objectContaining({ api_key: "sk-****9f3a" })
      );
    });

    // 3. One-click local Ollama preset fills loopback URL and creates endpoint
    await user.click(screen.getByRole("button", { name: /填充本地 Ollama/ }));
    expect(screen.getByLabelText("Base URL")).toHaveValue("http://127.0.0.1:11434/v1");
    await user.click(screen.getByRole("button", { name: /新增端点/ }));

    await waitFor(() => {
      expect(createEpSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "本地 Ollama",
          base_url: "http://127.0.0.1:11434/v1",
        })
      );
    });

    // 4. Historical sessions enforce export format constraints (PDF row cannot export .docx)
    // and keep status badges / format / timestamp columns single-line (no vertical wrapping)
    const docxRow = screen.getByTestId("history-session-sess_docx_1");
    const statusBadge = within(docxRow).getByText("已完成");
    expect(statusBadge).toHaveClass("inline-flex", "items-center", "whitespace-nowrap");
    const docxCells = within(docxRow).getAllByRole("cell");
    expect(docxCells[1]).toHaveClass("whitespace-nowrap"); // 格式 / 模式
    expect(docxCells[2]).toHaveClass("whitespace-nowrap"); // 状态
    expect(docxCells[4]).toHaveClass("whitespace-nowrap"); // 更新时间

    const pdfRow = screen.getByTestId("history-session-sess_pdf_2");
    expect(within(pdfRow).getByText("已完成")).toHaveClass(
      "inline-flex",
      "items-center",
      "whitespace-nowrap"
    );
    expect(within(pdfRow).queryByRole("button", { name: /修改版 \.docx/ })).not.toBeInTheDocument();
    expect(within(pdfRow).getByRole("button", { name: /意见表 \.xlsx/ })).toBeEnabled();
  });

  it("renders App shell navigation, security badges, fail-closed health error, and opens historical session into Workbench", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const healthSpy = vi
      .spyOn(apiClient, "getHealth")
      .mockRejectedValueOnce(new ApiError(503, "后端服务启动中"))
      .mockResolvedValueOnce(LAN_ONLY_STATUS);

    const getSessionSpy = vi
      .spyOn(apiClient, "getSession")
      .mockResolvedValue(buildSessionDetail("sess_docx_1"));

    render(<App />);

    // Header title, version badge, and 4 navigation views
    expect(screen.getByText("技术报告检验工作台")).toBeInTheDocument();
    expect(screen.getByText("v1.1.1")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /检验工作台/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /历史语料与词库/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /规则包与脱敏/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /模型与历史记录/ })).toBeInTheDocument();

    // Fail-closed when health check fails: error banner + hybrid mode stays disabled
    expect(await screen.findByText(/后端服务启动中/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /离线\+大模型/ })).toBeDisabled();

    // Retry health check -> resolves LAN_ONLY_STATUS and displays LAN badge
    await user.click(screen.getByRole("button", { name: /重试连接/ }));
    await waitFor(() => {
      expect(healthSpy).toHaveBeenCalledTimes(2);
    });
    expect(await screen.findByText(/仅本机\/内网大模型/)).toBeInTheDocument();

    // Switch to Settings & History, open a historical session -> switches back to Workbench & loads session
    await user.click(screen.getByRole("tab", { name: /模型与历史记录/ }));
    const openBtns = await screen.findAllByRole("button", { name: /打开继续审校/ });
    await user.click(openBtns[0]);

    await waitFor(() => {
      expect(getSessionSpy).toHaveBeenCalledWith("sess_docx_1");
    });
    expect(await screen.findByTestId("mock-docx-original-pane")).toHaveAttribute(
      "data-session-id",
      "sess_docx_1"
    );
    await user.click(screen.getByRole("button", { name: "精简审校" }));
    expect(await screen.findByText("变电站系统运行稳定。")).toBeInTheDocument();
  });

  it("supports corpus CSV/JSON import & export, profile hard-rule switches with default protection, and desensitize rule CRUD", async () => {
    const user = userEvent.setup();

    // 1. Corpus CSV/JSON import & export
    const importSpy = vi.spyOn(apiClient, "importCorpusJson").mockResolvedValue({
      kind: "terms",
      format: "json",
      tag_id: "global",
      imported_count: 1,
    });
    const exportSpy = vi.spyOn(apiClient, "exportCorpus").mockResolvedValue({
      blob: new Blob(["term\n绝缘配合\n"], { type: "text/csv" }),
      filename: "corpus_terms_all.csv",
    });
    const origCreateObjectUrl = URL.createObjectURL;
    const origRevokeObjectUrl = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn().mockReturnValue("blob:mock-csv");
    URL.revokeObjectURL = vi.fn();
    const anchorClickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    try {
      const { unmount: unmountCorpus } = render(<CorpusLexiconPage />);
      await user.click(await screen.findByRole("tab", { name: /专业术语与白名单/ }));

      await user.click(screen.getByRole("button", { name: /导出 CSV/ }));
      await waitFor(() => {
        expect(exportSpy).toHaveBeenCalledWith({
          kind: "terms",
          format: "csv",
          tag_id: undefined,
        });
      });
      expect(anchorClickSpy).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole("button", { name: /导入 CSV\/JSON/ }));
      const importDialog = await screen.findByRole("dialog", { name: "批量导入词库数据" });
      await user.selectOptions(within(importDialog).getByLabelText("导入格式"), "json");
      const importTextarea = within(importDialog).getByLabelText("批量导入文本内容");
      await user.click(importTextarea);
      await user.paste('[{"term": "继电保护", "term_type": "manual_standard"}]');
      await user.click(within(importDialog).getByRole("button", { name: /确认导入/ }));

      await waitFor(() => {
        expect(importSpy).toHaveBeenCalledWith({
          kind: "terms",
          format: "json",
          tag_id: "global",
          content: '[{"term": "继电保护", "term_type": "manual_standard"}]',
        });
      });

      unmountCorpus();
    } finally {
      anchorClickSpy.mockRestore();
      URL.createObjectURL = origCreateObjectUrl;
      URL.revokeObjectURL = origRevokeObjectUrl;
    }

    // 2. Profiles default protection, hard-rule switch, checklist & desensitize CRUD
    const updateProfSpy = vi.spyOn(apiClient, "updateProfile").mockResolvedValue({
      ...MOCK_PROFILES[0],
      enabled_rules: {
        ...MOCK_PROFILES[0].enabled_rules,
        undefined_acronym: true,
      },
      llm_checklist: ["语病与指代检查", "术语一致性检查", "图表编号连续性"],
      tag_ids: [],
      primary_tag_id: null,
    });
    const createRuleSpy = vi.spyOn(apiClient, "createDesensitizeRule").mockResolvedValue({
      id: "des_new",
      name: "项目代号",
      match_type: "regex",
      pattern: "PRJ-\\d{4}",
      category: "PROJECT",
      is_active: true,
      created_at: "2026-12-17T04:00:00Z",
      updated_at: "2026-12-17T04:00:00Z",
    });
    const toggleRuleSpy = vi.spyOn(apiClient, "updateDesensitizeRule").mockResolvedValue({
      ...MOCK_DESENSITIZE_RULES[0],
      is_active: false,
    });

    const { unmount: unmountProf } = render(<ProfilesDesensitizePage />);

    // Default profile delete button is disabled
    const deleteProfBtn = await screen.findByRole("button", { name: /默认规则包受保护/ });
    expect(deleteProfBtn).toBeDisabled();

    // Toggle undefined_acronym hard rule and unbind global tag -> primary_tag_id becomes null
    await user.click(screen.getByLabelText(/首次缩写未定义提示/));
    await user.click(screen.getByLabelText("关联词库分组 全局通用"));
    await user.type(screen.getByLabelText("新增检查清单项"), "图表编号连续性");
    await user.click(screen.getByRole("button", { name: "添加" }));
    await user.click(screen.getByRole("button", { name: /保存规则包/ }));

    await waitFor(() => {
      expect(updateProfSpy).toHaveBeenCalledWith(
        "default",
        expect.objectContaining({
          enabled_rules: expect.objectContaining({ undefined_acronym: true }),
          tag_ids: [],
          primary_tag_id: null,
          llm_checklist: ["语病与指代检查", "术语一致性检查", "图表编号连续性"],
        })
      );
    });

    // Create & toggle desensitize rule
    await user.type(screen.getByLabelText("脱敏规则名称"), "项目代号");
    await user.selectOptions(screen.getByLabelText("脱敏匹配模式"), "regex");
    const catInput = screen.getByLabelText("脱敏占位符类别");
    await user.clear(catInput);
    await user.type(catInput, "PROJECT");
    await user.type(screen.getByLabelText("脱敏匹配模式内容"), "PRJ-\\d{{4}");
    await user.click(screen.getByRole("button", { name: /新增脱敏规则/ }));

    await waitFor(() => {
      expect(createRuleSpy).toHaveBeenCalledWith({
        name: "项目代号",
        match_type: "regex",
        pattern: "PRJ-\\d{4}",
        category: "PROJECT",
        is_active: true,
      });
    });

    const activeButtons = screen.getAllByRole("button", { name: "已启用" });
    await user.click(activeButtons[0]);
    await waitFor(() => {
      expect(toggleRuleSpy).toHaveBeenCalledWith("des_1", { is_active: false });
    });

    unmountProf();

    // 3. App shows --offline-only global security badge when health returns offline_only=true
    vi.spyOn(apiClient, "getHealth").mockResolvedValue(OFFLINE_STATUS);
    render(<App />);
    const badge = await screen.findByTestId("security-policy-badge");
    await waitFor(() => {
      expect(badge).toHaveTextContent("纯离线硬锁");
    });
  });

  it("preserves existing is_active and source when editing a confusion rule", async () => {
    const user = userEvent.setup();
    const disabledFeedbackRule: ConfusionRule = {
      id: "conf_fb_disabled",
      wrong_text: "避雷器试验电压",
      canonical_text: "避雷器工频参考电压",
      rule_kind: "confused_concept",
      context_keywords: ["变电站"],
      explanation: "审校反哺规则原说明",
      severity: "warning",
      tag_id: "tag_power",
      source: "feedback",
      is_active: false,
      updated_at: "2026-12-17T01:00:00Z",
    };
    vi.spyOn(apiClient, "listConfusions").mockResolvedValue([disabledFeedbackRule]);
    const upsertSpy = vi.spyOn(apiClient, "upsertConfusion").mockResolvedValue({
      ...disabledFeedbackRule,
      explanation: "更新后的概念辨析说明",
    });

    render(<CorpusLexiconPage />);
    await user.click(await screen.findByRole("tab", { name: /易错词与易混概念表/ }));

    expect(await screen.findByText("避雷器试验电压")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "编辑" }));

    const explanationInput = screen.getByLabelText("规则说明");
    await user.clear(explanationInput);
    await user.type(explanationInput, "更新后的概念辨析说明");
    await user.click(screen.getByRole("button", { name: /保存修改/ }));

    await waitFor(() => {
      expect(upsertSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          rule_id: "conf_fb_disabled",
          wrong_text: "避雷器试验电压",
          explanation: "更新后的概念辨析说明",
          source: "feedback",
          is_active: false,
        })
      );
    });
  });

  it("preserves all active filter controls when clicking top 刷新 button in CorpusLexiconPage", async () => {
    const user = userEvent.setup();
    const listTermsSpy = vi.spyOn(apiClient, "listTerms").mockResolvedValue(MOCK_TERMS);
    const listConfusionsSpy = vi
      .spyOn(apiClient, "listConfusions")
      .mockResolvedValue(MOCK_CONFUSIONS);
    const listCollocationsSpy = vi
      .spyOn(apiClient, "listCollocations")
      .mockResolvedValue(MOCK_COLLOCATIONS);
    const listDocsSpy = vi
      .spyOn(apiClient, "listCorpusDocuments")
      .mockResolvedValue(MOCK_DOCUMENTS);

    render(<CorpusLexiconPage />);

    // Set filters on Tab 2 (Terms)
    await user.click(await screen.findByRole("tab", { name: /专业术语与白名单/ }));
    await user.selectOptions(screen.getByLabelText("按分组筛选术语"), "tag_power");
    await user.selectOptions(screen.getByLabelText("按类型筛选术语"), "manual_standard");
    await user.type(screen.getByLabelText("搜索术语"), "绝缘");

    // Set filters on Tab 3 (Confusions)
    await user.click(screen.getByRole("tab", { name: /易错词与易混概念表/ }));
    await user.selectOptions(screen.getByLabelText("按分组筛选易错词"), "tag_power");
    await user.selectOptions(screen.getByLabelText("按类型筛选易错词"), "typo");
    await user.type(screen.getByLabelText("搜索易错词规则"), "组健");

    // Set filter on Tab 4 (Collocations)
    await user.click(screen.getByRole("tab", { name: /高频搭配统计/ }));
    await user.selectOptions(screen.getByLabelText("按分组筛选高频搭配"), "tag_power");

    // Set filter on Tab 5 (Documents)
    await user.click(screen.getByRole("tab", { name: /已入库历史报告/ }));
    await user.selectOptions(screen.getByLabelText("按分组筛选历史报告"), "tag_power");

    listTermsSpy.mockClear();
    listConfusionsSpy.mockClear();
    listCollocationsSpy.mockClear();
    listDocsSpy.mockClear();

    // Click top 刷新 button and verify every active filter is forwarded
    await user.click(screen.getByRole("button", { name: /刷新/ }));

    await waitFor(() => {
      expect(listTermsSpy).toHaveBeenCalledWith({
        tag_id: "tag_power",
        term_type: "manual_standard",
        q: "绝缘",
      });
      expect(listConfusionsSpy).toHaveBeenCalledWith({
        tag_id: "tag_power",
        rule_kind: "typo",
        q: "组健",
      });
      expect(listCollocationsSpy).toHaveBeenCalledWith({
        tag_id: "tag_power",
        limit: 200,
      });
      expect(listDocsSpy).toHaveBeenCalledWith("tag_power");
    });
  });

  it("detects .csv file format explicitly even when batch import modal format is set to json", async () => {
    const user = userEvent.setup();
    const importFileSpy = vi.spyOn(apiClient, "importCorpusFile").mockResolvedValue({
      kind: "terms",
      format: "csv",
      tag_id: "global",
      imported_count: 2,
    });

    render(<CorpusLexiconPage />);
    await user.click(await screen.findByRole("tab", { name: /专业术语与白名单/ }));
    await user.click(screen.getByRole("button", { name: /导入 CSV\/JSON/ }));

    const dialog = await screen.findByRole("dialog", { name: "批量导入词库数据" });
    await user.selectOptions(within(dialog).getByLabelText("导入格式"), "json");

    const fileInput = within(dialog).getByLabelText("选择批量导入文件");
    const csvFile = new File(["term,term_type\n绝缘配合,manual_standard\n"], "terms.csv", {
      type: "text/csv",
    });
    await user.upload(fileInput, csvFile);

    await waitFor(() => {
      expect(importFileSpy).toHaveBeenCalledWith(csvFile, {
        kind: "terms",
        format: "csv",
        tag_id: "global",
      });
    });
  });

  it("remounts WorkbenchPage to reload profiles, tags, and endpoints when recovering from an initial health failure", async () => {
    const user = userEvent.setup();

    vi.spyOn(apiClient, "getHealth")
      .mockRejectedValueOnce(new ApiError(503, "后端服务尚未就绪"))
      .mockResolvedValueOnce(LAN_ONLY_STATUS);

    const listProfilesSpy = vi
      .spyOn(apiClient, "listProfiles")
      .mockRejectedValueOnce(new ApiError(503, "service unavailable"))
      .mockResolvedValueOnce(MOCK_PROFILES);
    const listTagsSpy = vi
      .spyOn(apiClient, "listTags")
      .mockRejectedValueOnce(new ApiError(503, "service unavailable"))
      .mockResolvedValueOnce(MOCK_TAGS);
    const listEndpointsSpy = vi
      .spyOn(apiClient, "listEndpoints")
      .mockRejectedValueOnce(new ApiError(503, "service unavailable"))
      .mockResolvedValueOnce(MOCK_ENDPOINTS);

    render(<App />);

    // Initial mount fails: error banner visible, profile selector only shows fallback option
    expect(await screen.findByText(/后端服务尚未就绪/)).toBeInTheDocument();
    const profileSelectBefore = screen.getByLabelText("规则包");
    expect(within(profileSelectBefore).queryByRole("option", { name: "电力专项规则包" })).toBeNull();
    expect(listProfilesSpy).toHaveBeenCalledTimes(1);

    // Click 重试连接 -> health recovers -> WorkbenchPage remounts and fetches metadata cleanly
    await user.click(screen.getByRole("button", { name: /重试连接/ }));

    await waitFor(() => {
      expect(listProfilesSpy).toHaveBeenCalledTimes(2);
      expect(listTagsSpy).toHaveBeenCalledTimes(2);
      expect(listEndpointsSpy).toHaveBeenCalledTimes(2);
    });

    const profileSelectAfter = screen.getByLabelText("规则包");
    expect(
      await within(profileSelectAfter).findByRole("option", { name: "电力专项规则包" })
    ).toBeInTheDocument();

    // Switch to Hybrid mode and verify recovered LLM endpoint is also populated
    const hybridBtn = screen.getByRole("button", { name: /离线\+大模型/ });
    expect(hybridBtn).toBeEnabled();
    await user.click(hybridBtn);
    const endpointSelect = await screen.findByLabelText("大模型端点");
    expect(
      within(endpointSelect).getByRole("option", { name: /内网 DeepSeek 网关/ })
    ).toBeInTheDocument();
  });

  it("normalizes desensitize rule category to uppercase on create/edit and highlights lowercase and non-ASCII placeholders", async () => {
    const user = userEvent.setup();

    const createRuleSpy = vi.spyOn(apiClient, "createDesensitizeRule").mockResolvedValue({
      id: "des_lower",
      name: "客户简称",
      match_type: "exact",
      pattern: "星辰科技",
      category: "CLIENT",
      is_active: true,
      created_at: "2026-12-17T04:00:00Z",
      updated_at: "2026-12-17T04:00:00Z",
    });

    const updateRuleSpy = vi.spyOn(apiClient, "updateDesensitizeRule").mockResolvedValue({
      ...MOCK_DESENSITIZE_RULES[0],
      category: "PROJECT_X",
    });

    vi.spyOn(apiClient, "testDesensitizeRules").mockResolvedValue({
      masked_text: "[[client_01]]和[[客户_01]]已接入内网。",
      restored_text: "星辰科技和华能集团已接入内网。",
      mappings: [
        { placeholder: "[[client_01]]", original: "星辰科技", category: "client" },
        { placeholder: "[[客户_01]]", original: "华能集团", category: "客户" },
      ],
      total_hits: 2,
    });

    render(<ProfilesDesensitizePage />);

    // 1. Creating a rule with lowercase category normalizes to UPPERCASE on submit
    const nameInput = await screen.findByLabelText("脱敏规则名称");
    const catInput = screen.getByLabelText("脱敏占位符类别");
    const patternInput = screen.getByLabelText("脱敏匹配模式内容");

    await user.type(nameInput, "客户简称");
    await user.clear(catInput);
    await user.type(catInput, "  client  ");
    await user.type(patternInput, "星辰科技");
    await user.click(screen.getByRole("button", { name: /新增脱敏规则/ }));

    await waitFor(() => {
      expect(createRuleSpy).toHaveBeenCalledWith({
        name: "客户简称",
        match_type: "exact",
        pattern: "星辰科技",
        category: "CLIENT",
        is_active: true,
      });
    });

    // 2. Editing an existing rule with lowercase category also normalizes to UPPERCASE on submit
    const editButtons = screen.getAllByRole("button", { name: "编辑" });
    await user.click(editButtons[0]);
    await user.clear(catInput);
    await user.type(catInput, "project_x");
    await user.click(screen.getByRole("button", { name: "保存规则" }));

    await waitFor(() => {
      expect(updateRuleSpy).toHaveBeenCalledWith(
        "des_1",
        expect.objectContaining({
          category: "PROJECT_X",
        })
      );
    });

    // 3. Sandbox highlights lowercase and non-ASCII placeholder tokens alike
    await user.click(screen.getByRole("button", { name: /执行脱敏\/还原测试/ }));
    const maskedBox = await screen.findByTestId("desensitize-masked-output");
    const lowerToken = within(maskedBox).getByText("[[client_01]]");
    const nonAsciiToken = within(maskedBox).getByText("[[客户_01]]");
    expect(lowerToken).toHaveClass("bg-indigo-100");
    expect(nonAsciiToken).toHaveClass("bg-indigo-100");
  });

  it("displays optional local engine status card for LibreOffice 1:1 preview and MacBERT4CSC across ready and unavailable states", async () => {
    const unavailableStatus: RuntimeStatus = {
      ...OFFLINE_STATUS,
      libreoffice_available: false,
      libreoffice_version: null,
      csc_enabled: false,
      csc_model_ready: false,
      csc_model_dir: null,
    };

    const { rerender } = render(
      <SettingsHistoryPage runtimeStatus={unavailableStatus} onOpenSession={vi.fn()} />
    );

    const engineSection = await screen.findByTestId("optional-engines-section");
    expect(within(engineSection).getByText("可选本地引擎状态")).toBeInTheDocument();

    const loCard = within(engineSection).getByTestId("engine-status-libreoffice");
    expect(within(loCard).getByText("LibreOffice 1:1 打印预览")).toBeInTheDocument();
    expect(within(loCard).getByText("未安装（可选）")).toBeInTheDocument();
    expect(loCard).toHaveTextContent("soffice");
    expect(loCard).toHaveTextContent("WORKBENCH_LIBREOFFICE_BIN");
    expect(loCard).toHaveTextContent("--libreoffice-bin");
    expect(loCard).toHaveTextContent("--no-libreoffice-preview");
    expect(loCard).toHaveTextContent("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW=1");

    const cscCard = within(engineSection).getByTestId("engine-status-csc");
    expect(within(cscCard).getByText("离线谐音模型 (MacBERT4CSC)")).toBeInTheDocument();
    expect(within(cscCard).getByText("未启用（可选）")).toBeInTheDocument();
    expect(cscCard).toHaveTextContent("WORKBENCH_CSC_MODEL_DIR");
    expect(cscCard).toHaveTextContent("--csc-model-dir");
    expect(cscCard).toHaveTextContent("--disable-csc");
    expect(cscCard).toHaveTextContent("WORKBENCH_CSC_ENABLED=1");
    expect(cscCard).toHaveTextContent("python3 scripts/prepare_csc_model.py");
    expect(cscCard).toHaveTextContent("python -m app --csc-model-dir /path/to/macbert4csc");
    expect(cscCard).not.toHaveTextContent("--enable-csc");

    // Ready state for both engines
    rerender(
      <SettingsHistoryPage
        runtimeStatus={{
          ...LAN_ONLY_STATUS,
          libreoffice_available: true,
          libreoffice_version: "LibreOffice 24.2.7",
          csc_enabled: true,
          csc_model_ready: true,
          csc_model_dir: "/opt/models/macbert4csc",
        }}
        onOpenSession={vi.fn()}
      />
    );

    expect(within(loCard).getByText("已就绪")).toBeInTheDocument();
    expect(within(loCard).getByText(/LibreOffice 24\.2\.7/)).toBeInTheDocument();
    expect(within(cscCard).getByText("已启用并就绪")).toBeInTheDocument();
    expect(within(cscCard).getByText(/\/opt\/models\/macbert4csc/)).toBeInTheDocument();

    // CSC enabled but model weights not ready
    rerender(
      <SettingsHistoryPage
        runtimeStatus={{
          ...LAN_ONLY_STATUS,
          libreoffice_available: false,
          csc_enabled: true,
          csc_model_ready: false,
          csc_model_dir: "/tmp/missing-csc",
        }}
        onOpenSession={vi.fn()}
      />
    );

    expect(within(cscCard).getByText("已启用 · 模型未就绪")).toBeInTheDocument();
    expect(within(cscCard).getByText(/\/tmp\/missing-csc/)).toBeInTheDocument();
    expect(cscCard).toHaveTextContent("WORKBENCH_CSC_MODEL_DIR");
    expect(cscCard).toHaveTextContent("--csc-model-dir");
    expect(cscCard).toHaveTextContent("python3 scripts/prepare_csc_model.py");

    // CSC model downloaded locally but explicitly disabled
    rerender(
      <SettingsHistoryPage
        runtimeStatus={{
          ...LAN_ONLY_STATUS,
          libreoffice_available: false,
          csc_enabled: false,
          csc_model_ready: true,
          csc_model_dir: "/opt/models/macbert4csc",
        }}
        onOpenSession={vi.fn()}
      />
    );

    expect(within(cscCard).getByText("模型已下载 · 未开启")).toBeInTheDocument();
    expect(cscCard).toHaveTextContent("--disable-csc");
    expect(cscCard).toHaveTextContent("WORKBENCH_CSC_ENABLED=1");
    expect(cscCard).not.toHaveTextContent("--enable-csc");
  });
});
