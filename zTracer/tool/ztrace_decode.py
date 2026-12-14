#!/usr/bin/env python3
"""
ztrace_decode.py — decode a ztrace/ capture (ztrace.bin + metadata) into
trace.txt, in pure Python (stdlib only). No babeltrace2 dependency, so
this runs identically on Windows and Linux. Self-contained: no imports
from this repo, so it can be packaged/downloaded as a single file.

How it works: the CTF TSDL "metadata" file retrieved alongside ztrace.bin
is plain text describing every event's id and field layout. This script
parses that file at runtime (not hardcoded), then walks the binary
ztrace.bin stream decoding each event's fixed-size header (timestamp,
id) and type-specific fields using struct, writing output lines in the
same format babeltrace2 produces, compatible with the existing visualiser.

Usage:
    ztrace_decode <ztrace_dir_or_bin> [--out trace.txt] [--metadata <file>]

Exit codes: 0 ok, 2 bad args, 3 metadata parse failed, 4 decode failed.
"""

import argparse
import os
import re
import sys

# ── TSDL type table (name -> (size_bytes, signed, is_string)) ────────────────
# Populated from "typealias integer {...} := name;" lines in metadata.
_BASE_TYPES = {}

_EVENT_HEADER_FIELDS = [("uint32_t", "timestamp", None), ("uint16_t", "id", None)]


def _err(code: int, message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(code)


def _warn(message: str) -> None:
    print(f"WARNING: {message}", file=sys.stderr)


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


def _parse_typealiases(text: str) -> None:
    for m in re.finditer(
        r"typealias\s+integer\s*\{([^}]*)\}\s*:=\s*(\w+)\s*;", text
    ):
        body, alias = m.group(1), m.group(2)
        size_m = re.search(r"size\s*=\s*(\d+)", body)
        signed_m = re.search(r"signed\s*=\s*(true|false)", body)
        encoding_m = re.search(r"encoding\s*=\s*(\w+)", body)
        size_bits = int(size_m.group(1)) if size_m else 32
        signed = signed_m and signed_m.group(1) == "true"
        is_string = bool(encoding_m)
        _BASE_TYPES[alias] = (size_bits // 8, bool(signed), is_string)


_FIELD_RE = re.compile(r"(\w+)\s+(\w+)(?:\[(\d+)\])?")


def _parse_fields_block(fields_text: str) -> list:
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


def _parse_events(text: str) -> dict:
    """Returns {event_id: (name, [(type_name, field_name, array_len), ...], has_fields_clause)}.

    has_fields_clause distinguishes an explicit empty 'fields := struct {};'
    (babeltrace2 prints "{ }") from no fields clause at all, e.g. idle
    (babeltrace2 prints nothing after the colon)."""
    events = {}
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
        fields = []
        has_fields_clause = bool(fields_m)
        if fields_m:
            fblock_start = fields_m.end() - 1
            fblock_end = _find_balanced(block, fblock_start)
            if fblock_end != -1:
                fields = _parse_fields_block(block[fblock_start + 1:fblock_end])

        events[event_id] = (event_name, fields, has_fields_clause)
        pos = block_end + 1

    return events


def parse_metadata(metadata_path: str) -> dict:
    """Parses the TSDL metadata file into {event_id: (name, fields)}."""
    with open(metadata_path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()

    if "/* CTF " not in text:
        _err(3, f"{metadata_path} does not look like CTF TSDL metadata "
                 "(missing '/* CTF ... */' signature).")

    _parse_typealiases(text)
    if not _BASE_TYPES:
        _err(3, f"No typealias integer declarations found in {metadata_path}.")

    events = _parse_events(text)
    if not events:
        _err(3, f"No event declarations found in {metadata_path}.")

    return events


def _field_size(type_name: str, array_len) -> int:
    base = _BASE_TYPES.get(type_name)
    if base is None:
        _warn(f"Unknown TSDL type '{type_name}'; assuming 4-byte unsigned.")
        base = (4, False, False)
    elem_size, _signed, _is_string = base
    return elem_size * (array_len if array_len else 1)


def _decode_field(data: bytes, offset: int, type_name: str, array_len):
    """Returns (value, bytes_consumed)."""
    base = _BASE_TYPES.get(type_name, (4, False, False))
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


def decode(ctf_bin_path: str, events: dict, out_path: str) -> None:
    with open(ctf_bin_path, "rb") as f:
        data = f.read()

    header_size = sum(_field_size(t, n) for t, _, n in _EVENT_HEADER_FIELDS)

    virtual_ns = 0
    last_raw_ts = None
    decoded_count = 0
    offset = 0
    truncated = False

    with open(out_path, "w", encoding="utf-8", newline="\n") as out:
        while offset < len(data):
            if offset + header_size > len(data):
                truncated = True
                break

            raw_ts, _ = _decode_field(data, offset, "uint32_t", None)
            event_id, _ = _decode_field(data, offset + 4, "uint16_t", None)
            offset += header_size

            event = events.get(event_id)
            if event is None:
                _warn(f"No event class with ID 0x{event_id:x} at byte offset "
                      f"{offset - header_size}; stopping decode (stream desync).")
                break

            event_name, fields, has_fields_clause = event

            record_size = sum(_field_size(t, n) for t, _, n in fields)
            if offset + record_size > len(data):
                truncated = True
                break

            field_strs = []
            foff = offset
            for type_name, field_name, array_len in fields:
                value, consumed = _decode_field(data, foff, type_name, array_len)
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
                out.write(f"[{ts_str}] {event_name}: {{ {', '.join(field_strs)} }}\n")
            elif has_fields_clause:
                out.write(f"[{ts_str}] {event_name}: {{ }}\n")
            else:
                out.write(f"[{ts_str}] {event_name}: \n")

            decoded_count += 1

    if truncated:
        _warn(f"Last event truncated at byte offset {offset} (buffer tail is "
              f"zero-padded). {decoded_count:,} events decoded successfully.")

    if decoded_count == 0:
        _err(4, "No events decoded — check that ztrace.bin and metadata match.")

    print(f"Decoded {decoded_count:,} events -> {out_path}")


def _resolve_input(raw_input_path: str) -> tuple:
    abs_path = os.path.abspath(raw_input_path)

    if os.path.isdir(abs_path):
        ztrace_dir = abs_path
        candidate = os.path.join(ztrace_dir, "ztrace.bin")
        if not os.path.isfile(candidate):
            bins = [f for f in os.listdir(ztrace_dir) if f.lower().endswith(".bin")]
            if not bins:
                _err(2, f"No .bin file found in directory: {ztrace_dir}")
            candidate = os.path.join(ztrace_dir, sorted(bins)[0])
        bin_path = candidate
    elif os.path.isfile(abs_path):
        bin_path = abs_path
        ztrace_dir = os.path.dirname(abs_path)
    else:
        _err(2, f"Input not found: {abs_path}")
        return "", "", None  # unreachable

    metadata = os.path.join(ztrace_dir, "metadata")
    return bin_path, ztrace_dir, (metadata if os.path.isfile(metadata) else None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("ztrace_input",
                         help="Path to the ztrace/ folder (ztrace.bin + metadata), or to ztrace.bin.")
    parser.add_argument("--out", metavar="trace_txt", default=None,
                         help="Output path for trace.txt (default: <ztrace_folder>/trace.txt).")
    parser.add_argument("--metadata", metavar="metadata_file", default=None,
                         help="Explicit metadata file path (default: sibling 'metadata' file).")
    args = parser.parse_args()

    bin_path, ztrace_dir, metadata_hint = _resolve_input(args.ztrace_input)
    if not os.path.isfile(bin_path):
        _err(2, f"Input file not found: {bin_path}")
    if os.path.getsize(bin_path) == 0:
        _err(2, f"Input file is empty: {bin_path}")

    metadata_path = os.path.abspath(args.metadata) if args.metadata else metadata_hint
    if metadata_path is None or not os.path.isfile(metadata_path):
        _err(2, "No metadata file found next to the input ztrace.bin. "
                "Re-run trace_save on the target — it writes metadata automatically "
                "alongside ztrace.bin. Retrieve both files together, or pass --metadata.")

    out_path = os.path.abspath(args.out) if args.out else os.path.join(ztrace_dir, "trace.txt")

    print("=== Step 1: parse metadata ===")
    events = parse_metadata(metadata_path)
    print(f"Parsed {len(events)} event definitions from {metadata_path}")

    print("\n=== Step 2: decode ztrace.bin ===")
    decode(bin_path, events, out_path)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        sys.exit(130)