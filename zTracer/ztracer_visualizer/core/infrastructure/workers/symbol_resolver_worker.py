# SPDX-License-Identifier: Apache-2.0

"""
@file symbol_resolver_worker.py
@brief Background QThread for batch ELF symbol resolution.

Resolves all unique PC addresses in a single addr2line subprocess call,
eliminating the per-address subprocess overhead that causes UI freezes.

Performance improvement:
  Before: 17,000+ subprocess calls for a typical 3,390-allocation trace
  After:  ceil(unique_pcs / 500) calls — typically 1-7 calls total

Design:
  - Processes addresses in chunks of 500 to avoid OS arg-list limits.
  - Uses addr2line WITHOUT -i for deterministic 2-lines-per-address output.
    (Individual call-stack display still uses -i via _ElfResolver.resolve().)
  - Emits progress(done, total) for UI progress feedback.
  - Emits finished(Dict[int, str]) with the complete resolved symbol cache.
  - Thread-safe: no shared mutable state with the main thread.
"""

from __future__ import annotations

import logging
import os
import subprocess
from typing import Dict, List, Optional

from PySide6.QtCore import QThread, Signal

log = logging.getLogger(__name__)

# Maximum addresses per addr2line invocation — avoids OS ARG_MAX limits.
_CHUNK_SIZE = 500


class SymbolResolverWorker(QThread):
    """
    Background worker that resolves all unique PC addresses in batch.

    Signals:
        progress(done: int, total: int)  — emitted after each chunk
        finished()                       — emitted once when complete

    The resolved symbol cache is stored internally and retrieved via
    get_result() after the finished signal is received.  This avoids
    the PySide6 QVariantMap serialization error that occurs when a
    Dict[int, str] is emitted through Signal(dict) across a thread
    boundary (_pythonToCppCopy: Cannot copy-convert ... (dict) to C++).

    Symbol resolution strategy (two-pass):
      Pass 1 — Batch without -i: fast, deterministic 2-lines-per-address
               output.  Resolves the majority of PCs in ceil(N/500) calls.
      Pass 2 — Individual with -i: re-resolves any PC whose batch result
               is a Zephyr kernel-namespace function (k_*, z_*, arch_*).
               addr2line without -i reports the innermost *inlined* function
               (e.g. k_current_get) instead of the real outer function
               (e.g. z_thread_entry).  The -i pass corrects this so the
               flamegraph shows application-level call paths, matching the
               legacy ztracer_visualizer behaviour.
    """

    progress = Signal(int, int)   # (done, total)
    finished = Signal()           # parameterless — result retrieved via get_result()

    def __init__(
        self,
        elf_path: str,
        pcs:      List[int],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._elf  = elf_path
        # Deduplicate and filter zero addresses
        self._pcs: List[int] = list(dict.fromkeys(pc for pc in pcs if pc != 0))
        self._result: Dict[int, str] = {}

    def get_result(self) -> Dict[int, str]:
        """Return the resolved symbol cache after finished() has been emitted."""
        return self._result

    # ── QThread entry point ───────────────────────────────────────────────────

    def run(self) -> None:
        result: Dict[int, str] = {}

        if not self._pcs:
            self._result = result
            self.finished.emit()
            return

        if not self._elf or not os.path.isfile(self._elf):
            # ELF not available — return raw hex addresses
            for pc in self._pcs:
                result[pc] = f'0x{pc:08x}'
            self._result = result
            self.finished.emit()
            return

        total = len(self._pcs)
        done  = 0

        for i in range(0, total, _CHUNK_SIZE):
            chunk = self._pcs[i : i + _CHUNK_SIZE]
            self._resolve_chunk(chunk, result)
            done += len(chunk)
            self.progress.emit(done, total)

        # Pass 2: re-resolve kernel-namespace PCs with -i (inline expansion).
        # addr2line without -i reports the innermost inlined function name
        # (e.g. k_current_get) instead of the real outer function
        # (e.g. z_thread_entry).  Re-resolving with -i corrects this so the
        # flamegraph shows application-level call paths, matching the legacy
        # ztracer_visualizer behaviour.
        inline_pcs = [pc for pc, sym in result.items()
                      if self._is_likely_inlined(sym)]
        if inline_pcs:
            log.debug('Re-resolving %d likely-inlined PCs with -i flag',
                      len(inline_pcs))
            for pc in inline_pcs:
                corrected = self._resolve_single_with_inline(pc)
                if corrected is not None:
                    result[pc] = corrected

        self._result = result
        self.finished.emit()

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _is_likely_inlined(sym: str) -> bool:
        """
        Return True if *sym* looks like a Zephyr kernel inline function.

        addr2line without -i reports the innermost inlined function name.
        Zephyr kernel inline functions live in the k_*, z_*, and arch_*
        namespaces.  These PCs need to be re-resolved with -i to obtain the
        real outer (non-inlined) function name.
        """
        func = sym.split('(')[0].strip().split()[0]
        return (
            func.startswith('k_') or
            func.startswith('z_') or
            func.startswith('arch_')
        )

    def _resolve_single_with_inline(self, pc: int) -> Optional[str]:
        """
        Resolve a single PC with full inline expansion (-i flag).

        Returns the outermost (real) function name in the same format as
        _ElfResolver.resolve(), or None if resolution fails / produces no
        useful result.
        """
        try:
            out = subprocess.check_output(
                ['addr2line', '-e', self._elf, '-f', '-C', '-i',
                 f'0x{pc:08x}'],
                stderr=subprocess.DEVNULL,
                timeout=5,
                encoding='utf-8',
                errors='replace',
            ).strip()
            lines = out.splitlines()
            # Parse pairs: (func_name, file:line) — innermost first, outermost last
            pairs = []
            for i in range(0, len(lines) - 1, 2):
                fn  = lines[i].strip()
                loc = lines[i + 1].strip() if i + 1 < len(lines) else ''
                if loc in ('??:0', '??:?', ''):
                    loc = ''
                if fn not in ('??', ''):
                    pairs.append((fn, loc))
            if not pairs:
                return None
            # Use the OUTERMOST (last) function — the real non-inlined function
            outer_func, outer_loc = pairs[-1]
            if outer_func in ('??', ''):
                return None
            if len(pairs) > 1:
                inner_func = pairs[0][0]
                if outer_loc:
                    return f'{outer_func}  ({outer_loc})  [via {inner_func}]'
                return f'{outer_func}  [via {inner_func}]'
            return f'{outer_func}  ({outer_loc})' if outer_loc else outer_func
        except Exception as exc:
            log.debug('addr2line -i failed for 0x%08x: %s', pc, exc)
            return None

    def _resolve_chunk(self, chunk: List[int], result: Dict[int, str]) -> None:
        """
        Resolve one chunk of addresses via a single addr2line call.

        addr2line WITHOUT -i produces exactly 2 output lines per address:
          Line 2j+0: function name (or '??')
          Line 2j+1: source location (or '??:0')

        This deterministic layout makes batch parsing straightforward.
        """
        addrs = [f'0x{pc:08x}' for pc in chunk]
        try:
            out = subprocess.check_output(
                ['addr2line', '-e', self._elf, '-f', '-C'] + addrs,
                stderr=subprocess.DEVNULL,
                timeout=60,
                encoding='utf-8',
                errors='replace',
            )
            lines = out.splitlines()
            for j, pc in enumerate(chunk):
                fn_idx  = j * 2
                loc_idx = j * 2 + 1
                fn  = lines[fn_idx].strip()  if fn_idx  < len(lines) else '??'
                loc = lines[loc_idx].strip() if loc_idx < len(lines) else '??:0'
                if fn in ('??', ''):
                    result[pc] = f'0x{pc:08x}'
                elif loc and loc not in ('??:0', '??:?'):
                    result[pc] = f'{fn}  ({loc})'
                else:
                    result[pc] = fn

        except FileNotFoundError:
            log.warning('addr2line not found on PATH — returning raw addresses.')
            for pc in chunk:
                result.setdefault(pc, f'0x{pc:08x}')
        except subprocess.TimeoutExpired:
            log.warning('addr2line batch timed out — returning raw addresses for chunk.')
            for pc in chunk:
                result.setdefault(pc, f'0x{pc:08x}')
        except Exception as exc:
            log.debug('addr2line batch failed: %s', exc)
            for pc in chunk:
                result.setdefault(pc, f'0x{pc:08x}')