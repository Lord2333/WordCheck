import type { DocumentBlock } from "../api/types";

const SKIPPED_DESCENDANT_TAGS = new Set(["SVG", "STYLE", "SCRIPT", "DEL", "NOSCRIPT"]);
const SKIPPED_SECTION_CHROME_TAGS = new Set(["HEADER", "FOOTER", "OL", "UL", "NAV"]);
const BLOCK_ID_ATTR = "data-block-id";

interface ParagraphCandidate {
  element: HTMLElement;
  docIndex: number;
  isTableCell: boolean;
  normText: string;
  compactText: string;
  hasVisual: boolean;
}

function parseMetaInt(value: unknown): number | null {
  if (typeof value === "number" && Number.isInteger(value) && value >= 0) {
    return value;
  }
  if (typeof value === "string" && /^\d+$/.test(value.trim())) {
    const parsed = Number.parseInt(value.trim(), 10);
    return Number.isSafeInteger(parsed) && parsed >= 0 ? parsed : null;
  }
  return null;
}

function normalizeWhitespace(text: string): string {
  return text.replace(/[\u2003\u00a0\s]+/g, " ").trim();
}

function stripWhitespace(text: string): string {
  return text.replace(/[\u2003\u00a0\s]+/g, "");
}

function extractParagraphRawText(el: HTMLElement): string {
  const parts: string[] = [];

  const walk = (node: Node): void => {
    if (node.nodeType === Node.TEXT_NODE) {
      const value = node.nodeValue ?? "";
      if (value) {
        parts.push(value);
      }
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) {
      return;
    }
    const childEl = node as HTMLElement;
    const tag = childEl.tagName.toUpperCase();
    if (SKIPPED_DESCENDANT_TAGS.has(tag) || tag === "TABLE") {
      return;
    }
    if (tag === "BR") {
      parts.push("\n");
      return;
    }
    for (let child = childEl.firstChild; child !== null; child = child.nextSibling) {
      walk(child);
    }
  };

  walk(el);
  return parts.join("");
}

function hasVisualDescendant(el: HTMLElement): boolean {
  return el.querySelector("img, svg, canvas, picture, object") !== null;
}

function isInsideHeaderOrFooter(el: Element, root: Element): boolean {
  let curr: Element | null = el.parentElement;
  while (curr && curr !== root) {
    const tag = curr.tagName.toUpperCase();
    if (tag === "HEADER" || tag === "FOOTER") {
      return true;
    }
    curr = curr.parentElement;
  }
  return false;
}

function getBodyFlowContainers(container: HTMLElement): HTMLElement[] {
  const sectionArticles = Array.from(
    container.querySelectorAll<HTMLElement>("section > article")
  ).filter((el) => !isInsideHeaderOrFooter(el, container));
  if (sectionArticles.length > 0) {
    return sectionArticles;
  }

  const articles = Array.from(container.querySelectorAll<HTMLElement>("article")).filter(
    (el) => !isInsideHeaderOrFooter(el, container)
  );
  if (articles.length > 0) {
    return articles;
  }

  // Fallback for direct or single-wrapper DOM structures (e.g., inWrapper: false or test fixtures)
  let current: HTMLElement = container;
  for (let depth = 0; depth < 3; depth += 1) {
    const directChildren = Array.from(current.children) as HTMLElement[];
    const hasFlow = directChildren.some((c) => {
      const tag = c.tagName.toUpperCase();
      return tag === "P" || tag === "TABLE";
    });
    if (hasFlow) {
      return [current];
    }
    const sections = directChildren.filter((c) => c.tagName.toUpperCase() === "SECTION");
    if (sections.length > 0) {
      return sections;
    }
    if (directChildren.length === 1 && directChildren[0].tagName.toUpperCase() === "DIV") {
      current = directChildren[0];
      continue;
    }
    break;
  }

  return [current];
}

function getDirectTableRows(table: HTMLTableElement): HTMLTableRowElement[] {
  const rows: HTMLTableRowElement[] = [];
  for (const child of Array.from(table.children)) {
    const tag = child.tagName.toUpperCase();
    if (tag === "TR") {
      rows.push(child as HTMLTableRowElement);
    } else if (tag === "TBODY" || tag === "THEAD" || tag === "TFOOT") {
      for (const grand of Array.from(child.children)) {
        if (grand.tagName.toUpperCase() === "TR") {
          rows.push(grand as HTMLTableRowElement);
        }
      }
    }
  }
  return rows;
}

function getDirectRowCells(tr: HTMLTableRowElement): HTMLTableCellElement[] {
  const cells: HTMLTableCellElement[] = [];
  for (const child of Array.from(tr.children)) {
    const tag = child.tagName.toUpperCase();
    if (tag === "TD" || tag === "TH") {
      cells.push(child as HTMLTableCellElement);
    }
  }
  return cells;
}

function getDirectCellParagraphs(cell: HTMLTableCellElement): HTMLElement[] {
  const paragraphs: HTMLElement[] = [];

  const collect = (node: HTMLElement): void => {
    for (const child of Array.from(node.children) as HTMLElement[]) {
      const tag = child.tagName.toUpperCase();
      if (tag === "P") {
        paragraphs.push(child);
      } else if (tag === "TABLE" || SKIPPED_DESCENDANT_TAGS.has(tag)) {
        // Never descend into nested tables or SVG diagrams when collecting direct cell paragraphs
        continue;
      } else {
        collect(child);
      }
    }
  };

  collect(cell);
  return paragraphs;
}

interface CollectedDom {
  topLevelParagraphs: HTMLElement[];
  topLevelTables: HTMLTableElement[];
  candidates: ParagraphCandidate[];
  candidateByEl: Map<HTMLElement, ParagraphCandidate>;
}

function collectDomStructure(container: HTMLElement): CollectedDom {
  const flowContainers = getBodyFlowContainers(container);
  const topLevelParagraphs: HTMLElement[] = [];
  const topLevelTables: HTMLTableElement[] = [];
  const candidates: ParagraphCandidate[] = [];
  const candidateByEl = new Map<HTMLElement, ParagraphCandidate>();

  const registerParagraph = (p: HTMLElement, isTableCell: boolean): void => {
    if (candidateByEl.has(p)) {
      return;
    }
    const rawText = extractParagraphRawText(p);
    const candidate: ParagraphCandidate = {
      element: p,
      docIndex: candidates.length,
      isTableCell,
      normText: normalizeWhitespace(rawText),
      compactText: stripWhitespace(rawText),
      hasVisual: hasVisualDescendant(p),
    };
    candidates.push(candidate);
    candidateByEl.set(p, candidate);
  };

  const walkTable = (table: HTMLTableElement, tableDepth: number): void => {
    if (tableDepth === 0) {
      topLevelTables.push(table);
    }
    const rows = getDirectTableRows(table);
    for (const row of rows) {
      const cells = getDirectRowCells(row);
      for (const cell of cells) {
        walkCellChildren(cell, tableDepth + 1);
      }
    }
  };

  const walkCellChildren = (node: HTMLElement, tableDepth: number): void => {
    for (const child of Array.from(node.children) as HTMLElement[]) {
      const tag = child.tagName.toUpperCase();
      if (SKIPPED_DESCENDANT_TAGS.has(tag)) {
        continue;
      }
      if (tag === "P") {
        registerParagraph(child, true);
      } else if (tag === "TABLE") {
        walkTable(child as HTMLTableElement, tableDepth);
      } else {
        walkCellChildren(child, tableDepth);
      }
    }
  };

  const walkFlow = (node: HTMLElement): void => {
    for (const child of Array.from(node.children) as HTMLElement[]) {
      const tag = child.tagName.toUpperCase();
      if (SKIPPED_DESCENDANT_TAGS.has(tag) || SKIPPED_SECTION_CHROME_TAGS.has(tag)) {
        continue;
      }
      if (tag === "P") {
        topLevelParagraphs.push(child);
        registerParagraph(child, false);
      } else if (tag === "TABLE") {
        walkTable(child as HTMLTableElement, 0);
      } else {
        walkFlow(child);
      }
    }
  };

  for (const flowRoot of flowContainers) {
    walkFlow(flowRoot);
  }

  return {
    topLevelParagraphs,
    topLevelTables,
    candidates,
    candidateByEl,
  };
}

function blockHasVisualMeta(block: DocumentBlock): boolean {
  const meta = block.source_meta;
  if (!meta) {
    return false;
  }
  const images = meta.images;
  return Boolean((Array.isArray(images) && images.length > 0) || meta.has_drawing);
}

function isCandidateTextCompatible(candidate: ParagraphCandidate, block: DocumentBlock): boolean {
  const targets: string[] = [];
  if (block.text) {
    targets.push(block.text);
  }
  if (block.original_text && block.original_text !== block.text) {
    targets.push(block.original_text);
  }
  if (block.auto_number_prefix) {
    targets.push(`${block.auto_number_prefix}${block.text}`);
    targets.push(`${block.auto_number_prefix} ${block.text}`);
  }

  const nonEmptyTargets = targets.filter((t) => normalizeWhitespace(t).length > 0);
  if (nonEmptyTargets.length === 0) {
    // Empty/image-only or auto-number-only paragraph
    if (blockHasVisualMeta(block)) {
      return candidate.hasVisual || candidate.normText === "";
    }
    return candidate.normText === "" || block.auto_number_prefix !== null;
  }

  for (const target of nonEmptyTargets) {
    const targetNorm = normalizeWhitespace(target);
    if (candidate.normText === targetNorm) {
      return true;
    }
    const targetCompact = stripWhitespace(target);
    if (targetCompact.length > 0 && candidate.compactText === targetCompact) {
      return true;
    }
  }
  return false;
}

function isEmptyVisualExact(candidate: ParagraphCandidate, block: DocumentBlock): boolean {
  if (normalizeWhitespace(block.text).length > 0 || normalizeWhitespace(block.original_text).length > 0) {
    return false;
  }
  if (blockHasVisualMeta(block)) {
    return candidate.hasVisual;
  }
  return candidate.normText === "";
}

function lookupStructuralElement(
  block: DocumentBlock,
  dom: CollectedDom
): HTMLElement | null {
  const meta = block.source_meta ?? {};
  const tableIdx = parseMetaInt(meta.table_idx);
  const rowIdx = parseMetaInt(meta.row_idx);
  const colIdx = parseMetaInt(meta.col_idx);
  const paraIdx = parseMetaInt(meta.para_idx);

  if (
    block.block_type === "table_cell" &&
    tableIdx !== null &&
    rowIdx !== null &&
    colIdx !== null &&
    paraIdx !== null
  ) {
    const table = dom.topLevelTables[tableIdx];
    if (!table) {
      return null;
    }
    const rows = getDirectTableRows(table);
    const row = rows[rowIdx];
    if (!row) {
      return null;
    }
    const cells = getDirectRowCells(row);
    const directCell = cells[colIdx];
    if (directCell) {
      const directPara = getDirectCellParagraphs(directCell)[paraIdx] ?? null;
      if (directPara) {
        const directInfo = dom.candidateByEl.get(directPara);
        if (directInfo && isCandidateTextCompatible(directInfo, block)) {
          return directPara;
        }
      }
    }

    // Handle docx-preview gridBefore placeholder <td> (no <p> children) shifting col_idx
    const contentCells = cells.filter((cell) => getDirectCellParagraphs(cell).length > 0);
    const shiftedCell = contentCells[colIdx];
    if (shiftedCell && shiftedCell !== directCell) {
      const shiftedPara = getDirectCellParagraphs(shiftedCell)[paraIdx] ?? null;
      if (shiftedPara) {
        const shiftedInfo = dom.candidateByEl.get(shiftedPara);
        if (shiftedInfo && isCandidateTextCompatible(shiftedInfo, block)) {
          return shiftedPara;
        }
      }
    }

    // Return direct positional element as structural fallback candidate even if text changed
    if (directCell) {
      return getDirectCellParagraphs(directCell)[paraIdx] ?? null;
    }
    return null;
  }

  if (
    (block.block_type === "paragraph" || block.block_type === "heading") &&
    tableIdx === null &&
    paraIdx !== null
  ) {
    return dom.topLevelParagraphs[paraIdx] ?? null;
  }

  return null;
}

/**
 * Maps rendered `docx-preview` paragraph DOM elements inside `container` to backend `DocumentBlock` IDs,
 * stamping `data-block-id="b0"` etc. onto every matched `<p>` element.
 *
 * Uses a two-phase matcher:
 * - Phase A: exact structural coordinates from `source_meta` (`para_idx` or `table_idx/row_idx/col_idx/para_idx`)
 *   with text/visual sanity checks (immune to duplicate text, empty spacer paragraphs, and nested tables).
 * - Phase B: monotonic document-order matching for blocks lacking structural metadata (including nested table cells
 *   or documents whose paragraph indices shifted due to section breaks).
 */
export function mapDocxDomToBlocks(
  container: HTMLElement,
  blocks: DocumentBlock[]
): Map<string, HTMLElement> {
  // Clear stale block-id markers before re-mapping
  const staleMarked = container.querySelectorAll<HTMLElement>(`[${BLOCK_ID_ATTR}]`);
  for (const el of staleMarked) {
    el.removeAttribute(BLOCK_ID_ATTR);
  }

  const result = new Map<string, HTMLElement>();
  if (blocks.length === 0) {
    return result;
  }

  const dom = collectDomStructure(container);
  if (dom.candidates.length === 0) {
    return result;
  }

  const sortedBlocks = [...blocks].sort((a, b) => a.order_index - b.order_index);
  const usedElements = new Set<HTMLElement>();
  const boundDocIndex = new Array<number>(sortedBlocks.length).fill(-1);
  const structuralFallbacks = new Map<number, HTMLElement>();

  const bind = (sortedIdx: number, block: DocumentBlock, el: HTMLElement): void => {
    el.setAttribute(BLOCK_ID_ATTR, block.block_id);
    usedElements.add(el);
    result.set(block.block_id, el);
    const info = dom.candidateByEl.get(el);
    if (info) {
      boundDocIndex[sortedIdx] = info.docIndex;
    }
  };

  // Phase A: High-confidence structural matching from source_meta
  for (let i = 0; i < sortedBlocks.length; i += 1) {
    const block = sortedBlocks[i];
    const el = lookupStructuralElement(block, dom);
    if (!el || usedElements.has(el)) {
      continue;
    }
    const candidate = dom.candidateByEl.get(el);
    if (candidate && isCandidateTextCompatible(candidate, block)) {
      bind(i, block, el);
    } else {
      structuralFallbacks.set(i, el);
    }
  }

  // Phase B: Monotonic document-order matching for remaining blocks (nested tables, missing meta, shifted indices)
  for (let i = 0; i < sortedBlocks.length; i += 1) {
    const block = sortedBlocks[i];
    if (result.has(block.block_id)) {
      continue;
    }

    let minDocIdx = -1;
    for (let j = i - 1; j >= 0; j -= 1) {
      if (boundDocIndex[j] !== -1) {
        minDocIdx = boundDocIndex[j];
        break;
      }
    }
    let maxDocIdx = Number.POSITIVE_INFINITY;
    for (let j = i + 1; j < sortedBlocks.length; j += 1) {
      if (boundDocIndex[j] !== -1) {
        maxDocIdx = boundDocIndex[j];
        break;
      }
    }

    const expectTableCell = block.block_type === "table_cell";
    const isEmptyBlock =
      normalizeWhitespace(block.text).length === 0 &&
      normalizeWhitespace(block.original_text).length === 0;

    const findBest = (
      predicate: (c: ParagraphCandidate) => boolean
    ): ParagraphCandidate | undefined => {
      return dom.candidates.find((c) => !usedElements.has(c.element) && predicate(c));
    };

    const matchesBlock = (c: ParagraphCandidate): boolean =>
      isEmptyBlock ? isEmptyVisualExact(c, block) : isCandidateTextCompatible(c, block);

    const matched =
      // 1. Inside exact monotonic window + same table/body kind
      findBest(
        (c) =>
          c.docIndex > minDocIdx &&
          c.docIndex < maxDocIdx &&
          c.isTableCell === expectTableCell &&
          matchesBlock(c)
      ) ??
      // 2. Inside exact monotonic window (any kind)
      findBest((c) => c.docIndex > minDocIdx && c.docIndex < maxDocIdx && matchesBlock(c)) ??
      // 3. After previous bound block + same kind
      findBest(
        (c) => c.docIndex > minDocIdx && c.isTableCell === expectTableCell && matchesBlock(c)
      ) ??
      // 4. Anywhere unused + matching text
      findBest((c) => matchesBlock(c));

    if (matched) {
      bind(i, block, matched.element);
      continue;
    }

    // 5. Fallback to unused structural position (e.g., if symbol glyphs or edited text differed)
    const fallbackEl = structuralFallbacks.get(i);
    if (fallbackEl && !usedElements.has(fallbackEl)) {
      bind(i, block, fallbackEl);
    }
  }

  return result;
}
