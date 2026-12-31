type Bounds = Pick<DOMRect, 'left' | 'right' | 'top' | 'bottom'>;

// All inputs and the result are in viewport pixels, independent of PDF zoom.
export function cropHistoryPosition(
  frame: Bounds,
  label: Bounds,
  controls: Pick<DOMRect, 'width' | 'height'>,
  view: Bounds,
): { left: number; top: number } | null {
  if (
    frame.right <= view.left ||
    frame.left >= view.right ||
    frame.bottom <= view.top ||
    frame.top >= view.bottom
  ) {
    return null;
  }

  const edge = 4;
  const handleGap = 7;
  const labelGap = 6;
  const minLeft = view.left + edge;
  const maxLeft = Math.max(minLeft, view.right - controls.width - edge);
  const rightAligned = frame.right - controls.width;
  const besideLabel = label.right + labelGap;

  // Prefer sitting above the frame's top-right corner, right-aligned to the
  // frame without colliding with the top-left FAI label. On a narrow box,
  // slide right past the label while it still fits inside the viewport;
  // only stack above the label when the viewport's right edge leaves no room.
  const overlapsLabel = rightAligned < besideLabel;
  const stack = overlapsLabel && besideLabel > maxLeft;
  const above = stack ? label.top - edge : frame.top - handleGap;
  let top = above - controls.height;
  let steppedOffTop = false;
  if (top < view.top + edge) {
    // Near the upper viewport edge, step inside the top of the frame while
    // keeping the top corner handles accessible.
    steppedOffTop = true;
    top = Math.max(view.top + edge, frame.top + handleGap);
    if (
      top + controls.height > frame.bottom - handleGap &&
      frame.bottom + handleGap + controls.height <= view.bottom - edge
    ) {
      top = frame.bottom + handleGap;
    }
  }

  // Once stepped inside or below the frame, the controls no longer share a row
  // with the top-left label, so anchor to the frame's top-right (or left edge
  // if the box is narrower than the controls).
  const preferred = steppedOffTop
    ? Math.max(frame.left, rightAligned)
    : stack
      ? rightAligned
      : Math.max(rightAligned, besideLabel);
  const left = Math.max(minLeft, Math.min(maxLeft, preferred));
  const maxTop = Math.max(view.top + edge, view.bottom - controls.height - edge);
  return { left, top: Math.min(top, maxTop) };
}
