'use client';

import { useCallback, useEffect, useEffectEvent, useLayoutEffect, useRef, type RefObject } from 'react';
import {
  advancePan,
  computeCenterZoomAnchorScroll,
  computePointAnchorScroll,
  createWheelStepper,
  nextZoomIndex,
  ZOOM_STEPS,
  zoomScaleAt,
} from './zoom-utils';

type NavigationOptions = {
  viewportRef: RefObject<HTMLElement | null>;
  surfaceRef: RefObject<HTMLElement | null>;
  zoomIndex: number;
  onZoom: (index: number) => void;
  mode?: 'view' | 'audit' | 'draw';
  isEditing?: () => boolean;
};

type Gesture = {
  pointerId: number;
  x: number;
  y: number;
  left: number;
  top: number;
  canClick: boolean;
  pan: { left: number; top: number } | null;
};

export function useCanvasNavigation({
  viewportRef, surfaceRef, zoomIndex, onZoom, mode = 'view', isEditing,
}: NavigationOptions): { zoomTo: (nextIndex: number) => void } {
  const pendingScroll = useRef<{ left: number; top: number } | null>(null);

  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    if (viewport && pendingScroll.current) {
      viewport.scrollTo(pendingScroll.current);
      pendingScroll.current = null;
    }
  }, [viewportRef, zoomIndex]);

  const zoomTo = useCallback((nextIndex: number) => {
    const viewport = viewportRef.current;
    const surface = surfaceRef.current;
    if (!viewport || !surface?.parentElement) return;
    const clamped = Math.max(0, Math.min(ZOOM_STEPS.length - 1, Math.floor(nextIndex)));
    if (clamped === zoomIndex) return;
    if (clamped === 0) {
      pendingScroll.current = { left: 0, top: 0 };
      onZoom(0);
      return;
    }
    const view = viewport.getBoundingClientRect();
    const image = surface.getBoundingClientRect();
    if (!image.width || !image.height || !view.width || !view.height) return;
    const style = getComputedStyle(surface.parentElement);
    pendingScroll.current = computeCenterZoomAnchorScroll({
      imageLeft: image.left,
      imageTop: image.top,
      imageWidth: image.width,
      imageHeight: image.height,
      viewportLeft: view.left,
      viewportTop: view.top,
      viewportWidth: viewport.clientWidth,
      viewportHeight: viewport.clientHeight,
      paddingLeft: parseFloat(style.paddingLeft),
      paddingTop: parseFloat(style.paddingTop),
      prevZoom: zoomScaleAt(zoomIndex),
      nextZoom: zoomScaleAt(clamped),
    });
    onZoom(clamped);
  }, [viewportRef, surfaceRef, zoomIndex, onZoom]);

  const editing = useEffectEvent(() => isEditing?.() ?? false);
  const zoomAt = useEffectEvent((event: MouseEvent, step: (index: number) => number) => {
    const viewport = viewportRef.current;
    const surface = surfaceRef.current;
    if (!viewport || !surface?.parentElement) return;
    const next = step(zoomIndex);
    if (next === zoomIndex) return;
    const view = viewport.getBoundingClientRect();
    const image = surface.getBoundingClientRect();
    if (!image.width || !image.height || !view.width || !view.height) return;
    // A fitted screenshot may be centered. When enlarged it starts at its
    // container's padding, which differs between the two previews and the PDF.
    const style = getComputedStyle(surface.parentElement);
    pendingScroll.current = computePointAnchorScroll({
      pointX: Math.min(image.width, event.clientX - image.left),
      pointY: Math.min(image.height, event.clientY - image.top),
      pointerX: event.clientX - view.left,
      pointerY: event.clientY - view.top,
      paddingLeft: parseFloat(style.paddingLeft),
      paddingTop: parseFloat(style.paddingTop),
      prevZoom: zoomScaleAt(zoomIndex),
      nextZoom: zoomScaleAt(next),
    });
    onZoom(next);
  });

  useEffect(() => {
    const viewport = viewportRef.current;
    const surface = surfaceRef.current;
    if (!viewport || !surface) return;
    const stepWheel = createWheelStepper();
    let gesture: Gesture | null = null;
    let space = false;
    let frame = 0;

    const setCursor = () => {
      if (gesture?.pan) viewport.dataset.pan = 'dragging';
      else if (space) viewport.dataset.pan = 'ready';
      else delete viewport.dataset.pan;
    };

    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || event.metaKey) return;
      if (gesture || editing()) {
        event.preventDefault();
        return;
      }
      if (!event.deltaY || event.shiftKey) return;
      event.preventDefault();
      zoomAt(event, index => stepWheel(index, event.deltaY, event.deltaMode, event.timeStamp));
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
      const target = event.target;
      if (target instanceof HTMLElement && (target.isContentEditable ||
          target.closest('input, textarea, select, [role="textbox"]'))) return;
      // Space may already be held when the pointer enters a canvas.
      if (viewport.matches(':hover')) event.preventDefault();
      space = true;
      setCursor();
    };
    const onKeyUp = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || !space) return;
      space = false;
      setCursor();
    };

    const onDown = (event: PointerEvent) => {
      if (!event.isPrimary || event.button !== 0 || gesture || editing()) return;
      const target = event.target;
      if (!(target instanceof Element)) return;
      // Let native scrollbar clicks, editing handles and FAI points keep their
      // own event handlers. Space claims the gesture before those handlers run.
      const rect = viewport.getBoundingClientRect();
      if (event.clientX >= rect.left + viewport.clientWidth ||
          event.clientY >= rect.top + viewport.clientHeight) return;
      if (!space && (mode === 'draw' || target.closest('button, .inline-crop-box, .crop-history-controls'))) return;
      if (space) event.preventDefault();
      event.stopPropagation();
      viewport.setPointerCapture(event.pointerId);
      gesture = {
        pointerId: event.pointerId,
        x: event.clientX, y: event.clientY,
        left: viewport.scrollLeft, top: viewport.scrollTop,
        canClick: !space && surface.contains(target),
        pan: null,
      };
    };

    const flushPan = () => {
      frame = 0;
      if (gesture?.pan) viewport.scrollTo(gesture.pan);
    };
    const onMove = (event: PointerEvent) => {
      if (!gesture || gesture.pointerId !== event.pointerId) return;
      const wasDragging = Boolean(gesture.pan);
      gesture.pan = advancePan(gesture, event.clientX, event.clientY, wasDragging);
      if (!gesture.pan) return;
      if (!wasDragging) setCursor();
      if (!frame) frame = requestAnimationFrame(flushPan);
    };
    const cancel = (event?: PointerEvent) => {
      if (!gesture || (event && gesture.pointerId !== event.pointerId)) return;
      const { pointerId } = gesture;
      gesture = null;
      cancelAnimationFrame(frame);
      frame = 0;
      if (viewport.hasPointerCapture(pointerId)) viewport.releasePointerCapture(pointerId);
      setCursor();
    };
    const onUp = (event: PointerEvent) => {
      if (!gesture || gesture.pointerId !== event.pointerId) return;
      const pan = advancePan(gesture, event.clientX, event.clientY, Boolean(gesture.pan));
      if (pan) viewport.scrollTo(pan);
      else if (gesture.canClick) zoomAt(event, nextZoomIndex);
      cancel(event);
    };
    const reset = () => {
      space = false;
      cancel();
      setCursor();
    };

    const controller = new AbortController();
    const { signal } = controller;
    viewport.addEventListener('wheel', onWheel, { passive: false, signal });
    viewport.addEventListener('pointerdown', onDown, { capture: true, signal });
    viewport.addEventListener('pointermove', onMove, { signal });
    viewport.addEventListener('pointerup', onUp, { signal });
    viewport.addEventListener('pointercancel', cancel, { signal });
    viewport.addEventListener('lostpointercapture', cancel, { signal });
    window.addEventListener('keydown', onKeyDown, { signal });
    window.addEventListener('keyup', onKeyUp, { signal });
    window.addEventListener('blur', reset, { signal });
    return () => {
      controller.abort();
      reset();
    };
  }, [viewportRef, surfaceRef, mode]);

  return { zoomTo };
}
