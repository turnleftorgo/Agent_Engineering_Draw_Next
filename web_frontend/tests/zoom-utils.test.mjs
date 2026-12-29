import assert from 'node:assert/strict';
import test from 'node:test';
import {
  ZOOM_STEPS,
  computeContainedFitSize,
  computeTopLeftAnchorScroll,
  isCleanZoomClick,
  isMaxZoomIndex,
  nextZoomIndex,
  zoomScaleAt,
} from '../app/scan/zoom-utils.ts';

test('zoom steps cycle progressively and loop back to 1x', () => {
  assert.deepEqual([...ZOOM_STEPS], [1, 1.75, 2.5, 3.5]);
  let idx = 0;
  const visited = [zoomScaleAt(idx)];
  for (let step = 0; step < ZOOM_STEPS.length; step += 1) {
    idx = nextZoomIndex(idx);
    visited.push(zoomScaleAt(idx));
  }
  assert.deepEqual(visited, [1, 1.75, 2.5, 3.5, 1]);
  assert.equal(isMaxZoomIndex(0), false);
  assert.equal(isMaxZoomIndex(2), false);
  assert.equal(isMaxZoomIndex(3), true);
});

test('top-left anchor scroll stays pinned at origin when unscrolled and preserves viewport top-left when panned', () => {
  assert.deepEqual(
    computeTopLeftAnchorScroll({
      scrollLeft: 0,
      scrollTop: 0,
      prevZoom: 1,
      nextZoom: 1.75,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 0, top: 0 },
  );

  // When already scrolled into the drawing (200px right, 200px down past padding),
  // stepping 1.75x -> 2.5x keeps the same image pixel at the viewport's top-left corner.
  assert.deepEqual(
    computeTopLeftAnchorScroll({
      scrollLeft: 228,
      scrollTop: 272,
      prevZoom: 1.75,
      nextZoom: 2.5,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 314, top: 358 },
  );

  // Cycling back to 1x resets horizontal scroll and scales vertical scroll proportionally.
  assert.deepEqual(
    computeTopLeftAnchorScroll({
      scrollLeft: 420,
      scrollTop: 422,
      prevZoom: 3.5,
      nextZoom: 1,
      paddingLeft: 28,
      paddingTop: 72,
    }),
    { left: 0, top: 172 },
  );

  // Without padding (screenshot containers), scroll offsets scale cleanly from (0, 0).
  assert.deepEqual(
    computeTopLeftAnchorScroll({
      scrollLeft: 100,
      scrollTop: 80,
      prevZoom: 1.75,
      nextZoom: 2.5,
    }),
    { left: 143, top: 114 },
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
