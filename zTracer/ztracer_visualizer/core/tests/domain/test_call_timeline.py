# SPDX-License-Identifier: Apache-2.0

"""
Tests for core/domain/analytics/call_timeline.py

Covers:
  1. Normal nested call tree (A→B→C→D)
  2. Unclosed frame at trace end (thread still running)
  3. Thread blocked inside a function (exit_ts=None at blocking point)
  4. Exit with no matching enter (trace started mid-call)
  5. Mismatched exit (dropped enter event)
  6. Multiple threads — events are correctly filtered by tid
  7. frames_in_range() — overlap logic
  8. find_open_frame_at() — "blocked inside" query
  9. ancestor_chain() — path from root to frame
 10. format_call_tree() — indented text rendering
 11. Empty input
 12. Single function (no nesting)
"""

import sys
import os
import unittest

# Add project root to path for imports (matches convention in test_parsers.py)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

from core.domain.analytics.call_timeline import (
    FunctionFrame,
    build_call_timeline,
    frames_in_range,
    find_open_frame_at,
    ancestor_chain,
    format_call_tree,
)

# ── Helpers ────────────────────────────────────────────────────────────────────

TID = 0xDEAD_BEEF   # arbitrary raw TID used in all single-thread tests

def _enter(ts: float, addr: int, tid: int = TID):
    return (ts, addr, tid)

def _exit(ts: float, addr: int, tid: int = TID):
    return (ts, addr, tid)

# Canonical A→B→C→D addresses (matching dummy_mem_test analogy)
A, B, C, D = 0x1000, 0x2000, 0x3000, 0x4000


# ── Test cases ─────────────────────────────────────────────────────────────────

class TestBuildCallTimeline(unittest.TestCase):

    # ── 1. Normal nested call tree ─────────────────────────────────────────────

    def test_normal_abcd_nesting(self):
        """A calls B calls C calls D — all return cleanly."""
        fn_enter = [
            _enter(0.0, A),
            _enter(0.1, B),
            _enter(0.2, C),
            _enter(0.3, D),
        ]
        fn_exit = [
            _exit(0.35, D),
            _exit(0.4,  C),
            _exit(0.45, B),
            _exit(0.5,  A),
        ]
        roots = build_call_timeline(fn_enter, fn_exit, TID)

        self.assertEqual(len(roots), 1)
        a = roots[0]
        self.assertEqual(a.addr, A)
        self.assertAlmostEqual(a.enter_ts, 0.0)
        self.assertAlmostEqual(a.exit_ts,  0.5)
        self.assertEqual(len(a.children), 1)

        b = a.children[0]
        self.assertEqual(b.addr, B)
        self.assertAlmostEqual(b.exit_ts, 0.45)
        self.assertEqual(len(b.children), 1)

        c = b.children[0]
        self.assertEqual(c.addr, C)
        self.assertAlmostEqual(c.exit_ts, 0.4)
        self.assertEqual(len(c.children), 1)

        d = c.children[0]
        self.assertEqual(d.addr, D)
        self.assertAlmostEqual(d.enter_ts, 0.3)
        self.assertAlmostEqual(d.exit_ts,  0.35)
        self.assertEqual(len(d.children), 0)

    def test_depth_values(self):
        """Depth is assigned correctly: A=0, B=1, C=2, D=3."""
        # Entries: A@0.0, B@0.1, C@0.2, D@0.3
        # Exits (reverse order, after all entries): D@0.35, C@0.40, B@0.45, A@0.50
        fn_enter = [_enter(i * 0.1, addr) for i, addr in enumerate([A, B, C, D])]
        fn_exit  = [_exit(0.3 + (i + 1) * 0.05, addr) for i, addr in enumerate([D, C, B, A])]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        flat = [roots[0],
                roots[0].children[0],
                roots[0].children[0].children[0],
                roots[0].children[0].children[0].children[0]]
        for expected_depth, frame in enumerate(flat):
            self.assertEqual(frame.depth, expected_depth)

    def test_parent_links(self):
        """Parent links are set correctly for all frames."""
        # Entries: A@0.0, B@0.1, C@0.2
        # Exits (reverse order, after all entries): C@0.25, B@0.30, A@0.35
        fn_enter = [_enter(i * 0.1, addr) for i, addr in enumerate([A, B, C])]
        fn_exit  = [_exit(0.2 + (i + 1) * 0.05, addr) for i, addr in enumerate([C, B, A])]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        a = roots[0]
        b = a.children[0]
        c = b.children[0]
        self.assertIsNone(a.parent)
        self.assertIs(b.parent, a)
        self.assertIs(c.parent, b)

    def test_multiple_root_calls(self):
        """A called twice at the top level — two root frames."""
        fn_enter = [_enter(0.0, A), _enter(0.2, A)]
        fn_exit  = [_exit(0.1, A), _exit(0.3, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        self.assertEqual(len(roots), 2)
        self.assertAlmostEqual(roots[0].enter_ts, 0.0)
        self.assertAlmostEqual(roots[1].enter_ts, 0.2)

    # ── 2. Unclosed frame at trace end ─────────────────────────────────────────

    def test_unclosed_frame_at_trace_end(self):
        """A enters but never exits — exit_ts is None."""
        fn_enter = [_enter(0.0, A)]
        fn_exit  = []
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        self.assertEqual(len(roots), 1)
        self.assertIsNone(roots[0].exit_ts)
        self.assertTrue(roots[0].is_open)

    def test_partial_close_at_trace_end(self):
        """A→B→C: only D exits, A and B remain open."""
        fn_enter = [_enter(0.0, A), _enter(0.1, B), _enter(0.2, C)]
        fn_exit  = [_exit(0.3, C)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        a = roots[0]
        b = a.children[0]
        c = b.children[0]
        self.assertIsNone(a.exit_ts)
        self.assertIsNone(b.exit_ts)
        self.assertAlmostEqual(c.exit_ts, 0.3)

    # ── 3. Thread blocked inside a function ────────────────────────────────────

    def test_blocked_inside_c(self):
        """A→B→C: C never exits (thread blocked inside C).
        find_open_frame_at(ts=0.25) should return C."""
        fn_enter = [_enter(0.0, A), _enter(0.1, B), _enter(0.2, C)]
        fn_exit  = []
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        blocked = find_open_frame_at(roots, ts=0.25)
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked.addr, C)

    # ── 4. Exit with no matching enter ─────────────────────────────────────────

    def test_exit_no_enter_discarded(self):
        """Spurious exit event (trace started mid-call) is discarded."""
        fn_enter = [_enter(0.1, A)]
        fn_exit  = [_exit(0.05, B),   # spurious — no matching enter
                    _exit(0.2,  A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        self.assertEqual(len(roots), 1)
        self.assertAlmostEqual(roots[0].exit_ts, 0.2)

    # ── 5. Mismatched exit (dropped enter event) ───────────────────────────────

    def test_mismatched_exit_unwinds_stack(self):
        """A→B→C: B's enter was dropped.  C's exit fires, then A's exit.
        Stack should unwind gracefully."""
        fn_enter = [_enter(0.0, A),
                    # B's enter is missing (dropped event)
                    _enter(0.2, C)]
        fn_exit  = [_exit(0.3, C),
                    _exit(0.4, B),   # mismatched — B was never pushed
                    _exit(0.5, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        # Should not raise; A should be closed
        self.assertEqual(len(roots), 1)
        self.assertIsNotNone(roots[0].exit_ts)

    # ── 6. Multiple threads ────────────────────────────────────────────────────

    def test_tid_filtering(self):
        """Events from a different TID are ignored."""
        OTHER_TID = 0xCAFE_BABE
        fn_enter = [_enter(0.0, A, TID),
                    _enter(0.1, B, OTHER_TID)]
        fn_exit  = [_exit(0.2, A, TID),
                    _exit(0.3, B, OTHER_TID)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0].addr, A)

    def test_empty_for_unknown_tid(self):
        """No events for the requested TID → empty list."""
        fn_enter = [_enter(0.0, A, 0x1111)]
        fn_exit  = [_exit(0.1,  A, 0x1111)]
        roots = build_call_timeline(fn_enter, fn_exit, 0x9999)
        self.assertEqual(roots, [])

    # ── 7. frames_in_range() ──────────────────────────────────────────────────

    def test_frames_in_range_overlap(self):
        """frames_in_range returns only frames overlapping [t_start, t_end]."""
        fn_enter = [_enter(0.0, A), _enter(0.1, B), _enter(0.3, C)]
        fn_exit  = [_exit(0.2, B), _exit(0.4, C), _exit(0.5, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)

        # Window [0.15, 0.25]: A (0.0–0.5) overlaps, B (0.1–0.2) overlaps,
        # C (0.3–0.4) does NOT overlap (enters after window end)
        result = frames_in_range(roots, 0.15, 0.25)
        addrs = {f.addr for f in result}
        self.assertIn(A, addrs)
        self.assertIn(B, addrs)
        self.assertNotIn(C, addrs)

    def test_frames_in_range_open_frame_included(self):
        """An open frame (exit_ts=None) is included if it entered before t_end."""
        fn_enter = [_enter(0.0, A)]
        fn_exit  = []
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        result = frames_in_range(roots, 0.5, 1.0)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].addr, A)

    def test_frames_in_range_empty_window(self):
        """Window entirely before all frames → empty result."""
        fn_enter = [_enter(1.0, A)]
        fn_exit  = [_exit(2.0, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        result = frames_in_range(roots, 0.0, 0.5)
        self.assertEqual(result, [])

    # ── 8. find_open_frame_at() ───────────────────────────────────────────────

    def test_find_open_frame_returns_deepest(self):
        """A→B→C all open: find_open_frame_at returns C (deepest)."""
        fn_enter = [_enter(0.0, A), _enter(0.1, B), _enter(0.2, C)]
        fn_exit  = []
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        frame = find_open_frame_at(roots, ts=0.5)
        self.assertIsNotNone(frame)
        self.assertEqual(frame.addr, C)

    def test_find_open_frame_before_entry(self):
        """Query before any frame entered → None."""
        fn_enter = [_enter(1.0, A)]
        fn_exit  = []
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        frame = find_open_frame_at(roots, ts=0.5)
        self.assertIsNone(frame)

    def test_find_open_frame_after_exit(self):
        """Query after all frames exited → None."""
        fn_enter = [_enter(0.0, A)]
        fn_exit  = [_exit(0.5, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        frame = find_open_frame_at(roots, ts=1.0)
        self.assertIsNone(frame)

    # ── 9. ancestor_chain() ───────────────────────────────────────────────────

    def test_ancestor_chain_full_path(self):
        """ancestor_chain returns [A_name, B_name, C_name] for C."""
        fn_enter = [_enter(0.0, A), _enter(0.1, B), _enter(0.2, C)]
        fn_exit  = []
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        c_frame = roots[0].children[0].children[0]
        chain = ancestor_chain(c_frame)
        self.assertEqual(len(chain), 3)
        self.assertEqual(chain[0], f'0x{A:08x}')
        self.assertEqual(chain[1], f'0x{B:08x}')
        self.assertEqual(chain[2], f'0x{C:08x}')

    def test_ancestor_chain_root_only(self):
        """ancestor_chain for a root frame returns a single-element list."""
        fn_enter = [_enter(0.0, A)]
        fn_exit  = [_exit(0.1, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        chain = ancestor_chain(roots[0])
        self.assertEqual(chain, [f'0x{A:08x}'])

    # ── 10. format_call_tree() ────────────────────────────────────────────────

    def test_format_call_tree_indentation(self):
        """Root frame has no indent; child has '└ ' prefix."""
        fn_enter = [_enter(0.0, A), _enter(0.1, B)]
        fn_exit  = [_exit(0.2, B), _exit(0.3, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        all_frames = frames_in_range(roots, 0.0, 1.0)
        lines = format_call_tree(all_frames)
        self.assertEqual(len(lines), 2)
        self.assertFalse(lines[0].startswith(' '))   # root: no indent
        self.assertIn('└', lines[1])                  # child: has connector

    def test_format_call_tree_open_shows_open(self):
        """Open frame shows '(open)' instead of a duration."""
        fn_enter = [_enter(0.0, A)]
        fn_exit  = []
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        lines = format_call_tree(roots)
        self.assertEqual(len(lines), 1)
        self.assertIn('(open)', lines[0])

    def test_format_call_tree_max_lines(self):
        """max_lines is respected; overflow line is appended."""
        fn_enter = [_enter(i * 0.1, 0x1000 + i) for i in range(20)]
        fn_exit  = [_exit((i + 0.5) * 0.1, 0x1000 + i) for i in range(20)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        all_frames = frames_in_range(roots, 0.0, 10.0)
        lines = format_call_tree(all_frames, max_lines=5)
        self.assertEqual(len(lines), 6)   # 5 frames + 1 overflow line
        self.assertIn('more frames', lines[-1])

    # ── 11. Empty input ───────────────────────────────────────────────────────

    def test_empty_input(self):
        """No events → empty roots list."""
        roots = build_call_timeline([], [], TID)
        self.assertEqual(roots, [])

    def test_empty_frames_in_range(self):
        roots = build_call_timeline([], [], TID)
        self.assertEqual(frames_in_range(roots, 0.0, 1.0), [])

    def test_empty_find_open_frame(self):
        roots = build_call_timeline([], [], TID)
        self.assertIsNone(find_open_frame_at(roots, 0.5))

    # ── 12. Single function ───────────────────────────────────────────────────

    def test_single_function_no_nesting(self):
        """A single function with no children."""
        fn_enter = [_enter(0.0, A)]
        fn_exit  = [_exit(0.1, A)]
        roots = build_call_timeline(fn_enter, fn_exit, TID)
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0].addr, A)
        self.assertAlmostEqual(roots[0].duration, 0.1)
        self.assertEqual(roots[0].children, [])
        self.assertFalse(roots[0].is_open)


if __name__ == '__main__':
    unittest.main()