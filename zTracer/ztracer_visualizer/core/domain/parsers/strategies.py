# SPDX-License-Identifier: Apache-2.0

"""
@file strategies.py
@brief Segment-building state machines — pure domain logic, no UI dependencies.

Converts the raw event dictionary produced by line_tokenizer into structured
Segment objects and a TraceData domain model.

Six strategies are evaluated in priority order:
  1. Probe + native events with CPU ID  (best path)
  2. Native events only with CPU ID     (probe disabled)
  3. Probe polling fallback             (old traces, no native cpu_id)
  4. Legacy native + probe TID map      (no cpu_id)
  5. Legacy native without probe        (no cpu_id, no probe)
  6. No usable events                   (empty result)
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, List, Optional, Tuple

from ..models.trace import Segment, TraceData, thread_color

# ── Constants ─────────────────────────────────────────────────────────────────
# NUM_CPUS is intentionally NOT defined here.  The number of CPU cores is
# derived from the trace at parse time by _detect_n_cpus() and stored in
# TraceData.n_cpus.  Hard-coding it here caused cpu_id=2+ events to be
# silently discarded on 3+ core systems.
THREAD_Y_BASE = 10

CPU_COLORS = ['#58a6ff', '#3fb950', '#e3b341', '#f85149']
# thread_color() is imported from core.domain.models.trace — the canonical
# golden-angle HSL generator shared by both the parser and the presentation
# layer, guaranteeing that CPU lane blocks and thread legend swatches always
# resolve to the exact same color for any given thread index.


def _detect_n_cpus(events: dict, native_in: list, native_out: list) -> int:
    """Detect the number of CPU cores from trace events.

    Uses the maximum cpu_id seen across all event sources + 1.
    Guards against corrupt cpu_id values (max 16 cores).
    Falls back to 1 if no cpu_id data is found.
    """
    cpu_ids: set = set()
    for _ts, _tid, cpu_id in native_in:
        if 0 <= cpu_id < 16:
            cpu_ids.add(cpu_id)
    for _ts, _tid, cpu_id in native_out:
        if 0 <= cpu_id < 16:
            cpu_ids.add(cpu_id)
    for _ts, cpu_id, _load in events.get('perf_cpu_load', []):
        if 0 <= cpu_id < 16:
            cpu_ids.add(cpu_id)
    return max(cpu_ids) + 1 if cpu_ids else 1


# ── Segment-closing helper ────────────────────────────────────────────────────

def _close_native_segment(
    cpu_segments:    Dict[int, list],
    thread_segments: Dict[int, list],
    cpu_state:       dict,
    cpu_id:          int,
    tidx:            int,
    ts:              float,
) -> bool:
    """Close a native switch segment if the expected thread is running on cpu_id."""
    if cpu_id in cpu_state and cpu_state[cpu_id][0] == tidx:
        running_tidx, start_time = cpu_state[cpu_id]
        dur = ts - start_time
        if dur > 1e-9:
            cpu_segments[cpu_id].append((start_time, dur, tidx))
            thread_segments[tidx].append((start_time, dur, cpu_id))
        del cpu_state[cpu_id]
        return True
    return False


# ── Strategy implementations ──────────────────────────────────────────────────

def _build_native_segments(
    native_in:      list,
    native_out:     list,
    tid_to_idx:     dict,
    total_duration: float,
    n_cpus:         int = 2,
) -> Tuple[dict, dict]:
    """
    Strategy 1 & 4: Build CPU/thread segments from native context-switch events
    using the probe's tid_to_idx map.
    """
    events = []
    for ts, tid, cpu_id in native_in:
        events.append((ts, tid, cpu_id, 'in'))
    for ts, tid, cpu_id in native_out:
        events.append((ts, tid, cpu_id, 'out'))
    events.sort(key=lambda e: e[0])

    cpu_segments    = defaultdict(list)
    thread_segments = defaultdict(list)
    cpu_state: dict = {}

    for ts, raw_tid, cpu_id, action in events:
        if raw_tid not in tid_to_idx:
            continue

        tidx    = tid_to_idx[raw_tid]
        has_cpu = 0 <= cpu_id < n_cpus

        if action == 'in':
            assigned_cpu = cpu_id if has_cpu else _first_free_cpu(cpu_state, n_cpus)
            # FIX: close previous segment before overwriting cpu_state
            if assigned_cpu in cpu_state:
                prev_tidx, prev_start = cpu_state[assigned_cpu]
                dur = ts - prev_start
                if dur > 1e-9:
                    cpu_segments[assigned_cpu].append((prev_start, dur, prev_tidx))
                    thread_segments[prev_tidx].append((prev_start, dur, assigned_cpu))
            cpu_state[assigned_cpu] = (tidx, ts)

        elif action == 'out':
            if has_cpu and _close_native_segment(
                    cpu_segments, thread_segments, cpu_state, cpu_id, tidx, ts):
                continue
            # Fallback: search all CPUs for this thread
            for cid, (running_tidx, _) in list(cpu_state.items()):
                if running_tidx == tidx:
                    _close_native_segment(
                        cpu_segments, thread_segments, cpu_state, cid, tidx, ts)
                    break

    # Close any still-running segments at trace end
    for cid, (running_tidx, start_time) in cpu_state.items():
        dur = total_duration - start_time
        if dur > 1e-9:
            cpu_segments[cid].append((start_time, dur, running_tidx))
            thread_segments[running_tidx].append((start_time, dur, cid))

    return dict(cpu_segments), dict(thread_segments)


def _build_native_segments_no_probe(
    native_in:          list,
    native_out:         list,
    native_tid_to_name: dict,
    total_duration:     float,
    n_cpus:             int = 2,
) -> Tuple[dict, dict, dict]:
    """
    Strategy 2 & 5: Build CPU/thread segments from native context-switch events
    when the probe is disabled (no perf_tid_map events available).
    """
    all_events = []
    for ts, tid, cpu_id in native_in:
        all_events.append((ts, tid, cpu_id, 'in'))
    for ts, tid, cpu_id in native_out:
        all_events.append((ts, tid, cpu_id, 'out'))
    all_events.sort(key=lambda e: e[0])

    tid_to_idx:     dict = {}
    next_idx:       int  = 0
    cpu_segments    = defaultdict(list)
    thread_segments = defaultdict(list)
    cpu_state:      dict = {}

    for ts, raw_tid, cpu_id, action in all_events:
        if raw_tid not in tid_to_idx:
            tid_to_idx[raw_tid] = next_idx
            next_idx += 1

        tidx    = tid_to_idx[raw_tid]
        has_cpu = 0 <= cpu_id < n_cpus

        if action == 'in':
            assigned_cpu = cpu_id if has_cpu else _first_free_cpu(cpu_state, n_cpus)
            if assigned_cpu in cpu_state:
                prev_tidx, prev_start = cpu_state[assigned_cpu]
                dur = ts - prev_start
                if dur > 1e-9:
                    cpu_segments[assigned_cpu].append((prev_start, dur, prev_tidx))
                    thread_segments[prev_tidx].append((prev_start, dur, assigned_cpu))
            cpu_state[assigned_cpu] = (tidx, ts)

        elif action == 'out':
            if has_cpu and _close_native_segment(
                    cpu_segments, thread_segments, cpu_state, cpu_id, tidx, ts):
                continue
            for cid, (running_tidx, _) in list(cpu_state.items()):
                if running_tidx == tidx:
                    _close_native_segment(
                        cpu_segments, thread_segments, cpu_state, cid, tidx, ts)
                    break

    for cid, (running_tidx, start_time) in cpu_state.items():
        dur = total_duration - start_time
        if dur > 1e-9:
            cpu_segments[cid].append((start_time, dur, running_tidx))
            thread_segments[running_tidx].append((start_time, dur, cid))

    thread_name_map: dict = {
        idx: native_tid_to_name.get(tid, f'thread_{idx}')
        for tid, idx in tid_to_idx.items()
    }
    return dict(cpu_segments), dict(thread_segments), thread_name_map


def _build_raw_segments(
    thread_cpu_events: list,
    total_duration:    float,
) -> Tuple[dict, dict]:
    """Strategy 3: Fallback using polled perf_thread_cpu events."""
    sorted_ev       = sorted(thread_cpu_events, key=lambda e: e[0])
    cpu_state       = {}
    cpu_segments    = defaultdict(list)
    thread_segments = defaultdict(list)

    for ts, cpu_id, thread_idx in sorted_ev:
        if cpu_id in cpu_state:
            prev_thread, prev_start = cpu_state[cpu_id]
            dur = ts - prev_start
            if dur > 1e-9:
                cpu_segments[cpu_id].append((prev_start, dur, prev_thread))
                thread_segments[prev_thread].append((prev_start, dur, cpu_id))
        cpu_state[cpu_id] = (thread_idx, ts)

    for cpu_id, (thread_idx, start_time) in cpu_state.items():
        dur = total_duration - start_time
        if dur > 1e-9:
            cpu_segments[cpu_id].append((start_time, dur, thread_idx))
            thread_segments[thread_idx].append((start_time, dur, cpu_id))

    return dict(cpu_segments), dict(thread_segments)


# ── Name-map helpers ──────────────────────────────────────────────────────────

def _build_thread_name_map(
    thread_cpu_events:  list,
    trace_names:        Optional[dict] = None,
) -> dict:
    if trace_names is None:
        trace_names = {}
    name_map: dict = {}
    counter = Counter(tidx for _, _, tidx in thread_cpu_events)
    for tidx, tname in trace_names.items():
        if tname:
            name_map[tidx] = tname
    for tidx in counter:
        if tidx not in name_map:
            name_map[tidx] = f'Thread {tidx}'
    return name_map


def _merge_probe_names(thread_name_map: dict, probe_names: dict) -> None:
    """
    Merge probe-emitted thread names for threads not seen in context-switch
    events (e.g. sleeping threads like 'main' that never ran during capture).
    """
    if not probe_names:
        return
    existing_names   = set(thread_name_map.values())
    existing_indices = set(thread_name_map.keys())
    for probe_idx, probe_name in sorted(probe_names.items()):
        if probe_name and probe_name not in existing_names:
            safe_idx = probe_idx
            while safe_idx in existing_indices:
                safe_idx += 100
            thread_name_map[safe_idx] = probe_name
            existing_indices.add(safe_idx)


def _first_free_cpu(cpu_state: dict, n_cpus: int) -> int:
    for cid in range(n_cpus):
        if cid not in cpu_state:
            return cid
    return 0


# ── Public entry point ────────────────────────────────────────────────────────

def build_trace_data(path: str, events: dict) -> TraceData:
    """
    Convert the parsed event dict into a structured TraceData domain model.

    Selects the appropriate segment-building strategy based on which events
    are present in the trace.  Segments are sorted by start_time to enable
    O(log N) binary-search viewport queries.
    """
    thread_cpu = events.get('perf_thread_cpu', [])
    native_in  = events.get('thread_switched_in', [])
    native_out = events.get('thread_switched_out', [])

    all_ts = (
        [e[0] for e in thread_cpu]
        + [e[0] for e in native_in]
        + [e[0] for e in native_out]
    )
    for key in ('perf_cpu_load', 'perf_migration'):
        if key in events:
            all_ts += [e[0] for e in events[key]]
    total_duration = max(all_ts) if all_ts else 1.0

    trace_names    = events.get('_thread_names', {})
    tid_map_events = events.get('perf_tid_map', [])

    tid_to_idx: dict = {}
    for ts, idx, tid_32 in tid_map_events:
        tid_to_idx[tid_32] = idx

    # ── Dynamic fallback: assign indices to threads not covered by perf_tid_map ──
    # Under CONFIG_TRACING_ASYNC, the probe monitor thread (priority
    # CONFIG_ZTRACER_PROBE_MOD_MONITOR_PRIO, default 2) may be
    # starved by high-priority application threads during short captures (< 30 s),
    # causing perf_tid_map events to be missing for some or all threads.
    #
    # Without this fallback, _build_native_segments() silently discards all
    # context-switch events for unmapped threads via:
    #     if raw_tid not in tid_to_idx: continue
    # making them completely invisible on the CPU Core Lanes and Thread States
    # panel even though their thread_switched_in/out events are fully present
    # in trace.txt.
    #
    # Fix: assign sequential indices (above the probe-assigned range) to any
    # raw TID that appears in native context-switch events but has no perf_tid_map
    # entry.  Resolve the thread name from native scheduler events
    # (_native_tid_to_name) so the thread label is correct in the UI.
    #
    # This guarantees that every thread that ran is always visible, regardless
    # of whether the probe had time to emit its mapping during a short capture.
    _native_tid_to_name = events.get('_native_tid_to_name', {})
    _next_dynamic_idx = (max(tid_to_idx.values(), default=-1) + 1) if tid_to_idx else 0

    _all_native_tids: set = set()
    for _ts, _raw_tid, _cpu_id in native_in:
        _all_native_tids.add(_raw_tid)
    for _ts, _raw_tid, _cpu_id in native_out:
        _all_native_tids.add(_raw_tid)

    for _raw_tid in sorted(_all_native_tids):   # sorted for deterministic index assignment
        if _raw_tid not in tid_to_idx:
            tid_to_idx[_raw_tid] = _next_dynamic_idx
            # Propagate the native name into trace_names so thread_name_map
            # resolves the label correctly in the CPU Core Lanes and Thread Legend.
            if _raw_tid in _native_tid_to_name:
                trace_names[_next_dynamic_idx] = _native_tid_to_name[_raw_tid]
            _next_dynamic_idx += 1

    # ── Native priority fallback ───────────────────────────────────────────
    # thread_switched_in/out carry the thread's scheduler priority directly
    # alongside cpu_id.  Map it through tid_to_idx so DetailsPanel can show
    # a Priority value even for threads that have no matching
    # perf_thread_prio event (e.g. threads indexed only via native context
    # switches, or threads that ran before the probe's first poll).
    _native_tid_to_prio = events.get('_native_tid_to_prio', {})
    thread_prio_map: Dict[int, int] = {}
    for _raw_tid, _prio in _native_tid_to_prio.items():
        _tidx = tid_to_idx.get(_raw_tid)
        if _tidx is not None:
            thread_prio_map[_tidx] = _prio

    native_has_cpu = (
        any(e[2] >= 0 for e in native_in)
        and any(e[2] >= 0 for e in native_out)
    )

    # ── Detect CPU count from trace data ──────────────────────────────────────
    n_cpus = _detect_n_cpus(events, native_in, native_out)

    # ── Strategy selector ─────────────────────────────────────────────────────
    if native_in and native_out and tid_map_events and native_has_cpu:
        # Strategy 1: Best path
        cpu_segs, thread_segs = _build_native_segments(
            native_in, native_out, tid_to_idx, total_duration, n_cpus)
        thread_name_map = _build_thread_name_map(thread_cpu, trace_names)

    elif native_in and native_out and native_has_cpu:
        # Strategy 2: Probe disabled, native events with CPU ID
        native_tid_to_name = events.get('_native_tid_to_name', {})
        cpu_segs, thread_segs, thread_name_map = _build_native_segments_no_probe(
            native_in, native_out, native_tid_to_name, total_duration, n_cpus)
        _merge_probe_names(thread_name_map, events.get('_thread_names', {}))

    elif thread_cpu:
        # Strategy 3: Polled perf_thread_cpu fallback
        cpu_segs, thread_segs = _build_raw_segments(thread_cpu, total_duration)
        thread_name_map = _build_thread_name_map(thread_cpu, trace_names)

    elif native_in and native_out and tid_map_events:
        # Strategy 4: Legacy native + probe TID map, no CPU ID
        cpu_segs, thread_segs = _build_native_segments(
            native_in, native_out, tid_to_idx, total_duration, n_cpus)
        thread_name_map = _build_thread_name_map(thread_cpu, trace_names)

    elif native_in and native_out:
        # Strategy 5: Legacy native without probe, no CPU ID
        native_tid_to_name = events.get('_native_tid_to_name', {})
        cpu_segs, thread_segs, thread_name_map = _build_native_segments_no_probe(
            native_in, native_out, native_tid_to_name, total_duration, n_cpus)
        _merge_probe_names(thread_name_map, events.get('_thread_names', {}))

    else:
        # Strategy 6: No usable events
        cpu_segs, thread_segs, thread_name_map = {}, {}, {}

    # ── Build Segment objects ─────────────────────────────────────────────────
    # Iterate over cpu_segs.keys() — not range(n_cpus) — so we only create
    # Segments for CPUs that actually have data.  This is correct for all
    # strategies and handles sparse cpu_id spaces (e.g. cpu_id 0 and 2 only).
    segments: List[Segment] = []

    for cpu_id, segs in cpu_segs.items():
        for start, dur, tidx in segs:
            label = thread_name_map.get(tidx, f'Thread {tidx}')
            segments.append(Segment(
                start_time=start,
                end_time=start + dur,
                core_id=cpu_id,
                thread_idx=tidx,
                label=label,
                color=thread_color(tidx),
                is_cpu_row=True,
            ))

    # Sort by start_time for binary-search viewport queries
    segments.sort(key=lambda s: s.start_time)

    # Expose the native-priority fallback map so TraceData.thread_latest_prio()
    # can use it for threads with no perf_thread_prio event.
    events['_thread_prios'] = thread_prio_map

    return TraceData(
        path=path,
        events=events,
        segments=segments,
        cpu_segments=cpu_segs,
        thread_segments=thread_segs,
        total_duration=total_duration,
        thread_name_map=thread_name_map,
        n_cpus=n_cpus,
    )
