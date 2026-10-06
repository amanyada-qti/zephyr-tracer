# SPDX-License-Identifier: Apache-2.0

"""
@file call_timeline.py
@brief Per-thread call timeline reconstruction from perf_fn_enter/exit events.

Implements the host-side stack machine that converts the flat stream of
perf_fn_enter / perf_fn_exit CTF events (emitted by ztracer_fn_trace.c via
GCC -finstrument-functions) into a nested tree of FunctionFrame objects with
exact entry/exit timestamps.

Design mirrors Linux ftrace's function_graph tracer — same concept, done
offline rather than at interrupt time.

── Data model ────────────────────────────────────────────────────────────────

  FunctionFrame
    addr      : int           — function address (from this_fn)
    name      : str           — resolved symbol (or '0x{addr:08x}')
    enter_ts  : float         — timestamp of entry (seconds, trace-relative)
    exit_ts   : float | None  — timestamp of exit; None = still open
    depth     : int           — nesting depth (0 = root)
    children  : list          — nested calls made from this function

  exit_ts = None has two meanings:
    1. The trace ended while the function was still executing.
    2. The thread blocked inside this function (PENDING/SLEEPING state).
       The "blocked inside" tooltip uses this to show the call path.

── Public API ─────────────────────────────────────────────────────────────────

  build_call_timeline(fn_enter, fn_exit, tid, resolver=None)
      → List[FunctionFrame]   (root frames for this thread)

  frames_in_range(roots, t_start, t_end)
      → List[FunctionFrame]   (frames that overlap [t_start, t_end])

  find_open_frame_at(roots, ts)
      → FunctionFrame | None  (deepest open frame at timestamp ts)

  ancestor_chain(frame)
      → List[str]             (name path from root to frame, inclusive)

  format_call_tree(frames, max_lines=12)
      → List[str]             (indented text lines for tooltip display)
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# ── Data model ─────────────────────────────────────────────────────────────────

@dataclass
class FunctionFrame:
    """One function invocation captured by -finstrument-functions.

    Attributes:
        addr      Function address (lower 32 bits of this_fn).
        name      Resolved symbol name, or '0x{addr:08x}' if unresolved.
        enter_ts  Timestamp of function entry (seconds, trace-relative).
        exit_ts   Timestamp of function exit, or None if still open.
        depth     Nesting depth (0 = root / thread entry point).
        parent    Parent frame, or None for root frames.
        children  Nested calls made from this function, in call order.
    """
    addr:     int
    name:     str
    enter_ts: float
    exit_ts:  Optional[float]
    depth:    int
    parent:   Optional['FunctionFrame'] = field(default=None, repr=False)
    children: List['FunctionFrame']     = field(default_factory=list)

    @property
    def duration(self) -> Optional[float]:
        """Wall-clock duration in seconds, or None if still open."""
        return (self.exit_ts - self.enter_ts) if self.exit_ts is not None else None

    @property
    def is_open(self) -> bool:
        """True if the function has no exit event (blocked or trace ended)."""
        return self.exit_ts is None


# ── Stack machine ──────────────────────────────────────────────────────────────

def build_call_timeline(
    fn_enter: List[Tuple[float, int, int]],   # [(ts, addr, tid_lo32), ...]
    fn_exit:  List[Tuple[float, int, int]],   # [(ts, addr, tid_lo32), ...]
    tid:      int,
    resolver: Optional[Any] = None,
) -> List[FunctionFrame]:
    """Build a per-thread call timeline from enter/exit events.

    Merges enter and exit events for the given tid in timestamp order,
    pushes frames on enter, pops on matching exit, and nests children
    automatically.

    Args:
        fn_enter  List of (ts, addr, tid_lo32) from 'perf_fn_enter' events.
        fn_exit   List of (ts, addr, tid_lo32) from 'perf_fn_exit' events.
        tid       Raw TID (lo32) to filter for.
        resolver  Optional symbol resolver with .resolve(addr) → str.
                  If None or not configured, addresses are shown as hex.

    Returns:
        List of root FunctionFrame objects.  Each frame may have children
        (nested calls).  Frames with exit_ts=None were still open when the
        trace ended or when the thread blocked.

    Edge cases handled:
        - Exit with no matching enter: discarded (trace started mid-call).
        - Enter with no matching exit: frame left open (exit_ts=None).
        - Mismatched exit (dropped event): stack unwound to nearest match.
    """
    tid_key = int(tid) & 0xFFFFFFFF

    # Filter and tag events for this thread
    merged: List[Tuple[float, str, int]] = []   # (ts, 'enter'/'exit', addr)
    for ts, addr, t in fn_enter:
        if (int(t) & 0xFFFFFFFF) == tid_key:
            merged.append((float(ts), 'enter', int(addr) & 0xFFFFFFFF))
    for ts, addr, t in fn_exit:
        if (int(t) & 0xFFFFFFFF) == tid_key:
            merged.append((float(ts), 'exit', int(addr) & 0xFFFFFFFF))

    if not merged:
        return []

    merged.sort(key=lambda e: e[0])

    def _resolve(addr: int) -> str:
        if resolver is not None and getattr(resolver, 'is_configured', False):
            raw = resolver.resolve(addr)
            # Strip source location '  (file:line)' for brevity
            return raw.split('  ')[0].strip() if '  ' in raw else raw
        return f'0x{addr:08x}'

    roots:  List[FunctionFrame] = []
    stack:  List[FunctionFrame] = []   # current call stack

    for ts, kind, addr in merged:
        if kind == 'enter':
            depth  = len(stack)
            parent = stack[-1] if stack else None
            frame  = FunctionFrame(
                addr     = addr,
                name     = _resolve(addr),
                enter_ts = ts,
                exit_ts  = None,
                depth    = depth,
                parent   = parent,
            )
            if parent is not None:
                parent.children.append(frame)
            else:
                roots.append(frame)
            stack.append(frame)

        else:  # 'exit'
            if not stack:
                # Exit with no matching enter — trace started mid-call, discard
                continue

            if stack[-1].addr == addr:
                # Normal case: exit matches the top of the stack
                stack[-1].exit_ts = ts
                stack.pop()
            else:
                # Mismatched exit — search the stack for the matching frame
                # (handles a single dropped enter event)
                for i in range(len(stack) - 1, -1, -1):
                    if stack[i].addr == addr:
                        # Close all frames above the match (they lost their exit)
                        for j in range(len(stack) - 1, i - 1, -1):
                            stack[j].exit_ts = ts   # approximate close time
                        del stack[i:]
                        break
                # If no match found, discard the exit event

    return roots


# ── Query helpers ──────────────────────────────────────────────────────────────

def _flatten(roots: List[FunctionFrame]) -> List[FunctionFrame]:
    """Depth-first flattening of a frame tree into a list."""
    result: List[FunctionFrame] = []
    stack = list(reversed(roots))
    while stack:
        f = stack.pop()
        result.append(f)
        stack.extend(reversed(f.children))
    return result


def frames_in_range(
    roots:   List[FunctionFrame],
    t_start: float,
    t_end:   float,
) -> List[FunctionFrame]:
    """Return all frames that overlap with the time range [t_start, t_end].

    A frame overlaps if it entered before t_end AND either:
      - it exited after t_start, or
      - it is still open (exit_ts is None).

    Returns frames in depth-first order (same as the call tree).
    """
    result: List[FunctionFrame] = []
    for f in _flatten(roots):
        if f.enter_ts > t_end:
            continue
        if f.exit_ts is not None and f.exit_ts < t_start:
            continue
        result.append(f)
    return result


def find_open_frame_at(
    roots: List[FunctionFrame],
    ts:    float,
) -> Optional[FunctionFrame]:
    """Return the deepest open frame at timestamp ts.

    An open frame at ts is one that:
      - entered at or before ts, AND
      - has no exit event (exit_ts is None) OR exited after ts.

    Used to populate the "Blocked inside: A → B → C" line in the
    PENDING segment tooltip.

    Returns the deepest (highest depth) such frame, or None.
    """
    best: Optional[FunctionFrame] = None
    for f in _flatten(roots):
        if f.enter_ts > ts:
            continue
        if f.exit_ts is not None and f.exit_ts <= ts:
            continue
        # Frame was entered before ts and has not exited yet at ts
        if best is None or f.depth > best.depth:
            best = f
    return best


def ancestor_chain(
    frame:    FunctionFrame,
    resolver: Optional[Any] = None,
) -> List[str]:
    """Return the name path from the root to this frame, inclusive.

    Example: ['mem_test_fn', 'mt_func_a', 'mt_func_b', 'mt_func_c']
    Used to render "Blocked inside: mem_test_fn → mt_func_a → ... → mt_func_c".

    Args:
        frame     The deepest frame in the blocked call chain.
        resolver  Optional ELF symbol resolver.  When provided, any frame
                  whose stored name is a raw hex address is resolved lazily
                  at display time (same lazy-resolution strategy as
                  format_call_tree).
    """
    def _lazy_name(f: FunctionFrame) -> str:
        name = f.name
        if (name.startswith('0x')
                and resolver is not None
                and getattr(resolver, 'is_configured', False)):
            try:
                raw = resolver.resolve(f.addr)
                resolved = raw.split('  ')[0].strip() if '  ' in raw else raw
                if resolved and not resolved.startswith('0x'):
                    return resolved
            except Exception:
                pass
        return name

    chain: List[str] = []
    cur: Optional[FunctionFrame] = frame
    while cur is not None:
        chain.append(_lazy_name(cur))
        cur = cur.parent
    chain.reverse()
    return chain


def format_call_tree(
    frames:    List[FunctionFrame],
    max_lines: int = 12,
    resolver:  Optional[Any] = None,
) -> List[str]:
    """Format a list of frames as indented text lines for tooltip display.

    Each line shows:
        <indent><connector><name>  <duration>

    Where:
        indent    = '  ' * depth (relative to the minimum depth in the list)
        connector = '└ ' for non-root frames, '' for roots
        duration  = formatted wall-clock span, or '(open)' if still running

    Args:
        frames     Frames to render, typically from frames_in_range().
        max_lines  Maximum number of lines to emit (avoids huge tooltips).
        resolver   Optional ELF symbol resolver.  When provided, any frame
                   whose stored name is still a raw hex address (starts with
                   '0x') is resolved lazily at display time.  This handles
                   the case where the ELF was loaded after the trace, or
                   where build_call_timeline() was called before the resolver
                   was configured.

    Returns:
        List of formatted strings, one per frame.
    """
    if not frames:
        return []

    from core.presentation.themes.dark_theme import fmt_time   # local import avoids circular dep

    # ── Lazy resolver helper ──────────────────────────────────────────────────
    # Resolves a frame's display name at render time.
    # If the stored name is already a symbol (not a hex address), it is used
    # as-is.  If it looks like a raw hex address AND a configured resolver is
    # available, we attempt resolution now.  This makes the tooltip correct
    # regardless of whether the ELF was loaded before or after the trace.
    def _display_name(frame: FunctionFrame) -> str:
        name = frame.name
        if (name.startswith('0x')
                and resolver is not None
                and getattr(resolver, 'is_configured', False)):
            try:
                raw = resolver.resolve(frame.addr)
                # Strip source location '  (file:line)' for tooltip brevity
                resolved = raw.split('  ')[0].strip() if '  ' in raw else raw
                if resolved and not resolved.startswith('0x'):
                    return resolved
            except Exception:
                pass
        return name

    min_depth = min(f.depth for f in frames)
    lines: List[str] = []

    for f in frames:
        if len(lines) >= max_lines:
            lines.append(f'  … ({len(frames) - max_lines} more frames)')
            break
        rel_depth = f.depth - min_depth
        indent    = '  ' * rel_depth
        connector = '└ ' if rel_depth > 0 else ''
        if f.exit_ts is not None:
            dur_str = fmt_time(f.exit_ts - f.enter_ts)
        else:
            dur_str = '(open)'
        lines.append(f'{indent}{connector}{_display_name(f)}  {dur_str}')

    return lines
