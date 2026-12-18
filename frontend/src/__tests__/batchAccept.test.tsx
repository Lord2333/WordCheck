import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { DocumentBlock, ReviewIssue } from "../api/types";
import {
  IssueListPane,
  isIssueBatchAcceptable,
} from "../components/IssueListPane";

function makeBlock(overrides: Partial<DocumentBlock> = {}): DocumentBlock {
  return {
    block_id: "b1",
    block_type: "paragraph",
    order_index: 0,
    heading_level: null,
    auto_number_prefix: null,
    original_text: "示例正文内容，用于校验一键批量采纳安全准入契约。",
    text: "示例正文内容，用于校验一键批量采纳安全准入契约。",
    editable: true,
    protected_spans: [],
    source_meta: {},
    page_number: null,
    ...overrides,
  };
}

function makeIssue(overrides: Partial<ReviewIssue> = {}): ReviewIssue {
  return {
    issue_id: "iss_default",
    session_id: "sess_1",
    block_id: "b1",
    start_offset: 0,
    end_offset: 2,
    orig_start_offset: 0,
    orig_end_offset: 2,
    original_text: "部暑",
    suggested_text: "部署",
    category: "typo",
    severity: "error",
    source: "lexicon",
    reason: "测试问题",
    status: "pending",
    is_paragraph_level: false,
    confidence: 0.95,
    rule_code: "builtin_confusion",
    ...overrides,
  };
}

describe("Task 2 batch-accept safety contract symmetry", () => {
  it("matches backend is_issue_batch_acceptable across every category, rule_code, confidence and block constraint", () => {
    const editableBlock = makeBlock();
    const readonlyBlock = makeBlock({ block_id: "b_ro", editable: false });
    const protectedBlock = makeBlock({
      block_id: "b_prot",
      protected_spans: [{ start: 4, end: 8, kind: "field" }],
    });

    // Acceptable deterministic / corroborated / dual-evidence issues
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "hard_rule", category: "unit", rule_code: "unit_casing", confidence: 0.95 }),
        editableBlock
      )
    ).toBe(true);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "hard_rule", category: "punctuation", rule_code: "ascii_punct_in_zh", confidence: 0.92 }),
        editableBlock
      )
    ).toBe(true);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "lexicon", category: "typo", rule_code: "domain_confusion_typo", confidence: 0.98 }),
        editableBlock
      )
    ).toBe(true);
    expect(
      isIssueBatchAcceptable(
        makeIssue({
          source: "hybrid",
          category: "typo",
          rule_code: "lexicon_indoc_homophone,llm_review",
          confidence: 0.96,
        }),
        editableBlock
      )
    ).toBe(true);
    expect(
      isIssueBatchAcceptable(
        makeIssue({
          source: "lexicon",
          category: "typo",
          rule_code: "lexicon_real_word_homophone",
          confidence: 0.9,
        }),
        editableBlock
      )
    ).toBe(true);

    // Excluded by category, heuristic rule_code, single-evidence threshold, source, or block constraints
    expect(
      isIssueBatchAcceptable(
        makeIssue({
          source: "lexicon",
          category: "confused_concept",
          rule_code: "domain_confused_concept",
          confidence: 0.88,
        }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "lexicon", rule_code: "lexicon_indoc_homophone", confidence: 0.92 }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "lexicon", rule_code: "lexicon_indoc_fuzzy_pinyin", confidence: 0.92 }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "lexicon", rule_code: "lexicon_fuzzy_pinyin", confidence: 0.86 }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "lexicon", rule_code: "lexicon_edit_distance", confidence: 0.88 }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "lexicon", rule_code: "offline_csc_homophone", confidence: 0.95 }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "lexicon", rule_code: "lexicon_real_word_homophone", confidence: 0.86 }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ source: "llm", rule_code: "llm_review", confidence: 0.98 }),
        editableBlock
      )
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(makeIssue({ is_paragraph_level: true }), editableBlock)
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(makeIssue({ suggested_text: "" }), editableBlock)
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(makeIssue({ original_text: "一致", suggested_text: "一致" }), editableBlock)
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(makeIssue({ status: "accepted" }), editableBlock)
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(makeIssue({ block_id: "b_ro" }), readonlyBlock)
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(makeIssue(), undefined)
    ).toBe(false);
    expect(
      isIssueBatchAcceptable(
        makeIssue({ block_id: "b_prot", start_offset: 5, end_offset: 7 }),
        protectedBlock
      )
    ).toBe(false);
  });

  it("excludes confused_concept, heuristic rules, and 0.86 single-evidence items from IssueListPane count and shows category breakdown tooltip", async () => {
    const user = userEvent.setup();
    const onBatchAccept = vi.fn();
    const block = makeBlock();
    const issues: ReviewIssue[] = [
      // 4 eligible issues
      makeIssue({ issue_id: "ok_unit", source: "hard_rule", category: "unit", rule_code: "unit_casing", confidence: 0.95 }),
      makeIssue({ issue_id: "ok_punct", source: "hard_rule", category: "punctuation", rule_code: "ascii_punct_in_zh", confidence: 0.92 }),
      makeIssue({ issue_id: "ok_typo", source: "lexicon", category: "typo", rule_code: "domain_confusion_typo", confidence: 0.98 }),
      makeIssue({ issue_id: "ok_rw_dual", source: "lexicon", category: "typo", rule_code: "lexicon_real_word_homophone", confidence: 0.9 }),
      // 6 excluded issues
      makeIssue({ issue_id: "no_confused", source: "lexicon", category: "confused_concept", rule_code: "domain_confused_concept", confidence: 0.88 }),
      makeIssue({ issue_id: "no_indoc", source: "lexicon", category: "typo", rule_code: "lexicon_indoc_homophone", confidence: 0.82 }),
      makeIssue({ issue_id: "no_indoc_fuzzy", source: "lexicon", category: "typo", rule_code: "lexicon_indoc_fuzzy_pinyin", confidence: 0.8 }),
      makeIssue({ issue_id: "no_fuzzy", source: "lexicon", category: "typo", rule_code: "lexicon_fuzzy_pinyin", confidence: 0.86 }),
      makeIssue({ issue_id: "no_csc", source: "lexicon", category: "typo", rule_code: "offline_csc_homophone", confidence: 0.92 }),
      makeIssue({ issue_id: "no_rw_single", source: "lexicon", category: "typo", rule_code: "lexicon_real_word_homophone", confidence: 0.86 }),
    ];

    render(
      <IssueListPane
        issues={issues}
        blocksById={{ b1: block }}
        tags={[]}
        defaultTargetTagId="global"
        selectedIssueId={null}
        isReviewing={false}
        busyIssueId={null}
        isBatchAccepting={false}
        onSelectIssue={vi.fn()}
        onAcceptIssue={vi.fn()}
        onIgnoreIssue={vi.fn()}
        onWhitelistIssue={vi.fn()}
        onBatchAccept={onBatchAccept}
      />
    );

    const batchBtn = screen.getByRole("button", { name: /一键采纳高置信规则项/ });
    expect(batchBtn).toHaveTextContent("一键采纳高置信规则项 (4)");
    expect(batchBtn.getAttribute("title")).toContain("错别字/术语 2 处");
    expect(batchBtn.getAttribute("title")).toContain("标点格式 1 处");
    expect(batchBtn.getAttribute("title")).toContain("工程单位 1 处");
    expect(batchBtn.getAttribute("title")).toContain("已自动排除");

    // < 10 eligible items -> direct one-click invocation
    await user.click(batchBtn);
    expect(onBatchAccept).toHaveBeenCalledTimes(1);
  });

  it("shows a lightweight per-category confirmation summary when >= 10 eligible items are queued", async () => {
    const user = userEvent.setup();
    const onBatchAccept = vi.fn();
    const block = makeBlock();
    const issues: ReviewIssue[] = [
      ...Array.from({ length: 7 }, (_, idx) =>
        makeIssue({
          issue_id: `punct_${idx}`,
          source: "hard_rule",
          category: "punctuation",
          rule_code: "ascii_punct_in_zh",
          confidence: 0.92,
        })
      ),
      ...Array.from({ length: 3 }, (_, idx) =>
        makeIssue({
          issue_id: `unit_${idx}`,
          source: "hard_rule",
          category: "unit",
          rule_code: "unit_casing",
          confidence: 0.95,
        })
      ),
      makeIssue({
        issue_id: "typo_1",
        source: "lexicon",
        category: "typo",
        rule_code: "lexicon_real_word_homophone",
        confidence: 0.9,
      }),
      // Excluded item must not inflate the count
      makeIssue({
        issue_id: "skip_1",
        source: "lexicon",
        category: "confused_concept",
        rule_code: "domain_confused_concept",
        confidence: 0.88,
      }),
    ];

    render(
      <IssueListPane
        issues={issues}
        blocksById={{ b1: block }}
        tags={[]}
        defaultTargetTagId="global"
        selectedIssueId={null}
        isReviewing={false}
        busyIssueId={null}
        isBatchAccepting={false}
        onSelectIssue={vi.fn()}
        onAcceptIssue={vi.fn()}
        onIgnoreIssue={vi.fn()}
        onWhitelistIssue={vi.fn()}
        onBatchAccept={onBatchAccept}
      />
    );

    const batchBtn = screen.getByRole("button", { name: /一键采纳高置信规则项/ });
    expect(batchBtn).toHaveTextContent("一键采纳高置信规则项 (11)");

    // Clicking with >= 10 eligible items opens confirmation panel instead of firing immediately
    await user.click(batchBtn);
    expect(onBatchAccept).not.toHaveBeenCalled();

    const confirmPanel = screen.getByTestId("batch-accept-confirm-panel");
    expect(confirmPanel).toHaveTextContent("标点格式 7 处");
    expect(confirmPanel).toHaveTextContent("工程单位 3 处");
    expect(confirmPanel).toHaveTextContent("错别字/术语 1 处");

    // Cancelling closes panel without calling onBatchAccept
    await user.click(within(confirmPanel).getByRole("button", { name: "取消" }));
    expect(screen.queryByTestId("batch-accept-confirm-panel")).not.toBeInTheDocument();
    expect(onBatchAccept).not.toHaveBeenCalled();

    // Re-opening and clicking Confirm invokes onBatchAccept once and closes panel
    await user.click(batchBtn);
    const panelAgain = screen.getByTestId("batch-accept-confirm-panel");
    await user.click(within(panelAgain).getByRole("button", { name: /确认采纳/ }));
    expect(onBatchAccept).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("batch-accept-confirm-panel")).not.toBeInTheDocument();
  });
});
