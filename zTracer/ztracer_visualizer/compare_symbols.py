#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""
compare_symbols.py — validate the new single-pass batched symbol resolver
against the legacy per-PC _ElfResolver.resolve() output.

Usage (run from zTracer/ztracer_visualizer/, with addr2line on PATH):
    python compare_symbols.py <zephyr.elf> <ztrace_dir_or_trace.txt>

It collects all unique PCs referenced in the trace (same way heap_profiler
does: alloc callstacks + thread callstack samples), resolves them with:
  A) the OLD per-PC logic (addr2line -i, one call per PC)       [reference]
  B) the NEW SymbolResolverWorker._resolve_chunk() batched '-a -i' logic
and prints a diff. Exit code 0 means 0 differences.

This is slow for (A) by design — it is the thing being replaced — so run it
on a modest PC subset if you just want a quick sanity check, or let it run
to completion for a full, authoritative 0-diff validation.
"""
import os
import sys
import subprocess
import re

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.infrastructure.workers.symbol_resolver_worker import SymbolResolverWorker
from core.infrastructure.subprocess_env import subprocess_env


def old_resolve_single(elf: str, pc: int) -> str:
    """Legacy _ElfResolver.resolve() logic — one addr2line -i call per PC."""
    try:
        out = subprocess.check_output(
            ['addr2line', '-e', elf, '-f', '-C', '-i', f'0x{pc:08x}'],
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
            return f'0x{pc:08x}'
        outer_func, outer_loc = pairs[-1]
        if outer_func in ('??', ''):
            return f'0x{pc:08x}'
        if len(pairs) > 1:
            inner_func = pairs[0][0]
            if outer_loc:
                return f'{outer_func}  ({outer_loc})  [via {inner_func}]'
            return f'{outer_func}  [via {inner_func}]'
        return f'{outer_func}  ({outer_loc})' if outer_loc else outer_func
    except Exception as e:
        return f'0x{pc:08x}'


_PC_RE = re.compile(r'0x([0-9a-fA-F]{6,16})')


def collect_pcs_from_trace_txt(path: str) -> list:
    """Best-effort PC extraction straight from trace.txt (any hex-looking token)."""
    pcs = set()
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            for m in _PC_RE.finditer(line):
                try:
                    pcs.add(int(m.group(0), 16))
                except ValueError:
                    pass
    return sorted(pcs)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(2)
    elf = sys.argv[1]
    trace_path = sys.argv[2]
    if os.path.isdir(trace_path):
        trace_path = os.path.join(trace_path, 'trace.txt')

    pcs = collect_pcs_from_trace_txt(trace_path)
    print(f'Collected {len(pcs)} candidate PCs from {trace_path}')

    # New: batched resolver (reuses the actual shipped code)
    result_new = {}
    worker = SymbolResolverWorker(elf, pcs)
    for i in range(0, len(pcs), 500):
        chunk = pcs[i:i + 500]
        worker._resolve_chunk(chunk, result_new)
        print(f'  new: resolved {min(i+500, len(pcs))}/{len(pcs)}', end='\r')
    print()

    # Old: one-by-one reference
    result_old = {}
    for n, pc in enumerate(pcs, 1):
        result_old[pc] = old_resolve_single(elf, pc)
        if n % 50 == 0 or n == len(pcs):
            print(f'  old: resolved {n}/{len(pcs)}', end='\r')
    print()

    diffs = 0
    for pc in pcs:
        o = result_old.get(pc, '<missing>')
        new = result_new.get(pc, '<missing>')
        if o != new:
            diffs += 1
            print(f'DIFF 0x{pc:08x}:\n  old: {o}\n  new: {new}')

    print(f'\n{len(pcs)} PCs compared, {diffs} differences.')
    sys.exit(0 if diffs == 0 else 1)


if __name__ == '__main__':
    main()