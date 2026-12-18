import type { DocumentBlock, ReviewIssue } from "../api/types";
import { segmentTextWithIssues, type HighlightTone, type TextSegment } from "./highlight";

const HIGHLIGHT_ATTR = "data-issue-highlight";
const SKIPPED_CONTAINER_TAGS = new Set(["SVG", "STYLE", "SCRIPT", "DEL", "TABLE", "NOSCRIPT"]);

const TONE_CLASS_MAP: Record<HighlightTone, string> = {
  lexicon: "issue-underline issue-underline-lexicon",
  hard_rule: "issue-underline issue-underline-hard-rule",
  concept: "issue-underline issue-underline-concept",
};

const SOURCE_LABELS: Record<ReviewIssue["source"], string> = {
  lexicon: "本地词库",
  hard_rule: "硬规范",
  llm: "大模型",
  hybrid: "综合校验",
};

type FlowUnit =
  | {
      kind: "text";
      node: Text;
      start: number;
      end: number;
    }
  | {
      kind: "br";
      node: HTMLBRElement;
      start: number;
      end: number;
    }
  | {
      kind: "wbr";
      node: HTMLElement;
      start: number;
      end: number;
    };

function collectFlowUnits(blockEl: HTMLElement): { units: FlowUnit[]; text: string } {
  const units: FlowUnit[] = [];
  const parts: string[] = [];
  let cursor = 0;

  const walk = (node: Node): void => {
    if (node.nodeType === Node.TEXT_NODE) {
      const textNode = node as Text;
      const value = textNode.nodeValue ?? "";
      if (value.length > 0) {
        units.push({
          kind: "text",
          node: textNode,
          start: cursor,
          end: cursor + value.length,
        });
        parts.push(value);
        cursor += value.length;
      }
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) {
      return;
    }
    const el = node as HTMLElement;
    const tag = el.tagName.toUpperCase();
    if (SKIPPED_CONTAINER_TAGS.has(tag) || el.getAttribute("data-docx-overlay") === "true") {
      return;
    }
    if (tag === "BR") {
      units.push({
        kind: "br",
        node: el as HTMLBRElement,
        start: cursor,
        end: cursor + 1,
      });
      parts.push("\n");
      cursor += 1;
      return;
    }
    if (tag === "WBR") {
      units.push({
        kind: "wbr",
        node: el,
        start: cursor,
        end: cursor + 1,
      });
      parts.push("-");
      cursor += 1;
      return;
    }
    for (let child = el.firstChild; child !== null; child = child.nextSibling) {
      walk(child);
    }
  };

  walk(blockEl);
  return { units, text: parts.join("") };
}

/**
 * Unwraps all highlight `<span data-issue-highlight="true">` wrappers inside `blockEl`
 * and merges split adjacent `Text` nodes back into their original Run elements without
 * destroying Run `<span>` references or styles.
 */
export function clearBlockHighlights(blockEl: HTMLElement): void {
  const wrappers = Array.from(
    blockEl.querySelectorAll<HTMLElement>(`span[${HIGHLIGHT_ATTR}="true"]`)
  );
  if (wrappers.length === 0) {
    return;
  }

  const affectedParents = new Set<Node>();
  // Process in reverse document order so nested wrappers (if any) unwrap cleanly inner-first.
  for (let i = wrappers.length - 1; i >= 0; i -= 1) {
    const wrapper = wrappers[i];
    const parent = wrapper.parentNode;
    if (!parent) {
      continue;
    }
    affectedParents.add(parent);
    while (wrapper.firstChild) {
      parent.insertBefore(wrapper.firstChild, wrapper);
    }
    parent.removeChild(wrapper);
  }

  for (const parent of affectedParents) {
    if (typeof parent.normalize === "function") {
      parent.normalize();
    }
  }
}

function findNearestOccurrence(haystack: string, needle: string, expectedStart: number): number {
  if (!needle) {
    return -1;
  }
  let bestIdx = -1;
  let bestDist = Number.POSITIVE_INFINITY;
  let searchFrom = 0;

  while (searchFrom <= haystack.length - needle.length) {
    const idx = haystack.indexOf(needle, searchFrom);
    if (idx === -1) {
      break;
    }
    const dist = Math.abs(idx - expectedStart);
    if (dist < bestDist) {
      bestDist = dist;
      bestIdx = idx;
    }
    searchFrom = idx + 1;
  }

  return bestIdx;
}

function resolveSegmentsForDomText(
  domText: string,
  blockText: string,
  blockIssues: ReviewIssue[]
): TextSegment[] {
  if (domText.length === 0) {
    return [];
  }

  // Fast path: 1:1 character alignment (including \u2003 tabs and <br> -> \n)
  if (
    domText === blockText ||
    domText.length === blockText.length ||
    domText.replace(/\u2003/g, "\t") === blockText
  ) {
    return segmentTextWithIssues(domText, blockIssues);
  }

  // Realignment fallback when DOM contains minor non-extracted glyphs (e.g. footnote reference numbers)
  const realignedIssues: ReviewIssue[] = [];
  for (const issue of blockIssues) {
    if (issue.status !== "pending" || issue.is_paragraph_level) {
      continue;
    }
    const expectedLen = Math.max(0, issue.end_offset - issue.start_offset);
    const needle =
      issue.original_text ||
      (expectedLen > 0 ? blockText.slice(issue.start_offset, issue.end_offset) : "");
    if (!needle) {
      continue;
    }
    const found = findNearestOccurrence(domText, needle, issue.start_offset);
    if (found !== -1) {
      realignedIssues.push({
        ...issue,
        start_offset: found,
        end_offset: found + needle.length,
      });
    }
  }

  return segmentTextWithIssues(domText, realignedIssues);
}

function createHighlightSpan(
  doc: Document,
  text: string,
  seg: TextSegment,
  blockId: string,
  selectedIssueId: string | null
): HTMLSpanElement {
  const primaryIssue = seg.issues[0];
  const tone = seg.primaryTone ?? "lexicon";
  const isActive =
    selectedIssueId !== null && seg.issues.some((iss) => iss.issue_id === selectedIssueId);
  const overlapClass = seg.issues.length > 1 ? " issue-underline-overlap" : "";

  const span = doc.createElement("span");
  span.setAttribute(HIGHLIGHT_ATTR, "true");
  span.setAttribute("data-block-id", blockId);
  span.setAttribute("data-issue-id", primaryIssue.issue_id);
  span.setAttribute("data-issue-ids", seg.issues.map((i) => i.issue_id).join(","));
  span.setAttribute("data-tone", tone);
  span.setAttribute("data-active", isActive ? "true" : "false");
  span.setAttribute("role", "button");
  span.setAttribute("tabindex", "0");
  span.className = `${TONE_CLASS_MAP[tone]}${overlapClass}`;
  span.title = `${SOURCE_LABELS[primaryIssue.source]}：${
    primaryIssue.reason || primaryIssue.suggested_text || "点击处理"
  }`;
  span.appendChild(doc.createTextNode(text));
  return span;
}

/**
 * Applies semantic proofreading wavy/solid/dashed underlines across arbitrary Run `<span>`
 * boundaries inside `blockEl`. Always clears previous highlights first so repeated calls
 * are strictly idempotent and original Run elements/styles remain intact.
 */
export function applyBlockHighlights(
  blockEl: HTMLElement,
  block: DocumentBlock,
  issues: ReviewIssue[],
  selectedIssueId: string | null
): void {
  clearBlockHighlights(blockEl);

  const blockIssues = issues.filter(
    (iss) =>
      iss.block_id === block.block_id && iss.status === "pending" && !iss.is_paragraph_level
  );
  if (blockIssues.length === 0) {
    return;
  }

  const { units, text: domText } = collectFlowUnits(blockEl);
  if (units.length === 0 || domText.length === 0) {
    return;
  }

  const segments = resolveSegmentsForDomText(domText, block.text, blockIssues);
  if (segments.length === 0 || !segments.some((s) => s.issues.length > 0)) {
    return;
  }

  const doc = blockEl.ownerDocument;
  let segCursor = 0;

  for (const unit of units) {
    if (unit.kind !== "text") {
      continue;
    }

    const parent = unit.node.parentNode;
    if (!parent) {
      continue;
    }

    while (segCursor < segments.length && segments[segCursor].end <= unit.start) {
      segCursor += 1;
    }

    const overlapping: TextSegment[] = [];
    for (let k = segCursor; k < segments.length && segments[k].start < unit.end; k += 1) {
      overlapping.push(segments[k]);
    }

    // Fast path: leave untouched text nodes completely alone
    if (!overlapping.some((s) => s.issues.length > 0)) {
      continue;
    }

    const nodeValue = unit.node.nodeValue ?? "";
    const frag = doc.createDocumentFragment();
    let coveredUpTo = unit.start;

    for (const seg of overlapping) {
      const sliceStart = Math.max(unit.start, seg.start);
      const sliceEnd = Math.min(unit.end, seg.end);
      if (sliceEnd <= sliceStart) {
        continue;
      }

      if (sliceStart > coveredUpTo) {
        frag.appendChild(
          doc.createTextNode(nodeValue.slice(coveredUpTo - unit.start, sliceStart - unit.start))
        );
      }

      const sliceText = nodeValue.slice(sliceStart - unit.start, sliceEnd - unit.start);
      if (seg.issues.length > 0 && seg.primaryTone) {
        frag.appendChild(createHighlightSpan(doc, sliceText, seg, block.block_id, selectedIssueId));
      } else {
        frag.appendChild(doc.createTextNode(sliceText));
      }

      coveredUpTo = sliceEnd;
    }

    if (coveredUpTo < unit.end) {
      frag.appendChild(doc.createTextNode(nodeValue.slice(coveredUpTo - unit.start)));
    }

    parent.replaceChild(frag, unit.node);
  }
}

function createTextWithBreaksFragment(doc: Document, value: string): DocumentFragment {
  const frag = doc.createDocumentFragment();
  const lines = value.split("\n");
  for (let i = 0; i < lines.length; i += 1) {
    if (i > 0) {
      frag.appendChild(doc.createElement("br"));
    }
    if (lines[i].length > 0 || lines.length === 1) {
      frag.appendChild(doc.createTextNode(lines[i]));
    }
  }
  return frag;
}

function replaceTextNodeContent(node: Text, value: string): void {
  if (!value.includes("\n")) {
    node.nodeValue = value;
    return;
  }
  const parent = node.parentNode;
  if (!parent) {
    node.nodeValue = value;
    return;
  }
  const frag = createTextWithBreaksFragment(node.ownerDocument, value);
  parent.replaceChild(frag, node);
}

function findFirstRunHost(blockEl: HTMLElement): HTMLElement {
  for (const child of Array.from(blockEl.children) as HTMLElement[]) {
    const tag = child.tagName.toUpperCase();
    if (tag === "SPAN" && !SKIPPED_CONTAINER_TAGS.has(tag)) {
      return child;
    }
  }
  return blockEl;
}

/**
 * Updates `blockEl`'s displayed text in-place using a minimal common-prefix / common-suffix diff,
 * preserving existing Run `<span>` DOM nodes and their inline styles while never touching sibling
 * paragraphs in the rendered document. Always inserts strictly as plain `Text` nodes (XSS-safe).
 */
export function patchBlockDomText(blockEl: HTMLElement, newText: string): void {
  clearBlockHighlights(blockEl);

  const doc = blockEl.ownerDocument;
  const { units, text: oldText } = collectFlowUnits(blockEl);

  if (oldText === newText) {
    return;
  }

  // Empty paragraph with no existing text/break units
  if (units.length === 0) {
    if (newText.length === 0) {
      return;
    }
    const host = findFirstRunHost(blockEl);
    host.appendChild(createTextWithBreaksFragment(doc, newText));
    return;
  }

  // Compute minimal common prefix & suffix so untouched runs remain 100% preserved
  const minLen = Math.min(oldText.length, newText.length);
  let prefixLen = 0;
  while (prefixLen < minLen && oldText.charCodeAt(prefixLen) === newText.charCodeAt(prefixLen)) {
    prefixLen += 1;
  }

  let suffixLen = 0;
  const maxSuffix = minLen - prefixLen;
  while (
    suffixLen < maxSuffix &&
    oldText.charCodeAt(oldText.length - 1 - suffixLen) ===
      newText.charCodeAt(newText.length - 1 - suffixLen)
  ) {
    suffixLen += 1;
  }

  const replaceStart = prefixLen;
  const replaceEnd = oldText.length - suffixLen;
  const inserted = newText.slice(prefixLen, newText.length - suffixLen);

  // Pure insertion at replaceStart === replaceEnd
  if (replaceStart === replaceEnd) {
    const targetUnit = units.find(
      (u) => u.kind === "text" && replaceStart >= u.start && replaceStart <= u.end
    );
    if (targetUnit && targetUnit.kind === "text") {
      const localOffset = Math.max(
        0,
        Math.min(targetUnit.node.length, replaceStart - targetUnit.start)
      );
      const val = targetUnit.node.nodeValue ?? "";
      replaceTextNodeContent(
        targetUnit.node,
        `${val.slice(0, localOffset)}${inserted}${val.slice(localOffset)}`
      );
    } else {
      // Boundary falls on or between <br>/<wbr> elements: insert positionally by DOM anchor
      const frag = createTextWithBreaksFragment(doc, inserted);
      const nextUnit = units.find((u) => u.start >= replaceStart);
      if (nextUnit && nextUnit.node.parentNode) {
        nextUnit.node.parentNode.insertBefore(frag, nextUnit.node);
      } else {
        let prevUnit: FlowUnit | null = null;
        for (let i = units.length - 1; i >= 0; i -= 1) {
          if (units[i].end <= replaceStart) {
            prevUnit = units[i];
            break;
          }
        }
        if (prevUnit && prevUnit.node.parentNode) {
          prevUnit.node.parentNode.insertBefore(frag, prevUnit.node.nextSibling);
        } else {
          findFirstRunHost(blockEl).appendChild(frag);
        }
      }
    }
  } else {
    // Replacement or deletion over [replaceStart, replaceEnd)
    let insertedPlaced = false;
    for (const unit of units) {
      if (unit.end <= replaceStart || unit.start >= replaceEnd) {
        continue;
      }

      if (unit.kind === "text") {
        const val = unit.node.nodeValue ?? "";
        const keepBefore =
          replaceStart > unit.start ? val.slice(0, replaceStart - unit.start) : "";
        const keepAfter =
          replaceEnd < unit.end ? val.slice(replaceEnd - unit.start) : "";

        if (!insertedPlaced) {
          insertedPlaced = true;
          replaceTextNodeContent(unit.node, `${keepBefore}${inserted}${keepAfter}`);
        } else {
          replaceTextNodeContent(unit.node, `${keepBefore}${keepAfter}`);
        }
      } else {
        // <br> or <wbr> falls completely inside [replaceStart, replaceEnd)
        const parent = unit.node.parentNode;
        if (!insertedPlaced && inserted.length > 0 && parent) {
          insertedPlaced = true;
          parent.replaceChild(createTextWithBreaksFragment(doc, inserted), unit.node);
        } else if (parent) {
          parent.removeChild(unit.node);
        }
      }
    }

    if (!insertedPlaced && inserted.length > 0) {
      findFirstRunHost(blockEl).appendChild(createTextWithBreaksFragment(doc, inserted));
    }
  }

  // Final safety invariant: guarantee rendered text equals newText without destroying media nodes
  const { units: postUnits, text: postText } = collectFlowUnits(blockEl);
  if (postText !== newText) {
    let firstText: Text | null = null;
    for (const u of postUnits) {
      if (u.kind === "text") {
        if (!firstText) {
          firstText = u.node;
        } else {
          u.node.nodeValue = "";
        }
      } else if (u.node.parentNode) {
        u.node.parentNode.removeChild(u.node);
      }
    }
    if (firstText) {
      replaceTextNodeContent(firstText, newText);
    } else if (newText.length > 0) {
      findFirstRunHost(blockEl).appendChild(createTextWithBreaksFragment(doc, newText));
    }
  }
}
