import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ZOOM_STEPS,
  computeContainedFitSize,
  computePointAnchorScroll,
  computeViewportCenterAnchorScroll,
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

test('contained fit size preserves aspect ratio without upscaling at 1x by default', () => {
  assert.deepEqual(computeContainedFitSize(1200, 600, 600, 400), { width: 600, height: 300 });
  assert.deepEqual(computeContainedFitSize(240, 180, 600, 400), { width: 240, height: 180 });
  assert.deepEqual(computeContainedFitSize(240, 180, 600, 400, true), { width: 533.3333333333334, height: 400 });
  assert.deepEqual(computeContainedFitSize(0, 100, 500, 500), { width: 0, height: 0 });
});
