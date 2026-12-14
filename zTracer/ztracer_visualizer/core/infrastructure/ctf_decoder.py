# SPDX-License-Identifier: BSD-3-Clause

"""
@file ctf_decoder.py
@brief In-process pure-Python CTF decoder — ztracer_viewer ztrace/ auto-decode.

Ported from the validated standalone tool/ztrace_decode.py (0-diff verified
against babeltrace2 on real capture data, see SESSION_NOTES.md Section 12).
Moved into the visualiser package itself (core/infrastructure/) so
PyInstaller's existing `--add-data core:core` flag bundles it automatically
with no build-script changes, and so ztracer_viewer can accept a ztrace/
folder directly and decode+visualise in one shot with no separate script
and no babeltrace2 dependency on either platform.

Public API:
    resolve_ztrace_dir(path) -> ZtraceInputs
        Resolve a user-supplied path (ztrace/ folder, or ztrace.bin file)
        into (bin_path, ztrace_dir, metadata_path, elf_path_or_None).

    decode_to_file(bin_path, metadata_path, out_path) -> int
        Decode ztrace.bin -> trace.txt.  Returns the number of events
        decoded.  Raises CtfDecodeError on failure (bad metadata, no
        events, etc.) instead of calling sys.exit(), since this runs
        inside a long-lived GUI process.

Unlike the standalone script, parsing state (the TSDL type table) is kept
local to each call instead of a module-level global, so this is safe to
call repeatedly / concurrently within the same process.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Tuple, NamedTuple


class CtfDecodeError(Exception):
    """Raised for any decode failure — caller shows this in a QMessageBox."""


# ── TSDL parsing (metadata) ───────────────────────────────────────────────────

# Fallback header layout (standard Zephyr CTF: uint32_t timestamp + uint8_t id).
# Real layout is parsed from metadata by _parse_event_header(); this is only
# used if 'struct event_header' isn't found there.
_DEFAULT_EVENT_HEADER_FIELDS = [("uint32_t", "timestamp", None), ("uint8_t", "id", None)]
_FIELD_RE = re.compile(r"(\w+)\s+(\w+)(?:\[(\d+)\])?")


def _find_balanced(text: str, start: int) -> int:
    """Given text[start] == '{', return the index of its matching '}'."""
    depth = 0
    i = start
    while i < len(text):
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _parse_typealiases(text: str) -> Dict[str, Tuple[int, bool, bool]]:
    """Returns {type_name: (size_bytes, signed, is_string)}."""
    base_types: Dict[str, Tuple[int, bool, bool]] = {}
    for m in re.finditer(
        r"typealias\s+integer\s*\{([^}]*)\}\s*:=\s*(\w+)\s*;", text
    ):
        body, alias = m.group(1), m.group(2)
        size_m = re.search(r"size\s*=\s*(\d+)", body)
        signed_m = re.search(r"signed\s*=\s*(true|false)", body)
        encoding_m = re.search(r"encoding\s*=\s*(\w+)", body)
        size_bits = int(size_m.group(1)) if size_m else 32
        signed = bool(signed_m and signed_m.group(1) == "true")
        is_string = bool(encoding_m)
        base_types[alias] = (size_bits // 8, signed, is_string)
    return base_types


def _parse_fields_block(fields_text: str) -> List[Tuple[str, str, Optional[int]]]:
    """Parses 'uint32_t thread_id; ctf_bounded_string_t name[20];' into
    [(type_name, field_name, array_len_or_None), ...]."""
    fields = []
    for decl in fields_text.split(";"):
        decl = decl.strip()
        if not decl:
            continue
        m = _FIELD_RE.match(decl)
        if not m:
            continue
        type_name, field_name, array_len = m.group(1), m.group(2), m.group(3)
        fields.append((type_name, field_name, int(array_len) if array_len else None))
    return fields


def _parse_event_header(text: str) -> List[Tuple[str, str, Optional[int]]]:
    """Parse 'struct event_header { ... };' fields from metadata.

    Handles both uint8_t id (standard Zephyr) and uint16_t id (extended
    targets). Falls back to _DEFAULT_EVENT_HEADER_FIELDS if not found.
    """
    m = re.search(r"struct\s+event_header\s*\{", text)
    if not m:
        return list(_DEFAULT_EVENT_HEADER_FIELDS)

    block_start = m.end() - 1
    block_end = _find_balanced(text, block_start)
    if block_end == -1:
        return list(_DEFAULT_EVENT_HEADER_FIELDS)

    fields = _parse_fields_block(text[block_start + 1:block_end])
    return fields if fields else list(_DEFAULT_EVENT_HEADER_FIELDS)


class _EventDef(NamedTuple):
    name: str
    fields: List[Tuple[str, str, Optional[int]]]
    has_fields_clause: bool


def _parse_events(text: str) -> Dict[int, _EventDef]:
    """Returns {event_id: _EventDef}.

    has_fields_clause distinguishes an explicit empty 'fields := struct {};'
    (babeltrace2 prints "{ }") from no fields clause at all, e.g. idle
    (babeltrace2 prints nothing after the colon)."""
    events: Dict[int, _EventDef] = {}
    pos = 0
    while True:
        m = re.search(r"\bevent\s*\{", text[pos:])
        if not m:
            break
        block_start = pos + m.end() - 1  # index of the opening '{'
        block_end = _find_balanced(text, block_start)
        if block_end == -1:
            break
        block = text[block_start + 1:block_end]

        name_m = re.search(r"name\s*=\s*(\w+)\s*;", block)
        id_m = re.search(r"id\s*=\s*(0[xX][0-9a-fA-F]+|\d+)\s*;", block)
        if not name_m or not id_m:
            pos = block_end + 1
            continue

        event_name = name_m.group(1)
        event_id = int(id_m.group(1), 0)

        fields_m = re.search(r"fields\s*:=\s*struct\s*\{", block)
        fields: List[Tuple[str, str, Optional[int]]] = []
        has_fields_clause = bool(fields_m)
        if fields_m:
            fblock_start = fields_m.end() - 1
            fblock_end = _find_balanced(block, fblock_start)
            if fblock_end != -1:
                fields = _parse_fields_block(block[fblock_start + 1:fblock_end])

        events[event_id] = _EventDef(event_name, fields, has_fields_clause)
        pos = block_end + 1

    return events


class _ParsedMetadata(NamedTuple):
    base_types:    Dict[str, Tuple[int, bool, bool]]
    events:        Dict[int, _EventDef]
    header_fields: List[Tuple[str, str, Optional[int]]]


def _parse_metadata(metadata_path: str) -> _ParsedMetadata:
    with open(metadata_path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()

    if "/* CTF " not in text:
        raise CtfDecodeError(
            f"{metadata_path} does not look like CTF TSDL metadata "
            "(missing '/* CTF ... */' signature).")

    base_types = _parse_typealiases(text)
    if not base_types:
        raise CtfDecodeError(f"No typealias integer declarations found in {metadata_path}.")

    events = _parse_events(text)
    if not events:
        raise CtfDecodeError(f"No event declarations found in {metadata_path}.")

    header_fields = _parse_event_header(text)

    return _ParsedMetadata(base_types, events, header_fields)


# ── Binary decode ──────────────────────────────────────────────────────────────

def _field_size(base_types: Dict[str, Tuple[int, bool, bool]],
                 type_name: str, array_len: Optional[int]) -> int:
    base = base_types.get(type_name)
    if base is None:
        base = (4, False, False)   # unknown type: assume 4-byte unsigned
    elem_size, _signed, _is_string = base
    return elem_size * (array_len if array_len else 1)


def _decode_field(base_types: Dict[str, Tuple[int, bool, bool]],
                    data: bytes, offset: int, type_name: str,
                    array_len: Optional[int]):
    """Returns (value, bytes_consumed)."""
    base = base_types.get(type_name, (4, False, False))
    elem_size, signed, is_string = base

    if array_len and is_string:
        raw = data[offset:offset + array_len]
        nul = raw.find(b"\x00")
        text = raw[:nul if nul >= 0 else len(raw)].decode("ascii", errors="replace")
        return text, array_len

    size = elem_size * (array_len if array_len else 1)
    raw = data[offset:offset + size]
    value = int.from_bytes(raw, byteorder="little", signed=signed)
    return value, size


def _format_value(field_name: str, value) -> str:
    if isinstance(value, str):
        return f'{field_name} = "{value}"'
    return f"{field_name} = {value}"


def _decode_lines(data: bytes, parsed: _ParsedMetadata) -> List[str]:
    """Core decode loop — returns decoded text lines (no file I/O).

    Shared by decode_to_file() (post-process, writes to disk) and
    decode_to_lines() (live mode, kept entirely in memory so
    CtfStreamListener.poll() can re-decode a growing binary stream on
    every tick without touching the filesystem for output).
    """
    base_types, events = parsed.base_types, parsed.events
    header_fields = parsed.header_fields
    header_size = sum(_field_size(base_types, t, n) for t, _, n in header_fields)
    # id's type (uint8_t/uint16_t) comes from metadata, not hardcoded.
    _id_type = next((t for t, n, _ in header_fields if n == "id"), "uint16_t")

    virtual_ns = 0
    last_raw_ts = None
    offset = 0
    lines: List[str] = []

    while offset < len(data):
        if offset + header_size > len(data):
            break   # truncated tail (zero-padded) — stop cleanly

        raw_ts, _ = _decode_field(base_types, data, offset, "uint32_t", None)
        event_id, _ = _decode_field(base_types, data, offset + 4, _id_type, None)
        offset += header_size

        event = events.get(event_id)
        if event is None:
            break   # unknown event id: stream desync, stop decode

        event_name, fields, has_fields_clause = event

        record_size = sum(_field_size(base_types, t, n) for t, _, n in fields)
        if offset + record_size > len(data):
            break   # truncated record

        field_strs = []
        foff = offset
        for type_name, field_name, array_len in fields:
            value, consumed = _decode_field(base_types, data, foff, type_name, array_len)
            field_strs.append(_format_value(field_name, value))
            foff += consumed
        offset = foff

        if last_raw_ts is None:
            delta = 0
        elif raw_ts >= last_raw_ts:
            delta = raw_ts - last_raw_ts
        else:
            delta = (raw_ts + (1 << 32)) - last_raw_ts  # 32-bit wrap
        virtual_ns += delta
        last_raw_ts = raw_ts

        total_s = virtual_ns // 1_000_000_000
        frac_ns = virtual_ns % 1_000_000_000
        h = int(total_s // 3600) % 100
        m = int((total_s % 3600) // 60)
        s = int(total_s % 60)
        ts_str = f"{h:02d}:{m:02d}:{s:02d}.{frac_ns:09d}"

        if field_strs:
            lines.append(f"[{ts_str}] {event_name}: {{ {', '.join(field_strs)} }}")
        elif has_fields_clause:
            lines.append(f"[{ts_str}] {event_name}: {{ }}")
        else:
            lines.append(f"[{ts_str}] {event_name}: ")

    return lines


def _decode(ctf_bin_path: str, parsed: _ParsedMetadata, out_path: str) -> int:
    with open(ctf_bin_path, "rb") as f:
        data = f.read()

    lines = _decode_lines(data, parsed)
    if not lines:
        raise CtfDecodeError(
            "No events decoded — check that ztrace.bin and metadata match.")

    with open(out_path, "w", encoding="utf-8", newline="\n") as out:
        for line in lines:
            out.write(line + "\n")

    return len(lines)


# ── Public API ─────────────────────────────────────────────────────────────────

class ZtraceInputs(NamedTuple):
    bin_path: str
    ztrace_dir: str
    metadata_path: Optional[str]
    elf_path: Optional[str]


def resolve_ztrace_dir(raw_input_path: str) -> ZtraceInputs:
    """
    Resolve a user-supplied path into its component files.

    Accepts either:
      - a directory containing ztrace.bin (+ sibling 'metadata', + optional
        *.elf) — the common case, e.g. a folder pulled via adb/QDL,
      - a directory containing channel0_0 (the live-capture binary stream
        name used by `stty`+`cat` CTF capture, e.g. live/main.py's --ctf
        directory), or
      - a direct path to a .bin/channel0_0 file (sibling 'metadata' / *.elf
        still looked up in its parent directory).

    Raises CtfDecodeError if no binary stream file can be found at all.
    """
    abs_path = os.path.abspath(raw_input_path)

    if os.path.isdir(abs_path):
        ztrace_dir = abs_path
        candidate = os.path.join(ztrace_dir, "ztrace.bin")
        if not os.path.isfile(candidate):
            candidate = os.path.join(ztrace_dir, "channel0_0")
        if not os.path.isfile(candidate):
            bins = [f for f in os.listdir(ztrace_dir) if f.lower().endswith(".bin")]
            if not bins:
                raise CtfDecodeError(
                    f"No .bin / channel0_0 file found in directory: {ztrace_dir}")
            candidate = os.path.join(ztrace_dir, sorted(bins)[0])
        bin_path = candidate
    elif os.path.isfile(abs_path):
        bin_path = abs_path
        ztrace_dir = os.path.dirname(abs_path)
    else:
        raise CtfDecodeError(f"Input not found: {abs_path}")

    metadata_path = os.path.join(ztrace_dir, "metadata")
    metadata_path = metadata_path if os.path.isfile(metadata_path) else None

    elf_path = None
    try:
        elfs = [f for f in os.listdir(ztrace_dir) if f.lower().endswith(".elf")]
        if elfs:
            elf_path = os.path.join(ztrace_dir, sorted(elfs)[0])
    except OSError:
        pass

    return ZtraceInputs(bin_path, ztrace_dir, metadata_path, elf_path)


def decode_to_file(bin_path: str, metadata_path: str, out_path: str) -> int:
    """
    Decode ztrace.bin (+ its TSDL metadata) into a babeltrace2-compatible
    trace.txt at out_path.  Returns the number of events decoded.

    Raises CtfDecodeError on any failure (missing/invalid metadata, empty
    input, zero events decoded, etc.) — callers in a GUI context should
    catch this and show a QMessageBox instead of letting it propagate.
    """
    if not os.path.isfile(bin_path):
        raise CtfDecodeError(f"Input file not found: {bin_path}")
    if os.path.getsize(bin_path) == 0:
        raise CtfDecodeError(f"Input file is empty: {bin_path}")
    if not metadata_path or not os.path.isfile(metadata_path):
        raise CtfDecodeError(
            "No metadata file found next to the input ztrace.bin. "
            "Re-run trace_save on the target — it writes metadata automatically "
            "alongside ztrace.bin. Retrieve both files together.")

    parsed = _parse_metadata(metadata_path)
    return _decode(bin_path, parsed, out_path)


def decode_to_lines(bin_path: str, metadata_path: str) -> List[str]:
    """
    Decode a binary CTF stream (ztrace.bin or a live-capture channel0_0)
    entirely in memory and return the decoded text lines — no file I/O
    for the output.

    Used by the Live Dashboard's CtfStreamListener.poll() to re-decode a
    growing channel0_0 file on every tick without touching the filesystem.
    Safe to call on a file that is still being written to: the shared
    _decode_lines() loop stops cleanly at the first truncated/incomplete
    trailing record instead of raising.

    Raises CtfDecodeError on missing/invalid metadata or an empty/missing
    binary file.  Returns an empty list (not an error) if the binary file
    exists but contains no complete event yet — this is expected on the
    very first poll of a fresh capture.
    """
    if not os.path.isfile(bin_path):
        raise CtfDecodeError(f"Input file not found: {bin_path}")
    if not metadata_path or not os.path.isfile(metadata_path):
        raise CtfDecodeError(f"Metadata file not found: {metadata_path}")

    parsed = _parse_metadata(metadata_path)
    with open(bin_path, "rb") as f:
        data = f.read()
    if not data:
        return []
    return _decode_lines(data, parsed)
