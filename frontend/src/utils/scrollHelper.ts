export interface ScrollCenteredOptions {
  /** Scroll distance (px) above which scrolling jumps instantaneously instead of smoothly. Defaults to 2400. */
  instantThresholdPx?: number;
  /** Invoked after the 2-frame stabilization check (and any residual drift correction) completes. */
  onSettled?: () => void;
}

export const DEFAULT_INSTANT_SCROLL_THRESHOLD_PX = 2400;
export const RESIDUAL_DRIFT_TOLERANCE_PX = 24;

interface MeasuredScrollTarget {
  deltaY: number;
  deltaX: number;
  horizontalOutOfView: boolean;
  nextTop: number;
  nextLeft: number;
}

function clampScrollCoord(raw: number, maxScroll: number): number {
  const clamped = maxScroll > 0 ? Math.max(0, Math.min(maxScroll, raw)) : Math.max(0, raw);
  const rounded = Math.round(clamped);
  return rounded === 0 ? 0 : rounded;
}

function measureCenteredScroll(
  container: HTMLElement,
  target: HTMLElement
): MeasuredScrollTarget {
  const vpRect = container.getBoundingClientRect();
  const targetRect = target.getBoundingClientRect();

  // Visual viewport-space delta naturally incorporates any CSS transform: scale(...) on ancestors.
  const deltaY =
    targetRect.top - vpRect.top - (vpRect.height - targetRect.height) / 2;

  const vpRight = vpRect.left + vpRect.width;
  const targetRight = targetRect.left + targetRect.width;
  const horizontalOutOfView =
    vpRect.width > 0 && (targetRect.left < vpRect.left || targetRight > vpRight);

  const deltaX = horizontalOutOfView
    ? targetRect.left - vpRect.left - (vpRect.width - targetRect.width) / 2
    : 0;

  const maxScrollTop = container.scrollHeight - container.clientHeight;
  const maxScrollLeft = container.scrollWidth - container.clientWidth;

  const nextTop = clampScrollCoord(container.scrollTop + deltaY, maxScrollTop);
  const nextLeft = horizontalOutOfView
    ? clampScrollCoord(container.scrollLeft + deltaX, maxScrollLeft)
    : container.scrollLeft === 0
      ? 0
      : container.scrollLeft;

  return {
    deltaY,
    deltaX,
    horizontalOutOfView,
    nextTop,
    nextLeft,
  };
}

function applyScroll(
  container: HTMLElement,
  top: number,
  left: number,
  behavior: ScrollBehavior
): void {
  if (typeof container.scrollTo === "function") {
    container.scrollTo({ top, left, behavior });
  } else {
    container.scrollTop = top;
    container.scrollLeft = left;
  }
}

/**
 * Scroll `container` so `target` is vertically centered (and horizontally centered only if out of
 * view), using visual `getBoundingClientRect()` coordinates that remain exact under CSS transforms.
 *
 * Jumps farther than `instantThresholdPx` (default 2400px) use `"instant"` to avoid multi-second
 * smooth-scroll drift on long documents; shorter jumps use `"smooth"`. Two animation frames later,
 * residual layout drift > 24px (e.g. from late images or ResizeObserver height updates) is corrected
 * instantaneously before invoking `onSettled`.
 *
 * Returns a cleanup function that cancels pending animation frames and suppresses `onSettled`.
 */
export function scrollElementCenteredInContainer(
  container: HTMLElement,
  target: HTMLElement,
  options?: ScrollCenteredOptions
): () => void {
  let cancelled = false;
  let rafId1: number | null = null;
  let rafId2: number | null = null;

  const wasConnected = container.isConnected && target.isConnected;
  const instantThreshold =
    options?.instantThresholdPx ?? DEFAULT_INSTANT_SCROLL_THRESHOLD_PX;

  const initial = measureCenteredScroll(container, target);
  const isLongJump =
    Math.abs(initial.deltaY) > instantThreshold ||
    Math.abs(initial.deltaX) > instantThreshold;
  const initialBehavior: ScrollBehavior = isLongJump ? "instant" : "smooth";

  applyScroll(container, initial.nextTop, initial.nextLeft, initialBehavior);

  const scheduleFrame = (cb: () => void): number => {
    if (typeof requestAnimationFrame === "function") {
      return requestAnimationFrame(() => cb());
    }
    return setTimeout(cb, 16) as unknown as number;
  };

  const cancelFrame = (id: number): void => {
    if (typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(id);
    } else {
      clearTimeout(id);
    }
  };

  const isStale = () =>
    cancelled || (wasConnected && (!container.isConnected || !target.isConnected));

  rafId1 = scheduleFrame(() => {
    rafId1 = null;
    if (isStale()) {
      return;
    }

    rafId2 = scheduleFrame(() => {
      rafId2 = null;
      if (isStale()) {
        return;
      }

      const residual = measureCenteredScroll(container, target);

      const needsYCorrection =
        initialBehavior === "instant"
          ? Math.abs(residual.deltaY) > RESIDUAL_DRIFT_TOLERANCE_PX &&
            Math.abs(residual.nextTop - container.scrollTop) > 1
          : Math.abs(residual.nextTop - initial.nextTop) >
              RESIDUAL_DRIFT_TOLERANCE_PX &&
            Math.abs(residual.nextTop - container.scrollTop) > 1;

      const needsXCorrection =
        residual.horizontalOutOfView &&
        (initialBehavior === "instant"
          ? Math.abs(residual.deltaX) > RESIDUAL_DRIFT_TOLERANCE_PX &&
            Math.abs(residual.nextLeft - container.scrollLeft) > 1
          : Math.abs(residual.nextLeft - initial.nextLeft) >
              RESIDUAL_DRIFT_TOLERANCE_PX &&
            Math.abs(residual.nextLeft - container.scrollLeft) > 1);

      if (needsYCorrection || needsXCorrection) {
        const correctedTop =
          needsYCorrection || initialBehavior === "smooth"
            ? residual.nextTop
            : container.scrollTop;
        const correctedLeft = needsXCorrection
          ? residual.nextLeft
          : initial.horizontalOutOfView && initialBehavior === "smooth"
            ? residual.nextLeft
            : container.scrollLeft;

        applyScroll(container, correctedTop, correctedLeft, "instant");
      }

      if (!isStale()) {
        options?.onSettled?.();
      }
    });
  });

  return () => {
    cancelled = true;
    if (rafId1 !== null) {
      cancelFrame(rafId1);
      rafId1 = null;
    }
    if (rafId2 !== null) {
      cancelFrame(rafId2);
      rafId2 = null;
    }
  };
}
