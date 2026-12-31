export const ZOOM_STEPS = [1, 1.75, 2.5, 3.5, 5.25, 7, 8.75] as const;

export const ZOOM_CLICK_MAX_DRIFT = 4;

export function nextZoomIndex(currentIndex: number, stepCount: number = ZOOM_STEPS.length): number {
  if (!Number.isFinite(stepCount) || stepCount <= 1) return 0;
  const normalized = Number.isFinite(currentIndex) && currentIndex >= 0 ? Math.floor(currentIndex) : 0;
  return (normalized + 1) % Math.floor(stepCount);
}

export function stepZoomIn(currentIndex: number, stepCount: number = ZOOM_STEPS.length): number {
  if (!Number.isFinite(stepCount) || stepCount <= 1) return 0;
  const maxIndex = Math.floor(stepCount) - 1;
  const normalized = Number.isFinite(currentIndex) ? Math.max(0, Math.min(maxIndex, Math.floor(currentIndex))) : 0;
  return Math.min(maxIndex, normalized + 1);
}

export function stepZoomOut(currentIndex: number, stepCount: number = ZOOM_STEPS.length): number {
  if (!Number.isFinite(stepCount) || stepCount <= 1) return 0;
  const maxIndex = Math.floor(stepCount) - 1;
  const normalized = Number.isFinite(currentIndex) ? Math.max(0, Math.min(maxIndex, Math.floor(currentIndex))) : 0;
  return Math.max(0, normalized - 1);
}

export function zoomScaleAt(index: number, steps: readonly number[] = ZOOM_STEPS): number {
  if (!steps.length) return 1;
  const clamped = Number.isFinite(index)
    ? Math.max(0, Math.min(steps.length - 1, Math.floor(index)))
    : 0;
  const scale = steps[clamped];
  return Number.isFinite(scale) && scale > 0 ? scale : 1;
}

export function isMinZoomIndex(index: number): boolean {
  return !Number.isFinite(index) || Math.floor(index) <= 0;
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

// Each viewport accumulates its own fine trackpad deltas. A reversal should
// respond immediately, even in the tail of a fast scroll in the other direction.
export function createWheelStepper() {
  let total = 0;
  let direction = 0;
  let lastInput = -Infinity;
  let lastStep = -Infinity;
  return (index: number, deltaY: number, deltaMode: number, time: number) => {
    if (!deltaY || !Number.isFinite(deltaY)) return index;
    const sign = Math.sign(deltaY);
    if (sign !== direction || time - lastInput > 180) {
      total = 0;
      lastStep = -Infinity;
    }
    direction = sign;
    lastInput = time;
    // WheelEvent units are pixels (0), lines (1), or pages (2).
    const pixels = deltaMode === 1 ? Math.abs(deltaY) * 40 : deltaMode === 2 ? 100 : Math.abs(deltaY);
    if (time - lastStep < 65) return index;
    total += pixels;
    if (total < 40) return index;
    total = 0;
    lastStep = time;
    return sign < 0 ? stepZoomIn(index) : stepZoomOut(index);
  };
}

export function advancePan(
  start: { x: number; y: number; left: number; top: number },
  clientX: number,
  clientY: number,
  alreadyDragging: boolean,
): { left: number; top: number } | null {
  if (!alreadyDragging && isCleanZoomClick(start.x, start.y, clientX, clientY)) return null;
  // The native scroll container enforces the far edges as its size changes.
  return {
    left: Math.max(0, start.left + start.x - clientX),
    top: Math.max(0, start.top + start.y - clientY),
  };
}

export function computePointAnchorScroll({
  pointX,
  pointY,
  pointerX,
  pointerY,
  prevZoom,
  nextZoom,
  paddingLeft = 0,
  paddingTop = 0,
}: {
  pointX: number;
  pointY: number;
  pointerX: number;
  pointerY: number;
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
  const safePointX = Math.max(0, pointX);
  const safePointY = Math.max(0, pointY);
  const safePointerX = Math.max(0, pointerX);
  const safePointerY = Math.max(0, pointerY);

  const nextTop = Math.max(0, Math.round(safePadTop + safePointY * ratio - safePointerY));

  if (safeNext <= 1) {
    return { left: 0, top: nextTop };
  }

  const nextLeft = Math.max(0, Math.round(safePadLeft + safePointX * ratio - safePointerX));
  return { left: nextLeft, top: nextTop };
}

export function computeCenterZoomAnchorScroll({
  imageLeft,
  imageTop,
  imageWidth,
  imageHeight,
  viewportLeft,
  viewportTop,
  viewportWidth,
  viewportHeight,
  prevZoom,
  nextZoom,
  paddingLeft = 0,
  paddingTop = 0,
}: {
  imageLeft: number;
  imageTop: number;
  imageWidth: number;
  imageHeight: number;
  viewportLeft: number;
  viewportTop: number;
  viewportWidth: number;
  viewportHeight: number;
  prevZoom: number;
  nextZoom: number;
  paddingLeft?: number;
  paddingTop?: number;
}): { left: number; top: number } {
  const safeNext = Number.isFinite(nextZoom) && nextZoom > 0 ? nextZoom : 1;
  if (safeNext <= 1) {
    return { left: 0, top: 0 };
  }
  const pointerX = Math.max(0, viewportWidth / 2);
  const pointerY = Math.max(0, viewportHeight / 2);
  const centerClientX = viewportLeft + pointerX;
  const centerClientY = viewportTop + pointerY;
  const pointX = Math.max(0, Math.min(Math.max(0, imageWidth), centerClientX - imageLeft));
  const pointY = Math.max(0, Math.min(Math.max(0, imageHeight), centerClientY - imageTop));
  return computePointAnchorScroll({
    pointX,
    pointY,
    pointerX,
    pointerY,
    prevZoom,
    nextZoom: safeNext,
    paddingLeft,
    paddingTop,
  });
}

export function computeViewportCenterAnchorScroll({
  scrollLeft,
  scrollTop,
  viewportWidth,
  viewportHeight,
  prevZoom,
  nextZoom,
  paddingLeft = 0,
  paddingTop = 0,
}: {
  scrollLeft: number;
  scrollTop: number;
  viewportWidth: number;
  viewportHeight: number;
  prevZoom: number;
  nextZoom: number;
  paddingLeft?: number;
  paddingTop?: number;
}): { left: number; top: number } {
  const safePrev = Number.isFinite(prevZoom) && prevZoom > 0 ? prevZoom : 1;
  const safeNext = Number.isFinite(nextZoom) && nextZoom > 0 ? nextZoom : 1;
  const safeScrollLeft = Math.max(0, scrollLeft);
  const safeScrollTop = Math.max(0, scrollTop);
  const safePadLeft = Math.max(0, paddingLeft);
  const safePadTop = Math.max(0, paddingTop);
  const safeViewportWidth = Math.max(0, viewportWidth);
  const safeViewportHeight = Math.max(0, viewportHeight);

  if (safeScrollLeft === 0 && safeScrollTop === 0 && safeNext > 1) {
    return { left: 0, top: 0 };
  }

  const ratio = safeNext / safePrev;
  const centerImgX = Math.max(0, safeScrollLeft + safeViewportWidth / 2 - safePadLeft);
  const centerImgY = Math.max(0, safeScrollTop + safeViewportHeight / 2 - safePadTop);
  const nextTop = Math.max(0, Math.round(safePadTop + centerImgY * ratio - safeViewportHeight / 2));

  if (safeNext <= 1) {
    return { left: 0, top: nextTop };
  }

  const nextLeft = Math.max(0, Math.round(safePadLeft + centerImgX * ratio - safeViewportWidth / 2));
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
