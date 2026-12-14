# SPDX-License-Identifier: Apache-2.0

"""
@file symbols.py
@brief Domain models for ELF symbol resolution.

Defines Frame and AllocRecord — the entities used by the heap profiler and
call-stack symbolication pipeline.  (There is no separate SourceLocation
class; source file/line are plain fields on Frame.)
"""

from __future__ import annotations

from typing import List, Optional


class Frame:
    """A single call-stack frame with an optional resolved symbol."""
    __slots__ = ('pc', 'function_name', 'source_file', 'source_line', 'is_inlined')

    def __init__(
        self,
        pc:            int,
        function_name: str  = '',
        source_file:   str  = '',
        source_line:   int  = 0,
        is_inlined:    bool = False,
    ) -> None:
        self.pc            = pc
        self.function_name = function_name
        self.source_file   = source_file
        self.source_line   = source_line
        self.is_inlined    = is_inlined

    @property
    def is_resolved(self) -> bool:
        return bool(self.function_name and self.function_name != '??')

    def display(self) -> str:
        if not self.is_resolved:
            return f'0x{self.pc:08x}'
        loc = f'  ({self.source_file}:{self.source_line})' if self.source_file else ''
        inline = '  [inlined]' if self.is_inlined else ''
        return f'{self.function_name}{loc}{inline}'

    def __repr__(self) -> str:
        return f'Frame(pc=0x{self.pc:08x}, fn={self.function_name!r})'


class AllocRecord:
    """
    A single heap allocation event with its call-stack frames.

    Used by the Heap Profiler to display allocation tables, leak reports,
    and flamegraph trees.
    """
    __slots__ = (
        'seq_id', 'timestamp', 'tid', 'tid_name',
        'pointer_addr', 'allocated_bytes', 'frames', 'is_leaked',
    )

    def __init__(
        self,
        seq_id:          int,
        timestamp:       float,
        tid:             int,
        tid_name:        str,
        pointer_addr:    int,
        allocated_bytes: int,
        frames:          List[int],
        is_leaked:       bool = False,
    ) -> None:
        self.seq_id          = seq_id
        self.timestamp       = timestamp
        self.tid             = tid
        self.tid_name        = tid_name
        self.pointer_addr    = pointer_addr
        self.allocated_bytes = allocated_bytes
        self.frames          = frames          # List of raw PC values
        self.is_leaked       = is_leaked

    def __repr__(self) -> str:
        return (
            f'AllocRecord(seq={self.seq_id}, tid={self.tid_name!r}, '
            f'size={self.allocated_bytes}, leaked={self.is_leaked})'
        )