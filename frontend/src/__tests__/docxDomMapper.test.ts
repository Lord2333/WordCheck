import { describe, expect, it } from "vitest";
import type { DocumentBlock, ReviewIssue } from "../api/types";
import { mapDocxDomToBlocks } from "../utils/docxDomMapper";
import {
  applyBlockHighlights,
  clearBlockHighlights,
  patchBlockDomText,
} from "../utils/domHighlighter";

function makeBlock(overrides: Partial<DocumentBlock> & { block_id: string }): DocumentBlock {
  return {
    block_type: "paragraph",
    order_index: 0,
    heading_level: null,
    auto_number_prefix: null,
    original_text: overrides.text ?? "",
    text: "",
    editable: true,
    protected_spans: [],
    source_meta: {},
    page_number: null,
    ...overrides,
  };
}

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
    reason: "错别字：应为组件",
    status: "pending",
    is_paragraph_level: false,
    confidence: 0.95,
    rule_code: "lexicon_typo",
    ...overrides,
  };
}

describe("mapDocxDomToBlocks", () => {
  it("binds multi-paragraph body, empty/image-only paragraphs, and nested tables to data-block-id while excluding headers/footers", () => {
    const container = document.createElement("div");
    container.innerHTML = `
      <div class="docx-wrapper">
        <section class="docx">
          <header><p><span>机密技术报告页眉</span></p></header>
          <article>
            <p class="docx-heading"><span>1 项目概述</span></p>
            <p></p>
            <p><img src="blob:mock-image-1" alt="diagram" /></p>
            <p><span>本报告介绍光伏组健设计与测试结果。</span></p>
            <table>
              <tbody>
                <tr>
                  <td>
                    <p><span>主表单元格A</span></p>
                    <table>
                      <tbody>
                        <tr>
                          <td><p><span>嵌套子表单元格</span></p></td>
                        </tr>
                      </tbody>
                    </table>
                  </td>
                  <td><p><span>主表单元格B</span></p></td>
                </tr>
              </tbody>
            </table>
          </article>
          <footer><p><span>第 1 页</span></p></footer>
        </section>
        <section class="docx">
          <article>
            <p><span>第二页结论段落。</span></p>
          </article>
        </section>
      </div>
    `;

    const blocks: DocumentBlock[] = [
      makeBlock({
        block_id: "b0",
        block_type: "heading",
        order_index: 0,
        heading_level: 1,
        text: "1 项目概述",
        source_meta: { para_idx: 0 },
      }),
      makeBlock({
        block_id: "b1",
        block_type: "paragraph",
        order_index: 1,
        text: "",
        editable: false,
        source_meta: { para_idx: 2, images: [{ media_name: "image1.png" }] },
      }),
      makeBlock({
        block_id: "b2",
        block_type: "paragraph",
        order_index: 2,
        text: "本报告介绍光伏组健设计与测试结果。",
        source_meta: { para_idx: 3 },
      }),
      makeBlock({
        block_id: "b3",
        block_type: "table_cell",
        order_index: 3,
        text: "主表单元格A",
        source_meta: { table_idx: 0, row_idx: 0, col_idx: 0, para_idx: 0 },
      }),
      makeBlock({
        block_id: "b4",
        block_type: "table_cell",
        order_index: 4,
        text: "嵌套子表单元格",
        source_meta: {},
      }),
      makeBlock({
        block_id: "b5",
        block_type: "table_cell",
        order_index: 5,
        text: "主表单元格B",
        source_meta: { table_idx: 0, row_idx: 0, col_idx: 1, para_idx: 0 },
      }),
      makeBlock({
        block_id: "b6",
        block_type: "paragraph",
        order_index: 6,
        text: "第二页结论段落。",
        source_meta: { para_idx: 4 },
      }),
    ];

    const mapped = mapDocxDomToBlocks(container, blocks);

    expect(mapped.size).toBe(7);
    expect(mapped.get("b0")?.textContent).toBe("1 项目概述");
    expect(mapped.get("b0")?.getAttribute("data-block-id")).toBe("b0");

    // Image-only paragraph binds to the <p><img></p> (para_idx=2), NOT the empty spacer (para_idx=1)
    expect(mapped.get("b1")?.querySelector("img")).not.toBeNull();
    expect(mapped.get("b1")?.getAttribute("data-block-id")).toBe("b1");

    expect(mapped.get("b2")?.textContent).toBe("本报告介绍光伏组健设计与测试结果。");
    expect(mapped.get("b3")?.textContent).toBe("主表单元格A");
    expect(mapped.get("b4")?.textContent).toBe("嵌套子表单元格");
    expect(mapped.get("b5")?.textContent).toBe("主表单元格B");
    expect(mapped.get("b6")?.textContent).toBe("第二页结论段落。");

    // Header, footer, and empty spacer paragraphs must NOT receive data-block-id
    const headerP = container.querySelector("header p");
    const footerP = container.querySelector("footer p");
    expect(headerP?.getAttribute("data-block-id")).toBeNull();
    expect(footerP?.getAttribute("data-block-id")).toBeNull();
  });

  it("keeps top-level table_idx intact after nested tables and supports direct table > tr created by docx-preview", () => {
    const container = document.createElement("div");
    const wrapper = document.createElement("div");
    wrapper.className = "docx-wrapper";
    const section = document.createElement("section");
    section.className = "docx";
    const article = document.createElement("article");

    // Table 0 with nested inner table inside cell (0,0)
    const tbl0 = document.createElement("table");
    const tr0 = document.createElement("tr");
    const td0 = document.createElement("td");
    const outerP = document.createElement("p");
    outerP.textContent = "外层表格内容";
    const nestedTbl = document.createElement("table");
    const nestedTr = document.createElement("tr");
    const nestedTd = document.createElement("td");
    const nestedP = document.createElement("p");
    nestedP.textContent = "嵌套内部内容";
    nestedTd.appendChild(nestedP);
    nestedTr.appendChild(nestedTd);
    nestedTbl.appendChild(nestedTr);
    td0.appendChild(outerP);
    td0.appendChild(nestedTbl);
    tr0.appendChild(td0);
    tbl0.appendChild(tr0);

    // Table 1 (second top-level table, must have table_idx === 1 despite nestedTbl inside tbl0)
    const tbl1 = document.createElement("table");
    const tr1 = document.createElement("tr");
    const td1 = document.createElement("td");
    const tbl1P = document.createElement("p");
    tbl1P.textContent = "第二个顶层表格";
    td1.appendChild(tbl1P);
    tr1.appendChild(td1);
    tbl1.appendChild(tr1);

    article.appendChild(tbl0);
    article.appendChild(tbl1);
    section.appendChild(article);
    wrapper.appendChild(section);
    container.appendChild(wrapper);

    const blocks: DocumentBlock[] = [
      makeBlock({
        block_id: "b0",
        block_type: "table_cell",
        order_index: 0,
        text: "外层表格内容",
        source_meta: { table_idx: 0, row_idx: 0, col_idx: 0, para_idx: 0 },
      }),
      makeBlock({
        block_id: "b1",
        block_type: "table_cell",
        order_index: 1,
        text: "第二个顶层表格",
        source_meta: { table_idx: 1, row_idx: 0, col_idx: 0, para_idx: 0 },
      }),
    ];

    const mapped = mapDocxDomToBlocks(container, blocks);
    expect(mapped.get("b0")).toBe(outerP);
    expect(mapped.get("b1")).toBe(tbl1P);
    expect(outerP.dataset.blockId).toBe("b0");
    expect(tbl1P.dataset.blockId).toBe("b1");
    expect(nestedP.dataset.blockId).toBeUndefined();
  });

  it("maps duplicate-text paragraphs in monotonic reading order even without source_meta", () => {
    const container = document.createElement("div");
    container.innerHTML = `
      <div class="docx-wrapper">
        <section class="docx">
          <article>
            <p><span>合计</span></p>
            <p><span>中间说明</span></p>
            <p><span>合计</span></p>
          </article>
        </section>
      </div>
    `;

    const ps = container.querySelectorAll("article > p");
    const blocks: DocumentBlock[] = [
      makeBlock({ block_id: "b0", order_index: 0, text: "合计" }),
      makeBlock({ block_id: "b1", order_index: 1, text: "中间说明" }),
      makeBlock({ block_id: "b2", order_index: 2, text: "合计" }),
    ];

    const mapped = mapDocxDomToBlocks(container, blocks);
    expect(mapped.get("b0")).toBe(ps[0]);
    expect(mapped.get("b1")).toBe(ps[1]);
    expect(mapped.get("b2")).toBe(ps[2]);
  });
});

describe("applyBlockHighlights", () => {
  it("wraps cross-run spans accurately while preserving original run styling and remaining idempotent on repeated calls", () => {
    const p = document.createElement("p");
    p.setAttribute("data-block-id", "b0");

    const run1 = document.createElement("span");
    run1.style.fontWeight = "700";
    run1.style.fontFamily = "SimSun";
    run1.textContent = "光伏组";

    const run2 = document.createElement("span");
    run2.style.color = "rgb(20, 40, 120)";
    run2.style.fontStyle = "italic";
    run2.textContent = "健效率达到500";

    const run3 = document.createElement("span");
    run3.style.fontSize = "14pt";
    run3.textContent = "Mpa指标。";

    p.append(run1, run2, run3);

    const fullText = "光伏组健效率达到500Mpa指标。";
    const block = makeBlock({ block_id: "b0", text: fullText });
    const issues: ReviewIssue[] = [
      makeIssue({
        issue_id: "iss_typo",
        block_id: "b0",
        start_offset: 2,
        end_offset: 4, // "组健" spans run1 ("组") and run2 ("健")
        original_text: "组健",
        suggested_text: "组件",
        source: "lexicon",
        category: "typo",
      }),
      makeIssue({
        issue_id: "iss_unit",
        block_id: "b0",
        start_offset: 11,
        end_offset: 14, // "Mpa" inside run3
        original_text: "Mpa",
        suggested_text: "MPa",
        source: "hard_rule",
        category: "unit_casing",
        reason: "压力单位应写作 MPa",
      }),
    ];

    applyBlockHighlights(p, block, issues, "iss_typo");

    // Full text must remain lossless
    expect(p.textContent).toBe(fullText);

    // Original Run elements and inline styles must be preserved
    expect(p.children[0]).toBe(run1);
    expect(p.children[1]).toBe(run2);
    expect(p.children[2]).toBe(run3);
    expect(run1.style.fontWeight).toBe("700");
    expect(run1.style.fontFamily).toBe("SimSun");
    expect(run2.style.color).toBe("rgb(20, 40, 120)");
    expect(run2.style.fontStyle).toBe("italic");
    expect(run3.style.fontSize).toBe("14pt");

    // Cross-run highlight splits across run1 and run2 with active state
    const typoSpans = Array.from(
      p.querySelectorAll<HTMLElement>('span[data-issue-id="iss_typo"]')
    );
    expect(typoSpans).toHaveLength(2);
    expect(typoSpans.map((el) => el.textContent)).toEqual(["组", "健"]);
    expect(typoSpans[0].parentElement).toBe(run1);
    expect(typoSpans[1].parentElement).toBe(run2);
    for (const sp of typoSpans) {
      expect(sp.classList.contains("issue-underline")).toBe(true);
      expect(sp.classList.contains("issue-underline-lexicon")).toBe(true);
      expect(sp.getAttribute("data-active")).toBe("true");
      expect(sp.getAttribute("data-block-id")).toBe("b0");
    }

    // Second issue inside run3 has hard_rule class and inactive state
    const unitSpans = Array.from(
      p.querySelectorAll<HTMLElement>('span[data-issue-id="iss_unit"]')
    );
    expect(unitSpans).toHaveLength(1);
    expect(unitSpans[0].textContent).toBe("Mpa");
    expect(unitSpans[0].parentElement).toBe(run3);
    expect(unitSpans[0].classList.contains("issue-underline-hard-rule")).toBe(true);
    expect(unitSpans[0].getAttribute("data-active")).toBe("false");

    // Re-running with different selectedIssueId must be idempotent (no nested highlight spans)
    applyBlockHighlights(p, block, issues, "iss_unit");
    expect(p.textContent).toBe(fullText);
    expect(p.querySelectorAll("span.issue-underline span.issue-underline")).toHaveLength(0);
    expect(p.querySelectorAll('span[data-issue-id="iss_typo"]')).toHaveLength(2);
    expect(
      p.querySelector('span[data-issue-id="iss_typo"]')?.getAttribute("data-active")
    ).toBe("false");
    expect(
      p.querySelector('span[data-issue-id="iss_unit"]')?.getAttribute("data-active")
    ).toBe("true");
    expect(p.children[0]).toBe(run1);
    expect(p.children[1]).toBe(run2);
    expect(p.children[2]).toBe(run3);

    // Clearing highlights restores clean normalized text inside original runs
    clearBlockHighlights(p);
    expect(p.querySelectorAll(".issue-underline")).toHaveLength(0);
    expect(run1.childNodes).toHaveLength(1);
    expect(run1.textContent).toBe("光伏组");
    expect(run2.childNodes).toHaveLength(1);
    expect(run2.textContent).toBe("健效率达到500");
  });

  it("handles overlapping issues, soft <br> line breaks, and ignores non-pending or SVG text", () => {
    const p = document.createElement("p");
    p.innerHTML =
      '<span>第一行组健</span><br><span>第二行测试</span><svg><text>SVG标签文本</text></svg>';

    const block = makeBlock({ block_id: "b1", text: "第一行组健\n第二行测试" });
    const issues: ReviewIssue[] = [
      makeIssue({
        issue_id: "iss_overlap_a",
        block_id: "b1",
        start_offset: 3,
        end_offset: 5, // "组健"
        original_text: "组健",
        source: "lexicon",
      }),
      makeIssue({
        issue_id: "iss_overlap_b",
        block_id: "b1",
        start_offset: 2,
        end_offset: 5, // "行组健"
        original_text: "行组健",
        source: "llm",
        category: "concept",
      }),
      makeIssue({
        issue_id: "iss_after_br",
        block_id: "b1",
        start_offset: 9,
        end_offset: 11, // "测试" after "\n"
        original_text: "测试",
        source: "hard_rule",
      }),
      makeIssue({
        issue_id: "iss_ignored",
        block_id: "b1",
        start_offset: 0,
        end_offset: 2,
        status: "ignored",
      }),
    ];

    applyBlockHighlights(p, block, issues, null);

    // Overlap span on "组健" carries both issue IDs and overlap class
    const overlapSpan = Array.from(p.querySelectorAll<HTMLElement>(".issue-underline")).find(
      (el) => el.textContent === "组健"
    );
    expect(overlapSpan).toBeDefined();
    expect(overlapSpan?.classList.contains("issue-underline-overlap")).toBe(true);
    expect(overlapSpan?.classList.contains("issue-underline-lexicon")).toBe(true);
    expect(overlapSpan?.getAttribute("data-issue-ids")?.split(",").sort()).toEqual([
      "iss_overlap_a",
      "iss_overlap_b",
    ]);

    // Highlight after <br> aligns strictly to "测试"
    const afterBr = p.querySelector<HTMLElement>('span[data-issue-id="iss_after_br"]');
    expect(afterBr?.textContent).toBe("测试");

    // SVG text was untouched and never wrapped
    expect(p.querySelector("svg .issue-underline")).toBeNull();
    expect(p.querySelector("svg text")?.textContent).toBe("SVG标签文本");
  });
});

describe("patchBlockDomText", () => {
  it("updates single block text in place, re-applies highlights accurately, and preserves sibling DOM identity", () => {
    const container = document.createElement("div");
    container.innerHTML = `
      <div class="docx-wrapper">
        <section class="docx">
          <article>
            <p><span style="font-weight: 700;">核心组</span><span style="color: rgb(30, 64, 175);">健达到500Mpa。</span></p>
            <p><span>相邻第二段落不受影响。</span></p>
          </article>
        </section>
      </div>
    `;

    const p0 = container.querySelectorAll("article > p")[0] as HTMLElement;
    const p1 = container.querySelectorAll("article > p")[1] as HTMLElement;
    const p1ChildSpan = p1.firstElementChild;
    const run0Bold = p0.children[0] as HTMLElement;
    const run0Blue = p0.children[1] as HTMLElement;

    const initialBlocks: DocumentBlock[] = [
      makeBlock({
        block_id: "b0",
        order_index: 0,
        text: "核心组健达到500Mpa。",
        source_meta: { para_idx: 0 },
      }),
      makeBlock({
        block_id: "b1",
        order_index: 1,
        text: "相邻第二段落不受影响。",
        source_meta: { para_idx: 1 },
      }),
    ];

    const mapped = mapDocxDomToBlocks(container, initialBlocks);
    expect(mapped.get("b0")).toBe(p0);
    expect(mapped.get("b1")).toBe(p1);

    // Apply initial highlights for two issues on b0
    applyBlockHighlights(
      p0,
      initialBlocks[0],
      [
        makeIssue({
          issue_id: "iss_1",
          block_id: "b0",
          start_offset: 2,
          end_offset: 4,
          original_text: "组健",
          suggested_text: "组件",
          source: "lexicon",
        }),
        makeIssue({
          issue_id: "iss_2",
          block_id: "b0",
          start_offset: 9,
          end_offset: 12,
          original_text: "Mpa",
          suggested_text: "MPa",
          source: "hard_rule",
        }),
      ],
      null
    );

    // Accept iss_1: "组健" -> "核心组件" (length changes by +2 -> offsets shift!)
    const updatedText = "核心光伏组件达到500Mpa。";
    patchBlockDomText(p0, updatedText);

    const updatedBlock = makeBlock({
      block_id: "b0",
      order_index: 0,
      text: updatedText,
      source_meta: { para_idx: 0 },
    });
    const shiftedIssues: ReviewIssue[] = [
      makeIssue({
        issue_id: "iss_1",
        block_id: "b0",
        start_offset: 2,
        end_offset: 6,
        status: "accepted",
      }),
      makeIssue({
        issue_id: "iss_2",
        block_id: "b0",
        start_offset: 11,
        end_offset: 14, // shifted by +2 -> "Mpa"
        original_text: "Mpa",
        suggested_text: "MPa",
        source: "hard_rule",
      }),
    ];

    applyBlockHighlights(p0, updatedBlock, shiftedIssues, "iss_2");

    // Verify new text and shifted highlight offset
    expect(p0.textContent).toBe(updatedText);
    expect(p0.querySelectorAll('span[data-issue-id="iss_1"]')).toHaveLength(0);
    const remaining = p0.querySelectorAll<HTMLElement>('span[data-issue-id="iss_2"]');
    expect(remaining).toHaveLength(1);
    expect(remaining[0].textContent).toBe("Mpa");
    expect(remaining[0].getAttribute("data-active")).toBe("true");

    // Verify run formatting and sibling paragraph DOM identity were preserved
    expect(p0.children[0]).toBe(run0Bold);
    expect(p0.children[1]).toBe(run0Blue);
    expect(run0Bold.style.fontWeight).toBe("700");
    expect(run0Blue.style.color).toBe("rgb(30, 64, 175)");
    expect(container.querySelectorAll("article > p")[1]).toBe(p1);
    expect(p1.firstElementChild).toBe(p1ChildSpan);
    expect(p1.textContent).toBe("相邻第二段落不受影响。");
  });

  it("treats untrusted HTML-like text strictly as plain text without XSS injection", () => {
    const p = document.createElement("p");
    p.innerHTML = "<span>原始文本</span>";

    const payload = '<img src=x onerror="window.__xss=1">安全文本';
    patchBlockDomText(p, payload);

    expect(p.textContent).toBe(payload);
    expect(p.querySelector("img")).toBeNull();
  });

  it("handles <br>-boundary pure insertions without shifting text to the wrong side of <br>", () => {
    const readWithBreaks = (el: HTMLElement): string => {
      const parts: string[] = [];
      const walk = (node: Node) => {
        if (node.nodeType === Node.TEXT_NODE) {
          parts.push(node.nodeValue ?? "");
        } else if (node.nodeType === Node.ELEMENT_NODE) {
          if ((node as HTMLElement).tagName === "BR") {
            parts.push("\n");
          } else {
            for (let c = node.firstChild; c; c = c.nextSibling) walk(c);
          }
        }
      };
      walk(el);
      return parts.join("");
    };

    // Case 1: trailing <br> -> append text after <br> ("第一行\n" -> "第一行\n第二行")
    const p1 = document.createElement("p");
    p1.innerHTML = "<span>第一行</span><br>";
    patchBlockDomText(p1, "第一行\n第二行");
    expect(p1.querySelectorAll("br")).toHaveLength(1);
    expect(readWithBreaks(p1)).toBe("第一行\n第二行");
    applyBlockHighlights(
      p1,
      makeBlock({ block_id: "b_br1", text: "第一行\n第二行" }),
      [
        makeIssue({
          issue_id: "iss_br1",
          block_id: "b_br1",
          start_offset: 4,
          end_offset: 7,
          original_text: "第二行",
        }),
      ],
      null
    );
    expect(p1.querySelector('span[data-issue-id="iss_br1"]')?.textContent).toBe("第二行");

    // Case 2: leading <br> -> prepend text before <br> ("\n第二行" -> "前置\n第二行")
    const p2 = document.createElement("p");
    p2.innerHTML = '<br><span style="font-weight: 700;">第二行</span>';
    patchBlockDomText(p2, "前置\n第二行");
    expect(p2.querySelectorAll("br")).toHaveLength(1);
    expect(readWithBreaks(p2)).toBe("前置\n第二行");
    expect(p2.querySelector("span")?.textContent).toBe("第二行");
    applyBlockHighlights(
      p2,
      makeBlock({ block_id: "b_br2", text: "前置\n第二行" }),
      [
        makeIssue({
          issue_id: "iss_br2",
          block_id: "b_br2",
          start_offset: 0,
          end_offset: 2,
          original_text: "前置",
        }),
      ],
      null
    );
    expect(p2.querySelector('span[data-issue-id="iss_br2"]')?.textContent).toBe("前置");

    // Case 3: consecutive <br><br> -> insert between breaks ("a\n\nb" -> "a\nx\nb")
    const p3 = document.createElement("p");
    p3.innerHTML = "<span>a</span><br><br><span>b</span>";
    patchBlockDomText(p3, "a\nx\nb");
    expect(p3.querySelectorAll("br")).toHaveLength(2);
    expect(readWithBreaks(p3)).toBe("a\nx\nb");
    applyBlockHighlights(
      p3,
      makeBlock({ block_id: "b_br3", text: "a\nx\nb" }),
      [
        makeIssue({
          issue_id: "iss_br3",
          block_id: "b_br3",
          start_offset: 2,
          end_offset: 3,
          original_text: "x",
        }),
      ],
      null
    );
    expect(p3.querySelector('span[data-issue-id="iss_br3"]')?.textContent).toBe("x");
  });
});

