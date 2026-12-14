# SPDX-License-Identifier: Apache-2.0

"""
@file line_tokenizer.py
@brief CTF trace line tokenizer — pure domain logic, no UI dependencies.

Parses babeltrace2-decoded .txt files and returns a structured event
dictionary consumed by the segment-building strategies.

Thread name resolution priority:
  1. Direct probe-emitted perf_tname* chunks (robust, deterministic)
  2. Native scheduler/thread_info join via thread_id (legacy fallback)
  3. thread_<idx> fallback if neither source exists

Returns:
  dict: {event_name: [(ts_rel, arg0, arg1), ...], '_thread_names': {idx: name}, ...}

Performance:
  Streaming 1 MB block reader — the file is never loaded into memory as a
  whole.  babeltrace2 multi-line field blocks are merged on-the-fly so the
  downstream parse loop always sees single logical lines.  This keeps the
  memory footprint constant at ~50 MB regardless of trace file size (1–5 GB).
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, Generator, List, Optional

# ── Timestamp regex ───────────────────────────────────────────────────────────
_TS_RE = re.compile(r'(\d{2}):(\d{2}):(\d{2})\.(\d+)')

# ── Thread lifecycle event names ──────────────────────────────────────────────
_THREAD_LIFECYCLE = (
    'thread_sched_ready', 'thread_create',
    'thread_abort', 'thread_suspend', 'thread_resume',
)

# ── Streaming block size ──────────────────────────────────────────────────────
_BLOCK_SIZE = 1024 * 1024   # 1 MB — keeps memory constant for 1–5 GB files


def _ts_to_seconds(ts_str: str) -> float:
    m = _TS_RE.match(ts_str)
    if not m:
        return 0.0
    h, mi, s, frac = (int(m.group(1)), int(m.group(2)),
                      int(m.group(3)), m.group(4))
    return h * 3600.0 + mi * 60.0 + s + int(frac) / (10 ** len(frac))


def _iter_lines(path: str) -> Generator[str, None, None]:
    """Yield logical trace lines, merging babeltrace2 multi-line field blocks.

    Reads the file in 1 MB chunks to keep memory usage constant regardless
    of file size.  babeltrace2 emits multi-line field blocks like:

        [ts] event: { field1 = val1,
          field2 = val2 }

    Continuation lines (starting with whitespace when the previous logical
    line ends with '{' or ',') are merged inline, reproducing the effect of
    the legacy _normalize_text(re.sub) without loading the whole file.
    """
    pending  = ''
    logical  = ''

    with open(path, 'r', encoding='utf-8', errors='replace') as fh:
        while True:
            chunk = fh.read(_BLOCK_SIZE)
            if not chunk:
                break
            chunk   = pending + chunk
            pending = ''
            lines   = chunk.split('\n')
            # Last element may be an incomplete line — carry it forward
            pending = lines[-1]
            for raw in lines[:-1]:
                # Continuation: previous logical line ended with { or ,
                # and this physical line starts with whitespace
                if (logical and raw and raw[0] in ' \t'
                        and logical.rstrip()[-1:] in ('{', ',')):
                    logical = logical.rstrip() + ' ' + raw.lstrip()
                else:
                    if logical:
                        yield logical
                    logical = raw

    # Flush the last pending fragment
    if pending:
        if (logical and pending and pending[0] in ' \t'
                and logical.rstrip()[-1:] in ('{', ',')):
            logical = logical.rstrip() + ' ' + pending.lstrip()
        else:
            if logical:
                yield logical
            logical = pending

    if logical:
        yield logical


def tokenize_trace_file(path: str) -> dict:
    """
    Parse a babeltrace2-decoded trace text file into a structured event dict.

    All timestamps are normalized to seconds relative to the first event.
    The returned dict contains:
      - Standard event lists keyed by event name.
      - '_thread_names'      : {thread_idx → name_str}
      - '_native_tid_to_name': {tid_lo32   → name_str}
      - '_thread_heap_peak'  : {tid_lo32   → peak_bytes}
      - '_alloc_callstacks'  : {seq        → [pc0, pc1, ...]}
      - '_seq_to_ptr'        : {seq        → ptr_lo32}

    Performance notes:
      - File is read in 1 MB streaming chunks; never fully loaded into memory.
      - Multi-line babeltrace2 blocks are merged on-the-fly in _iter_lines().
      - All regex searches operate on individual lines (short strings), not
        the full file, keeping per-line regex cost O(line_length).
    """
    try:
        lines = _iter_lines(path)
    except OSError as exc:
        raise RuntimeError(f'Cannot read trace file: {exc}') from exc

    events   = defaultdict(list)
    first_ts: Optional[float] = None

    _tid_to_name:        Dict[int, str]            = {}
    _tid_to_prio:        Dict[int, int]             = {}
    _idx_to_tid:         Dict[int, int]            = {}
    _idx_to_name_chunks: Dict[int, Dict[int, str]] = {}
    _thread_names:       Dict[int, str]            = {}
    _thread_heap:        Dict[int, int]            = {}
    _thread_heap_peak:   Dict[int, int]            = {}
    _alloc_callstacks:   Dict[int, List[int]]      = {}
    _seq_to_ptr:         Dict[int, int]            = {}
    _seq_to_size:        Dict[int, int]            = {}   # seq → size (Blocker 3 fix)
    _seq_to_tid:         Dict[int, int]            = {}   # seq → tid  (Fix 1: SMP race fix)
    _free_events:        List[tuple]               = []   # (ts, seq, free_site_pc, flags)

    for line in lines:

        # ── 1. Native thread name extraction ─────────────────────────────────
        if 'thread_id' in line and 'name' in line and 'named_event' not in line:
            m_tid  = re.search(r'thread(?:_id)?\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            m_name = re.search(r'name\s*=\s*"([^"]+)"', line)
            if m_tid and m_name:
                tid_full = int(m_tid.group(1), 0)
                _tid_to_name[tid_full & 0xFFFFFFFF] = m_name.group(1)
            # thread_switched_in/out (and other native events carrying both
            # thread_id and prio, e.g. thread_priority_set) report the
            # thread's scheduler priority directly — capture it so threads
            # without a matching perf_thread_prio event still show a
            # Priority value in the Details panel.
            m_prio = re.search(r'\bprio\s*=\s*(-?\d+)', line)
            if m_tid and m_prio:
                tid_full = int(m_tid.group(1), 0)
                _tid_to_prio[tid_full & 0xFFFFFFFF] = int(m_prio.group(1))

        # ── Timestamp extraction ──────────────────────────────────────────────
        m_ts = _TS_RE.search(line)
        if not m_ts:
            continue
        ts_abs = _ts_to_seconds(m_ts.group(0).strip('[]'))
        if first_ts is None:
            first_ts = ts_abs
        ts = ts_abs - first_ts

        # ── 2. Native context switches ────────────────────────────────────────
        if 'thread_switched_in' in line:
            m_tid = re.search(r'thread(?:_id)?\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            m_cpu = re.search(r'cpu_id\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            if m_tid:
                tid_32 = int(m_tid.group(1), 0) & 0xFFFFFFFF
                cpu_id = int(m_cpu.group(1), 0) if m_cpu else -1
                events['thread_switched_in'].append((ts, tid_32, cpu_id))
            continue

        if 'thread_switched_out' in line:
            m_tid = re.search(r'thread(?:_id)?\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            m_cpu = re.search(r'cpu_id\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            if m_tid:
                tid_32 = int(m_tid.group(1), 0) & 0xFFFFFFFF
                cpu_id = int(m_cpu.group(1), 0) if m_cpu else -1
                events['thread_switched_out'].append((ts, tid_32, cpu_id))
            continue

        # ── 3. Native ISR / idle events ───────────────────────────────────────
        if 'isr_enter' in line and 'named_event' not in line:
            m_cpu = re.search(r'cpu_id\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            events['isr_enter'].append((ts, int(m_cpu.group(1), 0) if m_cpu else 0, 0))
            continue

        if 'isr_exit' in line and 'named_event' not in line:
            m_cpu = re.search(r'cpu_id\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            events['isr_exit'].append((ts, int(m_cpu.group(1), 0) if m_cpu else 0, 0))
            continue

        if 'idle:' in line and 'named_event' not in line and 'thread_switched' not in line:
            m_cpu = re.search(r'cpu_id\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
            events['idle'].append((ts, int(m_cpu.group(1), 0) if m_cpu else -1, 0))
            continue

        # ── 4. Native thread lifecycle events ─────────────────────────────────
        _matched = False
        for _ev in _THREAD_LIFECYCLE:
            if _ev in line and 'named_event' not in line:
                m_tid = re.search(r'thread(?:_id)?\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
                m_cpu = re.search(r'cpu_id\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
                if m_tid:
                    tid_lo32 = int(m_tid.group(1), 0) & 0xFFFFFFFF
                    cpu_id   = int(m_cpu.group(1), 0) if m_cpu else -1
                    events[_ev].append((ts, tid_lo32, cpu_id))
                _matched = True
                break
        if _matched:
            continue

        # ── 5. Custom named events ────────────────────────────────────────────
        if 'named_event' not in line:
            continue

        m_name = re.search(r'name\s*=\s*"([^"]+)"', line)
        m_arg0 = re.search(r'arg0\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)
        m_arg1 = re.search(r'arg1\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)', line)

        if not m_name or not m_arg0 or not m_arg1:
            continue

        name = m_name.group(1)
        arg0 = int(m_arg0.group(1), 0)
        arg1 = int(m_arg1.group(1), 0)

        # ── 5a. TID map ───────────────────────────────────────────────────────
        if name == 'perf_tid_map':
            _idx_to_tid[arg0] = arg1 & 0xFFFFFFFF
            events[name].append((ts, arg0, arg1))
            continue

        # ── 5b. Direct thread-name chunks ─────────────────────────────────────
        if name.startswith('perf_tname') and len(name) == len('perf_tname0'):
            suffix = name[-1]
            if suffix.isdigit():
                chunk_idx = int(suffix)
                if 0 <= chunk_idx <= 3:
                    packed = arg1 & 0xFFFFFFFF
                    chars  = []
                    for shift in (0, 8, 16, 24):
                        ch = (packed >> shift) & 0xFF
                        if ch == 0:
                            break
                        chars.append(chr(ch))
                    _idx_to_name_chunks.setdefault(arg0, {})[chunk_idx] = ''.join(chars)
                    continue

        # ── 5c. Per-thread heap accounting ────────────────────────────────────
        if name == 'perf_heap_tid_alloc':
            _tid  = arg0 & 0xFFFFFFFF
            _size = arg1
            _thread_heap[_tid] = _thread_heap.get(_tid, 0) + _size
            _thread_heap_peak[_tid] = max(_thread_heap_peak.get(_tid, 0),
                                          _thread_heap[_tid])
            events[name].append((ts, arg0, arg1))
            continue

        if name == 'perf_heap_tid_free':
            _tid  = arg0 & 0xFFFFFFFF
            _size = arg1
            if _size > 0:
                _thread_heap[_tid] = max(0, _thread_heap.get(_tid, 0) - _size)
            events[name].append((ts, arg0, arg1))
            continue

        # ── 5d. Thread call-stack samples ─────────────────────────────────────
        if name == 'perf_cs_thread':
            _tidx  = arg0 & 0xFFFF
            _depth = (arg0 >> 16) & 0xFF
            _pc    = arg1 & 0xFFFFFFFF
            events[name].append((ts, _tidx, _depth, _pc))
            continue

        # ── 5e. Function entry/exit tracing (-finstrument-functions) ──────────
        # Emitted by ztracer_fn_trace.c when CONFIG_ZTRACER_FN_TRACE_APP/ALL=y.
        #   arg0 = function address (lower 32 bits of this_fn)
        #   arg1 = raw TID         (lower 32 bits of k_current_get())
        # Stored as (ts, addr, tid_lo32) — same tuple shape for both events.
        if name == 'perf_fn_enter':
            events[name].append((ts, arg0 & 0xFFFFFFFF, arg1 & 0xFFFFFFFF))
            continue

        if name == 'perf_fn_exit':
            events[name].append((ts, arg0 & 0xFFFFFFFF, arg1 & 0xFFFFFFFF))
            continue

        # ── 5f. Allocation-site call stacks ───────────────────────────────────
        if name == 'perf_heap_alloc_seq':
            _seq = arg0 & 0x00FFFFFF
            _ptr = arg1 & 0xFFFFFFFF
            _seq_to_ptr[_seq] = _ptr
            events[name].append((ts, arg0, arg1))
            continue

        # perf_heap_alloc_sz: seq → size binding (order-independent, Blocker 3 fix).
        # arg0 = seq (24-bit), arg1 = size in bytes.
        # Emitted by the probe immediately after perf_heap_alloc_seq.
        # The host uses this for a direct dict lookup instead of a
        # timestamp-window zip, eliminating SMP-induced size↔callstack mis-pairings.
        if name == 'perf_heap_alloc_sz':
            _seq  = arg0 & 0x00FFFFFF
            _size = arg1
            _seq_to_size[_seq] = _size
            events[name].append((ts, arg0, arg1))
            continue

        # perf_heap_alloc_tid: seq → tid binding (Fix 1 — eliminates SMP tid race).
        # arg0 = seq (24-bit), arg1 = tid (k_current_get() at allocation time).
        # Emitted by the probe immediately after perf_heap_alloc_sz.
        # Allows the host to pair each call-stack with the correct thread without
        # relying on a positional zip of two independent event streams.
        if name == 'perf_heap_alloc_tid':
            _seq = arg0 & 0x00FFFFFF
            _tid = arg1 & 0xFFFFFFFF
            _seq_to_tid[_seq] = _tid
            events[name].append((ts, arg0, arg1))
            continue

        if name == 'perf_heap_cs':
            _seq   = arg0 & 0x00FFFFFF
            _depth = (arg0 >> 24) & 0xFF
            _pc    = arg1 & 0xFFFFFFFF
            frames = _alloc_callstacks.setdefault(_seq, [])
            while len(frames) <= _depth:
                frames.append(0)
            frames[_depth] = _pc
            events[name].append((ts, arg0, arg1))
            continue

        # ── 5g. Free-site attribution (Call-Chain Memory Ledger) ──────────────
        # perf_heap_free_ev: exact ownership pairing emitted by __wrap_k_free /
        # __wrap_k_realloc in the probe.
        #   arg0 = (seq & 0x00FFFFFF) | (flags << 24)
        #          seq   = alloc sequence number of the block being freed
        #          flags = 0 (k_free) or 1 (k_realloc old-block release)
        #   arg1 = PC of the direct caller of k_free (free-site)
        if name == 'perf_heap_free_ev':
            _seq   = arg0 & 0x00FFFFFF
            _flags = (arg0 >> 24) & 0xFF
            _pc    = arg1 & 0xFFFFFFFF
            _free_events.append((ts, _seq, _pc, _flags))
            events[name].append((ts, arg0, arg1))
            continue

        # perf_heap_shadow_o: shadow table overflow diagnostic.
        #   arg0 = cumulative overflow count, arg1 = ZT_HEAP_SHADOW_SIZE
        if name == 'perf_heap_shadow_o':
            events[name].append((ts, arg0, arg1))
            continue

        # ── 5f. All other named events ────────────────────────────────────────
        events[name].append((ts, arg0, arg1))

    # ── Reconstruct thread names ──────────────────────────────────────────────
    # Priority: direct probe chunks > native scheduler join > fallback
    direct_names: Dict[int, str] = {}
    for idx, chunks in _idx_to_name_chunks.items():
        parts = [chunks[i] for i in sorted(chunks.keys())]
        direct = ''.join(parts)
        if direct:
            direct_names[idx] = direct

    for idx, tid in _idx_to_tid.items():
        if idx in direct_names:
            _thread_names[idx] = direct_names[idx]
        elif tid in _tid_to_name:
            _thread_names[idx] = _tid_to_name[tid]
        else:
            _thread_names[idx] = f'thread_{idx}'

    # ── Investigation 2 Fix: Retroactive heap TID → name resolution ──────────
    # Root cause (confirmed): Under CONFIG_TRACING_ASYNC, the async ring buffer
    # drains events in non-deterministic order across CPUs.  A
    # perf_heap_tid_alloc event from cam_encoder may be written to UART before
    # the probe's perf_tid_map event for cam_encoder, even if the probe emitted
    # the mapping first.
    #
    # The existing loop above already handles threads that ARE in _idx_to_tid
    # (Priority 2: native scheduler join via _tid_to_name).  This second pass
    # handles the edge case where a thread appears in perf_heap_tid_alloc but
    # has NO perf_tid_map entry at all — i.e., the thread was created after the
    # probe's first k_thread_foreach() interval but allocated heap memory before
    # the next discovery interval fires.
    #
    # For each such orphaned TID, we inject a synthetic perf_tid_map entry
    # using the native scheduler name (_tid_to_name), so that
    # _build_tid_to_idx() in memory_dashboard.py can resolve the name correctly.
    #
    # Synthetic indices start after the last probe-assigned index to avoid
    # colliding with real probe indices (0..ZT_MAX_THREADS-1 = 0..19).
    _tid_to_idx_rev: Dict[int, int] = {tid: idx for idx, tid in _idx_to_tid.items()}
    _next_synth_idx: int = (max(_idx_to_tid.keys(), default=-1) + 1) if _idx_to_tid else 0

    for _ev_name in ('perf_heap_tid_alloc', 'perf_heap_tid_free'):
        for _ts_ev, _arg0_ev, _arg1_ev in events.get(_ev_name, []):
            _heap_tid = int(_arg0_ev) & 0xFFFFFFFF
            if _heap_tid not in _tid_to_idx_rev:
                # This TID has no perf_tid_map entry.
                # If we have a native scheduler name for it, inject a synthetic
                # mapping so the heap profiler can resolve the thread name.
                if _heap_tid in _tid_to_name:
                    _idx_to_tid[_next_synth_idx]    = _heap_tid
                    _thread_names[_next_synth_idx]  = _tid_to_name[_heap_tid]
                    _tid_to_idx_rev[_heap_tid]       = _next_synth_idx
                    # Inject a synthetic perf_tid_map event at t=0 so that
                    # _build_tid_to_idx() in TraceData finds the mapping.
                    events['perf_tid_map'].append(
                        (0.0, _next_synth_idx, _heap_tid))
                    _next_synth_idx += 1

    result = dict(events)
    result['_thread_names']       = _thread_names
    result['_native_tid_to_name'] = _tid_to_name
    result['_native_tid_to_prio'] = _tid_to_prio
    result['_thread_heap_peak']   = _thread_heap_peak
    result['_alloc_callstacks']   = _alloc_callstacks
    result['_seq_to_ptr']         = _seq_to_ptr
    result['_seq_to_size']        = _seq_to_size   # Blocker 3 fix: seq → size
    result['_seq_to_tid']         = _seq_to_tid    # Fix 1: seq → tid (eliminates SMP race)
    result['_free_events']        = _free_events   # Call-Chain Ledger: free-site attribution

    return result
