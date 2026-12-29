export const ZOOM_STEPS = [1, 1.75, 2.5, 3.5] as const;

export const ZOOM_CLICK_MAX_DRIFT = 4;

export function nextZoomIndex(currentIndex: number, stepCount: number = ZOOM_STEPS.length): number {
  if (!Number.isFinite(stepCount) || stepCount <= 1) return 0;
  const normalized = Number.isFinite(currentIndex) && currentIndex >= 0 ? Math.floor(currentIndex) : 0;
  return (normalized + 1) % Math.floor(stepCount);
}

export function zoomScaleAt(index: number, steps: readonly number[] = ZOOM_STEPS): number {
  if (!steps.length) return 1;
  const clamped = Number.isFinite(index)
    ? Math.max(0, Math.min(steps.length - 1, Math.floor(index)))
    : 0;
  const scale = steps[clamped];
  return Number.isFinite(scale) && scale > 0 ? scale : 1;
}

export function isMaxZoomIndex(index: number, stepCount: number = ZOOM_STEPS.length): boolean {
  if (!Number.isFinite(stepCount) || stepCount <= 1) return false;
  return Number.isFinite(index) && Math.floor(index) >= Math.floor(stepCount) - 1;
}

export function isCleanZoomClick(
  startX: number,
  startY: number,
  endX: number,
  endY: number,
  maxDrift: number = ZOOM_CLICK_MAX_DRIFT,
): boolean {
  return Math.hypot(endX - startX, endY - startY) <= maxDrift;
}

export function computeTopLeftAnchorScroll({
  scrollLeft,
  scrollTop,
  prevZoom,
  nextZoom,
  paddingLeft = 0,
  paddingTop = 0,
}: {
  scrollLeft: number;
  scrollTop: number;
  prevZoom: number;
  nextZoom: number;
  paddingLeft?: number;
  paddingTop?: number;
}): { left: number; top: number } {
  const safePrev = Number.isFinite(prevZoom) && prevZoom > 0 ? prevZoom : 1;
  const safeNext = Number.isFinite(nextZoom) && nextZoom > 0 ? nextZoom : 1;
  const ratio = safeNext / safePrev;
  const safePadLeft = Math.max(0, paddingLeft);
  const safePadTop = Math.max(0, paddingTop);
  const safeScrollLeft = Math.max(0, scrollLeft);
  const safeScrollTop = Math.max(0, scrollTop);

  const nextTop = safeScrollTop <= safePadTop
    ? 0
    : Math.max(0, Math.round(safePadTop + (safeScrollTop - safePadTop) * ratio));

  if (safeNext <= 1) {
    return { left: 0, top: nextTop };
  }

  const nextLeft = safeScrollLeft <= safePadLeft
    ? 0
    : Math.max(0, Math.round(safePadLeft + (safeScrollLeft - safePadLeft) * ratio));

  return { left: nextLeft, top: nextTop };
}

export function computeContainedFitSize(
  naturalWidth: number,
  naturalHeight: number,
  maxWidth: number,
  maxHeight: number,
  allowUpscale = false,
): { width: number; height: number } {
  if (
    !Number.isFinite(naturalWidth) || naturalWidth <= 0 ||
    !Number.isFinite(naturalHeight) || naturalHeight <= 0 ||
    !Number.isFinite(maxWidth) || maxWidth <= 0 ||
    !Number.isFinite(maxHeight) || maxHeight <= 0
  ) {
    return { width: 0, height: 0 };
  }
  const rawScale = Math.min(maxWidth / naturalWidth, maxHeight / naturalHeight);
  const scale = allowUpscale ? rawScale : Math.min(1, rawScale);
  return {
    width: Math.max(1, naturalWidth * scale),
    height: Math.max(1, naturalHeight * scale),
  };
}
