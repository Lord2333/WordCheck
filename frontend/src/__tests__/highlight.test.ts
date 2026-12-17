import { describe, expect, it } from "vitest";
import type { ReviewIssue } from "../api/types";
import { classifyIssueTone, segmentTextWithIssues } from "../utils/highlight";

function makeIssue(overrides: Partial<ReviewIssue>): ReviewIssue {
  return {
    issue_id: "iss_1",
    session_id: "sess_1",
    block_id: "b0",
    start_offset: 0,
    end_offset: 2,
    orig_start_offset: 0,
    orig_end_offset: 2,
    original_text: "组健",
    suggested_text: "组件",
    category: "typo",
    severity: "error",
    source: "lexicon",
    reason: "错别字",
    status: "pending",
    is_paragraph_level: false,
    confidence: 0.95,
    rule_code: "lexicon_typo",
    ...overrides,
  };
}

describe("segmentTextWithIssues", () => {
  it("splits text into plain and overlapping highlighted segments without losing characters", () => {
    const segs = segmentTextWithIssues("核心组健达到500Mpa", [
      {
        issue_id: "1",
        start_offset: 2,
        end_offset: 4,
        status: "pending",
        is_paragraph_level: false,
        source: "lexicon",
        category: "typo",
      } as ReviewIssue,
      {
        issue_id: "2",
        start_offset: 9,
        end_offset: 12,
        status: "pending",
        is_paragraph_level: false,
        source: "hard_rule",
        category: "unit_casing",
      } as ReviewIssue,
    ]);
    expect(segs.map((s) => s.text).join("")).toBe("核心组健达到500Mpa");
    expect(segs.filter((s) => s.issues.length > 0)).toHaveLength(2);
    expect(segs.find((s) => s.text === "组健")?.primaryTone).toBe("lexicon");
    expect(segs.find((s) => s.text === "Mpa")?.primaryTone).toBe("hard_rule");
  });

  it("handles zero issues and empty text cleanly", () => {
    const plain = segmentTextWithIssues("系统运行稳定。", []);
    expect(plain).toHaveLength(1);
    expect(plain[0].text).toBe("系统运行稳定。");
    expect(plain[0].issues).toEqual([]);
    expect(plain[0].primaryTone).toBeNull();

    expect(segmentTextWithIssues("", [makeIssue({ start_offset: 0, end_offset: 2 })])).toEqual([]);
  });

  it("handles adjacent and overlapping/nested intervals without duplicating or dropping characters", () => {
    const text = "系统微服务组健部暑架构";
    const segs = segmentTextWithIssues(text, [
      makeIssue({ issue_id: "a", start_offset: 2, end_offset: 7, source: "llm", category: "concept" }),
      makeIssue({ issue_id: "b", start_offset: 5, end_offset: 9, source: "lexicon", category: "typo" }),
      makeIssue({ issue_id: "c", start_offset: 9, end_offset: 11, source: "hard_rule", category: "term_consistency" }),
    ]);

    expect(segs.map((s) => s.text).join("")).toBe(text);

    // Overlap region [5, 7) ("组健") should contain both "a" and "b"
    const overlapSeg = segs.find((s) => s.start === 5 && s.end === 7);
    expect(overlapSeg?.text).toBe("组健");
    expect(overlapSeg?.issues.map((i) => i.issue_id).sort()).toEqual(["a", "b"]);
    // Lexicon typo takes highest visual priority over concept/LLM on overlap
    expect(overlapSeg?.primaryTone).toBe("lexicon");

    // Adjacent region [9, 11) ("架构") should contain only "c"
    const adjSeg = segs.find((s) => s.start === 9 && s.end === 11);
    expect(adjSeg?.text).toBe("架构");
    expect(adjSeg?.issues.map((i) => i.issue_id)).toEqual(["c"]);
  });

  it("clamps out-of-bounds offsets and ignores invalid, paragraph-level, and non-pending issues", () => {
    const text = "测试文本1234";
    const segs = segmentTextWithIssues(text, [
      makeIssue({ issue_id: "oob", start_offset: -5, end_offset: 2 }),
      makeIssue({ issue_id: "beyond", start_offset: 6, end_offset: 99 }),
      makeIssue({ issue_id: "empty", start_offset: 3, end_offset: 3 }),
      makeIssue({ issue_id: "reversed", start_offset: 5, end_offset: 2 }),
      makeIssue({ issue_id: "para", start_offset: 0, end_offset: 8, is_paragraph_level: true }),
      makeIssue({ issue_id: "accepted", start_offset: 2, end_offset: 4, status: "accepted" }),
      makeIssue({ issue_id: "ignored", start_offset: 2, end_offset: 4, status: "ignored" }),
      makeIssue({ issue_id: "superseded", start_offset: 2, end_offset: 4, status: "superseded" }),
    ]);

    expect(segs.map((s) => s.text).join("")).toBe(text);
    const highlighted = segs.filter((s) => s.issues.length > 0);
    expect(highlighted.map((s) => s.text)).toEqual(["测试", "34"]);
    expect(highlighted.flatMap((s) => s.issues.map((i) => i.issue_id))).toEqual([
      "oob",
      "beyond",
    ]);
  });

  it("classifies confused_concept, llm, and hybrid issues under concept tone", () => {
    expect(classifyIssueTone(makeIssue({ source: "lexicon", category: "typo" }))).toBe("lexicon");
    expect(classifyIssueTone(makeIssue({ source: "hard_rule", category: "unit_casing" }))).toBe("hard_rule");
    expect(classifyIssueTone(makeIssue({ source: "lexicon", category: "confused_concept" }))).toBe("concept");
    expect(classifyIssueTone(makeIssue({ source: "llm", category: "grammar" }))).toBe("concept");
    expect(classifyIssueTone(makeIssue({ source: "hybrid", category: "logic" }))).toBe("concept");
  });
});
