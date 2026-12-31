import assert from 'node:assert/strict';
import test from 'node:test';
import { cropHistoryPosition } from '../app/scan/crop-history-position.ts';

const view = { left: 0, top: 0, right: 800, bottom: 500 };
const controls = { width: 164, height: 24 };
function locate(left, top, right, bottom) {
  return cropHistoryPosition(
    { left, top, right, bottom },
    { left, top: top - 21, right: left + 106, bottom: top - 5 },
    controls,
    view,
  );
}

test('wide box aligns history above top-right corner clear of handle and label', () => {
  assert.deepEqual(locate(75, 85, 440, 290), { left: 276, top: 54 });
});

test('narrow boxes slide right past the FAI label while room remains in viewport', () => {
  const mediumNarrow = locate(75, 85, 205, 290);
  assert.deepEqual(mediumNarrow, { left: 187, top: 54 });

  // Even when the box is narrower than the label itself, stay beside the label
  // instead of jumping far to the left viewport edge.
  const veryNarrow = locate(75, 85, 140, 290);
  assert.deepEqual(veryNarrow, { left: 187, top: 54 });
});

test('narrow box near right viewport edge stacks cleanly above the label', () => {
  const right = locate(660, 100, 795, 240);
  assert.deepEqual(right, { left: 631, top: 51 });
  assert.ok(right.left + controls.width <= view.right - 4);
  assert.ok(right.top + controls.height <= 100 - 21 - 4);
});

test('boxes near the top viewport edge step inside or below without blocking handles', () => {
  const tallTop = locate(50, 5, 310, 155);
  assert.deepEqual(tallTop, { left: 146, top: 12 });

  const shortTop = locate(50, 5, 100, 24);
  assert.deepEqual(shortTop, { left: 50, top: 31 });
});

test('zooming past the viewport keeps history near the visible top-right until the box leaves', () => {
  assert.deepEqual(locate(-300, -800, 1100, 950), { left: 632, top: 4 });
  assert.equal(locate(820, 20, 940, 70), null);
  assert.equal(locate(140, -400, 600, -12), null);
});
