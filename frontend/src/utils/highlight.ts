import type { IssueStatus, ReviewIssue } from "../api/types";

export type HighlightTone = "lexicon" | "hard_rule" | "concept";

export interface TextSegment {
  start: number;
  end: number;
  text: string;
  issues: ReviewIssue[];
  primaryTone: HighlightTone | null;
}

export interface SegmentOptions {
  statuses?: IssueStatus[];
}

const DEFAULT_VISIBLE_STATUSES: ReadonlySet<IssueStatus> = new Set(["pending"]);

const TONE_PRIORITY: Record<HighlightTone, number> = {
  lexicon: 3,
  hard_rule: 2,
  concept: 1,
};

/**
 * Maps an issue to one of the three semantic proofreading underline colors:
 * - lexicon (red): domain lexicon typo / deprecated term
 * - hard_rule (amber/orange): numbering, refs, unit casing, punctuation, consistency
 * - concept (violet/purple): confused concepts, LLM grammar/logic, or hybrid opinions
 */
export function classifyIssueTone(issue: ReviewIssue): HighlightTone {
  const category = (issue.category || "").toLowerCase();
  if (
    issue.source === "llm" ||
    issue.source === "hybrid" ||
    category === "confused_concept" ||
    category.includes("concept")
  ) {
    return "concept";
  }
  if (issue.source === "hard_rule") {
    return "hard_rule";
  }
  return "lexicon";
}

function pickPrimaryTone(issues: ReviewIssue[]): HighlightTone | null {
  if (issues.length === 0) {
    return null;
  }
  let best = classifyIssueTone(issues[0]);
  for (let i = 1; i < issues.length; i += 1) {
    const candidate = classifyIssueTone(issues[i]);
    if (TONE_PRIORITY[candidate] > TONE_PRIORITY[best]) {
      best = candidate;
    }
  }
  return best;
}

interface ClampedSpan {
  start: number;
  end: number;
  issue: ReviewIssue;
}

/**
 * Pure multi-interval text segmenter.
 * Splits `text` into contiguous non-overlapping slices covering [0, text.length)
 * such that `segments.map(s => s.text).join("") === text` always holds.
 * Overlapping issues share sub-segments with all covering issues attached.
 */
export function segmentTextWithIssues(
  text: string,
  issues: ReviewIssue[],
  options?: SegmentOptions
): TextSegment[] {
  const len = text.length;
  if (len === 0) {
    return [];
  }

  const allowedStatuses = options?.statuses
    ? new Set<IssueStatus>(options.statuses)
    : DEFAULT_VISIBLE_STATUSES;

  const spans: ClampedSpan[] = [];
  const boundarySet = new Set<number>([0, len]);

  for (const issue of issues) {
    if (issue.is_paragraph_level) {
      continue;
    }
    if (!allowedStatuses.has(issue.status)) {
      continue;
    }

    const rawStart = Number.isFinite(issue.start_offset) ? Math.trunc(issue.start_offset) : 0;
    const rawEnd = Number.isFinite(issue.end_offset) ? Math.trunc(issue.end_offset) : 0;
    if (rawEnd <= rawStart) {
      continue;
    }

    const clampedStart = Math.max(0, Math.min(len, rawStart));
    const clampedEnd = Math.max(0, Math.min(len, rawEnd));
    if (clampedEnd <= clampedStart) {
      continue;
    }

    spans.push({ start: clampedStart, end: clampedEnd, issue });
    boundarySet.add(clampedStart);
    boundarySet.add(clampedEnd);
  }

  if (spans.length === 0) {
    return [
      {
        start: 0,
        end: len,
        text,
        issues: [],
        primaryTone: null,
      },
    ];
  }

  const boundaries = Array.from(boundarySet).sort((a, b) => a - b);
  const segments: TextSegment[] = [];

  for (let i = 0; i < boundaries.length - 1; i += 1) {
    const start = boundaries[i];
    const end = boundaries[i + 1];
    if (end <= start) {
      continue;
    }

    const activeIssues: ReviewIssue[] = [];
    for (const span of spans) {
      if (span.start <= start && span.end >= end) {
        activeIssues.push(span.issue);
      }
    }

    segments.push({
      start,
      end,
      text: text.slice(start, end),
      issues: activeIssues,
      primaryTone: pickPrimaryTone(activeIssues),
    });
  }

  return segments;
}
