# SPDX-License-Identifier: Apache-2.0

"""
@file symbol_resolver_worker.py
@brief Background QThread for batch ELF symbol resolution.

Resolves all unique PC addresses in a single addr2line pass per chunk,
eliminating the per-address subprocess overhead that causes UI freezes.

Performance history:
  v1 (legacy, pre-worker): one addr2line -i subprocess call PER PC.
      17,000+ calls for a typical 3,390-allocation trace.
  v2 (two-pass batch): Pass 1 batched addr2line WITHOUT -i (ceil(N/500)
      calls), then Pass 2 re-resolved every Zephyr kernel-namespace PC
      (k_*/z_*/arch_*) INDIVIDUALLY with -i to correct inlining. Pass 2
      could still spawn hundreds-to-thousands of calls on a kernel-heavy
      trace, each one re-parsing the ELF's DWARF info from scratch.
  v3 (this version): a SINGLE batched addr2line call per chunk, always
      WITH -i (-a to disambiguate variable-length per-address output).
      This resolves every PC — including inline-corrected kernel frames —
      in ceil(N/500) calls total, with no separate individual-call pass.

Investigation note (devcompute, Dec 2026): addr2line was measured at
~0.93s/call identically whether invoked from a PyInstaller-frozen
executable or a plain venv process, against the same 121MB zephyr.elf.
The per-call cost is addr2line re-parsing the ELF's DWARF debug info from
scratch on every invocation — NOT an environment/LD_LIBRARY_PATH issue.
Batching to ceil(N/500) calls (this version) is therefore the fix that
matters; it applies equally to frozen and non-frozen runs.

Design:
  - Processes addresses in chunks of 500 to avoid OS arg-list limits.
  - Single pass per chunk: addr2line -a -f -C -i <addrs...>.  -a prints
    the queried address before each address's (possibly multi-frame)
    inline block, which makes splitting the variable-length -i output
    per-address unambiguous.
  - For each PC: the OUTERMOST frame is the real (non-inlined) function;
    if more than one frame was returned, the INNERMOST frame is appended
    as "[via inner]", matching the previous Pass-2 formatting exactly.
  - Emits progress(done, total) for UI progress feedback.
  - Emits finished() — result retrieved via get_result().
  - Thread-safe: no shared mutable state with the main thread.
"""

from __future__ import annotations

import logging
import os
import subprocess
from typing import Dict, List

from PySide6.QtCore import QThread, Signal

from core.infrastructure.subprocess_env import subprocess_env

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

        self._result = result
        self.finished.emit()

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _format_pairs(pairs: List[tuple]) -> str:
        """Format parsed (func, loc) pairs exactly like the legacy
        Pass-2 / _ElfResolver.resolve() single-PC -i output.

        pairs is innermost-first, outermost-last (addr2line -i order).
        The OUTERMOST frame is the real function; if there is more than
        one frame, the INNERMOST is appended as "[via inner]".
        """
        if not pairs:
            return ''
        outer_func, outer_loc = pairs[-1]
        if outer_func in ('??', ''):
            return ''
        if len(pairs) > 1:
            inner_func = pairs[0][0]
            if outer_loc:
                return f'{outer_func}  ({outer_loc})  [via {inner_func}]'
            return f'{outer_func}  [via {inner_func}]'
        return f'{outer_func}  ({outer_loc})' if outer_loc else outer_func

    def _resolve_chunk(self, chunk: List[int], result: Dict[int, str]) -> None:
        """
        Resolve one chunk of addresses via a SINGLE addr2line -i call.

        addr2line -a -f -C -i emits, for each queried address in order:
          <queried address>          (because of -a)
          <frame0 func>               (innermost; repeats for each inline level)
          <frame0 file:line>
          [<frame1 func>
           <frame1 file:line>]
          ...
        The next block begins with the next queried address line, which
        is always of the form "0x...." on its own — this is how we split
        the otherwise variable-length per-address output deterministically.
        """
        addrs = [f'0x{pc:08x}' for pc in chunk]
        addr_set = set(addrs)
        try:
            out = subprocess.check_output(
                ['addr2line', '-e', self._elf, '-a', '-f', '-C', '-i'] + addrs,
                stderr=subprocess.DEVNULL,
                timeout=60,
                encoding='utf-8',
                errors='replace',
                env=subprocess_env(),
            )
            lines = out.splitlines()

            # Split into per-address blocks using the "-a" address markers.
            blocks: List[List[str]] = []
            cur: List[str] = []
            for line in lines:
                stripped = line.strip()
                if stripped in addr_set:
                    if cur:
                        blocks.append(cur)
                    cur = []
                else:
                    cur.append(stripped)
            if cur:
                blocks.append(cur)

            for j, pc in enumerate(chunk):
                block = blocks[j] if j < len(blocks) else []
                pairs = []
                for k in range(0, len(block) - 1, 2):
                    fn  = block[k]
                    loc = block[k + 1] if k + 1 < len(block) else ''
                    if loc in ('??:0', '??:?', ''):
                        loc = ''
                    if fn not in ('??', ''):
                        pairs.append((fn, loc))
                formatted = self._format_pairs(pairs)
                result[pc] = formatted if formatted else f'0x{pc:08x}'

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