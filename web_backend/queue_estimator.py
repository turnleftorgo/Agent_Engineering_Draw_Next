"""K-slot min-heap queue wait estimator using a read-only SQLite snapshot."""
from __future__ import annotations

import heapq
import math
import sqlite3
from dataclasses import dataclass
from statistics import median
from typing import Any, Sequence


INSPECTION_SAMPLE_SIZE = 10
_MAX_REASONABLE_SECONDS_PER_POINT = 3600.0
_CANCELLING_TEARDOWN_SECONDS = 5.0
_COLD_START_ZERO_POINT_PER_PAGE_SECONDS = 1.5
_COLD_START_TAIL_SECONDS = 3.0


@dataclass(frozen=True)
class _ReferenceTiming:
    calibrated_rate: float | None
    fallback_rate: float | None
    preprocess_per_page: float
    metadata_seconds: float


def _valid_positive(value: float | None, *, upper: float | None = None) -> bool:
    if value is None or isinstance(value, bool):
        return False
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return False
    if upper is not None and number > upper:
        return False
    return True


def simulate_slot_wait(
    active_remaining: Sequence[float],
    queued_durations: Sequence[float],
    max_concurrent_runs: int,
) -> float:
    """Simulate FIFO assignment across K parallel execution slots using a min-heap.

    Returns the estimated seconds until the next queued task (immediately after
    `queued_durations`) can claim an open slot.
    """
    k = max(1, int(max_concurrent_runs))
    active = [max(0.0, float(item)) for item in active_remaining]
    queued = [max(0.0, float(item)) for item in queued_durations]
    available = max(0, k - len(active))
    if len(queued) < available:
        return 0.0

    slots = [0.0] * available + active
    heapq.heapify(slots)
    while len(slots) > k:
        heapq.heappop(slots)

    for duration in queued:
        earliest = slots[0]
        heapq.heapreplace(slots, earliest + duration)
    return max(0.0, slots[0])


def _load_reference_timing(
    db: sqlite3.Connection,
    active_rows: list[sqlite3.Row],
    max_concurrent_runs: int,
) -> _ReferenceTiming:
    load = max(1, min(max(1, max_concurrent_runs), len(active_rows)))

    # Include both 'completed' and 'partial_failed' attempts so drawings with a
    # few unresolved crops still contribute valid throughput and stage samples.
    history = db.execute(
        """SELECT seconds_per_point, preprocess_seconds, page_count, metadata_seconds,
                  completed_points,
                  ABS(COALESCE(active_load, concurrency_limit) - ?) AS distance
           FROM run_attempts
           WHERE result IN ('completed', 'partial_failed')
             AND finished_at IS NOT NULL
           ORDER BY distance ASC, finished_at DESC
           LIMIT 20""",
        (load,),
    ).fetchall()

    closest_distance = history[0]["distance"] if history else None
    closest_history = (
        [row for row in history if row["distance"] == closest_distance]
        if closest_distance is not None
        else []
    )

    prep_samples = [
        float(row["preprocess_seconds"]) / float(row["page_count"])
        for row in closest_history
        if _valid_positive(row["page_count"]) and _valid_positive(row["preprocess_seconds"])
    ]
    if not prep_samples:
        prep_samples = [
            float(row["preprocess_seconds"]) / float(row["page_count"])
            for row in history
            if _valid_positive(row["page_count"]) and _valid_positive(row["preprocess_seconds"])
        ]

    metadata_samples = [
        float(row["metadata_seconds"])
        for row in closest_history
        if _valid_positive(row["metadata_seconds"])
    ]
    if not metadata_samples:
        metadata_samples = [
            float(row["metadata_seconds"])
            for row in history
            if _valid_positive(row["metadata_seconds"])
        ]

    # Priority 2: calibrated rates from currently active runs (11, 21, 31... completions).
    live_rows = [
        row for row in active_rows
        if row["status"] in {"processing", "extracting"}
        and _valid_positive(row["seconds_per_point"], upper=_MAX_REASONABLE_SECONDS_PER_POINT)
    ]
    live_calibrated = [
        float(row["seconds_per_point"])
        for row in live_rows
        if int(row["completed_in_attempt"] or 0) > INSPECTION_SAMPLE_SIZE
    ]
    live_initial = [
        float(row["seconds_per_point"])
        for row in live_rows
        if int(row["completed_in_attempt"] or 0) <= INSPECTION_SAMPLE_SIZE
    ]

    # Priority 3: median of calibrated historical samples at the closest active load.
    hist_closest_calibrated = [
        float(row["seconds_per_point"])
        for row in closest_history
        if _valid_positive(row["seconds_per_point"], upper=_MAX_REASONABLE_SECONDS_PER_POINT)
        and int(row["completed_points"] or 0) > INSPECTION_SAMPLE_SIZE
    ]
    hist_closest_any = [
        float(row["seconds_per_point"])
        for row in closest_history
        if _valid_positive(row["seconds_per_point"], upper=_MAX_REASONABLE_SECONDS_PER_POINT)
    ]
    hist_any = [
        float(row["seconds_per_point"])
        for row in history
        if _valid_positive(row["seconds_per_point"], upper=_MAX_REASONABLE_SECONDS_PER_POINT)
    ]

    calibrated_rate: float | None = None
    if live_calibrated:
        calibrated_rate = float(median(live_calibrated))
    elif hist_closest_calibrated and closest_distance == 0:
        calibrated_rate = float(median(hist_closest_calibrated))
    elif hist_closest_calibrated:
        calibrated_rate = float(median(hist_closest_calibrated))

    fallback_rate: float | None = None
    if live_initial:
        fallback_rate = float(median(live_initial))
    elif hist_closest_any:
        fallback_rate = float(median(hist_closest_any))
    elif hist_any:
        fallback_rate = float(median(hist_any))
    else:
        # Pre-migration legacy databases only hold the most recent inspection_timing row.
        legacy_rates = [
            float(row[0])
            for row in db.execute(
                """SELECT t.seconds_per_point
                   FROM inspection_timing t
                   JOIN runs r ON r.id = t.run_id
                   WHERE r.attempt_id = 0
                     AND r.status IN ('completed', 'partial_failed')
                     AND t.seconds_per_point > 0
                   ORDER BY r.updated_at DESC
                   LIMIT 10"""
            ).fetchall()
            if _valid_positive(row[0], upper=_MAX_REASONABLE_SECONDS_PER_POINT)
        ]
        if legacy_rates:
            fallback_rate = float(median(legacy_rates))

    return _ReferenceTiming(
        calibrated_rate=calibrated_rate,
        fallback_rate=fallback_rate,
        preprocess_per_page=float(median(prep_samples)) if prep_samples else 0.0,
        metadata_seconds=float(median(metadata_samples)) if metadata_samples else 0.0,
    )


def _estimate_slot_duration(
    row: sqlite3.Row,
    reference: _ReferenceTiming,
) -> tuple[float | None, bool]:
    """Estimate remaining slot occupancy (seconds) and whether it is calibrated."""
    queued = not bool(row["occupied"])
    if not queued:
        if row["status"] == "cancelling":
            return _CANCELLING_TEARDOWN_SECONDS, False
        if row["status"] not in {"rendering", "processing", "extracting"}:
            return None, False

    planned = bool(row["plan_ready"]) or int(row["total"] or 0) > 0 or row["timing_id"] is not None
    if planned:
        points = max(0, int(row["total"] or 0) - int(row["completed"] or 0))
        # Failed points re-enter the plan upon resume until prepare_inspection resets them.
        if not queued and not (bool(row["resume_requested"]) and row["timing_id"] is None):
            points = max(0, points - int(row["failed"] or 0))
    elif row["estimated_points"] is not None and row["prescan_status"] != "failed":
        points = max(0, int(row["estimated_points"]))
    else:
        return None, False

    own_rate = row["seconds_per_point"] if not queued else None
    own_valid = _valid_positive(own_rate, upper=_MAX_REASONABLE_SECONDS_PER_POINT)
    own_calibrated = own_valid and int(row["completed_in_attempt"] or 0) > INSPECTION_SAMPLE_SIZE

    rate: float | None = None
    rate_calibrated = False
    if own_calibrated:
        rate = float(own_rate)
        rate_calibrated = True
    elif reference.calibrated_rate is not None:
        rate = reference.calibrated_rate
        rate_calibrated = True
    elif own_valid:
        rate = float(own_rate)
        rate_calibrated = False
    elif reference.fallback_rate is not None:
        rate = reference.fallback_rate
        rate_calibrated = False

    if points > 0 and rate is None:
        return None, False

    point_seconds = points * (rate or 0.0)
    elapsed = max(0.0, float(row["elapsed"] or 0.0))
    pages = int(row["total_pages"] or row["estimated_pages"] or 0)

    if row["preprocess_seconds"] is not None:
        est_prep = float(row["preprocess_seconds"])
        remaining_prep = 0.0
        prep_heuristic = False
    elif queued or row["status"] == "rendering" or not planned:
        if reference.preprocess_per_page > 0 and pages > 0:
            est_prep = pages * reference.preprocess_per_page
            prep_heuristic = False
        elif points == 0:
            est_prep = max(_COLD_START_ZERO_POINT_PER_PAGE_SECONDS, pages * _COLD_START_ZERO_POINT_PER_PAGE_SECONDS)
            prep_heuristic = True
        else:
            est_prep = 0.0
            prep_heuristic = False
        remaining_prep = est_prep if queued else max(0.0, est_prep - elapsed)
    else:
        est_prep = 0.0
        remaining_prep = 0.0
        prep_heuristic = False

    if row["metadata_seconds"] is not None:
        remaining_metadata = 0.0
    else:
        since_prep = 0.0 if queued else max(0.0, elapsed - est_prep)
        remaining_metadata = max(0.0, reference.metadata_seconds - since_prep)

    # Page-1 metadata runs in parallel with Stage 3 + field extraction; take max.
    seconds = remaining_prep + max(point_seconds, remaining_metadata)
    if not _valid_positive(seconds):
        # Zero-point drawing or finalizing metadata on cold start: return a small
        # initial estimate rather than collapsing the entire queue to unknown.
        fallback = (
            max(_COLD_START_ZERO_POINT_PER_PAGE_SECONDS, pages * _COLD_START_ZERO_POINT_PER_PAGE_SECONDS)
            if queued
            else _COLD_START_TAIL_SECONDS
        )
        return fallback, False

    if points == 0:
        reliable = not prep_heuristic and (reference.preprocess_per_page > 0 or reference.metadata_seconds > 0)
    else:
        reliable = rate_calibrated and not prep_heuristic
    return seconds, reliable


def estimate_queue_wait(
    db: sqlite3.Connection,
    run_id: str,
    max_concurrent_runs: int,
) -> dict[str, Any] | None:
    """Compute queue position and K-slot wait time inside the caller's read snapshot."""
    target = db.execute(
        "SELECT created_at FROM runs WHERE id = ? AND status = 'queued' AND delete_when_done = 0",
        (run_id,),
    ).fetchone()
    if target is None:
        return None

    rows = db.execute(
        """SELECT r.id, r.status, r.resume_requested, r.plan_ready, r.prescan_status,
                  r.estimated_points, r.estimated_pages, r.total_pages,
                  (r.status <> 'queued' OR a.started_at IS NOT NULL) AS occupied,
                  a.preprocess_seconds, a.metadata_seconds,
                  MAX(0, COALESCE((julianday('now') - julianday(a.started_at)) * 86400, 0)) AS elapsed,
                  t.run_id AS timing_id, t.seconds_per_point, t.completed_in_attempt,
                  COUNT(p.candidate_key) AS total,
                  COALESCE(SUM(p.state = 'completed'), 0) AS completed,
                  COALESCE(SUM(p.state = 'failed'), 0) AS failed
           FROM runs r
           LEFT JOIN run_attempts a ON a.run_id = r.id AND a.attempt_id = r.attempt_id AND a.finished_at IS NULL
           LEFT JOIN inspection_timing t ON t.run_id = r.id
           LEFT JOIN inspection_points p ON p.run_id = r.id
           WHERE r.id <> ? AND (
               (a.started_at IS NOT NULL AND a.finished_at IS NULL)
               OR (a.run_id IS NULL AND r.status IN ('rendering', 'processing', 'extracting', 'cancelling'))
               OR (r.status = 'queued' AND r.delete_when_done = 0 AND (r.created_at < ? OR (r.created_at = ? AND r.id < ?)))
           )
           GROUP BY r.id
           ORDER BY r.created_at ASC, r.id ASC""",
        (run_id, target["created_at"], target["created_at"], run_id),
    ).fetchall()

    k = max(1, int(max_concurrent_runs))
    active_rows = [row for row in rows if row["occupied"]]
    waiting_rows = [row for row in rows if not row["occupied"]]
    available = max(0, k - len(active_rows))

    base = {
        "ahead_active": len(active_rows),
        "ahead_queued": len(waiting_rows),
        "ahead_total": len(rows),
        "max_concurrent_runs": k,
        "available_slots": available,
        "estimated_seconds": None,
        "basis": "unknown",
    }
    if len(waiting_rows) < available:
        return {**base, "estimated_seconds": 0, "basis": "live"}
    if len(active_rows) > k:
        return base

    reference = _load_reference_timing(db, active_rows, k)
    active_durations: list[float] = []
    queued_durations: list[float] = []
    all_calibrated = True

    for row in active_rows:
        duration, reliable = _estimate_slot_duration(row, reference)
        if duration is None:
            return base
        active_durations.append(duration)
        all_calibrated = all_calibrated and reliable

    for row in waiting_rows:
        duration, reliable = _estimate_slot_duration(row, reference)
        if duration is None:
            return base
        queued_durations.append(duration)
        all_calibrated = all_calibrated and reliable

    wait_seconds = simulate_slot_wait(active_durations, queued_durations, k)
    return {
        **base,
        "estimated_seconds": max(1, round(wait_seconds)) if wait_seconds > 0 else 0,
        "basis": "live" if all_calibrated else "initial",
    }
