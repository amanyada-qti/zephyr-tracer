# SPDX-License-Identifier: Apache-2.0

"""
@file symbol_resolver_worker.py
@brief Background QThread for batch ELF symbol resolution.

Resolves all unique PC addresses via addr2line, batched in chunks of
500 addresses per invocation to minimize subprocess overhead. Runs on
a background QThread so the UI never blocks.

Signals:
  progress(done, total) — emitted after each chunk is resolved.
  finished()             — emitted when resolution is complete; the
                           result dict is retrieved via get_result().
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from typing import Dict, List

from PySide6.QtCore import QThread, Signal

from core.infrastructure.subprocess_env import subprocess_env

log = logging.getLogger(__name__)

# Maximum addresses per addr2line invocation — avoids OS ARG_MAX limits.
_CHUNK_SIZE = 500


def _addr2line_path() -> str:
    """Resolves which addr2line binary to use: ZTRACER_ADDR2LINE env var
    override if set, else addr2line on PATH. Returns '' if neither is
    available."""
    override = os.environ.get('ZTRACER_ADDR2LINE', '').strip()
    if override and shutil.which(override):
        return override
    found = shutil.which('addr2line')
    return found or ''


class SymbolResolverWorker(QThread):
    """Background worker that resolves all unique PC addresses in batch.

    The result is retrieved via get_result() (not emitted as a Signal
    argument, to avoid PySide6's dict serialization errors across the
    thread boundary)."""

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

        addr2line_bin = _addr2line_path()
        total = len(self._pcs)
        done  = 0

        if not addr2line_bin:
            log.warning('addr2line not found on PATH — returning raw addresses.')
            for pc in self._pcs:
                result[pc] = f'0x{pc:08x}'
            self._result = result
            self.finished.emit()
            return

        for i in range(0, total, _CHUNK_SIZE):
            chunk = self._pcs[i : i + _CHUNK_SIZE]
            self._resolve_chunk(addr2line_bin, chunk, result)
            done += len(chunk)
            self.progress.emit(done, total)

        self._result = result
        self.finished.emit()

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _format_pairs(pairs: List[tuple]) -> str:
        """Formats (func, loc) pairs — innermost-first, addr2line -i
        order — into 'func  (file:line)  [via inner]'."""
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

    def _resolve_chunk(self, addr2line_bin: str, chunk: List[int], result: Dict[int, str]) -> None:
        """Resolves one chunk of addresses via a single addr2line -i
        call. -a prints each queried address before its (possibly
        multi-frame) output block, used below to split the
        variable-length per-address output deterministically."""
        addrs = [f'0x{pc:08x}' for pc in chunk]
        addr_set = set(chunk)   # PCs as ints, for value-based marker matching
        try:
            out = subprocess.check_output(
                [addr2line_bin, '-e', self._elf, '-a', '-f', '-C', '-i'] + addrs,
                stderr=subprocess.DEVNULL,
                timeout=60,
                encoding='utf-8',
                errors='replace',
                env=subprocess_env(),
            )
            lines = out.splitlines()

            # Marker lines are matched by integer value, not exact
            # string equality, since addr2line pads the hex width to
            # the ELF's address size (8 digits for 32-bit, 16 for 64-bit).
            _MARKER_RE = re.compile(r'^0x[0-9a-fA-F]+$')
            blocks: List[List[str]] = []
            cur: List[str] = []
            for line in lines:
                stripped = line.strip()
                if _MARKER_RE.match(stripped) and int(stripped, 16) in addr_set:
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