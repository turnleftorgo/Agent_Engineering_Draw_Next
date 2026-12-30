"""K-slot min-heap queue wait estimator using read-only database snapshots."""
from __future__ import annotations

from datetime import datetime, timezone
import heapq
import math
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Any

from .logging_config import logger
from .postgres import PostgresConnection, PostgresRow

Connection = sqlite3.Connection | PostgresConnection
Row = sqlite3.Row | PostgresRow | Mapping[str, Any]


INSPECTION_SAMPLE_SIZE = 10
_MAX_REASONABLE_SECONDS_PER_POINT = 3600.0
_CANCELLING_TEARDOWN_SECONDS = 5.0
_COLD_START_ZERO_POINT_PER_PAGE_SECONDS = 1.5
_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)


def _parse_utc_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    raw = str(value).strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def queue_order_key(created_at: Any, run_id: str) -> tuple[int, datetime, str, str]:
    """Build a total-order FIFO key safe across SQLite and PostgreSQL timestamps."""
    parsed = _parse_utc_timestamp(created_at)
    if parsed is not None:
        return (0, parsed, "", str(run_id))
    return (1, _MIN_UTC, str(created_at or ""), str(run_id))


def _finished_sort_key(row: Mapping[str, Any]) -> tuple[int, int, float, str]:
    parsed = _parse_utc_timestamp(row.get("finished_at"))
    dist = int(row["distance"]) if row.get("distance") is not None else 10**9
    if parsed is not None:
        return (dist, 0, -parsed.timestamp(), "")
    return (dist, 1, 0.0, str(row.get("finished_at") or ""))


@dataclass(frozen=True)
class _ReferenceTiming:
    calibrated_rate: float | None
    fallback_rate: float | None
    preprocess_per_page: float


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


def _fetch_history_samples(db: Connection, load: int) -> list[dict[str, Any]]:
    # Include both 'completed' and 'partial_failed' attempts so drawings with a
    # few unresolved crops still contribute valid throughput and stage samples.
    rows = db.execute(
        """SELECT seconds_per_point, preprocess_seconds, page_count,
                  completed_points, finished_at,
                  ABS(COALESCE(active_load, concurrency_limit) - ?) AS distance
           FROM run_attempts
           WHERE result IN ('completed', 'partial_failed')
             AND finished_at IS NOT NULL
           ORDER BY distance ASC, finished_at DESC
           LIMIT 20""",
        (load,),
    ).fetchall()
    return [dict(row) for row in rows]


def _fetch_legacy_rates(db: Connection) -> list[float]:
    # Pre-migration legacy databases only hold the most recent inspection_timing row.
    return [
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


def _build_reference_timing(
    history: list[dict[str, Any]],
    active_rows: Sequence[Row],
    load_legacy_rates: Any,
) -> _ReferenceTiming:
    history_sorted = sorted(history, key=_finished_sort_key)[:20]

    closest_distance = history_sorted[0]["distance"] if history_sorted else None
    closest_history = (
        [row for row in history_sorted if row["distance"] == closest_distance]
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
            for row in history_sorted
            if _valid_positive(row["page_count"]) and _valid_positive(row["preprocess_seconds"])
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
        for row in history_sorted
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
        legacy_rates = load_legacy_rates()
        if legacy_rates:
            fallback_rate = float(median(legacy_rates))

    return _ReferenceTiming(
        calibrated_rate=calibrated_rate,
        fallback_rate=fallback_rate,
        preprocess_per_page=float(median(prep_samples)) if prep_samples else 0.0,
    )


def _fetch_queue_candidates(db: Connection, exclude_run_id: str) -> list[dict[str, Any]]:
    """Fetch all slot-occupying and non-deleted queued runs from a single store."""
    elapsed_sql = (
        "GREATEST(0, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - a.started_at::timestamptz)))"
        if isinstance(db, PostgresConnection)
        else "MAX(0, COALESCE((julianday('now') - julianday(a.started_at)) * 86400, 0))"
    )
    rows = db.execute(
        f"""SELECT r.id, r.status, r.created_at, r.resume_requested, r.plan_ready, r.prescan_status,
                  r.estimated_points, r.estimated_pages, r.total_pages,
                  (r.status <> 'queued' OR a.started_at IS NOT NULL) AS occupied,
                  a.preprocess_seconds, a.metadata_seconds,
                  {elapsed_sql} AS elapsed,
                  t.run_id AS timing_id, t.seconds_per_point, t.completed_in_attempt,
                  COUNT(p.candidate_key) AS total,
                  COUNT(CASE WHEN p.state = 'completed' THEN 1 END) AS completed,
                  COUNT(CASE WHEN p.state = 'failed' THEN 1 END) AS failed
           FROM runs r
           LEFT JOIN run_attempts a ON a.run_id = r.id AND a.attempt_id = r.attempt_id AND a.finished_at IS NULL
           LEFT JOIN inspection_timing t ON t.run_id = r.id
           LEFT JOIN inspection_points p ON p.run_id = r.id
           WHERE r.id <> ? AND (
               (a.started_at IS NOT NULL AND a.finished_at IS NULL)
               OR (a.run_id IS NULL AND r.status IN ('rendering', 'processing', 'extracting', 'cancelling'))
               OR (r.status = 'queued' AND r.delete_when_done = 0)
           )
           GROUP BY r.id, r.status, r.created_at, r.resume_requested, r.plan_ready, r.prescan_status,
                    r.estimated_points, r.estimated_pages, r.total_pages,
                    a.started_at, a.preprocess_seconds, a.metadata_seconds,
                    t.run_id, t.seconds_per_point, t.completed_in_attempt
           ORDER BY r.created_at ASC, r.id ASC""",
        (exclude_run_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def _estimate_slot_duration(
    row: Row,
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

    # Page-1 title/metadata extraction runs asynchronously in the Stage 1 pool and
    # does NOT hold the PDF slot, so slot occupancy depends solely on prep + points.
    seconds = remaining_prep + point_seconds
    if not _valid_positive(seconds):
        if queued:
            fallback = max(_COLD_START_ZERO_POINT_PER_PAGE_SECONDS, pages * _COLD_START_ZERO_POINT_PER_PAGE_SECONDS)
            return fallback, False
        # Active run has finished preprocessing and has 0 remaining automatic points;
        # its slot is releasing immediately so avoid a misleading multi-second tail.
        return 0.0, True

    if points == 0:
        reliable = not prep_heuristic and reference.preprocess_per_page > 0
    else:
        reliable = rate_calibrated and not prep_heuristic
    return seconds, reliable


def _compute_queue_wait(
    target_created_at: Any,
    run_id: str,
    candidate_rows: Sequence[dict[str, Any]],
    max_concurrent_runs: int,
    load_history: Any,
    load_legacy_rates: Any,
) -> dict[str, Any]:
    target_key = queue_order_key(target_created_at, run_id)
    seen_ids: set[str] = {str(run_id)}
    active_rows: list[dict[str, Any]] = []
    waiting_rows: list[dict[str, Any]] = []

    for row in candidate_rows:
        rid = str(row["id"])
        if rid in seen_ids:
            continue
        seen_ids.add(rid)
        if row["occupied"]:
            active_rows.append(row)
        elif queue_order_key(row.get("created_at"), rid) < target_key:
            waiting_rows.append(row)

    waiting_rows.sort(key=lambda r: queue_order_key(r.get("created_at"), str(r["id"])))

    k = max(1, int(max_concurrent_runs))
    available = max(0, k - len(active_rows))

    base = {
        "ahead_active": len(active_rows),
        "ahead_queued": len(waiting_rows),
        "ahead_total": len(active_rows) + len(waiting_rows),
        "max_concurrent_runs": k,
        "available_slots": available,
        "estimated_seconds": None,
        "basis": "unknown",
    }
    if len(waiting_rows) < available:
        return {**base, "estimated_seconds": 0, "basis": "live"}
    if len(active_rows) > k:
        return base

    load = max(1, min(k, len(active_rows)))
    history = load_history(load)
    reference = _build_reference_timing(history, active_rows, load_legacy_rates)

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


def estimate_queue_wait(
    db: Connection,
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
    candidates = _fetch_queue_candidates(db, run_id)
    return _compute_queue_wait(
        target["created_at"],
        run_id,
        candidates,
        max_concurrent_runs,
        load_history=lambda load: _fetch_history_samples(db, load),
        load_legacy_rates=lambda: _fetch_legacy_rates(db),
    )


def estimate_queue_wait_across_stores(
    db: Connection,
    run_id: str,
    max_concurrent_runs: int,
    peer_stores: Sequence[Any] = (),
) -> dict[str, Any] | None:
    """Compute K-slot wait time across the target DB snapshot plus read-only peer stores.

    Used when central PostgreSQL and isolated local SQLite (guest / admin 0-degree test)
    share a single TaskQueue execution pool. Only anonymous scheduling/timing metrics
    are read from peer stores; zero business data is written or exposed.
    """
    if not peer_stores:
        return estimate_queue_wait(db, run_id, max_concurrent_runs)

    target = db.execute(
        "SELECT created_at FROM runs WHERE id = ? AND status = 'queued' AND delete_when_done = 0",
        (run_id,),
    ).fetchone()
    if target is None:
        return None

    candidates = _fetch_queue_candidates(db, run_id)
    active_peers: list[Any] = []
    for peer in peer_stores:
        if peer is None:
            continue
        try:
            with peer.connect() as peer_db:
                candidates.extend(_fetch_queue_candidates(peer_db, run_id))
            active_peers.append(peer)
        except Exception:
            logger.warning(
                "Peer store read skipped during queue wait estimation",
                exc_info=True,
                extra={"run_id": run_id},
            )

    def load_history(load: int) -> list[dict[str, Any]]:
        samples = _fetch_history_samples(db, load)
        for peer in active_peers:
            try:
                with peer.connect() as peer_db:
                    samples.extend(_fetch_history_samples(peer_db, load))
            except Exception:
                logger.warning(
                    "Peer store history read skipped during queue wait estimation",
                    exc_info=True,
                    extra={"run_id": run_id},
                )
        return samples

    def load_legacy_rates() -> list[float]:
        rates = _fetch_legacy_rates(db)
        for peer in active_peers:
            try:
                with peer.connect() as peer_db:
                    rates.extend(_fetch_legacy_rates(peer_db))
            except Exception:
                logger.warning(
                    "Peer store legacy timing read skipped during queue wait estimation",
                    exc_info=True,
                    extra={"run_id": run_id},
                )
        return rates

    return _compute_queue_wait(
        target["created_at"],
        run_id,
        candidates,
        max_concurrent_runs,
        load_history=load_history,
        load_legacy_rates=load_legacy_rates,
    )
