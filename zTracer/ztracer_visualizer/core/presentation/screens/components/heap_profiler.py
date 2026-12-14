# SPDX-License-Identifier: Apache-2.0

"""
@file heap_profiler.py
@brief Heap Profiler Window — faithful port of the legacy heap_profiler_widget.py.

Reproduces 100% visual and functional parity with the legacy ztracer_visualizer
Heap Profiler, with the following performance improvements over the original:

  Async symbol resolution:
    SymbolResolverWorker runs on a background QThread so the main Qt event
    loop is never blocked.  A progress label shows "Resolving symbols…" while
    the worker runs.  The legacy blocks the UI for every addr2line call.

  Pre-resolved symbols in AllocRecord:
    AllocRecord.resolved_frames stores resolved strings so _AllocTableModel
    never calls the resolver during table rendering / scrolling.

Tabs:
  Tab 1 — Heap Allocations     : allocation table, call stack panel, leak report
  Tab 2 — Allocation Flamegraph: call-path tree weighted by bytes + table
  Tab 3 — Call-Chain Ledger    : per-thread owner/releaser memory ledger tree
  Tab 4 — CPU Flame Graph      : hot functions + CPU flame graph
"""

from __future__ import annotations

import subprocess
import os
from typing import Optional, List, Dict
from collections import defaultdict

from core.infrastructure.subprocess_env import subprocess_env

from PySide6.QtCore    import Qt, QAbstractTableModel, QAbstractItemModel, QModelIndex, QSortFilterProxyModel, Signal
from PySide6.QtGui     import QColor, QFont, QBrush, QPainter, QPen, QFontMetrics
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSplitter,
    QTableView, QTreeView, QHeaderView, QTextEdit, QLineEdit, QPushButton,
    QFileDialog, QSizePolicy, QFrame, QComboBox, QCheckBox,
    QTabWidget, QToolTip,
)

from core.domain.models.trace import TraceData
from core.domain.analytics.call_chain_ledger import build_ledger_from_trace, LedgerNode
from core.infrastructure.workers.symbol_resolver_worker import SymbolResolverWorker
from core.presentation.themes.dark_theme import (
    BG_DARK, BG_PANEL, BG_HEADER, SEP_COLOR, TEXT_COLOR, DIM_COLOR,
    GOLD, GREEN_OK, RED_ERR, thread_color, fmt_time,
)

_INFO_TEXT = '#e6edf3'
_STAT_TEXT = '#ffffff'


def _fmt_bytes(b: int) -> str:
    if b >= 1024 * 1024: return f'{b / 1024 / 1024:.1f}M'
    if b >= 1024:        return f'{b / 1024:.1f}K'
    return f'{b}B'


def _sep() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet(f'color: {SEP_COLOR};')
    line.setFixedHeight(1)
    return line


# ── ELF symbol resolver ───────────────────────────────────────────────────────

class _ElfResolver:
    """Resolves PC addresses to function names using addr2line.

    Uses addr2line -i (inline expansion) to handle inlined functions.
    Without -i, addr2line reports the innermost inlined function name
    (e.g. k_current_get) instead of the real outer function (z_thread_entry).
    With -i, we get all inlined frames and use the OUTERMOST one as the
    primary name, which is the actual function in the binary.

    Validation:
      - Checks ELF magic bytes (\x7fELF) before accepting a path.
      - Distinguishes FileNotFoundError (addr2line missing), CalledProcessError
        (not an ELF / wrong arch), and TimeoutExpired (huge ELF).
      - Exposes last_error for the UI to surface to the user.
      - Tracks resolved_count / total_count for a resolution-rate summary.
    """

    _ELF_MAGIC = b'\x7fELF'

    def __init__(self, elf_path: str = ''):
        self._elf   = elf_path
        self._cache: Dict[int, str] = {}
        self.last_error: str = ''          # last validation/resolution error
        self.resolved_count: int = 0       # PCs resolved to a real symbol
        self.total_count: int = 0          # total PCs attempted
        # While True, resolve() never spawns addr2line itself — it returns
        # a raw hex placeholder for any cache miss instead of blocking the
        # UI thread.  Views that called resolve() while deferred is active
        # are always rebuilt again once the background SymbolResolverWorker
        # populates the cache (see _on_symbols_resolved), so no symbol is
        # permanently lost — it just resolves one frame later, on the next
        # repaint, instead of synchronously here.
        self.deferred: bool = False

    def set_elf(self, path: str) -> None:
        self._elf         = path
        self._cache       = {}
        self.last_error   = ''
        self.resolved_count = 0
        self.total_count    = 0

    @property
    def elf_path(self) -> str:
        return self._elf

    def validate(self) -> str:
        """Return '' if the ELF looks valid, or a human-readable error string.

        Checks performed (in order):
          1. Path is non-empty and the file exists.
          2. File starts with the ELF magic bytes (\x7fELF).
          3. addr2line is on PATH (probe with --version).
        """
        if not self._elf:
            return 'No ELF path set.'
        if not os.path.isfile(self._elf):
            return f'File not found: {self._elf}'
        try:
            with open(self._elf, 'rb') as f:
                magic = f.read(4)
            if magic != self._ELF_MAGIC:
                return (f'Not an ELF file (magic bytes: {magic.hex()}).  '
                        f'Expected 7f454c46.')
        except OSError as e:
            return f'Cannot read file: {e}'
        try:
            subprocess.check_output(
                ['addr2line', '--version'],
                stderr=subprocess.STDOUT, timeout=3,
                encoding='utf-8', errors='replace',
                env=subprocess_env())
        except FileNotFoundError:
            return ('addr2line not found on PATH.  '
                    'Install binutils: sudo apt install binutils')
        except subprocess.TimeoutExpired:
            return 'addr2line --version timed out.'
        except subprocess.CalledProcessError:
            pass   # addr2line --version exits non-zero on some versions — that's fine
        return ''

    def populate_cache(self, batch_result: Dict[int, str]) -> None:
        """Merge a batch-resolved cache into the local cache."""
        self._cache.update(batch_result)

    def resolve(self, pc: int) -> str:
        if pc == 0:
            return '—'
        if pc in self._cache:
            return self._cache[pc]
        if not self._elf or not os.path.isfile(self._elf):
            result = f'0x{pc:08x}'
            self._cache[pc] = result
            return result
        if self.deferred:
            # Do NOT spawn addr2line on the caller's thread (typically the
            # UI thread) while the background SymbolResolverWorker is still
            # running — each call costs ~1s (DWARF re-parse) and would
            # freeze the UI.  Return a placeholder; do not cache it, so a
            # later non-deferred call for the same PC still resolves it.
            return f'0x{pc:08x}'
        self.total_count += 1
        try:
            out = subprocess.check_output(
                ['addr2line', '-e', self._elf, '-f', '-C', '-i', f'0x{pc:08x}'],
                stderr=subprocess.PIPE, timeout=5,
                encoding='utf-8', errors='replace',
                env=subprocess_env(),
            )
            lines = out.strip().splitlines()
            pairs = []
            for i in range(0, len(lines) - 1, 2):
                fn  = lines[i].strip()
                loc = lines[i + 1].strip() if i + 1 < len(lines) else ''
                if loc in ('??:0', '??:?', ''):
                    loc = ''
                if fn not in ('??', ''):
                    pairs.append((fn, loc))
            if not pairs:
                result = f'0x{pc:08x}'
            else:
                outer_func, outer_loc = pairs[-1]
                if outer_func in ('??', ''):
                    outer_func = f'0x{pc:08x}'
                if len(pairs) > 1:
                    inner_func = pairs[0][0]
                    if outer_loc:
                        result = f'{outer_func}  ({outer_loc})  [via {inner_func}]'
                    else:
                        result = f'{outer_func}  [via {inner_func}]'
                else:
                    result = f'{outer_func}  ({outer_loc})' if outer_loc else outer_func
                self.resolved_count += 1
        except FileNotFoundError:
            self.last_error = ('addr2line not found on PATH.  '
                               'Install binutils: sudo apt install binutils')
            result = f'0x{pc:08x}'
        except subprocess.TimeoutExpired:
            self.last_error = (f'addr2line timed out resolving 0x{pc:08x}.  '
                               f'ELF may be very large or on a slow filesystem.')
            result = f'0x{pc:08x}'
        except subprocess.CalledProcessError as e:
            stderr_msg = (e.stderr or '').strip()
            self.last_error = (f'addr2line error for 0x{pc:08x}: {stderr_msg}'
                               if stderr_msg else
                               f'addr2line returned exit code {e.returncode} '
                               f'for 0x{pc:08x}.  Wrong ELF architecture?')
            result = f'0x{pc:08x}'
        except Exception as e:
            self.last_error = f'Unexpected error resolving 0x{pc:08x}: {e}'
            result = f'0x{pc:08x}'
        self._cache[pc] = result
        return result

    def resolve_batch(self, pcs: List[int]) -> List[str]:
        return [self.resolve(pc) for pc in pcs]

    def resolution_summary(self) -> str:
        """Return a human-readable resolution rate string for the UI."""
        if self.total_count == 0:
            return ''
        pct = self.resolved_count * 100 // self.total_count
        summary = f'{self.resolved_count}/{self.total_count} PCs resolved ({pct}%)'
        if self.last_error:
            summary += f'  ⚠ {self.last_error}'
        return summary


# ── Allocation record ─────────────────────────────────────────────────────────

class AllocRecord:
    """Allocation record.

    resolved_frames stores pre-resolved symbol strings (populated after async
    batch resolution) so _AllocTableModel never calls the resolver during
    table rendering / scrolling.
    """
    __slots__ = ('seq', 'ts', 'tid', 'tid_name', 'thread_idx', 'size', 'frames',
                 'leaked', 'resolved_frames')

    def __init__(self, seq: int, ts: float, tid: int, tid_name: str,
                 size: int, frames: List[int], leaked: bool = False,
                 thread_idx: int = 0):
        self.seq             = seq
        self.ts              = ts
        self.tid             = tid
        self.tid_name        = tid_name
        # Stable sequential thread index (from TraceData._build_tid_to_idx()),
        # used for coloring so this view's colors match the CPU Core Lanes,
        # Thread Legend, and Memory Dashboard (all of which color by
        # thread_idx, not by the raw TID).  Defaults to 0 when the tid has
        # no known mapping (e.g. pre-probe-start allocations).
        self.thread_idx       = thread_idx
        self.size            = size
        self.frames          = frames
        self.leaked          = leaked
        self.resolved_frames: List[str] = []


# ── Allocation table model ────────────────────────────────────────────────────

_ALLOC_COLS = ['#', 'Time', 'Thread', 'Size', 'Frame 0 (caller)', 'Leaked']
_COL_SEQ, _COL_TS, _COL_THREAD, _COL_SIZE, _COL_FRAME0, _COL_LEAKED = range(6)
_SORT_ROLE = Qt.UserRole + 10


class _AllocTableModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: List[AllocRecord] = []
        self._resolver: Optional[_ElfResolver] = None

    def set_resolver(self, r: _ElfResolver) -> None:
        self._resolver = r

    def load(self, records: List[AllocRecord]) -> None:
        self.beginResetModel()
        self._rows = records
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_ALLOC_COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return _ALLOC_COLS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        rec = self._rows[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == _COL_SEQ:    return str(rec.seq)
            if col == _COL_TS:     return fmt_time(rec.ts)
            if col == _COL_THREAD: return rec.tid_name
            if col == _COL_SIZE:   return _fmt_bytes(rec.size)
            if col == _COL_FRAME0:
                # Use pre-resolved symbol if available, else resolve on demand
                if rec.resolved_frames:
                    return rec.resolved_frames[0]
                if rec.frames and self._resolver:
                    return self._resolver.resolve(rec.frames[0])
                return f'0x{rec.frames[0]:08x}' if rec.frames else '—'
            if col == _COL_LEAKED: return '⚠ LEAKED' if rec.leaked else ''

        if role == Qt.ForegroundRole:
            if col == _COL_LEAKED and rec.leaked:
                return QBrush(QColor(RED_ERR))
            if col == _COL_THREAD:
                return QBrush(QColor(thread_color(rec.thread_idx)))
            return QBrush(QColor(TEXT_COLOR))

        if role == Qt.FontRole:
            return QFont('monospace', 8)

        if role == Qt.BackgroundRole:
            if rec.leaked:
                return QBrush(QColor('#1a0a0a'))
            return QBrush(QColor(BG_DARK))

        if role == Qt.UserRole:
            return rec

        if role == _SORT_ROLE:
            if col == _COL_SEQ:    return rec.seq
            if col == _COL_TS:     return rec.ts
            if col == _COL_THREAD: return rec.tid_name
            if col == _COL_SIZE:   return rec.size
            if col == _COL_LEAKED: return 1 if rec.leaked else 0
            return 0

        return None

    def get_record(self, row: int) -> Optional[AllocRecord]:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None


# ── Flamegraph node ───────────────────────────────────────────────────────────

class _FlameNode:
    """Node in the allocation call-path tree.

    Tree structure (root at bottom, leaves at top):
      root → Frame[N-1] (outermost caller) → ... → Frame[0] (allocation site)

    Frames are stored in reversed order so that the outermost caller
    (e.g. z_thread_entry) is closest to the root and the allocation site
    (direct caller of k_malloc) is the leaf.
    """
    __slots__ = ('pc', 'name', 'total_bytes', 'count', 'children', 'parent')

    def __init__(self, pc: int, name: str,
                 parent: Optional['_FlameNode'] = None):
        self.pc:          int                     = pc
        self.name:        str                     = name
        self.total_bytes: int                     = 0
        self.count:       int                     = 0
        self.children:    Dict[int, '_FlameNode'] = {}
        self.parent:      Optional['_FlameNode']  = parent


def _build_flame_tree(records: List[AllocRecord],
                      resolver: Optional[_ElfResolver]) -> _FlameNode:
    """Build call-path tree from allocation records.

    Frames are reversed so the outermost caller is closest to the root.
    Example for cam_encoder_fn → encode_slice → z_thread_entry:
      root → z_thread_entry → encode_slice → cam_encoder_fn
    """
    root = _FlameNode(0, 'All Allocations')

    def _resolve(pc: int) -> str:
        if resolver:
            return resolver.resolve(pc)
        return f'0x{pc:08x}'

    for rec in records:
        root.total_bytes += rec.size
        root.count       += 1
        node = root
        frames = [f for f in rec.frames if f != 0]
        # Reverse: outermost caller first → allocation site last (leaf)
        for pc in reversed(frames):
            if pc not in node.children:
                child = _FlameNode(pc, _resolve(pc), parent=node)
                node.children[pc] = child
            node = node.children[pc]
            node.total_bytes += rec.size
            node.count       += 1

    return root


def _build_cpu_flame_tree(td: TraceData, thread_idx_filter: int,
                          resolver: Optional[_ElfResolver]) -> _FlameNode:
    """Build CPU flame tree from thread_callstack_events.

    Width = sample count (stored in total_bytes for layout compatibility).
    Tree: root → Frame[max_depth] → ... → Frame[0] (preemption point).
    """
    root = _FlameNode(0, 'All Samples')

    def _res(pc: int) -> str:
        if resolver:
            name = resolver.resolve(pc)
            func = name.split('(')[0].strip()
            if func.startswith('$') or not func or func == '??':
                return f'0x{pc:08x}'
            return func
        return f'0x{pc:08x}'

    samples: Dict = defaultdict(dict)
    for ts, tidx, depth, pc in td.thread_callstack_events:
        if thread_idx_filter >= 0 and tidx != thread_idx_filter:
            continue
        ts_key = round(ts, 2)
        samples[(ts_key, tidx)][depth] = pc

    for (ts_key, tidx), frames_dict in samples.items():
        root.total_bytes += 1
        root.count       += 1
        node = root
        for d in sorted(frames_dict.keys(), reverse=True):
            pc = frames_dict.get(d, 0)
            if pc == 0:
                continue
            func = _res(pc)
            if pc not in node.children:
                child = _FlameNode(pc, func, parent=node)
                node.children[pc] = child
            node = node.children[pc]
            node.total_bytes += 1
            node.count       += 1

    return root


# ── Flamegraph widget ─────────────────────────────────────────────────────────

class _FlamegraphWidget(QWidget):
    """Interactive allocation flamegraph.

    X axis  : bytes (proportional to total_bytes of each node)
    Y axis  : call depth (root at bottom, allocation site at top)
    Click   : zoom into subtree (left-click on a node with children)
    R-click : zoom out to parent node
    Hover   : tooltip with function name, bytes, count, avg size
    """

    node_selected = Signal(object)   # emits _FlameNode on left-click

    _PL, _PR, _PT, _PB = 4, 4, 4, 20

    def __init__(self, cpu_mode: bool = False, parent=None):
        super().__init__(parent)
        self._cpu_mode:   bool                    = cpu_mode
        self._root:       Optional[_FlameNode]    = None
        self._view_root:  Optional[_FlameNode]    = None
        self._layout:     list                    = []   # [(x0, x1, depth, node), ...]
        self._max_depth:  int                     = 0
        self._hover_node: Optional[_FlameNode]    = None
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setStyleSheet(f'background: {BG_DARK};')

    # ── Public API ─────────────────────────────────────────────────────────

    def set_root(self, root: Optional[_FlameNode]) -> None:
        self._root      = root
        self._view_root = root
        self._rebuild_layout()
        self.update()

    def reset_zoom(self) -> None:
        self._view_root = self._root
        self._rebuild_layout()
        self.update()

    # ── Layout ─────────────────────────────────────────────────────────────

    def _rebuild_layout(self) -> None:
        self._layout    = []
        self._max_depth = 0
        if self._view_root is not None:
            self._layout_node(self._view_root, 0.0, 1.0, 0)

    def _layout_node(self, node: _FlameNode,
                     x0: float, x1: float, depth: int) -> None:
        self._layout.append((x0, x1, depth, node))
        self._max_depth = max(self._max_depth, depth)
        if not node.children or node.total_bytes == 0:
            return
        children = sorted(node.children.values(), key=lambda n: -n.total_bytes)
        x = x0
        for child in children:
            w = (x1 - x0) * child.total_bytes / node.total_bytes
            if w > 4e-4:   # skip nodes narrower than 0.04% of total
                self._layout_node(child, x, x + w, depth + 1)
            x += w

    # ── Geometry helpers ───────────────────────────────────────────────────

    def _chart_dims(self):
        W, H = self.width(), self.height()
        cw   = W - self._PL - self._PR
        ch   = H - self._PT - self._PB
        n_rows = max(self._max_depth + 1, 1)
        rh   = max(16, ch // n_rows)
        return W, H, cw, ch, rh

    def _px_rect(self, x0, x1, depth, cw, ch, rh):
        px0 = self._PL + int(x0 * cw)
        px1 = self._PL + int(x1 * cw)
        py  = self._PT + ch - (depth + 1) * rh
        return px0, py, max(1, px1 - px0), rh - 1

    def _node_at(self, mx: int, my: int) -> Optional[_FlameNode]:
        W, H, cw, ch, rh = self._chart_dims()
        for x0, x1, depth, node in self._layout:
            px0, py, pw, ph = self._px_rect(x0, x1, depth, cw, ch, rh)
            if px0 <= mx <= px0 + pw and py <= my <= py + ph:
                return node
        return None

    # ── Color ──────────────────────────────────────────────────────────────

    @staticmethod
    def _node_color(node: _FlameNode, cpu_mode: bool = False) -> QColor:
        if node.pc == 0:
            return QColor('#c23b22')   # root: deep red (standard flame graph)
        h = abs(hash(node.name)) % 100
        # Standard flame graph warm palette: red-orange-yellow
        hue = 15 + int(h * 0.45)  # 15-60 degrees (red-orange to yellow)
        sat = 210 + (h % 45)      # 210-255 (vivid)
        val = 185 + (h % 70)      # 185-255 (bright)
        return QColor.fromHsv(hue, sat, val)

    # ── Paint ──────────────────────────────────────────────────────────────

    def paintEvent(self, _) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), QColor(BG_DARK))

        if not self._layout:
            p.setPen(QColor(_INFO_TEXT))
            p.setFont(QFont('monospace', 9))
            p.drawText(self.rect(), Qt.AlignCenter,
                       'No allocation data\n'
                       'Load a trace with CONFIG_FRAME_POINTER=y\n'
                       'then click "Resolve Symbols"')
            return

        W, H, cw, ch, rh = self._chart_dims()
        font = QFont('monospace', 7)
        p.setFont(font)
        fm = QFontMetrics(font)
        char_w = max(1, fm.horizontalAdvance('m'))

        for x0, x1, depth, node in self._layout:
            px0, py, pw, ph = self._px_rect(x0, x1, depth, cw, ch, rh)
            color = self._node_color(node, self._cpu_mode)
            p.fillRect(px0, py, pw, ph, color)

            # Hover highlight
            if node is self._hover_node:
                p.fillRect(px0, py, pw, ph, QColor(255, 255, 255, 55))

            # Border (1px dark separator)
            p.setPen(QPen(QColor(BG_DARK)))
            p.drawRect(px0, py, pw, ph)

            # Label — only if wide enough
            if pw >= 24:
                lum = color.lightness()
                p.setPen(QColor('#000000') if lum > 110 else QColor('#e0e0e0'))
                raw = node.name.split('(')[0].strip()
                max_chars = max(1, (pw - 4) // char_w)
                label = raw[:max_chars] if len(raw) > max_chars else raw
                p.drawText(px0 + 2, py, pw - 4, ph,
                           Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine,
                           label)

        # Bottom status bar
        if self._view_root:
            p.setPen(QColor(_INFO_TEXT))
            p.setFont(QFont('monospace', 7))
            total = self._view_root.total_bytes
            zoomed = '  [zoomed — right-click to zoom out]' \
                     if self._view_root is not self._root else \
                     '  [click node to zoom in, right-click to zoom out]'
            if self._cpu_mode:
                status = f'Total: {total} samples  ·  {self._view_root.count} samples{zoomed}'
            else:
                status = f'Total: {_fmt_bytes(total)}  ·  {self._view_root.count} allocs{zoomed}'
            p.drawText(self._PL, H - 4, status)

    # ── Mouse ──────────────────────────────────────────────────────────────

    def mouseMoveEvent(self, e) -> None:
        mx, my = int(e.position().x()), int(e.position().y())
        node = self._node_at(mx, my)
        if node is not self._hover_node:
            self._hover_node = node
            self.update()
        if node:
            root_val = self._view_root.total_bytes if self._view_root else 1
            pct = node.total_bytes * 100.0 / max(root_val, 1)
            if self._cpu_mode:
                tip = (f'{node.name}\n'
                       f'Samples : {node.total_bytes}  ({pct:.1f}% of CPU time)\n'
                       f'PC      : 0x{node.pc:08x}')
            else:
                avg = node.total_bytes // max(node.count, 1)
                tip = (f'{node.name}\n'
                       f'Bytes  : {_fmt_bytes(node.total_bytes)}  ({pct:.1f}%)\n'
                       f'Allocs : {node.count}\n'
                       f'Avg    : {_fmt_bytes(avg)}\n'
                       f'PC     : 0x{node.pc:08x}')
            QToolTip.showText(e.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, e) -> None:
        self._hover_node = None
        self.update()

    def mousePressEvent(self, e) -> None:
        mx, my = int(e.position().x()), int(e.position().y())
        node = self._node_at(mx, my)
        if e.button() == Qt.LeftButton and node:
            self.node_selected.emit(node)
            if node is not self._view_root and node.children:
                self._view_root = node
                self._rebuild_layout()
                self.update()
        elif e.button() == Qt.RightButton:
            if self._view_root and self._view_root.parent is not None:
                self._view_root = self._view_root.parent
            else:
                self._view_root = self._root
            self._rebuild_layout()
            self.update()


# ── Call path table ───────────────────────────────────────────────────────────

_CP_COLS = ['Call Path  (Frame0 \u2192 Frame1 \u2192 \u2026)', 'Total Bytes', 'Count', 'Avg Size', '% of Total']
_CP_PATH, _CP_BYTES, _CP_COUNT, _CP_AVG, _CP_PCT = range(5)
_CP_SORT_ROLE = Qt.UserRole + 11



class _CallPathTableModel(QAbstractTableModel):
    """Model for the call-path aggregation table.

    Each row = one unique call path (tuple of PC addresses), aggregated across
    all allocations that share that exact call path.
    Columns: path string, total bytes, count, avg size, % of total.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list = []   # [(path_str, total_bytes, count, avg, pct), ...]

    def load(self, rows: list) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_CP_COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return _CP_COLS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        path_str, total_bytes, count, avg, pct = self._rows[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == _CP_PATH:  return path_str
            if col == _CP_BYTES: return _fmt_bytes(total_bytes)
            if col == _CP_COUNT: return str(count)
            if col == _CP_AVG:   return _fmt_bytes(avg)
            if col == _CP_PCT:   return f'{pct:.1f}%'

        if role == Qt.ForegroundRole:
            if col == _CP_BYTES:
                return QBrush(QColor(GOLD))
            return QBrush(QColor(TEXT_COLOR))

        if role == Qt.FontRole:
            return QFont('monospace', 8)

        if role == Qt.BackgroundRole:
            return QBrush(QColor(BG_DARK))

        if role == _CP_SORT_ROLE:
            if col == _CP_BYTES: return total_bytes
            if col == _CP_COUNT: return count
            if col == _CP_AVG:   return avg
            if col == _CP_PCT:   return pct
            return path_str

        return None


# ── Table stylesheet ──────────────────────────────────────────────────────────

_TABLE_QSS = (
    f'QTableView {{ background: {BG_DARK}; color: {TEXT_COLOR}; '
    f'font-family: monospace; font-size: 8pt; border: none; '
    f'gridline-color: {SEP_COLOR}; }}'
    f'QTableView::item {{ padding: 2px 6px; }}'
    f'QTableView::item:selected {{ background: {BG_PANEL}; color: {GOLD}; }}'
    f'QHeaderView::section {{ background: {BG_PANEL}; color: {DIM_COLOR}; '
    f'font-size: 8pt; font-weight: bold; border: none; '
    f'border-right: 1px solid {SEP_COLOR}; border-bottom: 2px solid {GOLD}; '
    f'padding: 4px 6px; }}'
)


def _make_alloc_table(model) -> QTableView:
    tv = QTableView()
    tv.setModel(model)
    tv.setStyleSheet(_TABLE_QSS)
    tv.setSortingEnabled(True)
    tv.setAlternatingRowColors(False)
    tv.setSelectionBehavior(QTableView.SelectRows)
    tv.setSelectionMode(QTableView.SingleSelection)
    tv.setEditTriggers(QTableView.NoEditTriggers)
    tv.verticalHeader().setVisible(False)
    tv.verticalHeader().setDefaultSectionSize(20)
    return tv


def _make_cp_table(model) -> QTableView:
    tv = QTableView()
    tv.setModel(model)
    tv.setStyleSheet(_TABLE_QSS)
    tv.setSortingEnabled(True)
    tv.setAlternatingRowColors(False)
    tv.setSelectionBehavior(QTableView.SelectRows)
    tv.setSelectionMode(QTableView.SingleSelection)
    tv.setEditTriggers(QTableView.NoEditTriggers)
    tv.verticalHeader().setVisible(False)
    tv.verticalHeader().setDefaultSectionSize(20)
    return tv


# ── Call-Chain Ledger tree model ──────────────────────────────────────────────

# Fix 5A: self + inclusive column pairs; Fix 5B: cross-chain glyph in Call Chain
_LEDGER_COLS = [
    'Call Chain',    # 0 — function name + child-count badge + ↔ glyph
    'Alloc(self)',   # 1 — bytes allocated at THIS exact call path (not children)
    'Alloc(incl)',   # 2 — bytes allocated through this path + all descendants
    'OUTSTANDING',   # 3 — alloc_incl − freed_incl (red if > 0)
    'Released',      # 4 — bytes this function released via k_free (any owner)
    'Allocs',        # 5 — k_malloc call count (inclusive)
]
_LC_CHAIN, _LC_ALLOC_SELF, _LC_ALLOC_INCL, _LC_OUTSTANDING, _LC_RELEASED, _LC_ALLOCS = range(6)

# Proportional bar characters (Fix 5C)
_BAR_FULL  = '▇'
_BAR_EMPTY = '░'
_BAR_WIDTH = 8


def _make_bar(value: int, max_value: int) -> str:
    """Return an 8-char proportional bar string, e.g. '▇▇▇▇░░░░ 50%'."""
    if max_value <= 0:
        return ''
    pct = min(1.0, value / max_value)
    filled = round(pct * _BAR_WIDTH)
    bar = _BAR_FULL * filled + _BAR_EMPTY * (_BAR_WIDTH - filled)
    return f'{bar} {pct * 100:.0f}%'


class _LedgerTreeModel(QAbstractItemModel):
    """Real tree model for the Call-Chain Memory Ledger.

    Implements QAbstractItemModel so that QTreeView can render collapsible
    branches.  Each LedgerNode is stored as the internalPointer() of its
    QModelIndex.  Children are sorted by alloc_incl descending.

    Per-thread root nodes are the top-level items (level 0).  Top-level
    functions are their children (level 1).  Deeper call-chain nodes follow.

    Fix 4:  hasChildren() override — branch indicator only on nodes with children.
    Fix 5A: Alloc(self) + Alloc(incl) column pair.
    Fix 5B: ↔ glyph on nodes that released cross-chain blocks.
    Fix 5C: proportional bar in Alloc(incl) column.
    Fix 5G: contributing-PC list surfaced via Qt.UserRole+1.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._top_nodes: List[LedgerNode] = []
        self._resolver = None
        self._show_only_outstanding = False
        self._min_bytes: int = 0          # Fix 5E: noise filter threshold
        self._max_alloc_incl: int = 1     # Fix 5C: denominator for bar

    def set_resolver(self, r) -> None:
        self._resolver = r

    def load(self, top_nodes: List[LedgerNode],
             show_only_outstanding: bool = False,
             min_bytes: int = 0) -> None:
        """Set the top-level nodes and reset the model."""
        self.beginResetModel()
        self._top_nodes = list(top_nodes)
        self._show_only_outstanding = show_only_outstanding
        self._min_bytes = min_bytes
        # Compute max alloc_incl across top nodes for proportional bar (Fix 5C)
        self._max_alloc_incl = max(
            (n.alloc_incl for n in top_nodes), default=1) or 1
        self.endResetModel()

    def _visible_children(self, node: LedgerNode) -> List[LedgerNode]:
        """Return sorted, optionally filtered children of node."""
        children = sorted(node.children.values(),
                          key=lambda n: n.alloc_incl, reverse=True)
        if self._show_only_outstanding:
            children = [c for c in children if c.outstanding_incl > 0]
        if self._min_bytes > 0:
            children = [c for c in children if c.alloc_incl >= self._min_bytes]
        return children

    # ── Fix 4: hasChildren() — branch indicator only when children exist ──────

    def hasChildren(self, parent=QModelIndex()) -> bool:
        if not parent.isValid():
            return bool(self._top_nodes)
        node: LedgerNode = parent.internalPointer()
        if not node.children:
            return False
        if self._show_only_outstanding:
            return any(c.outstanding_incl > 0 for c in node.children.values())
        if self._min_bytes > 0:
            return any(c.alloc_incl >= self._min_bytes for c in node.children.values())
        return True

    # ── QAbstractItemModel interface ──────────────────────────────────────

    def index(self, row: int, col: int, parent=QModelIndex()) -> QModelIndex:
        if not self.hasIndex(row, col, parent):
            return QModelIndex()
        if not parent.isValid():
            # Top-level: thread root nodes
            if row < len(self._top_nodes):
                return self.createIndex(row, col, self._top_nodes[row])
            return QModelIndex()
        parent_node: LedgerNode = parent.internalPointer()
        children = self._visible_children(parent_node)
        if row < len(children):
            return self.createIndex(row, col, children[row])
        return QModelIndex()

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid():
            return QModelIndex()
        node: LedgerNode = index.internalPointer()
        parent_node = node.parent
        if parent_node is None:
            return QModelIndex()   # node is a top-level item
        # Find the row of parent_node in its own parent's children
        grandparent = parent_node.parent
        if grandparent is None:
            # parent_node is a top-level node
            try:
                row = self._top_nodes.index(parent_node)
            except ValueError:
                return QModelIndex()
        else:
            siblings = self._visible_children(grandparent)
            try:
                row = siblings.index(parent_node)
            except ValueError:
                return QModelIndex()
        return self.createIndex(row, 0, parent_node)

    def rowCount(self, parent=QModelIndex()) -> int:
        if not parent.isValid():
            return len(self._top_nodes)
        node: LedgerNode = parent.internalPointer()
        return len(self._visible_children(node))

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_LEDGER_COLS)

    def headerData(self, section: int, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return _LEDGER_COLS[section]
        if orientation == Qt.Horizontal and role == Qt.ToolTipRole:
            tips = [
                'Call path (outermost → allocation site).  ⊕N = N child paths.  ↔ = cross-chain free.',
                'Bytes allocated at THIS exact call path only (not children).',
                'Bytes allocated through this path + all descendants.  Bar = % of thread root.',
                'Bytes still outstanding (alloc_incl − freed_incl).  ⚠ = leak risk.',
                'Bytes this function released via k_free (any owner, incl. cross-chain).',
                'Number of k_malloc calls (inclusive of descendants).',
            ]
            return tips[section] if section < len(tips) else None
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        node: LedgerNode = index.internalPointer()
        col = index.column()

        if role == Qt.DisplayRole:
            if col == _LC_CHAIN:
                # QTreeView draws the branch indicator; just return the name.
                # Fix 5B: append ↔ glyph if this node performed cross-chain frees.
                # Fix 4:  append ⊕N child-count badge when children exist.
                if node.pc == 0:
                    name = node.name   # thread root or synthetic node
                else:
                    name = (self._resolver.resolve(node.pc)
                            if self._resolver else node.name)
                n_children = len(self._visible_children(node))
                badge = f'  ⊕{n_children}' if n_children > 0 else ''
                cross = '  ↔' if node.cross_frees else ''
                return f'{name}{badge}{cross}'

            if col == _LC_ALLOC_SELF:
                # Show self bytes; dim if zero (leaf or no direct allocs)
                return _fmt_bytes(node.alloc_self) if node.alloc_self > 0 else '—'

            if col == _LC_ALLOC_INCL:
                # Fix 5C: proportional bar
                bar = _make_bar(node.alloc_incl, self._max_alloc_incl)
                return f'{_fmt_bytes(node.alloc_incl)}  {bar}'

            if col == _LC_OUTSTANDING:
                v = node.outstanding_incl
                return (f'{_fmt_bytes(v)} ⚠' if v > 0 else _fmt_bytes(v))

            if col == _LC_RELEASED:
                if node.released_incl == 0:
                    return '—'
                cross_marker = ' ↔' if node.cross_frees else ''
                return f'{_fmt_bytes(node.released_incl)}{cross_marker}'

            if col == _LC_ALLOCS:
                return str(node.alloc_cnt_incl)

        if role == Qt.ForegroundRole:
            if col == _LC_OUTSTANDING:
                return QBrush(QColor(RED_ERR if node.outstanding_incl > 0 else DIM_COLOR))
            if col == _LC_ALLOC_INCL:  return QBrush(QColor(GOLD))
            if col == _LC_ALLOC_SELF:
                return QBrush(QColor(GOLD) if node.alloc_self > 0 else QColor(DIM_COLOR))
            if col == _LC_RELEASED:
                return QBrush(QColor(GREEN_OK) if node.released_incl > 0 else QColor(DIM_COLOR))
            return QBrush(QColor(TEXT_COLOR))

        if role == Qt.BackgroundRole:
            return QBrush(QColor(BG_DARK))

        if role == Qt.FontRole:
            f = QFont('monospace', 8)
            if col == _LC_CHAIN and node.parent is None:
                f.setBold(True)   # thread root rows are bold
            return f

        if role == Qt.UserRole:
            return node   # raw node for detail panel

        if role == Qt.UserRole + 1:
            # Fix 5G: contributing-PC set for the detail panel
            return node.pcs

        return None

    def get_node_from_index(self, index: QModelIndex) -> Optional[LedgerNode]:
        """Return the LedgerNode for a model index, or None."""
        if index.isValid():
            return index.internalPointer()
        return None


# ── Top Allocation Sites flat table (Fix 5D) ─────────────────────────────────

# ── Hot Functions table model ─────────────────────────────────────────────────

_HF_COLS = ['Rank', 'Function', 'Samples', '% Time', 'Load', 'PC']
_HF_RANK, _HF_FUNC, _HF_SAMPLES, _HF_PCT, _HF_LOAD, _HF_PC = range(6)
_HF_SORT_ROLE = Qt.UserRole + 40


class _HotFunctionsModel(QAbstractTableModel):
    """Sortable table model for the Hot Functions panel (Tab 4 left side).

    Each row = one application-level function, aggregated across all CPU
    call-stack samples for the selected thread.

    Columns: Rank, Function, Samples (count), % Time, Load (bar), PC (hex).
    Numeric columns use _HF_SORT_ROLE for correct numeric sort order.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # [(rank, func_name, count, pct, bar_str, pc_hex)]
        self._rows: list = []
        self._max_count: int = 1

    def load(self, rows: list, max_count: int) -> None:
        self.beginResetModel()
        self._rows = rows
        self._max_count = max(max_count, 1)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_HF_COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return _HF_COLS[section]
        if orientation == Qt.Horizontal and role == Qt.ToolTipRole:
            tips = [
                'Rank by sample count',
                'Function name (application functions only; kernel noise filtered)',
                'Number of CPU call-stack samples containing this function',
                'Percentage of total samples',
                'Visual load bar',
                'Representative PC address (first occurrence)',
            ]
            return tips[section] if section < len(tips) else None
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        rank, func, count, pct, bar, pc_hex = self._rows[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == _HF_RANK:    return f'#{rank}'
            if col == _HF_FUNC:    return func
            if col == _HF_SAMPLES: return str(count)
            if col == _HF_PCT:     return f'{pct:.1f}%'
            if col == _HF_LOAD:    return bar
            if col == _HF_PC:      return pc_hex

        if role == Qt.ForegroundRole:
            if col == _HF_FUNC:    return QBrush(QColor('#58a6ff'))   # blue
            if col == _HF_PCT:     return QBrush(QColor(GOLD))
            if col == _HF_SAMPLES: return QBrush(QColor(GOLD))
            if col == _HF_LOAD:    return QBrush(QColor('#3fb950'))   # green
            if col == _HF_PC:      return QBrush(QColor(DIM_COLOR))
            return QBrush(QColor(TEXT_COLOR))

        if role == Qt.FontRole:
            return QFont('monospace', 8)

        if role == Qt.BackgroundRole:
            return QBrush(QColor(BG_DARK))

        if role == _HF_SORT_ROLE:
            if col == _HF_RANK:    return rank
            if col == _HF_SAMPLES: return count
            if col == _HF_PCT:     return pct
            return func

        return None


_TS_COLS = ['Thread', 'Function (leaf)', 'Alloc(incl)', 'Outstanding', 'Allocs']
_TS_THREAD, _TS_FUNC, _TS_ALLOC, _TS_OUTSTANDING, _TS_ALLOCS = range(5)
_TS_SORT_ROLE = Qt.UserRole + 30


class _TopSitesModel(QAbstractTableModel):
    """Flat table: top allocation sites aggregated across all threads.

    Each row = one leaf function (alloc_self > 0) from the ledger tree,
    sorted by outstanding bytes descending.  Answers the question
    "which function leaks most overall?" independently of the tree view.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # [(thread_name, func_name, alloc_incl, outstanding_incl, alloc_cnt_incl)]
        self._rows: list = []

    def load(self, rows: list) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_TS_COLS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return _TS_COLS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        thread_name, func_name, alloc_incl, outstanding, alloc_cnt = self._rows[index.row()]
        col = index.column()

        if role == Qt.DisplayRole:
            if col == _TS_THREAD:      return thread_name
            if col == _TS_FUNC:        return func_name
            if col == _TS_ALLOC:       return _fmt_bytes(alloc_incl)
            if col == _TS_OUTSTANDING:
                return (f'{_fmt_bytes(outstanding)} ⚠' if outstanding > 0
                        else _fmt_bytes(outstanding))
            if col == _TS_ALLOCS:      return str(alloc_cnt)

        if role == Qt.ForegroundRole:
            if col == _TS_OUTSTANDING:
                return QBrush(QColor(RED_ERR if outstanding > 0 else DIM_COLOR))
            if col == _TS_ALLOC:
                return QBrush(QColor(GOLD))
            return QBrush(QColor(TEXT_COLOR))

        if role == Qt.BackgroundRole:
            return QBrush(QColor(BG_DARK))

        if role == Qt.FontRole:
            return QFont('monospace', 8)

        if role == _TS_SORT_ROLE:
            if col == _TS_ALLOC:       return alloc_incl
            if col == _TS_OUTSTANDING: return outstanding
            if col == _TS_ALLOCS:      return alloc_cnt
            return func_name

        return None


# ── Main HeapProfilerPanel ────────────────────────────────────────────────────

class HeapProfilerPanel(QWidget):
    """
    Heap Profiler Window — faithful port of the legacy HeapProfilerWidget.

    Tab 1: Heap Allocations
      - Allocation table (sortable, filterable by leaked/thread/function)
      - Call Stack panel (right side, HTML-rendered, updates on row selection)
      - Leak Report panel (bottom, grouped by thread)

    Tab 2: Allocation Flamegraph
      - Interactive flamegraph (width = bytes allocated through each call path)
      - Call path summary table (sorted by bytes)

    Tab 3: Call-Chain Ledger
      - Per-thread owner/releaser memory ledger tree (QTreeView)
      - Top Allocation Sites flat table

    Tab 4: CPU Flame Graph
      - Hot Functions list (application functions, kernel noise filtered)
      - CPU Flame Graph (width = sample count)

    Tabs 2-4 are omitted in live mode (mode='live') to avoid heavy
    computation overhead during real-time streaming.
    """

    # Emitted when "Resolve Symbols" completes successfully.
    # Carries the ELF file path so MainWindow can sync the CPU Dashboard resolver.
    elf_resolved = Signal(str)

    def __init__(self, mode: str = 'post_process', parent=None):
        super().__init__(parent)
        self._mode = mode
        self._trace_data:    Optional[TraceData]         = None
        self._resolver       = _ElfResolver()
        self._all_records:   List[AllocRecord]           = []
        self._hier_cache:    dict                        = {}   # tid -> hierarchy list
        self._is_loaded      = False
        self._symbol_worker: Optional[SymbolResolverWorker] = None

        self.setWindowTitle('zTracer — Heap Profiler (Allocation Call Stack)')
        self.resize(1400, 800)
        self.setStyleSheet(f'background: {BG_DARK}; color: {TEXT_COLOR};')

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # ── Title bar ─────────────────────────────────────────────────────
        title_row = QWidget()
        title_row.setStyleSheet(f'background: {BG_PANEL}; border-radius: 4px;')
        title_layout = QHBoxLayout(title_row)
        title_layout.setContentsMargins(10, 6, 10, 6)

        title_lbl = QLabel('Heap Profiler  \u2014  Allocation-Site Call Stack Analysis')
        title_lbl.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 11pt; border: none;')
        title_layout.addWidget(title_lbl)
        title_layout.addStretch()

        self._stats_lbl = QLabel('No trace loaded')
        self._stats_lbl.setStyleSheet(f'color: {DIM_COLOR}; font-size: 8pt; border: none;')
        title_layout.addWidget(self._stats_lbl)

        # Progress label for async symbol resolution
        self._progress_lbl = QLabel('')
        self._progress_lbl.setStyleSheet(
            f'color: {GOLD}; font-size: 8pt; font-family: monospace; border: none;')
        self._progress_lbl.setVisible(False)
        title_layout.addWidget(self._progress_lbl)

        root.addWidget(title_row)

        # ── ELF path row ──────────────────────────────────────────────────
        elf_row = QWidget()
        elf_row.setStyleSheet(f'background: {BG_PANEL}; border-radius: 3px;')
        elf_layout = QHBoxLayout(elf_row)
        elf_layout.setContentsMargins(8, 4, 8, 4)
        elf_layout.setSpacing(6)

        elf_layout.addWidget(QLabel('ELF:'))
        self._elf_edit = QLineEdit()
        self._elf_edit.setPlaceholderText(
            'Path to build/zephyr/zephyr.elf  (required for symbol resolution)')
        self._elf_edit.setStyleSheet(
            f'background: {BG_DARK}; color: {_INFO_TEXT}; '
            f'border: 1px solid {SEP_COLOR}; font-size: 8pt; padding: 2px;')
        self._elf_edit.textChanged.connect(self._on_elf_changed)
        elf_layout.addWidget(self._elf_edit, stretch=1)

        browse_btn = QPushButton('Browse\u2026')
        browse_btn.setStyleSheet(
            f'background: {BG_HEADER}; color: {TEXT_COLOR}; '
            f'border: 1px solid {SEP_COLOR}; padding: 3px 8px; font-size: 8pt;')
        browse_btn.clicked.connect(self._browse_elf)
        elf_layout.addWidget(browse_btn)

        resolve_btn = QPushButton('Resolve Symbols')
        resolve_btn.setStyleSheet(
            f'background: {BG_HEADER}; color: {GOLD}; font-weight: bold; '
            f'border: 1px solid {GOLD}; padding: 3px 8px; font-size: 8pt;')
        resolve_btn.clicked.connect(self._resolve_all)
        elf_layout.addWidget(resolve_btn)

        self._leaked_only = QCheckBox('Leaked only')
        self._leaked_only.setStyleSheet(f'color: {RED_ERR}; font-size: 8pt;')
        self._leaked_only.toggled.connect(self._apply_filter)
        elf_layout.addWidget(self._leaked_only)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText('Filter by thread / function\u2026')
        self._search_edit.setStyleSheet(
            f'background: {BG_DARK}; color: {_INFO_TEXT}; '
            f'border: 1px solid {SEP_COLOR}; font-size: 8pt; padding: 2px;')
        self._search_edit.setFixedWidth(200)
        self._search_edit.textChanged.connect(self._apply_filter)
        elf_layout.addWidget(self._search_edit)

        root.addWidget(elf_row)

        # ── Tab widget ────────────────────────────────────────────────────
        self._tabs = QTabWidget()
        self._tabs.setStyleSheet(
            f'QTabWidget::pane {{ border: 1px solid {SEP_COLOR}; background: {BG_DARK}; }}'
            f'QTabBar::tab {{ background: {BG_PANEL}; color: {DIM_COLOR}; '
            f'  padding: 5px 12px; border: 1px solid {SEP_COLOR}; }}'
            f'QTabBar::tab:selected {{ background: {BG_HEADER}; color: {GOLD}; '
            f'  font-weight: bold; border-bottom: 2px solid {GOLD}; }}'
            f'QTabBar::tab:hover {{ color: {TEXT_COLOR}; }}'
        )

        # ── Tab 1: Heap Allocations ───────────────────────────────────────
        splitter = QSplitter(Qt.Horizontal)
        splitter.setStyleSheet(
            'QSplitter::handle { background: #555; width: 4px; }'
            'QSplitter::handle:hover { background: #fff; }')

        # Left: allocation table
        left = QWidget()
        left.setStyleSheet(f'background: {BG_DARK};')
        left_vbox = QVBoxLayout(left)
        left_vbox.setContentsMargins(0, 0, 0, 0)
        left_vbox.setSpacing(3)

        tbl_hdr = QLabel('  Allocations')
        tbl_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        left_vbox.addWidget(tbl_hdr)

        self._model = _AllocTableModel(self)
        self._model.set_resolver(self._resolver)
        self._proxy = QSortFilterProxyModel(self)
        self._proxy.setSourceModel(self._model)
        self._proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self._proxy.setFilterKeyColumn(-1)
        self._proxy.setSortRole(_SORT_ROLE)

        self._table = _make_alloc_table(self._proxy)
        hdr = self._table.horizontalHeader()
        hdr.resizeSection(_COL_SEQ,    50)
        hdr.resizeSection(_COL_TS,     80)
        hdr.resizeSection(_COL_THREAD, 120)
        hdr.resizeSection(_COL_SIZE,   60)
        hdr.resizeSection(_COL_LEAKED, 70)
        hdr.setSectionResizeMode(_COL_FRAME0, QHeaderView.Stretch)

        self._table.selectionModel().currentRowChanged.connect(self._on_row_selected)
        left_vbox.addWidget(self._table, stretch=1)

        self._count_lbl = QLabel('0 allocations')
        self._count_lbl.setStyleSheet(f'color: {DIM_COLOR}; font-size: 8pt; padding: 2px 4px;')
        left_vbox.addWidget(self._count_lbl)

        splitter.addWidget(left)

        # Right: call stack + leak report
        right = QWidget()
        right.setStyleSheet(f'background: {BG_DARK};')
        right_vbox = QVBoxLayout(right)
        right_vbox.setContentsMargins(0, 0, 0, 0)
        right_vbox.setSpacing(3)

        right_splitter = QSplitter(Qt.Vertical)
        right_splitter.setStyleSheet(
            'QSplitter::handle { background: #555; height: 4px; }'
            'QSplitter::handle:hover { background: #fff; }')

        # Call stack panel
        cs_widget = QWidget()
        cs_vbox = QVBoxLayout(cs_widget)
        cs_vbox.setContentsMargins(0, 0, 0, 0)
        cs_vbox.setSpacing(3)

        cs_hdr = QLabel('  Call Stack  (select an allocation above)')
        cs_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        cs_vbox.addWidget(cs_hdr)

        self._cs_text = QTextEdit()
        self._cs_text.setReadOnly(True)
        self._cs_text.setStyleSheet(
            f'background: {BG_PANEL}; color: {_INFO_TEXT}; '
            f'font-family: monospace; font-size: 9pt; border: none; padding: 6px;')
        self._cs_text.setPlaceholderText(
            'Select an allocation in the table to see its call stack.\n\n'
            'Set the ELF path and click "Resolve Symbols" to see function names.')
        cs_vbox.addWidget(self._cs_text, stretch=1)
        right_splitter.addWidget(cs_widget)

        # Leak report panel
        leak_widget = QWidget()
        leak_vbox = QVBoxLayout(leak_widget)
        leak_vbox.setContentsMargins(0, 0, 0, 0)
        leak_vbox.setSpacing(3)

        leak_hdr = QLabel('  Leak Report')
        leak_hdr.setStyleSheet(
            f'color: {RED_ERR}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        leak_vbox.addWidget(leak_hdr)

        leak_filter_row = QWidget()
        leak_filter_row.setStyleSheet(f'background: {BG_PANEL}; border: none;')
        leak_filter_layout = QHBoxLayout(leak_filter_row)
        leak_filter_layout.setContentsMargins(4, 2, 4, 2)
        leak_filter_layout.setSpacing(6)
        leak_filter_layout.addWidget(QLabel('Filter thread:'))
        self._leak_thread_combo = QComboBox()
        self._leak_thread_combo.setStyleSheet(
            f'background: {BG_DARK}; color: {_INFO_TEXT}; '
            f'border: 1px solid {SEP_COLOR}; font-size: 8pt; padding: 2px;')
        self._leak_thread_combo.setMinimumWidth(180)
        self._leak_thread_combo.currentIndexChanged.connect(self._on_leak_thread_changed)
        leak_filter_layout.addWidget(self._leak_thread_combo)
        leak_filter_layout.addStretch()
        leak_vbox.addWidget(leak_filter_row)

        self._leak_text = QTextEdit()
        self._leak_text.setReadOnly(True)
        self._leak_text.setStyleSheet(
            f'background: {BG_PANEL}; color: {_INFO_TEXT}; '
            f'font-family: monospace; font-size: 8pt; border: none; padding: 6px;')
        self._leak_text.setPlaceholderText('No leaks detected.')
        leak_vbox.addWidget(self._leak_text, stretch=1)
        right_splitter.addWidget(leak_widget)

        right_splitter.setSizes([400, 200])
        right_vbox.addWidget(right_splitter, stretch=1)
        splitter.addWidget(right)
        splitter.setSizes([800, 600])

        self._tabs.addTab(splitter, 'Heap Allocations')

        # In live mode, omit Tab 2 (Allocation Flamegraph) and Tab 3
        # (Thread Profiling & CPU Flame Graph) to prevent heavy computation
        # overhead during real-time streaming.
        if mode == 'live':
            root.addWidget(self._tabs, stretch=1)
            self._proxy.rowsInserted.connect(self._update_count)
            self._proxy.rowsRemoved.connect(self._update_count)
            self._proxy.modelReset.connect(self._update_count)
            return

        # ── Tab 2: Allocation Flamegraph ──────────────────────────────────
        flame_tab = QWidget()
        flame_tab.setStyleSheet(f'background: {BG_DARK};')
        flame_vbox = QVBoxLayout(flame_tab)
        flame_vbox.setContentsMargins(6, 6, 6, 6)
        flame_vbox.setSpacing(6)

        # Controls row
        flame_ctrl = QWidget()
        flame_ctrl.setStyleSheet(f'background: {BG_PANEL}; border-radius: 3px;')
        flame_ctrl_layout = QHBoxLayout(flame_ctrl)
        flame_ctrl_layout.setContentsMargins(8, 4, 8, 4)
        flame_ctrl_layout.setSpacing(8)

        flame_ctrl_layout.addWidget(QLabel('Thread:'))
        self._flame_thread_combo = QComboBox()
        self._flame_thread_combo.setStyleSheet(
            f'background: {BG_DARK}; color: {_INFO_TEXT}; '
            f'border: 1px solid {SEP_COLOR}; font-size: 8pt; padding: 2px;')
        self._flame_thread_combo.setMinimumWidth(200)
        self._flame_thread_combo.currentIndexChanged.connect(self._on_flame_thread_changed)
        flame_ctrl_layout.addWidget(self._flame_thread_combo)

        reset_zoom_btn = QPushButton('Reset Zoom')
        reset_zoom_btn.setStyleSheet(
            f'background: {BG_HEADER}; color: {TEXT_COLOR}; '
            f'border: 1px solid {SEP_COLOR}; padding: 3px 8px; font-size: 8pt;')
        reset_zoom_btn.clicked.connect(self._on_flame_reset_zoom)
        flame_ctrl_layout.addWidget(reset_zoom_btn)

        flame_ctrl_layout.addStretch()

        self._flame_stats_lbl = QLabel('No data')
        self._flame_stats_lbl.setStyleSheet(f'color: {DIM_COLOR}; font-size: 8pt;')
        flame_ctrl_layout.addWidget(self._flame_stats_lbl)

        flame_vbox.addWidget(flame_ctrl)

        # Vertical splitter: flamegraph (top) + call path table (bottom)
        flame_splitter = QSplitter(Qt.Vertical)
        flame_splitter.setStyleSheet(
            'QSplitter::handle { background: #555; height: 4px; }'
            'QSplitter::handle:hover { background: #fff; }')

        # Flamegraph widget
        flame_graph_container = QWidget()
        flame_graph_container.setStyleSheet(f'background: {BG_DARK};')
        fg_vbox = QVBoxLayout(flame_graph_container)
        fg_vbox.setContentsMargins(0, 0, 0, 0)
        fg_vbox.setSpacing(2)

        fg_hdr = QLabel('Allocation Flamegraph  '
                        '(width = bytes allocated through each call path)')
        fg_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        fg_vbox.addWidget(fg_hdr)

        self._flame_widget = _FlamegraphWidget()
        self._flame_widget.node_selected.connect(self._on_flame_node_selected)
        fg_vbox.addWidget(self._flame_widget, stretch=1)

        self._flame_node_lbl = QLabel('')
        self._flame_node_lbl.setStyleSheet(
            f'color: {_INFO_TEXT}; font-size: 8pt; font-family: monospace; '
            f'background: {BG_PANEL}; padding: 3px 6px;')
        fg_vbox.addWidget(self._flame_node_lbl)

        flame_splitter.addWidget(flame_graph_container)

        # Call path table
        cp_container = QWidget()
        cp_container.setStyleSheet(f'background: {BG_DARK};')
        cp_vbox = QVBoxLayout(cp_container)
        cp_vbox.setContentsMargins(0, 0, 0, 0)
        cp_vbox.setSpacing(2)

        cp_hdr = QLabel('Total Bytes per Call Path  '
                        '(sorted by bytes \u2014 click column header to re-sort)')
        cp_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        cp_vbox.addWidget(cp_hdr)

        self._cp_model = _CallPathTableModel(self)
        self._cp_proxy = QSortFilterProxyModel(self)
        self._cp_proxy.setSourceModel(self._cp_model)
        self._cp_proxy.setSortRole(_CP_SORT_ROLE)

        self._cp_table = _make_cp_table(self._cp_proxy)
        cp_hdr_view = self._cp_table.horizontalHeader()
        cp_hdr_view.resizeSection(_CP_BYTES, 90)
        cp_hdr_view.resizeSection(_CP_COUNT, 60)
        cp_hdr_view.resizeSection(_CP_AVG,   70)
        cp_hdr_view.resizeSection(_CP_PCT,   70)
        cp_hdr_view.setSectionResizeMode(_CP_PATH, QHeaderView.Stretch)

        cp_vbox.addWidget(self._cp_table, stretch=1)
        flame_splitter.addWidget(cp_container)

        flame_splitter.setSizes([280, 220])
        flame_vbox.addWidget(flame_splitter, stretch=1)

        self._tabs.addTab(flame_tab, 'Allocation Flamegraph')

        # ── Tab 3: Call-Chain Memory Ledger ───────────────────────────────
        ledger_tab = QWidget()
        ledger_tab.setStyleSheet(f'background: {BG_DARK};')
        ledger_vbox = QVBoxLayout(ledger_tab)
        ledger_vbox.setContentsMargins(6, 6, 6, 6)
        ledger_vbox.setSpacing(4)

        ledger_ctrl = QWidget()
        ledger_ctrl.setStyleSheet(f'background: {BG_PANEL}; border-radius: 3px;')
        ledger_ctrl_layout = QHBoxLayout(ledger_ctrl)
        ledger_ctrl_layout.setContentsMargins(8, 4, 8, 4)
        ledger_ctrl_layout.setSpacing(8)
        ledger_ctrl_layout.addWidget(QLabel('Thread:'))
        self._ledger_thread_combo = QComboBox()
        self._ledger_thread_combo.setStyleSheet(
            f'background: {BG_DARK}; color: {_INFO_TEXT}; '
            f'border: 1px solid {SEP_COLOR}; font-size: 8pt; padding: 2px;')
        self._ledger_thread_combo.setMinimumWidth(220)
        self._ledger_thread_combo.currentIndexChanged.connect(self._on_ledger_thread_changed)
        ledger_ctrl_layout.addWidget(self._ledger_thread_combo)
        self._ledger_outstanding_only = QCheckBox('Only nodes holding memory')
        self._ledger_outstanding_only.setStyleSheet(f'color: {RED_ERR}; font-size: 8pt;')
        self._ledger_outstanding_only.toggled.connect(self._refresh_ledger_tree)
        ledger_ctrl_layout.addWidget(self._ledger_outstanding_only)
        # Fix 5E: noise filter — hide nodes below a byte threshold
        ledger_ctrl_layout.addWidget(QLabel('Hide <'))
        self._ledger_noise_combo = QComboBox()
        self._ledger_noise_combo.setStyleSheet(
            f'background: {BG_DARK}; color: {_INFO_TEXT}; '
            f'border: 1px solid {SEP_COLOR}; font-size: 8pt; padding: 2px;')
        for label, val in [('0 B (show all)', 0), ('1 K', 1024),
                            ('10 K', 10240), ('100 K', 102400), ('1 M', 1048576)]:
            self._ledger_noise_combo.addItem(label, userData=val)
        self._ledger_noise_combo.currentIndexChanged.connect(self._refresh_ledger_tree)
        ledger_ctrl_layout.addWidget(self._ledger_noise_combo)
        ledger_ctrl_layout.addStretch()
        self._ledger_stats_lbl = QLabel('No data')
        self._ledger_stats_lbl.setStyleSheet(f'color: {DIM_COLOR}; font-size: 8pt;')
        ledger_ctrl_layout.addWidget(self._ledger_stats_lbl)
        ledger_vbox.addWidget(ledger_ctrl)

        self._ledger_ovf_banner = QLabel('')
        self._ledger_ovf_banner.setStyleSheet(
            f'color: {RED_ERR}; font-size: 8pt; font-family: monospace; '
            f'background: #2a0a0a; padding: 3px 8px; border: 1px solid {RED_ERR};')
        self._ledger_ovf_banner.setVisible(False)
        ledger_vbox.addWidget(self._ledger_ovf_banner)

        self._ledger_mode_banner = QLabel(
            '\u2139  Owner view only \u2014 free-site attribution requires firmware '
            'with perf_heap_free_ev (rebuild with updated probe).')
        self._ledger_mode_banner.setStyleSheet(
            f'color: {GOLD}; font-size: 8pt; font-family: monospace; '
            f'background: {BG_PANEL}; padding: 3px 8px;')
        self._ledger_mode_banner.setVisible(False)
        ledger_vbox.addWidget(self._ledger_mode_banner)

        ledger_splitter = QSplitter(Qt.Vertical)
        ledger_splitter.setStyleSheet(
            'QSplitter::handle { background: #555; height: 4px; }'
            'QSplitter::handle:hover { background: #fff; }')

        tree_container = QWidget()
        tree_container.setStyleSheet(f'background: {BG_DARK};')
        tree_vbox = QVBoxLayout(tree_container)
        tree_vbox.setContentsMargins(0, 0, 0, 0)
        tree_vbox.setSpacing(2)
        tree_hdr = QLabel(
            'Call-Chain Memory Ledger  '
            '(outermost function first \u00b7 click column header to sort)')
        tree_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        tree_vbox.addWidget(tree_hdr)

        self._ledger_model = _LedgerTreeModel(self)
        self._ledger_model.set_resolver(self._resolver)

        # QTreeView with the real QAbstractItemModel — provides collapsible branches.
        # Fix 4b: Do NOT style QTreeView::branch with background — that replaces the
        # native expand/collapse arrow painting.  Only set background on ::item.
        _TREE_QSS = (
            f'QTreeView {{ background: {BG_DARK}; color: {TEXT_COLOR}; '
            f'font-family: monospace; font-size: 8pt; border: none; '
            f'gridline-color: {SEP_COLOR}; '
            f'show-decoration-selected: 1; }}'
            f'QTreeView::item {{ padding: 2px 4px; }}'
            f'QTreeView::item:selected {{ background: {BG_PANEL}; color: {GOLD}; }}'
            f'QHeaderView::section {{ background: {BG_PANEL}; color: {DIM_COLOR}; '
            f'font-size: 8pt; font-weight: bold; border: none; '
            f'border-right: 1px solid {SEP_COLOR}; border-bottom: 2px solid {GOLD}; '
            f'padding: 4px 6px; }}'
        )
        self._ledger_table = QTreeView()
        self._ledger_table.setModel(self._ledger_model)
        self._ledger_table.setStyleSheet(_TREE_QSS)
        self._ledger_table.setUniformRowHeights(True)
        self._ledger_table.setAnimated(False)
        self._ledger_table.setAlternatingRowColors(False)
        self._ledger_table.setSelectionBehavior(QTreeView.SelectRows)
        self._ledger_table.setSelectionMode(QTreeView.SingleSelection)
        self._ledger_table.setEditTriggers(QTreeView.NoEditTriggers)
        self._ledger_table.setExpandsOnDoubleClick(True)
        self._ledger_table.setRootIsDecorated(True)
        self._ledger_table.setIndentation(16)
        self._ledger_table.header().setVisible(True)
        self._ledger_table.header().setDefaultSectionSize(80)
        lhdr = self._ledger_table.header()
        lhdr.resizeSection(_LC_ALLOC_SELF,  70)
        lhdr.resizeSection(_LC_ALLOC_INCL,  160)   # wider for bar
        lhdr.resizeSection(_LC_OUTSTANDING, 100)
        lhdr.resizeSection(_LC_RELEASED,    80)
        lhdr.resizeSection(_LC_ALLOCS,      55)
        lhdr.setSectionResizeMode(_LC_CHAIN, QHeaderView.Stretch)
        self._ledger_table.selectionModel().currentChanged.connect(
            self._on_ledger_row_selected)
        tree_vbox.addWidget(self._ledger_table, stretch=1)
        ledger_splitter.addWidget(tree_container)

        detail_container = QWidget()
        detail_container.setStyleSheet(f'background: {BG_DARK};')
        detail_vbox = QVBoxLayout(detail_container)
        detail_vbox.setContentsMargins(0, 0, 0, 0)
        detail_vbox.setSpacing(2)
        detail_hdr = QLabel('Node Detail  (select a row above)')
        detail_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        detail_vbox.addWidget(detail_hdr)
        self._ledger_detail = QTextEdit()
        self._ledger_detail.setReadOnly(True)
        self._ledger_detail.setStyleSheet(
            f'background: {BG_PANEL}; color: {_INFO_TEXT}; '
            f'font-family: monospace; font-size: 9pt; border: none; padding: 6px;')
        self._ledger_detail.setPlaceholderText(
            'Select a row in the Call-Chain tree to see allocation/deallocation details.\n\n'
            'Columns:\n'
            '  Alloc\u2193       \u2014 bytes allocated through this call path (inclusive)\n'
            '  Freed        \u2014 bytes of those allocations later released (inclusive)\n'
            '  OUTSTANDING  \u2014 bytes still held (Alloc \u2212 Freed, \u26a0 = leak risk)\n'
            '  Released     \u2014 bytes this function released via k_free (any owner)\n'
            '  Allocs       \u2014 number of k_malloc calls (inclusive)')
        detail_vbox.addWidget(self._ledger_detail, stretch=1)
        ledger_splitter.addWidget(detail_container)

        ledger_splitter.setSizes([500, 200])
        ledger_vbox.addWidget(ledger_splitter, stretch=1)

        # Fix 5D: companion flat table — "Top Allocation Sites" across all threads
        top_sites_container = QWidget()
        top_sites_container.setStyleSheet(f'background: {BG_DARK};')
        ts_vbox = QVBoxLayout(top_sites_container)
        ts_vbox.setContentsMargins(0, 0, 0, 0)
        ts_vbox.setSpacing(2)
        ts_hdr = QLabel(
            'Top Allocation Sites  '
            '(aggregated across all threads, sorted by outstanding bytes)')
        ts_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        ts_vbox.addWidget(ts_hdr)
        self._top_sites_model = _TopSitesModel(self)
        self._top_sites_table = QTableView()
        self._top_sites_table.setModel(self._top_sites_model)
        self._top_sites_table.setStyleSheet(_TABLE_QSS)
        self._top_sites_table.setSortingEnabled(True)
        self._top_sites_table.setAlternatingRowColors(False)
        self._top_sites_table.setSelectionBehavior(QTableView.SelectRows)
        self._top_sites_table.setSelectionMode(QTableView.SingleSelection)
        self._top_sites_table.setEditTriggers(QTableView.NoEditTriggers)
        self._top_sites_table.verticalHeader().setVisible(False)
        self._top_sites_table.verticalHeader().setDefaultSectionSize(20)
        ts_hdr_view = self._top_sites_table.horizontalHeader()
        ts_hdr_view.resizeSection(0, 80)   # Thread
        ts_hdr_view.resizeSection(2, 80)   # Alloc(incl)
        ts_hdr_view.resizeSection(3, 90)   # Outstanding
        ts_hdr_view.resizeSection(4, 55)   # Allocs
        ts_hdr_view.setSectionResizeMode(1, QHeaderView.Stretch)  # Function
        ts_vbox.addWidget(self._top_sites_table, stretch=1)
        ledger_vbox.addWidget(top_sites_container)
        ledger_vbox.setStretch(ledger_vbox.count() - 2, 3)  # tree gets 3x height
        ledger_vbox.setStretch(ledger_vbox.count() - 1, 1)  # flat table gets 1x

        self._tabs.addTab(ledger_tab, 'Call-Chain Ledger')

        # Ledger state (built lazily on first activation)
        self._ledger = None

        # ── Tab 4: Thread Profiling & CPU Flame Graph ─────────────────────
        combined_tab = QWidget()
        combined_tab.setStyleSheet(f'background: {BG_DARK};')
        combined_vbox = QVBoxLayout(combined_tab)
        combined_vbox.setContentsMargins(6, 6, 6, 6)
        combined_vbox.setSpacing(6)

        # Shared controls: thread selector + stats label
        sel_row = QWidget()
        sel_row.setStyleSheet(f'background: {BG_PANEL}; border-radius: 3px;')
        sel_layout = QHBoxLayout(sel_row)
        sel_layout.setContentsMargins(8, 4, 8, 4)
        sel_layout.setSpacing(8)
        sel_layout.addWidget(QLabel('Thread:'))
        self._thread_combo = QComboBox()
        self._thread_combo.setStyleSheet(
            f'background: {BG_DARK}; color: {_INFO_TEXT}; '
            f'border: 1px solid {SEP_COLOR}; font-size: 8pt; padding: 2px;')
        self._thread_combo.setMinimumWidth(200)
        self._thread_combo.currentIndexChanged.connect(self._on_thread_selected)
        sel_layout.addWidget(self._thread_combo)

        cpu_reset_btn = QPushButton('Reset Zoom')
        cpu_reset_btn.setStyleSheet(
            f'background: {BG_HEADER}; color: {TEXT_COLOR}; '
            f'border: 1px solid {SEP_COLOR}; padding: 3px 8px; font-size: 8pt;')
        cpu_reset_btn.clicked.connect(self._on_cpu_flame_reset_zoom)
        sel_layout.addWidget(cpu_reset_btn)

        sel_layout.addStretch()
        self._prof_stats_lbl = QLabel('No thread profiling data')
        self._prof_stats_lbl.setStyleSheet(f'color: {DIM_COLOR}; font-size: 8pt;')
        sel_layout.addWidget(self._prof_stats_lbl)
        combined_vbox.addWidget(sel_row)

        # Horizontal splitter: Hot Functions (left) + CPU Flame Graph (right)
        h_splitter = QSplitter(Qt.Horizontal)
        h_splitter.setStyleSheet(
            'QSplitter::handle { background: #555; width: 4px; }'
            'QSplitter::handle:hover { background: #fff; }')

        # Left panel: Hot Functions
        hot_widget = QWidget()
        hot_vbox = QVBoxLayout(hot_widget)
        hot_vbox.setContentsMargins(0, 0, 0, 0)
        hot_vbox.setSpacing(3)
        self._hot_hdr = QLabel('Hot Functions  (application functions, kernel noise filtered)')
        self._hot_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        hot_vbox.addWidget(self._hot_hdr)

        # Mode/legend label below header
        self._hot_mode_lbl = QLabel(
            '  % = samples containing this function / total samples  ·  '
            'Application functions only (kernel noise filtered)')
        self._hot_mode_lbl.setStyleSheet(
            f'color: {DIM_COLOR}; font-size: 7pt; font-family: monospace; '
            f'background: {BG_PANEL}; padding: 2px 6px;')
        hot_vbox.addWidget(self._hot_mode_lbl)

        # Hot functions table
        self._hot_model = _HotFunctionsModel(self)
        self._hot_proxy = QSortFilterProxyModel(self)
        self._hot_proxy.setSourceModel(self._hot_model)
        self._hot_proxy.setSortRole(_HF_SORT_ROLE)
        self._hot_table = _make_cp_table(self._hot_proxy)
        self._hot_table.sortByColumn(_HF_SAMPLES, Qt.DescendingOrder)
        hf_hdr = self._hot_table.horizontalHeader()
        hf_hdr.resizeSection(_HF_RANK,    40)
        hf_hdr.resizeSection(_HF_SAMPLES, 65)
        hf_hdr.resizeSection(_HF_PCT,     55)
        hf_hdr.resizeSection(_HF_LOAD,    90)
        hf_hdr.resizeSection(_HF_PC,      80)
        hf_hdr.setSectionResizeMode(_HF_FUNC, QHeaderView.Stretch)
        hot_vbox.addWidget(self._hot_table, stretch=1)
        h_splitter.addWidget(hot_widget)

        # Right panel: CPU Flame Graph
        cpu_fg_container = QWidget()
        cpu_fg_container.setStyleSheet(f'background: {BG_DARK};')
        cpu_fg_vbox = QVBoxLayout(cpu_fg_container)
        cpu_fg_vbox.setContentsMargins(0, 0, 0, 0)
        cpu_fg_vbox.setSpacing(2)
        cpu_fg_hdr = QLabel(
            'CPU Flame Graph  '
            '(width = sample count  \u00b7  bottom = root  \u00b7  top = preemption point  \u00b7  click to zoom)')
        cpu_fg_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px;')
        cpu_fg_vbox.addWidget(cpu_fg_hdr)
        self._cpu_flame_widget = _FlamegraphWidget(cpu_mode=True)
        self._cpu_flame_widget.node_selected.connect(self._on_cpu_flame_node_selected)
        cpu_fg_vbox.addWidget(self._cpu_flame_widget, stretch=1)
        self._cpu_flame_node_lbl = QLabel('')
        self._cpu_flame_node_lbl.setStyleSheet(
            f'color: {_INFO_TEXT}; font-size: 8pt; font-family: monospace; '
            f'background: {BG_PANEL}; padding: 3px 6px;')
        cpu_fg_vbox.addWidget(self._cpu_flame_node_lbl)
        h_splitter.addWidget(cpu_fg_container)

        h_splitter.setSizes([500, 700])
        combined_vbox.addWidget(h_splitter, stretch=1)
        self._tabs.addTab(combined_tab, 'CPU Flame Graph')

        root.addWidget(self._tabs, stretch=1)

        self._proxy.rowsInserted.connect(self._update_count)
        self._proxy.rowsRemoved.connect(self._update_count)
        self._proxy.modelReset.connect(self._update_count)

    # ── Public API ─────────────────────────────────────────────────────────

    def load_trace(self, trace_data: TraceData) -> None:
        self._trace_data = trace_data
        self._is_loaded  = False
        if self.isVisible():
            self._ensure_loaded()

    def set_elf_path(self, path: str) -> None:
        if path and os.path.isfile(path):
            self._elf_edit.setText(path)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._ensure_loaded()

    # ── Private: async loading pipeline ───────────────────────────────────

    def _ensure_loaded(self) -> None:
        """Two-stage load: build records synchronously, then resolve symbols async.

        In live mode only Tab 1 widgets exist; Tab 2/Tab 3 builders are skipped.

        IMPORTANT: resolver.deferred is set True BEFORE any of the
        synchronous builders run (_build_leak_report, _build_thread_profiling
        -> _refresh_hot_functions), because those also call
        resolver.resolve() directly and would otherwise each individually
        block the UI thread for ~1s per cache-miss PC -- this was the real
        remaining cause of the long Heap Profiler open time even after the
        worker's own Pass-2 was batched.  All of these views are rebuilt
        again in _on_symbols_resolved() once the worker's cache is ready, so
        nothing resolved here is lost -- it is simply deferred one frame.
        """
        if self._is_loaded or self._trace_data is None:
            return
        self._is_loaded = True
        self._resolver.deferred = True
        self._build_records()
        self._update_stats()
        self._build_leak_report()
        # Tab 3 (Thread Profiling) widgets are only constructed in post_process mode.
        if self._mode == 'post_process':
            self._build_thread_profiling()
        # Launch async symbol resolution, then build flamegraph on completion
        all_pcs = self._collect_all_pcs()
        if all_pcs:
            self._launch_symbol_worker(all_pcs)
        else:
            # No PCs to resolve -- no worker will run to clear the flag.
            self._resolver.deferred = False
            if self._mode == 'post_process':
                self._build_flamegraph()
                self._build_cpu_flamegraph()
                self._build_ledger()

    def _collect_all_pcs(self) -> List[int]:
        """Collect all unique non-zero PCs from allocation records and CPU samples.

        CPU call-stack samples are only collected in post_process mode because
        Tab 3 (CPU Flame Graph) is not constructed in live mode.
        """
        pcs: set = set()
        for rec in self._all_records:
            pcs.update(pc for pc in rec.frames if pc != 0)
        if self._mode == 'post_process':
            td = self._trace_data
            if td and hasattr(td, 'thread_callstack_events') and td.thread_callstack_events:
                for ts, tidx, depth, pc in td.thread_callstack_events:
                    if pc != 0:
                        pcs.add(pc)
        return list(pcs)

    def _launch_symbol_worker(self, pcs: List[int]) -> None:
        """Start background SymbolResolverWorker.

        Sets resolver.deferred = True for the duration of the worker run so
        that any synchronous view-building code that still calls
        resolver.resolve() directly (e.g. table "Frame 0" column, leak
        report, call-stack panel) does NOT spawn its own addr2line process
        on the caller's thread — each such call costs ~1s (DWARF re-parse)
        and would freeze the UI exactly as long as the number of distinct
        cache-miss PCs it happens to touch.  Those views are rebuilt again
        in _on_symbols_resolved() once the batch cache is populated, so no
        symbol is lost — it just resolves one frame later than before.
        """
        if self._symbol_worker and self._symbol_worker.isRunning():
            self._symbol_worker.quit()
            self._symbol_worker.wait(2000)

        elf = self._resolver.elf_path
        self._resolver.deferred = True
        self._symbol_worker = SymbolResolverWorker(elf, pcs, parent=self)
        self._symbol_worker.progress.connect(self._on_symbol_progress)
        self._symbol_worker.finished.connect(self._on_symbols_resolved)

        n = len(pcs)
        self._progress_lbl.setText(f'Resolving symbols\u2026 0/{n}')
        self._progress_lbl.setVisible(True)
        self._symbol_worker.start()

    def _on_symbol_progress(self, done: int, total: int) -> None:
        self._progress_lbl.setText(f'Resolving symbols\u2026 {done}/{total}')

    def _on_symbols_resolved(self) -> None:
        """Called when SymbolResolverWorker finishes."""
        if self._symbol_worker is None:
            return
        self._resolver.deferred = False
        cache: Dict[int, str] = self._symbol_worker.get_result()
        self._resolver.populate_cache(cache)
        self._hier_cache = {}   # invalidate: symbol names changed
        # Populate resolved_frames for every record
        for rec in self._all_records:
            rec.resolved_frames = [
                cache.get(pc, f'0x{pc:08x}') for pc in rec.frames
            ]
        summary = self._resolver.resolution_summary()
        if summary:
            self._progress_lbl.setText(summary)
            self._progress_lbl.setVisible(True)
        else:
            self._progress_lbl.setVisible(False)
        # Notify MainWindow so it can sync the ELF path to the CPU Dashboard
        # resolver.  This allows the Thread State Canvas call timeline tooltip
        # to resolve function names without requiring the user to also set the
        # ELF path via File → Set ELF path… in the main window.
        if self._resolver.elf_path:
            self.elf_resolved.emit(self._resolver.elf_path)
        # Refresh all views that depend on resolved symbols
        self._model.beginResetModel()
        self._model.endResetModel()
        self._build_leak_report()
        if self._mode == 'post_process':
            self._build_flamegraph()
            self._build_cpu_flamegraph()
            self._build_ledger()
            self._refresh_hot_functions(
                self._thread_combo.currentData()
                if self._thread_combo.currentData() is not None else -1
            )
        idx = self._table.currentIndex()
        if idx.isValid():
            self._on_row_selected(idx, idx)

    # ── Private — record building ──────────────────────────────────────────


    def _build_thread_hierarchy(self, tid: int) -> list:
        """Build an aggregated 5-level call hierarchy for a thread.

        Reuses _build_flame_tree() on the subset of AllocRecords belonging to
        this thread, then walks the dominant path (highest total_bytes child at
        each level) up to MAX_LEVELS deep.

        Returns a list of dicts, one per level (outermost first):
            [{'level': int, 'name': str, 'own_bytes': int,
              'total_bytes': int, 'count': int}, ...]

        Results are cached by tid and invalidated when records or symbols change.
        """
        MAX_LEVELS = 5

        if tid in self._hier_cache:
            return self._hier_cache[tid]

        records = [r for r in self._all_records if r.tid == tid]
        if not records:
            self._hier_cache[tid] = []
            return []

        root = _build_flame_tree(records, self._resolver)

        # Walk the dominant path, skipping the synthetic root (pc=0)
        levels = []
        node = root
        depth = 0

        while node.pc == 0 and node.children:
            node = max(node.children.values(), key=lambda n: n.total_bytes)

        while node is not None and depth < MAX_LEVELS:
            own = node.total_bytes - sum(c.total_bytes for c in node.children.values())
            levels.append({
                'level':       depth + 1,
                'name':        self._resolver.resolve(node.pc) if node.pc != 0 else node.name,
                'own_bytes':   own,
                'total_bytes': node.total_bytes,
                'count':       node.count,
            })
            depth += 1
            if node.children:
                node = max(node.children.values(), key=lambda n: n.total_bytes)
            else:
                break

        self._hier_cache[tid] = levels
        return levels

    def _build_records(self) -> None:
        if self._trace_data is None:
            return

        td = self._trace_data
        if not td.has_callstack_data():
            self._stats_lbl.setText(
                'No call stack data — rebuild with CONFIG_FRAME_POINTER=y')
            self._model.load([])
            return

        tid_to_idx = td._build_tid_to_idx()

        def _tid_name(tid: int) -> str:
            idx = tid_to_idx.get(tid)
            return td.thread_name_map.get(idx, f'tid_0x{tid:08x}') \
                   if idx is not None else f'tid_0x{tid:08x}'

        seq_to_alloc: Dict[int, tuple] = {}

        # ── Fix 1 + Blocker 3: use seq-bound events for order-independent join ──
        #
        # New firmware emits three seq-bound events per allocation:
        #   perf_heap_alloc_seq(seq, ptr)   — seq → ptr
        #   perf_heap_alloc_sz (seq, size)  — seq → size  (Blocker 3 fix)
        #   perf_heap_alloc_tid(seq, tid)   — seq → tid   (Fix 1: SMP race fix)
        #
        # When all three are present, every field is bound to seq in the probe's
        # own arguments — no positional zip needed, immune to SMP interleaving.
        # Falls back gracefully for old traces that lack one or both events.
        seq_sizes = td.seq_to_size   # {seq: size} — empty for old traces
        seq_tids  = td.seq_to_tid    # {seq: tid}  — empty for old traces

        if seq_sizes and seq_tids:
            # ── Fully seq-bound path (new firmware) ──────────────────────────
            # All three fields come from seq-keyed events.  The alloc event
            # stream is only needed for the timestamp.
            alloc_evs = sorted(td.thread_heap_alloc_events, key=lambda e: e[0])
            seq_evs   = sorted(td.events.get('perf_heap_alloc_seq', []), key=lambda e: e[0])
            seq_idx = 0
            for ts, _tid_unused, _size_unused in alloc_evs:
                while seq_idx < len(seq_evs) and seq_evs[seq_idx][0] < ts - 0.001:
                    seq_idx += 1
                if seq_idx < len(seq_evs):
                    seq_ts, seq_packed, ptr = seq_evs[seq_idx]
                    seq  = seq_packed & 0x00FFFFFF
                    size = seq_sizes.get(seq, _size_unused)
                    tid  = seq_tids.get(seq, _tid_unused & 0xFFFFFFFF)
                    seq_to_alloc[seq] = (ts, tid, size)
                    seq_idx += 1

        elif seq_sizes:
            # ── Partial fix (Blocker 3 only, no Fix 1) ───────────────────────
            # Size is exact; tid still comes from the positional zip.
            alloc_evs = sorted(td.thread_heap_alloc_events, key=lambda e: e[0])
            seq_evs   = sorted(td.events.get('perf_heap_alloc_seq', []), key=lambda e: e[0])
            seq_idx = 0
            for ts, tid, _size_unused in alloc_evs:
                while seq_idx < len(seq_evs) and seq_evs[seq_idx][0] < ts - 0.001:
                    seq_idx += 1
                if seq_idx < len(seq_evs):
                    seq_ts, seq_packed, ptr = seq_evs[seq_idx]
                    seq  = seq_packed & 0x00FFFFFF
                    size = seq_sizes.get(seq, _size_unused)
                    seq_to_alloc[seq] = (ts, tid & 0xFFFFFFFF, size)
                    seq_idx += 1

        else:
            # ── Legacy path (old traces without seq-bound events) ─────────────
            alloc_evs = sorted(td.thread_heap_alloc_events, key=lambda e: e[0])
            seq_evs   = sorted(td.events.get('perf_heap_alloc_seq', []), key=lambda e: e[0])
            seq_idx = 0
            for ts, tid, size in alloc_evs:
                while seq_idx < len(seq_evs) and seq_evs[seq_idx][0] < ts - 0.001:
                    seq_idx += 1
                if seq_idx < len(seq_evs):
                    seq_ts, seq_packed, ptr = seq_evs[seq_idx]
                    seq = seq_packed & 0x00FFFFFF
                    seq_to_alloc[seq] = (ts, tid & 0xFFFFFFFF, size)
                    seq_idx += 1

        records = []
        for seq, frames in td.alloc_callstacks.items():
            alloc_info = seq_to_alloc.get(seq)
            if alloc_info is None:
                continue
            ts, tid, size = alloc_info
            tid_name = _tid_name(tid)
            thread_idx = tid_to_idx.get(tid, 0)
            records.append(AllocRecord(
                seq=seq, ts=ts, tid=tid, tid_name=tid_name,
                size=size, frames=[f for f in frames if f != 0],
                leaked=False, thread_idx=thread_idx,
            ))

        # ── Compute leaked status ─────────────────────────────────────────────
        # Two paths:
        #   Exact (new firmware): use perf_heap_free_ev seq-based pairing.
        #     An allocation is leaked iff its seq never appears in a free event.
        #     This is O(N) and 100% accurate.
        #   Heuristic (old firmware): per-thread alloc-total minus free-total,
        #     then mark the newest allocations as leaked.  Less accurate but
        #     backward compatible.
        if td.has_free_attribution():
            # Exact path: build set of freed seqs from perf_heap_free_ev
            _SEQ_NONE_VAL = 0x00FFFFFF
            freed_seqs = {
                seq for (_, seq, _, _) in td.free_site_events
                if seq != _SEQ_NONE_VAL
            }
            for rec in records:
                rec.leaked = rec.seq not in freed_seqs
        else:
            # Heuristic path (backward compatible with old traces)
            alloc_by_tid: Dict[int, int] = defaultdict(int)
            free_by_tid:  Dict[int, int] = defaultdict(int)
            for ts_ev, tid_ev, size_ev in td.thread_heap_alloc_events:
                alloc_by_tid[tid_ev & 0xFFFFFFFF] += size_ev
            for ts_ev, tid_ev, size_ev in td.thread_heap_free_events:
                if size_ev > 0:
                    free_by_tid[tid_ev & 0xFFFFFFFF] += size_ev

            leaked_tids = {
                tid_k for tid_k, alloc_total in alloc_by_tid.items()
                if max(0, alloc_total - free_by_tid.get(tid_k, 0)) > 0
            }

            if leaked_tids:
                by_tid_recs: Dict[int, list] = defaultdict(list)
                for rec in records:
                    by_tid_recs[rec.tid].append(rec)
                for tid_k in leaked_tids:
                    outstanding = max(0, alloc_by_tid[tid_k] - free_by_tid.get(tid_k, 0))
                    tid_recs = sorted(by_tid_recs.get(tid_k, []),
                                      key=lambda r: r.ts, reverse=True)
                    remaining = outstanding
                    for rec in tid_recs:
                        if remaining <= 0:
                            break
                        rec.leaked = True
                        remaining -= rec.size

        records.sort(key=lambda r: r.ts)
        self._all_records = records
        self._hier_cache  = {}   # invalidate on new records
        self._model.load(records)

    def _update_stats(self) -> None:
        if not self._all_records:
            self._stats_lbl.setText('No call stack data')
            return
        total       = len(self._all_records)
        total_bytes = sum(r.size for r in self._all_records)
        leaked      = sum(1 for r in self._all_records if r.leaked)
        self._stats_lbl.setText(
            f'{total:,} allocations  |  {_fmt_bytes(total_bytes)} total  |  '
            f'{leaked} leaked')

    # ── Private — leak report ──────────────────────────────────────────────

    def _build_leak_report(self) -> None:
        if self._trace_data is None:
            return

        td = self._trace_data
        peak = td.thread_heap_peak
        if not peak:
            self._leak_text.setPlainText('No per-thread heap data available.')
            return

        tid_to_idx = td._build_tid_to_idx()

        def _tid_name(tid: int) -> str:
            idx = tid_to_idx.get(tid)
            return td.thread_name_map.get(idx, f'tid_0x{tid:08x}') \
                   if idx is not None else f'tid_0x{tid:08x}'

        alloc_by_tid: Dict[int, int] = defaultdict(int)
        free_by_tid:  Dict[int, int] = defaultdict(int)
        for ts, tid, size in td.thread_heap_alloc_events:
            alloc_by_tid[tid & 0xFFFFFFFF] += size
        for ts, tid, size in td.thread_heap_free_events:
            if size > 0:
                free_by_tid[tid & 0xFFFFFFFF] += size

        leaked_tid_list = [
            tid for tid, alloc_total in sorted(alloc_by_tid.items(), key=lambda x: -x[1])
            if max(0, alloc_total - free_by_tid.get(tid, 0)) > 0
        ]

        self._leak_thread_combo.blockSignals(True)
        self._leak_thread_combo.clear()
        self._leak_thread_combo.addItem('All leaked threads', userData=None)
        for tid in leaked_tid_list:
            name        = _tid_name(tid)
            outstanding = max(0, alloc_by_tid[tid] - free_by_tid.get(tid, 0))
            self._leak_thread_combo.addItem(
                f'{name}  ({_fmt_bytes(outstanding)} outstanding)', userData=tid)
        self._leak_thread_combo.blockSignals(False)

        self._render_leak_report(leaked_tid_list, alloc_by_tid, free_by_tid, _tid_name)

    def _render_leak_report(self, tid_list, alloc_by_tid, free_by_tid, tid_name_fn) -> None:
        lines = []
        has_leaks = False
        for tid in tid_list:
            alloc_total = alloc_by_tid[tid]
            freed       = free_by_tid.get(tid, 0)
            outstanding = max(0, alloc_total - freed)
            if outstanding > 0:
                has_leaks = True
                name = tid_name_fn(tid)
                lines.append(
                    f'\u26a0  {name:<24}  outstanding: {_fmt_bytes(outstanding)}'
                    f'  (allocated: {_fmt_bytes(alloc_total)}, freed: {_fmt_bytes(freed)})')
                leaked_recs = [r for r in self._all_records
                               if r.tid == tid and r.leaked and r.frames][:5]
                for rec in leaked_recs:
                    lines.append(f'     seq={rec.seq}  size={_fmt_bytes(rec.size)}  t={fmt_time(rec.ts)}')
                    for d, pc in enumerate(rec.frames[:4]):
                        if pc:
                            resolved = self._resolver.resolve(pc)
                            lines.append(f'       [{d}] {resolved}')
                if leaked_recs:
                    lines.append('')
        if has_leaks:
            self._leak_text.setPlainText('\n'.join(lines))
        else:
            self._leak_text.setPlainText(
                '\u2713  No outstanding allocations detected at trace end.\n'
                '   All k_malloc() calls have matching k_free() calls.')

    def _on_leak_thread_changed(self, index: int) -> None:
        if self._trace_data is None:
            return
        td = self._trace_data
        tid_to_idx = td._build_tid_to_idx()

        def _tid_name(tid: int) -> str:
            idx = tid_to_idx.get(tid)
            return td.thread_name_map.get(idx, f'tid_0x{tid:08x}') \
                   if idx is not None else f'tid_0x{tid:08x}'

        alloc_by_tid: Dict[int, int] = defaultdict(int)
        free_by_tid:  Dict[int, int] = defaultdict(int)
        for ts, tid, size in td.thread_heap_alloc_events:
            alloc_by_tid[tid & 0xFFFFFFFF] += size
        for ts, tid, size in td.thread_heap_free_events:
            if size > 0:
                free_by_tid[tid & 0xFFFFFFFF] += size

        selected_tid = self._leak_thread_combo.itemData(index)
        if selected_tid is None:
            tid_list = [
                tid for tid, alloc_total in sorted(alloc_by_tid.items(), key=lambda x: -x[1])
                if max(0, alloc_total - free_by_tid.get(tid, 0)) > 0
            ]
        else:
            tid_list = [selected_tid]

        self._render_leak_report(tid_list, alloc_by_tid, free_by_tid, _tid_name)

    # ── Private — ELF / filter ─────────────────────────────────────────────

    def _on_elf_changed(self, path: str) -> None:
        path = path.strip()
        self._resolver.set_elf(path)
        if path:
            err = self._resolver.validate()
            if err:
                self._progress_lbl.setText(f'⚠ ELF: {err}')
                self._progress_lbl.setVisible(True)
            else:
                self._progress_lbl.setVisible(False)

    def _browse_elf(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, 'Select zephyr.elf', '', 'ELF files (*.elf);;All files (*.*)')
        if path:
            self._elf_edit.setText(path)

    def _resolve_all(self) -> None:
        """Resolve all PC addresses and refresh all views.

        Validates the ELF before launching the worker.
        Tab 2/Tab 3 builders are only invoked in post_process mode.
        """
        err = self._resolver.validate()
        if err:
            self._progress_lbl.setText(f'⚠ {err}')
            self._progress_lbl.setVisible(True)
            return
        all_pcs = self._collect_all_pcs()
        if all_pcs:
            self._launch_symbol_worker(all_pcs)
        else:
            self._model.beginResetModel()
            self._model.endResetModel()
            self._build_leak_report()
            if self._mode == 'post_process':
                self._build_flamegraph()
                self._build_cpu_flamegraph()
                self._refresh_hot_functions(
                    self._thread_combo.currentData()
                    if self._thread_combo.currentData() is not None else -1
                )
            idx = self._table.currentIndex()
            if idx.isValid():
                self._on_row_selected(idx, idx)

    def _apply_filter(self) -> None:
        text        = self._search_edit.text().strip()
        leaked_only = self._leaked_only.isChecked()
        if leaked_only:
            self._proxy.setFilterKeyColumn(_COL_LEAKED)
            self._proxy.setFilterFixedString('LEAKED')
        elif text:
            self._proxy.setFilterKeyColumn(-1)
            self._proxy.setFilterFixedString(text)
        else:
            self._proxy.setFilterKeyColumn(-1)
            self._proxy.setFilterFixedString('')

    # ── Private — allocation table selection ──────────────────────────────

    def _on_row_selected(self, current, previous) -> None:
        if not current.isValid():
            return
        src_idx = self._proxy.mapToSource(current)
        rec = self._model.get_record(src_idx.row())
        if rec is None:
            return
        self._show_callstack(rec)

    def _show_callstack(self, rec: AllocRecord) -> None:
        """Display call stack as colorful HTML with responsive table."""
        import html as _html

        def _e(s: str) -> str:
            return _html.escape(str(s))

        # Color palette
        CG  = '#e3b341'   # gold   — headers, frame numbers
        CB  = '#58a6ff'   # blue   — function names
        CGR = '#3fb950'   # green  — locations, size
        CR  = '#f85149'   # red    — alloc site, leaked
        CD  = '#8b949e'   # dim    — labels, PC, arrows
        CO  = '#f0883e'   # orange — k_malloc
        CBG = '#161b22'   # bg panel
        CBR = '#30363d'   # border
        CH  = '#21262d'   # header row bg
        CR0 = '#1a0a0a'   # alloc site row bg (reddish)
        CR1 = '#161b22'   # even row bg
        CR2 = '#1c2128'   # odd row bg

        leaked_color = CR if rec.leaked else CGR
        leaked_text  = 'YES &#9888;' if rec.leaked else 'no'

        html = f"""<div style='font-family:monospace;font-size:9pt;
                               color:#e6edf3;padding:6px;'>

<!-- Allocation Info -->
<div style='background:{CBG};border:1px solid {CBR};border-radius:4px;
            padding:10px 14px;margin-bottom:14px;'>
  <span style='color:{CG};font-weight:bold;font-size:10pt;'>
    Allocation #{_e(rec.seq)}
  </span><br><br>
  <table style='border-collapse:collapse;'>
    <tr>
      <td style='color:{CD};padding:3px 14px 3px 0;'>Thread</td>
      <td style='color:{CB};font-weight:bold;'>{_e(rec.tid_name)}</td>
      <td style='color:{CD};padding-left:14px;font-size:8pt;'>
        tid=0x{rec.tid:08x}
      </td>
    </tr>
    <tr>
      <td style='color:{CD};padding:3px 14px 3px 0;'>Size</td>
      <td style='color:{CGR};font-weight:bold;'>{_e(_fmt_bytes(rec.size))}</td>
    </tr>
    <tr>
      <td style='color:{CD};padding:3px 14px 3px 0;'>Time</td>
      <td style='color:#e6edf3;'>{_e(fmt_time(rec.ts))}</td>
    </tr>
    <tr>
      <td style='color:{CD};padding:3px 14px 3px 0;'>Leaked</td>
      <td style='color:{leaked_color};font-weight:bold;'>{leaked_text}</td>
    </tr>
  </table>
</div>"""


        # ── Section B: Aggregated per-thread call hierarchy ──────────────────
        hier = self._build_thread_hierarchy(rec.tid)
        if hier:
            html += (
                "<div style='margin-bottom:14px;'>"
                f"<span style='color:{CG};font-weight:bold;'>"
                f"Call Hierarchy &mdash; {_e(rec.tid_name)}"
                "</span>"
                f"<span style='color:{CD};font-size:8pt;'>"
                "&nbsp;(aggregated across all allocations for this thread)"
                "</span><br><br>"
                "<table style='border-collapse:collapse;margin-left:10px;width:100%;'>"
                f"<tr style='background:{CH};'>"
                f"<td style='color:{CD};padding:3px 10px;font-size:8pt;'>Level</td>"
                f"<td style='color:{CD};padding:3px 10px;font-size:8pt;'>Function</td>"
                f"<td style='color:{CD};padding:3px 10px;font-size:8pt;'>Own</td>"
                f"<td style='color:{CD};padding:3px 10px;font-size:8pt;'>Total</td>"
                f"<td style='color:{CD};padding:3px 10px;font-size:8pt;'>Allocs</td>"
                "</tr>"
            )
            for entry in hier:
                lvl    = entry['level']
                fname  = entry['name']
                own    = entry['own_bytes']
                tot    = entry['total_bytes']
                cnt    = entry['count']
                prefix    = '&nbsp;&nbsp;&nbsp;&nbsp;' * (lvl - 1)
                connector = '&#9492;&#9472;&nbsp;' if lvl > 1 else ''
                fc     = CR if own > 0 else CD
                bg     = CR0 if lvl == 1 else (CR1 if lvl % 2 == 0 else CR2)
                own_str = _fmt_bytes(own) if own > 0 else f"<span style='color:{CD}'>&#8212;</span>"
                html += (
                    f"<tr style='background:{bg};'>"
                    f"<td style='color:{CD};padding:4px 10px;white-space:nowrap;'>L{lvl}</td>"
                    f"<td style='color:{fc};padding:4px 10px;'>{prefix}{connector}{_e(fname)}</td>"
                    f"<td style='color:{CGR};padding:4px 10px;white-space:nowrap;'>{own_str}</td>"
                    f"<td style='color:{CB};padding:4px 10px;white-space:nowrap;'>{_e(_fmt_bytes(tot))}</td>"
                    f"<td style='color:{CD};padding:4px 10px;'>{cnt}</td>"
                    "</tr>"
                )
            html += "</table></div>"

        # ── Section A: This allocation's exact call chain ─────────────────────
        if not rec.frames:
            html += f"""
<div style='color:{CD};padding:8px;'>
  No call stack data &mdash; rebuild with CONFIG_FRAME_POINTER=y
</div></div>"""
            self._cs_text.setHtml(html)
            return

        # Resolve all frames
        resolved = []
        for pc in rec.frames:
            if pc == 0:
                break
            full = self._resolver.resolve(pc)
            if '(' in full:
                func = full[:full.index('(')].strip()
                loc  = full[full.index('(') + 1:].rstrip(')')
            else:
                func = full.strip()
                loc  = ''
            resolved.append((pc, func, loc))

        n = len(resolved)

        # Section 1: Call Chain
        html += f"""
<!-- Call Chain -->
<div style='margin-bottom:14px;'>
  <span style='color:{CG};font-weight:bold;'>Call Chain</span>
  <span style='color:{CD};font-size:8pt;'>
    &nbsp;(outermost &rarr; allocation site &rarr; k_malloc)
  </span><br><br>
  <table style='border-collapse:collapse;margin-left:10px;'>"""

        for i in range(n - 1, -1, -1):
            pc, func, loc = resolved[i]
            fc = CR if i == 0 else CB
            lc = CR if i == 0 else CD
            fw = 'bold' if i == 0 else 'normal'
            note = (f'&nbsp;<span style="color:{CR};font-size:8pt;">'
                    f'&larr; allocation site</span>') if i == 0 else ''
            html += f"""
    <tr>
      <td style='color:{lc};padding:4px 14px 4px 0;white-space:nowrap;'>
        [Frame {i}]
      </td>
      <td style='color:{fc};font-weight:{fw};padding:4px 0;'>
        {_e(func)}{note}
      </td>
    </tr>
    <tr>
      <td></td>
      <td style='color:{CD};padding:1px 0;font-size:11pt;'>&darr;</td>
    </tr>"""

        html += f"""
    <tr>
      <td style='color:{CD};padding:4px 14px 4px 0;white-space:nowrap;'>
        [k_malloc]
      </td>
      <td style='color:{CO};font-weight:bold;padding:4px 0;'>
        k_malloc({_e(_fmt_bytes(rec.size))})
      </td>
    </tr>
  </table>
</div>

<hr style='border:none;border-top:1px solid {CBR};margin:10px 0;'>

<!-- Detailed Table -->
<div>
  <span style='color:{CG};font-weight:bold;'>Detailed Call Stack</span>
  <br><br>
  <table style='width:100%;border-collapse:collapse;'>
    <thead>
      <tr style='background:{CH};border-bottom:2px solid {CG};'>
        <th style='color:{CG};text-align:left;padding:7px 10px;
                   width:55px;white-space:nowrap;'>Frame</th>
        <th style='color:{CG};text-align:left;padding:7px 10px;'>Function</th>
        <th style='color:{CG};text-align:left;padding:7px 10px;'>Location</th>
      </tr>
    </thead>
    <tbody>"""

        for d, (pc, func, loc) in enumerate(resolved):
            is0    = (d == 0)
            row_bg = CR0 if is0 else (CR1 if d % 2 == 0 else CR2)
            fc     = CR  if is0 else CB
            frc    = CR  if is0 else CG
            fw     = 'bold' if is0 else 'normal'
            badge  = (f'&nbsp;<span style="background:{CR};color:#fff;'
                      f'font-size:7pt;padding:1px 5px;border-radius:2px;">'
                      f'alloc site</span>') if is0 else ''
            sep    = (f'<tr style="background:{row_bg};">'
                      f'<td></td>'
                      f'<td colspan="2" style="color:{CD};padding:2px 10px 7px;'
                      f'font-size:8pt;">&uarr; called by</td></tr>') if d < n - 1 else ''

            html += f"""
      <tr style='background:{row_bg};border-bottom:1px solid {CBR};'>
        <td style='color:{frc};font-weight:bold;padding:9px 10px;
                   vertical-align:top;white-space:nowrap;'>[{d}]</td>
        <td style='padding:9px 10px;vertical-align:top;'>
          <span style='color:{fc};font-weight:{fw};'>{_e(func)}</span>{badge}
          <br>
          <span style='color:{CD};font-size:8pt;'>PC: 0x{pc:08x}</span>
        </td>
        <td style='color:{CGR};padding:9px 10px;vertical-align:top;
                   font-size:8pt;word-break:break-all;'>{_e(loc)}</td>
      </tr>
      {sep}"""

        html += """
    </tbody>
  </table>
</div>

</div>"""

        self._cs_text.setHtml(html)

    def _update_count(self) -> None:
        n     = self._proxy.rowCount()
        total = len(self._all_records)
        self._count_lbl.setText(f'{n:,} / {total:,} allocations shown')

    # ── Private — thread profiling (Tab 3) ────────────────────────────────

    def _build_thread_profiling(self) -> None:
        if self._trace_data is None:
            return
        td = self._trace_data
        if not td.has_thread_callstack_data():
            self._prof_stats_lbl.setText(
                'No data — rebuild with CONFIG_FRAME_POINTER=y')
            self._hot_model.load([], 1)
            self._hot_mode_lbl.setText(
                '  No thread call stack data.  '
                'Rebuild firmware with CONFIG_FRAME_POINTER=y and recapture the trace.')
            return

        self._thread_combo.blockSignals(True)
        self._thread_combo.clear()
        self._thread_combo.addItem('All threads', userData=-1)
        for tidx in sorted(td.thread_name_map.keys()):
            name = td.thread_name_map[tidx]
            self._thread_combo.addItem(f'{name}  (idx={tidx})', userData=tidx)
        self._thread_combo.blockSignals(False)

        sample_ts = sorted(set(
            ts for ts, tidx, depth, pc in td.thread_callstack_events
            if depth == 0
        ))
        n_samples = len(sample_ts)
        n_threads = len(set(tidx for _, tidx, _, _ in td.thread_callstack_events))
        # Compute the actual sampling interval empirically from consecutive
        # sample timestamps (median delta), rather than a hardcoded value —
        # the real interval is a firmware Kconfig setting
        # (CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS) that is not present
        # anywhere in the trace data itself.
        if len(sample_ts) >= 2:
            deltas = sorted(b - a for a, b in zip(sample_ts, sample_ts[1:]) if b > a)
            median_delta = deltas[len(deltas) // 2] if deltas else 0.0
            interval_str = f'~{median_delta * 1000:.0f}ms'
        else:
            interval_str = 'unknown'
        self._prof_stats_lbl.setText(
            f'{n_samples:,} samples  |  {n_threads} threads  |  interval: {interval_str}')

        self._refresh_hot_functions(-1)

    def _refresh_hot_functions(self, thread_idx: int) -> None:
        if self._trace_data is None:
            return
        td = self._trace_data
        hot = td.hot_functions(
            thread_idx if thread_idx >= 0 else None,
            exclusive=False)
        if not hot:
            self._hot_model.load([], 1)
            self._hot_mode_lbl.setText('  No hot function data.')
            return

        from collections import defaultdict as _dd
        merged_counts = _dd(int)
        merged_pc     = {}
        for pc, count in hot:
            resolved = self._resolver.resolve(pc)
            func = resolved.split('(')[0].strip()
            if not func or func.startswith('$') or func == '??':
                continue
            if '/zephyr/' in resolved or 'kernel/' in resolved or 'arch/' in resolved or 'include/zephyr' in resolved:
                continue
            merged_counts[func] += count
            if func not in merged_pc:
                merged_pc[func] = pc

        if not merged_counts:
            self._hot_model.load([], 1)
            self._hot_mode_lbl.setText('  No hot application functions detected.')
            return

        sorted_hot = sorted(merged_counts.items(), key=lambda x: -x[1])[:20]

        total_samples = len(set(
            (round(ts, 2), tidx)
            for ts, tidx, depth, pc in td.thread_callstack_events
            if (thread_idx < 0 or tidx == thread_idx)
        ))
        total_denom = max(total_samples, 1)
        max_count = sorted_hot[0][1] if sorted_hot else 1

        rows = []
        for rank, (func, count) in enumerate(sorted_hot, 1):
            pct    = count * 100.0 / total_denom
            pc     = merged_pc.get(func, 0)
            bar    = _make_bar(count, max_count)
            pc_hex = f'0x{pc:08x}'
            rows.append((rank, func, count, pct, bar, pc_hex))

        self._hot_model.load(rows, max_count)
        self._hot_mode_lbl.setText(
            f'  % = samples / total ({total_samples:,})  ·  '
            f'Application functions only  ·  {len(rows)} functions shown')

    def _on_thread_selected(self, index: int) -> None:
        if self._trace_data is None:
            return
        thread_idx = self._thread_combo.itemData(index)
        if thread_idx is None:
            return
        self._refresh_hot_functions(thread_idx)
        self._refresh_cpu_flamegraph()

    # ── Private — flamegraph (Tab 2) ──────────────────────────────────────

    def _build_flamegraph(self) -> None:
        """Build flamegraph and call path table from current records."""
        if self._trace_data is None:
            self._flame_widget.set_root(None)
            self._cp_model.load([])
            return

        # Populate thread filter combo (first time only — preserve selection)
        if self._flame_thread_combo.count() == 0:
            self._flame_thread_combo.blockSignals(True)
            self._flame_thread_combo.clear()
            self._flame_thread_combo.addItem('All threads', userData=None)
            seen_tids: dict = {}
            for rec in self._all_records:
                if rec.tid not in seen_tids:
                    seen_tids[rec.tid] = rec.tid_name
            for tid, name in sorted(seen_tids.items(), key=lambda x: x[1]):
                self._flame_thread_combo.addItem(name, userData=tid)
            self._flame_thread_combo.blockSignals(False)

        self._refresh_flamegraph()

    def _refresh_flamegraph(self) -> None:
        """Rebuild flamegraph for the currently selected thread filter."""
        selected_tid = self._flame_thread_combo.currentData()
        if selected_tid is None:
            records = self._all_records
        else:
            records = [r for r in self._all_records if r.tid == selected_tid]

        if not records:
            self._flame_widget.set_root(None)
            self._cp_model.load([])
            self._flame_stats_lbl.setText('No data for selected thread')
            return

        root = _build_flame_tree(records, self._resolver)
        self._flame_widget.set_root(root)

        total_bytes = sum(r.size for r in records)
        self._flame_stats_lbl.setText(
            f'{len(records):,} allocs  \u00b7  {_fmt_bytes(total_bytes)} total  '
            f'\u00b7  {len(set(tuple(r.frames) for r in records))} unique paths')

        self._build_call_path_table(records, total_bytes)

    def _build_call_path_table(self, records: List[AllocRecord],
                                total_bytes: int) -> None:
        """Aggregate allocations by unique call path and populate the table.

        Each unique call path (tuple of PC addresses) gets one row showing:
          - Human-readable path string: Frame0 → Frame1 → Frame2 → ...
          - Total bytes allocated through this path
          - Number of allocations
          - Average allocation size
          - Percentage of total bytes
        """
        path_stats: Dict[tuple, dict] = {}
        for rec in records:
            path = tuple(f for f in rec.frames if f != 0)
            if path not in path_stats:
                path_stats[path] = {'bytes': 0, 'count': 0}
            path_stats[path]['bytes'] += rec.size
            path_stats[path]['count'] += 1

        rows = []
        for path, stats in sorted(path_stats.items(), key=lambda x: -x[1]['bytes']):
            parts = []
            for pc in path:
                name = self._resolver.resolve(pc)
                func = name.split('(')[0].strip()
                if len(func) > 40:
                    func = func[:37] + '...'
                parts.append(func)
            path_str = '  \u2192  '.join(parts) if parts else '(no frames)'

            b   = stats['bytes']
            c   = stats['count']
            avg = b // max(c, 1)
            pct = b * 100.0 / max(total_bytes, 1)
            rows.append((path_str, b, c, avg, pct))

        self._cp_model.load(rows)
        self._cp_table.sortByColumn(_CP_BYTES, Qt.DescendingOrder)

    def _on_flame_thread_changed(self, index: int) -> None:
        self._refresh_flamegraph()

    def _on_flame_reset_zoom(self) -> None:
        self._flame_widget.reset_zoom()

    def _on_flame_node_selected(self, node: _FlameNode) -> None:
        if node is None:
            self._flame_node_lbl.setText('')
            return
        root_bytes = (self._flame_widget._view_root.total_bytes
                      if self._flame_widget._view_root else 1)
        pct = node.total_bytes * 100.0 / max(root_bytes, 1)
        avg = node.total_bytes // max(node.count, 1)
        self._flame_node_lbl.setText(
            f'Selected: {node.name}  \u00b7  '
            f'{_fmt_bytes(node.total_bytes)} ({pct:.1f}%)  \u00b7  '
            f'{node.count} allocs  \u00b7  avg {_fmt_bytes(avg)}  \u00b7  '
            f'PC: 0x{node.pc:08x}  \u00b7  '
            f'{"click to zoom in" if node.children else "leaf node"}')

    # ── Private — CPU flame graph (Tab 3) ─────────────────────────────────

    def _build_cpu_flamegraph(self) -> None:
        if self._trace_data is None:
            self._cpu_flame_widget.set_root(None)
            return
        td = self._trace_data
        if not td.has_thread_callstack_data():
            self._cpu_flame_widget.set_root(None)
            return
        self._refresh_cpu_flamegraph()

    def _refresh_cpu_flamegraph(self) -> None:
        if self._trace_data is None:
            return
        td = self._trace_data
        thread_idx = self._thread_combo.currentData()
        if thread_idx is None:
            thread_idx = -1
        root = _build_cpu_flame_tree(td, thread_idx, self._resolver)
        self._cpu_flame_widget.set_root(root)

    def _on_cpu_flame_reset_zoom(self) -> None:
        self._cpu_flame_widget.reset_zoom()

    def _on_cpu_flame_node_selected(self, node: _FlameNode) -> None:
        if node is None:
            self._cpu_flame_node_lbl.setText('')
            return
        root_count = (self._cpu_flame_widget._view_root.total_bytes
                      if self._cpu_flame_widget._view_root else 1)
        pct = node.total_bytes * 100.0 / max(root_count, 1)
        self._cpu_flame_node_lbl.setText(
            f'Selected: {node.name}  \u00b7  '
            f'{node.total_bytes} samples ({pct:.1f}%)  \u00b7  '
            f'PC: 0x{node.pc:08x}  \u00b7  '
            f'{"click to zoom in" if node.children else "leaf node (preemption point)"}')

    # ── Private — Call-Chain Memory Ledger (Tab 3) ────────────────────────

    def _build_ledger(self) -> None:
        """Build the CallChainLedger from current records and trace data.

        Called once after records are built (and again after symbol resolution
        so node names are updated with symbol-keyed aggregation).
        Populates the thread combo and refreshes the tree.
        """
        if self._trace_data is None or not self._all_records:
            self._ledger_stats_lbl.setText('No allocation data')
            return

        # Build {tid → thread_name} from TraceData so per-thread root nodes
        # display the real thread name instead of the hex placeholder.
        td = self._trace_data
        tid_to_idx = td._build_tid_to_idx()   # {tid → probe_idx}
        tid_names: Dict[int, str] = {}
        for tid, idx in tid_to_idx.items():
            name = td.thread_name_map.get(idx)
            if name and not name.startswith('thread_'):
                tid_names[tid] = name
        # Fallback: native scheduler events carry thread names too
        native = td.events.get('_native_tid_to_name', {})
        for tid, name in native.items():
            if tid not in tid_names and name:
                tid_names[tid] = name

        # Pass the resolver so children are keyed by resolved function name
        # (symbol-keyed aggregation — merges duplicate call-site rows).
        # Option B: always rebuild with resolver after symbol resolution.
        self._ledger = build_ledger_from_trace(
            self._all_records, self._trace_data,
            resolver=self._resolver if self._resolver.elf_path else None,
            tid_names=tid_names)

        # Show/hide banners
        ovf = self._ledger.shadow_overflow_count
        if ovf > 0:
            self._ledger_ovf_banner.setText(
                f'\u26a0  Shadow table overflow: {ovf} allocations untracked '
                f'(ledger integrity reduced).  Increase ZT_HEAP_SHADOW_SIZE in firmware.')
            self._ledger_ovf_banner.setVisible(True)
        else:
            self._ledger_ovf_banner.setVisible(False)

        self._ledger_mode_banner.setVisible(not self._ledger.has_free_attribution)

        # Populate thread combo
        self._ledger_thread_combo.blockSignals(True)
        self._ledger_thread_combo.clear()
        self._ledger_thread_combo.addItem('All threads', userData=None)

        td = self._trace_data
        tid_to_idx = td._build_tid_to_idx()

        def _tid_name(tid: int) -> str:
            idx = tid_to_idx.get(tid)
            return td.thread_name_map.get(idx, f'tid_0x{tid:08x}') \
                   if idx is not None else f'tid_0x{tid:08x}'

        for tid in sorted(self._ledger.all_thread_tids()):
            root = self._ledger.root_for_thread(tid)
            alloc_total = root.alloc_incl if root else 0
            name = _tid_name(tid)
            self._ledger_thread_combo.addItem(
                f'{name}  ({_fmt_bytes(alloc_total)})', userData=tid)
        self._ledger_thread_combo.blockSignals(False)

        # Stats
        total_alloc = sum(
            (self._ledger.root_for_thread(t).alloc_incl or 0)
            for t in self._ledger.all_thread_tids()
        )
        n_threads = len(self._ledger.all_thread_tids())
        attr_mode = 'owner+releaser' if self._ledger.has_free_attribution else 'owner only'
        self._ledger_stats_lbl.setText(
            f'{len(self._all_records):,} allocs  \u00b7  '
            f'{_fmt_bytes(total_alloc)} total  \u00b7  '
            f'{n_threads} threads  \u00b7  {attr_mode}')

        self._refresh_ledger_tree()

    def _refresh_ledger_tree(self) -> None:
        """Reload the ledger tree model for the currently selected thread.

        Per-thread root nodes are always level 0 so the user can see which
        thread owns which allocations.  Top-level functions are level 1.
        """
        if self._ledger is None:
            return

        selected_tid = self._ledger_thread_combo.currentData()
        show_only  = self._ledger_outstanding_only.isChecked()
        min_bytes  = self._ledger_noise_combo.currentData() or 0   # Fix 5E

        if selected_tid is None:
            # All threads: one thread-root node per thread at level 0
            top_nodes = []
            for tid in sorted(self._ledger.all_thread_tids()):
                root = self._ledger.root_for_thread(tid)
                if root:
                    top_nodes.append(root)
        else:
            # Single thread: the thread root is the single level-0 item
            root = self._ledger.root_for_thread(selected_tid)
            top_nodes = [root] if root else []

        self._ledger_model.load(top_nodes, show_only_outstanding=show_only,
                                min_bytes=min_bytes)
        self._ledger_detail.clear()

        # Auto-expand thread roots and their first level of children
        for row in range(self._ledger_model.rowCount()):
            idx = self._ledger_model.index(row, 0)
            self._ledger_table.expand(idx)

        # Fix 5D: refresh companion flat table
        self._build_top_sites()

    def _build_top_sites(self) -> None:
        """Populate the Top Allocation Sites flat table (Fix 5D).

        Walks all thread roots, collects every leaf node (alloc_self > 0),
        and sorts by outstanding_incl descending.  Thread name is derived
        from the root node's label.
        """
        if self._ledger is None:
            self._top_sites_model.load([])
            return

        rows = []
        for tid in sorted(self._ledger.all_thread_tids()):
            root = self._ledger.root_for_thread(tid)
            if root is None:
                continue
            thread_name = root.name   # already resolved by _build_ledger

            # DFS to collect all nodes with alloc_self > 0
            stack = list(root.children.values())
            while stack:
                node = stack.pop()
                if node.alloc_self > 0:
                    func_name = (self._resolver.resolve(node.pc)
                                 if node.pc != 0 else node.name)
                    # Strip location suffix for brevity
                    if '  (' in func_name:
                        func_name = func_name[:func_name.index('  (')].strip()
                    rows.append((
                        thread_name,
                        func_name,
                        node.alloc_incl,
                        node.outstanding_incl,
                        node.alloc_cnt_incl,
                    ))
                stack.extend(node.children.values())

        # Sort by outstanding descending, then alloc descending
        rows.sort(key=lambda r: (-r[3], -r[2]))
        self._top_sites_model.load(rows[:50])   # cap at 50 rows

    def _on_ledger_thread_changed(self, index: int) -> None:
        self._refresh_ledger_tree()

    def _on_ledger_row_selected(self, current, previous) -> None:
        """Show node detail when a row is selected in the ledger tree."""
        if not current.isValid():
            self._ledger_detail.clear()
            return
        # Use column 0 index to get the node (column doesn't matter for internalPointer)
        col0 = self._ledger_model.index(current.row(), 0, current.parent())
        node = self._ledger_model.get_node_from_index(col0)
        if node is None:
            self._ledger_detail.clear()
            return
        self._show_ledger_node_detail(node)

    def _show_ledger_node_detail(self, node: LedgerNode) -> None:
        """Render the detail panel for a selected LedgerNode.

        Fix 5F: breadcrumb path (walk up parent chain).
        Fix 5G: contributing-PC list (node.pcs).
        """
        name = self._resolver.resolve(node.pc) if node.pc != 0 else node.name

        # Fix 5F: breadcrumb — walk up to root and build path string
        breadcrumb_parts = []
        cur = node
        while cur is not None:
            if cur.pc == 0:
                breadcrumb_parts.append(cur.name)
            else:
                n = (self._resolver.resolve(cur.pc)
                     if self._resolver else cur.name)
                if '  (' in n:
                    n = n[:n.index('  (')].strip()
                breadcrumb_parts.append(n)
            cur = cur.parent
        breadcrumb_parts.reverse()
        breadcrumb = '  ▸  '.join(breadcrumb_parts)

        lines = [
            f'Function  : {name}',
            f'PC        : 0x{node.pc:08x}',
            f'Path      : {breadcrumb}',
            '',
        ]

        # Fix 5G: contributing-PC list (symbol-keyed aggregation may merge call-sites)
        if node.pcs and len(node.pcs) > 1:
            lines += ['── Contributing call-site PCs (symbol-keyed aggregation) ────────']
            for pc in sorted(node.pcs):
                lines.append(f'  0x{pc:08x}')
            lines.append('')

        lines += [
            '── Owner View (allocations made at this call path) ──────────────',
            f'  Allocated (self)  : {_fmt_bytes(node.alloc_self)}'
            f'  ({node.alloc_cnt_self} alloc{"s" if node.alloc_cnt_self != 1 else ""})',
            f'  Allocated (incl)  : {_fmt_bytes(node.alloc_incl)}'
            f'  ({node.alloc_cnt_incl} allocs)',
            f'  Freed (self)      : {_fmt_bytes(node.freed_self)}',
            f'  Freed (incl)      : {_fmt_bytes(node.freed_incl)}',
            f'  OUTSTANDING (self): {_fmt_bytes(node.outstanding_self)}'
            + (' \u26a0 LEAK RISK' if node.outstanding_self > 0 else ''),
            f'  OUTSTANDING (incl): {_fmt_bytes(node.outstanding_incl)}'
            + (' \u26a0 LEAK RISK' if node.outstanding_incl > 0 else ''),
        ]

        if self._ledger and self._ledger.has_free_attribution:
            lines += [
                '',
                '── Releaser View (bytes this function released via k_free) ──────',
                f'  Released (self)   : {_fmt_bytes(node.released_self)}'
                f'  ({node.released_cnt_self} free{"s" if node.released_cnt_self != 1 else ""})',
                f'  Released (incl)   : {_fmt_bytes(node.released_incl)}'
                f'  ({node.released_cnt_incl} frees)',
            ]

            if node.cross_frees:
                lines += ['', '── Cross-chain frees (blocks owned by other functions) ──────────']
                for ts, seq, freed_size, owner_node in node.cross_frees[:10]:
                    owner_name = (self._resolver.resolve(owner_node.pc)
                                  if owner_node.pc != 0 else owner_node.name)
                    lines.append(
                        f'  seq={seq:6d}  size={_fmt_bytes(freed_size):<8}'
                        f'  t={fmt_time(ts)}  owner: {owner_name}')
                if len(node.cross_frees) > 10:
                    lines.append(f'  ... and {len(node.cross_frees) - 10} more')
        else:
            lines += [
                '',
                '  (Free-site attribution not available \u2014 rebuild firmware with',
                '   updated probe to see the Releaser View)',
            ]

        self._ledger_detail.setPlainText('\n'.join(lines))
