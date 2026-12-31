import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ZOOM_STEPS,
  advancePan,
  computeCenterZoomAnchorScroll,
  computeContainedFitSize,
  computePointAnchorScroll,
  computeViewportCenterAnchorScroll,
  createWheelStepper,
  isCleanZoomClick,
  isMaxZoomIndex,
  isMinZoomIndex,
  nextZoomIndex,
  stepZoomIn,
  stepZoomOut,
  zoomScaleAt,
} from '../app/scan/zoom-utils.ts';

test('zoom steps cycle progressively and loop back to 1x', () => {
  assert.deepEqual([...ZOOM_STEPS], [1, 1.75, 2.5, 3.5, 5.25, 7, 8.75]);
  let idx = 0;
  const visited = [zoomScaleAt(idx)];
  for (let step = 0; step < ZOOM_STEPS.length; step += 1) {
    idx = nextZoomIndex(idx);
    visited.push(zoomScaleAt(idx));
  }
  assert.deepEqual(visited, [1, 1.75, 2.5, 3.5, 5.25, 7, 8.75, 1]);
  assert.equal(isMinZoomIndex(0), true);
  assert.equal(isMinZoomIndex(1), false);
  assert.equal(isMaxZoomIndex(0), false);
  assert.equal(isMaxZoomIndex(5), false);
  assert.equal(isMaxZoomIndex(6), true);
});

test('toolbar linear zoom steps clamp cleanly at min and max bounds', () => {
  assert.equal(stepZoomIn(0), 1);
  assert.equal(stepZoomIn(5), 6);
  assert.equal(stepZoomIn(6), 6);
  assert.equal(stepZoomOut(6), 5);
  assert.equal(stepZoomOut(1), 0);
  assert.equal(stepZoomOut(0), 0);
});

test('point-centered scroll keeps the clicked image pixel anchored under the pointer', () => {
  assert.deepEqual(
    computePointAnchorScroll({
      pointX: 400,
      pointY: 300,
      pointerX: 428,
      pointerY: 372,
      prevZoom: 1,
      nextZoom: 1.75,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 300, top: 225 },
  );

  assert.deepEqual(
    computePointAnchorScroll({
      pointX: 422,
      pointY: 528,
      pointerX: 250,
      pointerY: 300,
      prevZoom: 1.75,
      nextZoom: 2.5,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 381, top: 526 },
  );

  assert.deepEqual(
    computePointAnchorScroll({
      pointX: 3500,
      pointY: 7000,
      pointerX: 250,
      pointerY: 300,
      prevZoom: 8.75,
      nextZoom: 1,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 0, top: 572 },
  );

  assert.deepEqual(
    computePointAnchorScroll({
      pointX: 30,
      pointY: 20,
      pointerX: 191,
      pointerY: 60,
      prevZoom: 1,
      nextZoom: 1.75,
    }),
    { left: 0, top: 0 },
  );
});

test('viewport-center anchor scroll expands from origin when unscrolled and stays drift-free on round-trip zoom', () => {
  assert.deepEqual(
    computeViewportCenterAnchorScroll({
      scrollLeft: 0,
      scrollTop: 0,
      viewportWidth: 600,
      viewportHeight: 400,
      prevZoom: 1,
      nextZoom: 1.75,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 0, top: 0 },
  );

  const zoomedIn = computeViewportCenterAnchorScroll({
    scrollLeft: 200,
    scrollTop: 300,
    viewportWidth: 600,
    viewportHeight: 400,
    prevZoom: 1.75,
    nextZoom: 2.5,
    paddingLeft: 28,
    paddingTop: 72,
  });
  assert.deepEqual(zoomedIn, { left: 402, top: 483 });

  const zoomedBack = computeViewportCenterAnchorScroll({
    scrollLeft: zoomedIn.left,
    scrollTop: zoomedIn.top,
    viewportWidth: 600,
    viewportHeight: 400,
    prevZoom: 2.5,
    nextZoom: 1.75,
    paddingLeft: 28,
    paddingTop: 72,
  });
  assert.deepEqual(zoomedBack, { left: 200, top: 300 });

  assert.deepEqual(
    computeViewportCenterAnchorScroll({
      scrollLeft: 402,
      scrollTop: 483,
      viewportWidth: 600,
      viewportHeight: 400,
      prevZoom: 2.5,
      nextZoom: 1,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 0, top: 116 },
  );
});

test('clean click guard filters drags while allowing slight pointer jitter', () => {
  assert.equal(isCleanZoomClick(100, 100, 102, 103), true);
  assert.equal(isCleanZoomClick(100, 100, 104, 100), true);
  assert.equal(isCleanZoomClick(100, 100, 105, 100), false);
  assert.equal(isCleanZoomClick(100, 100, 103, 103), false);
});

test('wheel steps normalize pixels, lines and pages, with no wrap at zoom limits', () => {
  const wheel = createWheelStepper();
  assert.equal(wheel(0, -120, 0, 0), 1);
  assert.equal(wheel(1, -3, 1, 100), 2);
  assert.equal(wheel(2, 1, 2, 200), 1);
  assert.equal(wheel(0, 120, 0, 300), 0);
  assert.equal(wheel(6, -120, 0, 400), 6);
  assert.equal(wheel(6, 120, 0, 410), 5);
});

test('trackpad deltas accumulate per viewport, expire and reset on reversal', () => {
  const a = createWheelStepper();
  const b = createWheelStepper();
  assert.equal(a(1, -20, 0, 0), 1);
  assert.equal(b(1, -20, 0, 5), 1);
  assert.equal(a(1, -20, 0, 10), 2);
  assert.equal(a(2, -50, 0, 18), 2);
  assert.equal(a(2, 20, 0, 28), 2);
  assert.equal(a(2, 20, 0, 38), 1);
  assert.equal(b(1, -20, 0, 500), 1);
  assert.equal(b(1, 20, 0, 510), 1);
  assert.equal(b(1, -20, 0, 520), 1);
});

test('panning follows both axes and stays a drag after returning to the start', () => {
  const start = { x: 80, y: 70, left: 100, top: 200 };
  assert.equal(advancePan(start, 84, 70, false), null);
  assert.deepEqual(advancePan(start, 110, 40, false), { left: 70, top: 230 });
  assert.deepEqual(advancePan(start, 80, 70, true), { left: 100, top: 200 });
  assert.deepEqual(advancePan(start, 300, 400, true), { left: 0, top: 0 });
});

test('contained fit size preserves aspect ratio without upscaling at 1x by default', () => {
  assert.deepEqual(computeContainedFitSize(1200, 600, 600, 400), { width: 600, height: 300 });
  assert.deepEqual(computeContainedFitSize(240, 180, 600, 400), { width: 240, height: 180 });
  assert.deepEqual(computeContainedFitSize(240, 180, 600, 400, true), { width: 533.3333333333334, height: 400 });
  assert.deepEqual(computeContainedFitSize(0, 100, 500, 500), { width: 0, height: 0 });
});

test('center zoom anchor keeps centered 1x crop centered, preserves panned detail, and resets on 1:1', () => {
  // 1x centered screenshot (500x120) inside 520x136 viewport with 8px padding
  assert.deepEqual(
    computeCenterZoomAnchorScroll({
      imageLeft: 110,
      imageTop: 208,
      imageWidth: 500,
      imageHeight: 120,
      viewportLeft: 100,
      viewportTop: 200,
      viewportWidth: 520,
      viewportHeight: 136,
      prevZoom: 1,
      nextZoom: 1.75,
      paddingLeft: 8,
      paddingTop: 8,
    }),
    { left: 186, top: 45 },
  );

  // Panned zoomed audit crop (1250x375) inside 600x400 viewport with 10px padding at scrollLeft=600
  const zoomed = computeCenterZoomAnchorScroll({
    imageLeft: -490,
    imageTop: 222,
    imageWidth: 1250,
    imageHeight: 375,
    viewportLeft: 100,
    viewportTop: 200,
    viewportWidth: 600,
    viewportHeight: 400,
    prevZoom: 2.5,
    nextZoom: 3.5,
    paddingLeft: 10,
    paddingTop: 10,
  });
  assert.deepEqual(zoomed, { left: 956, top: 59 });

  // Resetting to 1:1 returns scroll origin
  assert.deepEqual(
    computeCenterZoomAnchorScroll({
      imageLeft: -490,
      imageTop: 222,
      imageWidth: 1250,
      imageHeight: 375,
      viewportLeft: 100,
      viewportTop: 200,
      viewportWidth: 600,
      viewportHeight: 400,
      prevZoom: 3.5,
      nextZoom: 1,
      paddingLeft: 10,
      paddingTop: 10,
    }),
    { left: 0, top: 0 },
  );
});
