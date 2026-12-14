# SPDX-License-Identifier: Apache-2.0

"""
@file ctf_stream_listener.py
@brief CTF streaming infrastructure worker for the Live Dashboard.

Decodes a growing CTF capture directory (channel0_0/ztrace.bin + metadata)
on every poll() call, parses the output into the same event-dict schema
used by LineTokenizer (domain layer), and emits the result as a Qt signal
so LiveProvider can merge it into TraceData.

Design decisions:
  - Primary decode path: in-process, pure-Python decode via
    core.infrastructure.ctf_decoder (no subprocess, no babeltrace2
    dependency).  Falls back to the babeltrace2 subprocess only if the
    pure-Python decode fails once (e.g. non-standard multi-stream CTF).
  - Tracks per-key watermarks to emit only *new* events on each tick,
    preventing duplicate processing in LiveProvider.
  - Parses perf_tid_map, perf_tname*, and native thread-name definitions
    so strategies.py can build full CPU-lane segments for ALL threads.
  - Stores raw scheduling lines under '_raw_sched_lines' so LiveProvider
    can feed them to ThreadStateMachine without re-parsing.

Thread name reconstruction (mirrors LineTokenizer priority order):
  1. Direct probe-emitted perf_tname* chunks (robust, deterministic)
  2. Native scheduler/thread_info join via thread_id (legacy fallback)
  3. thread_<idx> fallback if neither source exists

Event schema emitted via new_events signal:
  {
    'perf_cpu_load':        [(ts, cpu_id, load_pct), ...],
    'perf_thread_cpu':      [(ts, thread_idx, cpu_id), ...],
    'perf_tid_map':         [(ts, idx, tid), ...],
    '_thread_names':        {idx: name_str},
    '_native_tid_to_name':  {tid_lo32: name_str},
    '_raw_sched_lines':     [raw_line_str, ...],
    ...
  }
"""

from __future__ import annotations

import os
import re
import subprocess
import logging
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Signal

from core.infrastructure.ctf_decoder import (
    CtfDecodeError, decode_to_lines, resolve_ztrace_dir,
)

_log = logging.getLogger(__name__)

# ── Regex patterns ────────────────────────────────────────────────────────────

# Matches babeltrace2 named_event lines:
# [HH:MM:SS.nnnnnnnnn] ... named_event: { name = "perf_xxx", arg0 = N, arg1 = N }
# arg0/arg1 accept signed decimal (negative thread priorities) and hex (0x...).
_NAMED_EVENT_RE = re.compile(
    r'\[(\d{2}:\d{2}:\d{2}\.\d+)\]'
    r'[^\n]*'
    r'named_event:\s*\{'
    r'\s*name\s*=\s*"([^"]{1,64})"'
    r',\s*arg0\s*=\s*(-?(?:0[xX])?[0-9a-fA-F]+)'
    r',\s*arg1\s*=\s*(-?(?:0[xX])?[0-9a-fA-F]+)'
    r'\s*\}'
)

# Matches scheduling events (thread_switched_in/out, thread_sched_ready)
_SCHED_EVENT_RE = re.compile(
    r'\[(\d{2}:\d{2}:\d{2}\.\d+)\]'
    r'[^\n]*'
    r'(thread_switched_in|thread_switched_out|thread_sched_ready)'
)

# Matches native thread-name definitions (e.g. thread_id = 0x..., name = "...")
_THREAD_ID_RE = re.compile(
    r'thread(?:_id)?\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)'
)
_THREAD_NAME_RE = re.compile(r'name\s*=\s*"([^"]+)"')
# Matches cpu_id field in scheduling event lines
_CPU_ID_RE = re.compile(r'cpu_id\s*=\s*(-?(?:0x)?[0-9a-fA-F]+|-?[0-9]+)')
# Matches prio field in native thread_switched_in/out lines (and similar)
_PRIO_RE = re.compile(r'\bprio\s*=\s*(-?\d+)')


def _ts_to_seconds(ts_str: str) -> float:
    """Convert 'HH:MM:SS.nnnnnnnnn' to float seconds."""
    h, m, rest = ts_str.split(':')
    s, frac = rest.split('.')
    return int(h) * 3600.0 + int(m) * 60.0 + int(s) + int(frac) / (10 ** len(frac))


class CtfStreamListener(QObject):
    """
    Polls a CTF directory with babeltrace2 and emits parsed events.

    Signals:
        new_events(dict)    — emitted when new events are decoded.
        bt2_not_found()     — emitted once if babeltrace2 is not in PATH.
    """

    new_events    = Signal(dict)
    bt2_not_found = Signal()

    def __init__(
        self,
        ctf_dir: str,
        trace_txt_path: Optional[str] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._ctf_dir        = str(ctf_dir)
        self._trace_txt      = trace_txt_path
        self._bt2_warned     = False
        # Per-key watermarks: {event_key: count_seen_in_previous_poll}
        self._key_counts: dict = {}
        # True once the pure-Python decoder has failed once (e.g. a
        # non-standard multi-stream CTF layout) — sticks to the babeltrace2
        # fallback for the rest of this listener's lifetime to avoid
        # repeatedly retrying a decode that is known to fail.
        self._use_bt2_fallback = False

    # ── Public API ────────────────────────────────────────────────────────────

    def poll(self) -> None:
        """
        Run one CTF decode cycle and emit new_events if data changed.

        Primary path: pure-Python in-process decode via ctf_decoder
        (core.infrastructure.ctf_decoder.decode_to_lines) — no subprocess,
        no babeltrace2 dependency, works on Windows and Linux.  Safe to call
        repeatedly on a growing channel0_0/ztrace.bin file while QEMU is
        still writing to it (decode_to_lines stops cleanly at the first
        incomplete trailing record).

        Fallback path: babeltrace2 subprocess — used only if the pure-Python
        decode fails (e.g. a non-standard multi-stream CTF layout) or if it
        failed once already this session.

        Called from the main thread via QTimer.  For very large CTF
        directories this may block briefly; move to a QThread if needed.
        """
        lines: Optional[list] = None

        if not self._use_bt2_fallback:
            lines = self._poll_pure_python()
            if lines is None:
                self._use_bt2_fallback = True

        if lines is None:
            lines = self._poll_babeltrace2()
            if lines is None:
                return

        if not lines:
            return

        all_events = self._parse_lines(lines)

        # Compute per-key delta (only events added since the last poll)
        delta_events: dict = {}
        new_key_counts: dict = {}
        has_new = False

        for key, value in all_events.items():
            if isinstance(value, list):
                prev = self._key_counts.get(key, 0)
                new_key_counts[key] = len(value)
                delta_events[key] = value[prev:]
                if value[prev:]:
                    has_new = True
            else:
                # dict-valued keys (_thread_names, _native_tid_to_name):
                # always pass through the full latest mapping
                delta_events[key] = value
                if value:
                    has_new = True

        self._key_counts = new_key_counts

        if has_new:
            self.new_events.emit(delta_events)

    def stop(self) -> None:
        """No-op for the synchronous implementation; reserved for async variant."""

    # ── Private helpers ───────────────────────────────────────────────────────

    def _poll_pure_python(self) -> Optional[list]:
        """
        Decode the CTF directory in-process via ctf_decoder.decode_to_lines().

        Returns the decoded text lines, or None if the pure-Python decode
        path is not usable for this directory (missing/unsupported metadata,
        no binary stream file, etc.) so the caller falls back to babeltrace2.
        An empty list (not None) is returned when the stream file exists
        but has no complete event yet — normal on the very first poll.

        If the binary stream already contains a non-trivial amount of data
        (> 64 bytes) but decode_to_lines() still returns zero lines, the
        decoder could not make sense of the stream at all (e.g. metadata
        mismatch, desynced capture) — return None here too so the caller
        falls back to babeltrace2 instead of silently never decoding
        anything for the rest of the session.
        """
        try:
            inputs = resolve_ztrace_dir(self._ctf_dir)
            if not inputs.metadata_path:
                return None
            lines = decode_to_lines(inputs.bin_path, inputs.metadata_path)
            if not lines and os.path.getsize(inputs.bin_path) > 64:
                return None
        except CtfDecodeError as exc:
            _log.debug('Pure-Python CTF decode unavailable (%s); '
                       'falling back to babeltrace2.', exc)
            return None
        except OSError as exc:
            _log.debug('Pure-Python CTF decode I/O error (%s); '
                       'falling back to babeltrace2.', exc)
            return None

        if self._trace_txt and lines:
            try:
                Path(self._trace_txt).parent.mkdir(parents=True, exist_ok=True)
                Path(self._trace_txt).write_text(
                    '\n'.join(lines) + '\n', encoding='utf-8')
            except OSError as exc:
                _log.debug('Could not write trace txt: %s', exc)

        return lines

    def _poll_babeltrace2(self) -> Optional[list]:
        """
        Fallback: decode the CTF directory via the babeltrace2 subprocess.

        Returns the decoded text lines, or None on any failure (babeltrace2
        not found, timeout, or no output).
        """
        try:
            result = subprocess.run(
                ['babeltrace2', self._ctf_dir],
                capture_output=True, text=True, timeout=15,
            )
        except FileNotFoundError:
            if not self._bt2_warned:
                self._bt2_warned = True
                _log.error('babeltrace2 not found in PATH')
                self.bt2_not_found.emit()
            return None
        except subprocess.TimeoutExpired:
            _log.warning('babeltrace2 timed out on %s', self._ctf_dir)
            return None
        except Exception as exc:  # noqa: BLE001
            _log.warning('babeltrace2 error: %s', exc)
            return None

        if not result.stdout:
            return None

        # Optionally save raw text for debugging / offline replay
        if self._trace_txt:
            try:
                Path(self._trace_txt).parent.mkdir(parents=True, exist_ok=True)
                Path(self._trace_txt).write_text(result.stdout, encoding='utf-8')
            except OSError as exc:
                _log.debug('Could not write trace txt: %s', exc)

        return result.stdout.splitlines()

    def _parse_lines(self, lines: list) -> dict:
        """
        Parse all babeltrace2 output lines into the event-dict schema.

        Mirrors LineTokenizer's parsing priority:
          1. perf_tname* chunks  → direct thread names
          2. perf_tid_map        → idx → TID mapping
          3. native thread_id/name definitions → TID → name fallback
          4. All other named events
          5. Raw scheduling lines for ThreadStateMachine

        Returns a dict with ALL events seen so far (not just new ones).
        The caller uses per-key watermarks to extract the delta.
        """
        events = self._empty_events()
        first_ts: Optional[float] = None

        # Thread name reconstruction state (rebuilt from scratch each poll)
        _idx_to_tid: dict = {}
        _idx_to_name_chunks: dict = {}
        _native_tid_to_name: dict = {}
        _native_tid_to_prio: dict = {}

        for line in lines:

            # ── Native thread-name definitions ────────────────────────────────
            # e.g. [ts] thread_info: { thread_id = 0x20000abc, name = "main" }
            if ('thread_id' in line or 'thread =' in line) \
                    and 'name' in line and 'named_event' not in line:
                m_tid  = _THREAD_ID_RE.search(line)
                m_name = _THREAD_NAME_RE.search(line)
                if m_tid and m_name:
                    try:
                        tid_full = int(m_tid.group(1), 0)
                        _native_tid_to_name[tid_full & 0xFFFFFFFF] = m_name.group(1)
                    except (ValueError, OverflowError):
                        pass
                # thread_switched_in/out report the thread's scheduler
                # priority directly alongside cpu_id — capture it so
                # threads without a matching perf_thread_prio event still
                # show a Priority value in the Details panel.
                m_prio = _PRIO_RE.search(line)
                if m_tid and m_prio:
                    try:
                        tid_full = int(m_tid.group(1), 0)
                        _native_tid_to_prio[tid_full & 0xFFFFFFFF] = int(m_prio.group(1))
                    except (ValueError, OverflowError):
                        pass

            # ── Named perf_* events ───────────────────────────────────────────
            m = _NAMED_EVENT_RE.search(line)
            if m:
                ts_str = m.group(1)
                name   = m.group(2).rstrip('\x00').strip()
                try:
                    arg0 = int(m.group(3), 0)
                    arg1 = int(m.group(4), 0)
                except ValueError:
                    continue

                ts_abs = _ts_to_seconds(ts_str)
                if first_ts is None:
                    first_ts = ts_abs
                ts = ts_abs - first_ts

                # ── TID map ───────────────────────────────────────────────────
                if name == 'perf_tid_map':
                    _idx_to_tid[arg0] = arg1 & 0xFFFFFFFF
                    events['perf_tid_map'].append((ts, arg0, arg1))
                    continue

                # ── Direct thread-name chunks ─────────────────────────────────
                # perf_tname0 … perf_tname3: each carries 4 packed ASCII chars
                if (name.startswith('perf_tname')
                        and len(name) == len('perf_tname0')
                        and name[-1].isdigit()):
                    chunk_idx = int(name[-1])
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

                # ── perf_cs_thread: 4-tuple (ts, tidx, depth, pc) ────────────
                # Mirrors LineTokenizer's special handling so that
                # TraceData.thread_callstack_events has the correct format.
                if name == 'perf_cs_thread':
                    tidx  = arg0 & 0xFFFF
                    depth = (arg0 >> 16) & 0xFF
                    pc    = arg1 & 0xFFFFFFFF
                    events['perf_cs_thread'].append((ts, tidx, depth, pc))
                    continue

                self._dispatch_named_event(events, ts, name, arg0, arg1)
                continue

            # ── Scheduling events ─────────────────────────────────────────────
            # Store raw lines for ThreadStateMachine AND parse structured tuples
            # for strategies.build_trace_data() (native context-switch strategy).
            # Without structured thread_switched_in/out events, build_trace_data
            # cannot build CPU-lane segments and only idle/monitor threads appear.
            ms = _SCHED_EVENT_RE.search(line)
            if ms:
                events['_raw_sched_lines'].append(line)
                ev_name = ms.group(2)
                if ev_name in ('thread_switched_in', 'thread_switched_out'):
                    ts_abs = _ts_to_seconds(ms.group(1))
                    if first_ts is None:
                        first_ts = ts_abs
                    ts_ev = ts_abs - first_ts
                    m_tid = _THREAD_ID_RE.search(line)
                    m_cpu = _CPU_ID_RE.search(line)
                    if m_tid:
                        try:
                            tid_32 = int(m_tid.group(1), 0) & 0xFFFFFFFF
                            cpu_id = int(m_cpu.group(1), 0) if m_cpu else -1
                            events[ev_name].append((ts_ev, tid_32, cpu_id))
                        except (ValueError, OverflowError):
                            pass

        # ── Reconstruct thread names (mirrors LineTokenizer priority) ─────────
        direct_names: dict = {}
        for idx, chunks in _idx_to_name_chunks.items():
            parts = [chunks[i] for i in sorted(chunks.keys())]
            direct = ''.join(parts)
            if direct:
                direct_names[idx] = direct

        _thread_names: dict = {}
        for idx, tid in _idx_to_tid.items():
            if idx in direct_names:
                _thread_names[idx] = direct_names[idx]
            elif tid in _native_tid_to_name:
                _thread_names[idx] = _native_tid_to_name[tid]
            else:
                _thread_names[idx] = f'thread_{idx}'

        # ── Orphan heap-TID fallback (mirrors LineTokenizer) ──────────────────
        # perf_heap_tid_alloc/free carry a raw TID that may have no
        # perf_tid_map entry yet (e.g. heap event arrives before the probe's
        # periodic perf_tid_map emission).  Inject a synthetic perf_tid_map
        # entry using the native scheduler name so Memory Dashboard /
        # System Overview thread-name lookups resolve correctly.
        _tid_to_idx_rev = {tid: idx for idx, tid in _idx_to_tid.items()}
        _next_synth_idx = (max(_idx_to_tid.keys(), default=-1) + 1) if _idx_to_tid else 0
        for _ev_name in ('perf_heap_tid_alloc', 'perf_heap_tid_free'):
            for _ts_ev, _arg0_ev, _arg1_ev in events.get(_ev_name, []):
                _heap_tid = int(_arg0_ev) & 0xFFFFFFFF
                if _heap_tid not in _tid_to_idx_rev and _heap_tid in _native_tid_to_name:
                    _idx_to_tid[_next_synth_idx]   = _heap_tid
                    _thread_names[_next_synth_idx] = _native_tid_to_name[_heap_tid]
                    _tid_to_idx_rev[_heap_tid]      = _next_synth_idx
                    events['perf_tid_map'].append((0.0, _next_synth_idx, _heap_tid))
                    _next_synth_idx += 1

        events['_thread_names']       = _thread_names
        events['_native_tid_to_name'] = _native_tid_to_name
        events['_native_tid_to_prio'] = _native_tid_to_prio

        return events

    def _dispatch_named_event(
        self, events: dict, ts: float, name: str, arg0: int, arg1: int
    ) -> None:
        """Map a named event to the correct events-dict list.

        Covers every named event emitted by the zTracer probe, including
        physical-RAM, ROM, MMU, guard-band, VAS/PAS, page-fault, stack,
        and heap call-stack families that were previously silently dropped.

        perf_guard_band_siz is stored under the canonical key
        perf_guard_band_size so that TraceData.guard_band_events finds it.

        perf_cs_thread uses a 4-tuple (ts, tidx, depth, pc) format; it is
        handled in _parse_lines() before this method is called.
        """
        dispatch = {
            # ── CPU / thread ──────────────────────────────────────────────────
            'perf_cpu_load':        ('perf_cpu_load',        (ts, arg0, arg1)),
            # perf_thread_cpu / perf_migration: probe emits (cpu_id, thread_idx)
            # as (arg0, arg1).  Store as-is (ts, cpu_id, thread_idx) to match
            # line_tokenizer.py and strategies.py / trace.py consumers.
            'perf_thread_cpu':      ('perf_thread_cpu',      (ts, arg0, arg1)),
            'perf_migration':       ('perf_migration',       (ts, arg0, arg1)),
            'perf_thread_prio':     ('perf_thread_prio',     (ts, arg0, arg1)),
            'perf_thread_exec':     ('perf_thread_exec',     (ts, arg0, arg1)),
            'perf_thread_stack':    ('perf_thread_stack',    (ts, arg0, arg1)),
            'perf_thread_util':     ('perf_thread_util',     (ts, arg0, arg1)),
            'perf_cpu_exec':        ('perf_cpu_exec',        (ts, arg0, arg1)),
            'perf_cpu_total':       ('perf_cpu_total',       (ts, arg0, arg1)),
            'perf_cpu_inst':        ('perf_cpu_inst',        (ts, arg0, arg1)),
            'perf_sys_exec':        ('perf_sys_exec',        (ts, arg0, arg1)),
            'perf_sys_util':        ('perf_sys_util',        (ts, arg0, arg1)),
            # ── Stack ─────────────────────────────────────────────────────────
            'perf_stack_alloc':     ('perf_stack_alloc',     (ts, arg0, arg1)),
            # ── Heap (aggregate) ──────────────────────────────────────────────
            'perf_heap_alloc':      ('perf_heap_alloc',      (ts, arg0, arg1)),
            'perf_heap_free':       ('perf_heap_free',       (ts, arg0, arg1)),
            'perf_heap_max':        ('perf_heap_max',        (ts, arg0, arg1)),
            'perf_heap_pool':       ('perf_heap_pool',       (ts, arg0, arg1)),
            # ── Heap (per-thread) — Memory Dashboard per-thread chart ─────────
            'perf_heap_tid_alloc':  ('perf_heap_tid_alloc',  (ts, arg0, arg1)),
            'perf_heap_tid_free':   ('perf_heap_tid_free',   (ts, arg0, arg1)),
            # ── Heap call-stack (Heap Profiler, post-process mode only) ───────
            'perf_heap_alloc_seq':  ('perf_heap_alloc_seq',  (ts, arg0, arg1)),
            'perf_heap_cs':         ('perf_heap_cs',         (ts, arg0, arg1)),
            # ── Slab ──────────────────────────────────────────────────────────
            'perf_slab_used':       ('perf_slab_used',       (ts, arg0, arg1)),
            'perf_slab_free':       ('perf_slab_free',       (ts, arg0, arg1)),
            'perf_slab_max':        ('perf_slab_max',        (ts, arg0, arg1)),
            'perf_slab_info':       ('perf_slab_info',       (ts, arg0, arg1)),
            'perf_slab_blksz':      ('perf_slab_blksz',      (ts, arg0, arg1)),
            # ── Dynamic RAM ───────────────────────────────────────────────────
            'perf_ram_used':        ('perf_ram_used',        (ts, arg0, arg1)),
            'perf_ram_total':       ('perf_ram_total',       (ts, arg0, arg1)),
            # ── Physical RAM — System Overview ────────────────────────────────
            'perf_phys_ram':        ('perf_phys_ram',        (ts, arg0, arg1)),
            # ── ROM / Flash ───────────────────────────────────────────────────
            'perf_rom_phys':        ('perf_rom_phys',        (ts, arg0, arg1)),
            'perf_rom_image':       ('perf_rom_image',       (ts, arg0, arg1)),
            'perf_rom_used':        ('perf_rom_used',        (ts, arg0, arg1)),
            # ── MMU / memory protection ───────────────────────────────────────
            'perf_mmu_status':      ('perf_mmu_status',      (ts, arg0, arg1)),
            # perf_guard_band is the canonical probe event name; the legacy
            # truncated aliases are mapped to the same accessor key so
            # TraceData.guard_band_events finds it regardless of firmware version.
            'perf_guard_band':      ('perf_guard_band',      (ts, arg0, arg1)),
            'perf_guard_band_siz':  ('perf_guard_band_size', (ts, arg0, arg1)),
            'perf_guard_band_size': ('perf_guard_band_size', (ts, arg0, arg1)),
            # ── Virtual / physical address space ──────────────────────────────
            'perf_vas_pas':         ('perf_vas_pas',         (ts, arg0, arg1)),
            # ── Demand paging ─────────────────────────────────────────────────
            'perf_page_faults':     ('perf_page_faults',     (ts, arg0, arg1)),
            'perf_page_evict':      ('perf_page_evict',      (ts, arg0, arg1)),
            'perf_page_frames':     ('perf_page_frames',     (ts, arg0, arg1)),
        }
        entry = dispatch.get(name)
        if entry:
            key, tup = entry
            events[key].append(tup)

    @staticmethod
    def _has_any(events: dict) -> bool:
        return any(
            bool(v) for k, v in events.items()
            if k not in ('_raw_sched_lines', '_thread_names', '_native_tid_to_name')
            and isinstance(v, list)
        )

    @staticmethod
    def _empty_events() -> dict:
        return {
            # ── CPU / thread ──────────────────────────────────────────────────
            'perf_cpu_load':        [],
            'perf_thread_cpu':      [],
            'perf_migration':       [],
            'perf_thread_prio':     [],
            'perf_thread_exec':     [],
            'perf_thread_stack':    [],
            'perf_thread_util':     [],
            'perf_cpu_exec':        [],
            'perf_cpu_total':       [],
            'perf_cpu_inst':        [],
            'perf_sys_exec':        [],
            'perf_sys_util':        [],
            # ── Stack ─────────────────────────────────────────────────────────
            'perf_stack_alloc':     [],
            # ── Heap (aggregate) ──────────────────────────────────────────────
            'perf_heap_alloc':      [],
            'perf_heap_free':       [],
            'perf_heap_max':        [],
            'perf_heap_pool':       [],
            # ── Heap (per-thread) ─────────────────────────────────────────────
            'perf_heap_tid_alloc':  [],
            'perf_heap_tid_free':   [],
            # ── Heap call-stack ───────────────────────────────────────────────
            'perf_heap_alloc_seq':  [],
            'perf_heap_cs':         [],
            'perf_cs_thread':       [],
            # ── Slab ──────────────────────────────────────────────────────────
            'perf_slab_used':       [],
            'perf_slab_free':       [],
            'perf_slab_max':        [],
            'perf_slab_info':       [],
            'perf_slab_blksz':      [],
            # ── Dynamic RAM ───────────────────────────────────────────────────
            'perf_ram_used':        [],
            'perf_ram_total':       [],
            # ── Physical RAM ──────────────────────────────────────────────────
            'perf_phys_ram':        [],
            # ── ROM / Flash ───────────────────────────────────────────────────
            'perf_rom_phys':        [],
            'perf_rom_image':       [],
            'perf_rom_used':        [],
            # ── MMU / memory protection ───────────────────────────────────────
            'perf_mmu_status':      [],
            'perf_guard_band':      [],
            'perf_guard_band_size': [],   # legacy alias key
            # ── Virtual / physical address space ──────────────────────────────
            'perf_vas_pas':         [],
            # ── Demand paging ─────────────────────────────────────────────────
            'perf_page_faults':     [],
            'perf_page_evict':      [],
            'perf_page_frames':     [],
            # ── TID map ───────────────────────────────────────────────────────
            'perf_tid_map':         [],
            # ── Native scheduling events (structured, for CPU-lane segments) ──
            'thread_switched_in':   [],
            'thread_switched_out':  [],
            'thread_sched_ready':   [],
            # ── Thread name mappings (dict-valued, always latest snapshot) ────
            '_thread_names':        {},
            '_native_tid_to_name':  {},
            # ── Raw scheduling lines for ThreadStateMachine ───────────────────
            '_raw_sched_lines':     [],
        }
