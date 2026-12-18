# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

"""
@file subprocess_env.py
@brief Shared environment helper for spawning external CLI tools (addr2line).

NOTE: Investigation (devcompute, Dec 2026) measured addr2line at ~0.93s/call
identically in both the PyInstaller-frozen executable and a plain venv run
against the same 121MB zephyr.elf. The inherited LD_LIBRARY_PATH/_MEIPASS
from PyInstaller's --onefile bootloader was ruled out as a performance cause.
This helper is kept only for correctness/hygiene (avoid the bundle's temp
extraction dir leaking into child-process library search paths), not as a
performance fix. The real cost is addr2line re-parsing DWARF debug info on
every invocation; the fix is batching calls, not sanitizing the environment.
"""

from __future__ import annotations

import os
import sys


def subprocess_env() -> dict:
    """Environment for spawning external tools (addr2line).

    When running as a PyInstaller --onefile frozen executable, the
    bootloader injects LD_LIBRARY_PATH (Linux) / prepends to PATH
    (Windows) pointing at its extraction temp directory, so the bundled
    Python interpreter and its bundled shared libraries resolve
    correctly. That override is inherited by every subprocess. This
    strips it so external tools like addr2line always resolve their
    own dependencies via the normal system search path, regardless of
    how this app itself was launched.
    """
    env = os.environ.copy()

    orig_ld_path = env.pop('LD_LIBRARY_PATH_ORIG', None)
    if orig_ld_path is not None:
        env['LD_LIBRARY_PATH'] = orig_ld_path
    elif getattr(sys, 'frozen', False):
        env.pop('LD_LIBRARY_PATH', None)

    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            path_sep = os.pathsep
            parts = env.get('PATH', '').split(path_sep)
            parts = [p for p in parts if p and os.path.normcase(os.path.normpath(p))
                     != os.path.normcase(os.path.normpath(meipass))]
            env['PATH'] = path_sep.join(parts)

    return env