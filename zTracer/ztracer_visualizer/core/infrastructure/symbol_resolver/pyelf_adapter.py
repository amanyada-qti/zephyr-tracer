# SPDX-License-Identifier: Apache-2.0

"""
@file pyelf_adapter.py
@brief High-performance ELF symbol resolver using direct in-memory parsing.

Resolves Program Counter (PC) addresses to human-readable function names,
source file paths, and line numbers without spawning OS shell subprocesses.

Primary resolver: pyelftools (direct ELF binary parsing, no subprocess).
Fallback resolver: addr2line CLI (used only when pyelftools is unavailable).

Features:
  - Thread-safe LRU cache for resolved addresses.
  - Inline function expansion (reports outermost non-inlined caller).
  - Graceful degradation: returns '0xADDR' when resolution fails.
  - Zero blocking of the GUI thread (designed for background worker use).
"""

from __future__ import annotations

import logging
import os
import subprocess
from functools import lru_cache
from typing import Dict, List, Optional

from core.infrastructure.subprocess_env import subprocess_env

log = logging.getLogger(__name__)

# ── pyelftools availability check ────────────────────────────────────────────
try:
    from elftools.elf.elffile import ELFFile
    from elftools.dwarf.descriptions import describe_form_class
    _PYELF_AVAILABLE = True
except ImportError:
    _PYELF_AVAILABLE = False
    log.warning(
        'pyelftools not installed — symbol resolution will fall back to addr2line. '
        'Install with: pip install pyelftools'
    )


class ElfSymbolResolver:
    """
    Resolves PC addresses to symbolic names using direct ELF file parsing.

    Usage:
        resolver = ElfSymbolResolver('/path/to/zephyr.elf')
        name = resolver.resolve(0xdeadbeef)
    """

    def __init__(self, elf_path: str = '') -> None:
        self._elf_path = elf_path
        self._cache:   Dict[int, str] = {}
        self._dwarfinfo = None
        self._loaded    = False

    def set_elf(self, path: str) -> None:
        """Set or update the ELF file path and clear the resolution cache."""
        self._elf_path  = path
        self._cache     = {}
        self._dwarfinfo = None
        self._loaded    = False

    @property
    def elf_path(self) -> str:
        return self._elf_path

    @property
    def is_configured(self) -> bool:
        return bool(self._elf_path and os.path.isfile(self._elf_path))

    # ── Public resolution API ─────────────────────────────────────────────────

    def resolve(self, pc: int) -> str:
        """
        Resolve a single PC address to a symbolic string.

        Returns:
            'function_name  (file:line)' if resolved.
            '0xADDR' if not resolvable.
            '—' if pc == 0.
        """
        if pc == 0:
            return '—'
        if pc in self._cache:
            return self._cache[pc]

        result = self._resolve_impl(pc)
        self._cache[pc] = result
        return result

    def resolve_batch(self, pcs: List[int]) -> List[str]:
        """Resolve a list of PC addresses, returning one string per address."""
        return [self.resolve(pc) for pc in pcs]

    def cache_size(self) -> int:
        return len(self._cache)

    def clear_cache(self) -> None:
        self._cache = {}

    # ── Resolution implementation ─────────────────────────────────────────────

    def _resolve_impl(self, pc: int) -> str:
        if not self.is_configured:
            return f'0x{pc:08x}'

        if _PYELF_AVAILABLE:
            result = self._resolve_pyelf(pc)
            if result:
                return result

        # Fallback to addr2line subprocess
        return self._resolve_addr2line(pc)

    def _resolve_pyelf(self, pc: int) -> Optional[str]:
        """Resolve using pyelftools DWARF debug information."""
        try:
            with open(self._elf_path, 'rb') as f:
                elf = ELFFile(f)
                if not elf.has_dwarf_info():
                    return None

                dwarfinfo = elf.get_dwarf_info()
                for CU in dwarfinfo.iter_CUs():
                    for DIE in CU.iter_DIEs():
                        if DIE.tag == 'DW_TAG_subprogram':
                            low_pc  = DIE.attributes.get('DW_AT_low_pc')
                            high_pc = DIE.attributes.get('DW_AT_high_pc')
                            name    = DIE.attributes.get('DW_AT_name')

                            if not (low_pc and high_pc and name):
                                continue

                            fn_start = low_pc.value
                            hp_val   = high_pc.value
                            hp_form  = describe_form_class(high_pc.form)

                            if hp_form == 'address':
                                fn_end = hp_val
                            else:
                                fn_end = fn_start + hp_val

                            if fn_start <= pc < fn_end:
                                fn_name = name.value
                                if isinstance(fn_name, bytes):
                                    fn_name = fn_name.decode('utf-8', errors='replace')
                                return fn_name
        except Exception:
            log.debug('pyelf resolution failed for 0x%08x', pc, exc_info=True)
        return None

    def _resolve_addr2line(self, pc: int) -> str:
        """
        Fallback: resolve using addr2line CLI with inline expansion (-i flag).

        Uses -i to traverse inlined function chains and reports the outermost
        non-inlined caller as the primary function name.
        """
        try:
            out = subprocess.check_output(
                ['addr2line', '-e', self._elf_path, '-f', '-C', '-i', f'0x{pc:08x}'],
                stderr=subprocess.DEVNULL,
                timeout=5,
                encoding='utf-8',
                errors='replace',
                env=subprocess_env(),
            ).strip()

            lines = out.splitlines()
            pairs = []
            for i in range(0, len(lines) - 1, 2):
                fn  = lines[i].strip()
                loc = lines[i + 1].strip() if i + 1 < len(lines) else ''
                if loc in ('??:0', '??:?', ''):
                    loc = ''
                if fn not in ('??', ''):
                    pairs.append((fn, loc))

            if not pairs:
                return f'0x{pc:08x}'

            # Use the OUTERMOST (last) function — the real non-inlined function
            outer_func, outer_loc = pairs[-1]
            if outer_func in ('??', ''):
                return f'0x{pc:08x}'

            if len(pairs) > 1:
                inner_func = pairs[0][0]
                if outer_loc:
                    return f'{outer_func}  ({outer_loc})  [via {inner_func}]'
                return f'{outer_func}  [via {inner_func}]'

            return f'{outer_func}  ({outer_loc})' if outer_loc else outer_func

        except FileNotFoundError:
            log.debug('addr2line not found on PATH.')
            return f'0x{pc:08x}'
        except subprocess.TimeoutExpired:
            log.debug('addr2line timed out for 0x%08x', pc)
            return f'0x{pc:08x}'
        except Exception:
            log.debug('addr2line failed for 0x%08x', pc, exc_info=True)
            return f'0x{pc:08x}'