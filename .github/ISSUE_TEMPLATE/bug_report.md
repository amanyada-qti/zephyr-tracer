---
name: Bug report
about: Report a bug in zTracer (Probe or Visualizer)
title: '[BUG] '
labels: 'bug'
assignees: ''

---

**Component**
- [ ] Firmware Probe (`ztracer_probe`)
- [ ] Visualizer — Post-Process (`post_process`)
- [ ] Visualizer — Live Mode (`live`)
- [ ] CTF Decoder / Symbol Resolver (`ctf_decoder`, `addr2line` / ELF)

**Describe the bug**
A clear and concise description of what the bug is.

**To Reproduce**
1. Build/Run target with `...`
2. Capture/Load trace `...`
3. Open panel / click on `...`
4. See error

**Expected behavior**
A clear and concise description of what you expected to happen.

**Logs / Screenshots**
Attach screenshots, traceback, or relevant `trace.txt` lines.

**Target Environment (Firmware):**
 - Board / Target: [e.g. `qemu_cortex_a53/smp`, Wasp NSP]
 - Zephyr & SDK Version: [e.g. Zephyr v4.3.0, SDK 0.17.4]
 - Key Kconfigs: [e.g. `CONFIG_TRACING_ASYNC=y`, `CONFIG_FRAME_POINTER=y`]

**Host Environment (Visualizer):**
 - OS: [e.g. Ubuntu 22.04, Windows 11]
 - Python & PySide6 Version: [e.g. Python 3.12, PySide6 6.x]

**Additional context**
Add any other context (e.g. trace size, `zephyr.elf` availability) here.
