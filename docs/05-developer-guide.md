<!-- SPDX-License-Identifier: Apache-2.0 -->

# 5. Developer Guide

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Local Environment Setup](#2-local-environment-setup)
3. [Firmware Build Process](#3-firmware-build-process)
4. [CTF Trace Capture](#4-ctf-trace-capture)
5. [Visualizer Launch](#5-visualizer-launch)
6. [Development Workflow](#6-development-workflow)
7. [Testing](#7-testing)
8. [Adding New Features](#8-adding-new-features)
9. [Debugging and Diagnostics](#9-debugging-and-diagnostics)
10. [CI and Code Quality](#10-ci-and-code-quality)
11. [Troubleshooting Setup Issues](#11-troubleshooting-setup-issues)

---

## 1. Prerequisites

### 1.1 Host System Requirements

| Requirement | Version | Notes |
|-------------|---------|-------|
| **OS** | Ubuntu 20.04+ | Linux required for PTY capture and babeltrace2 |
| **Python** | 3.10+ | Required for the visualizer |
| **Git** | Any recent | For workspace management |
| **CMake** | 3.20+ | For firmware build |
| **Ninja** | Any recent | Build system for west |
| **QEMU** | qemu-system-aarch64 | For running Zephyr on Cortex-A53 |
| **babeltrace2** | Any recent | For CTF trace decoding |

### 1.2 Python Package Requirements

| Package | Version | Purpose |
|---------|---------|---------|
| `PySide6` | >= 6.5.0 | Qt6 Python bindings for the visualizer UI |
| `pyelftools` | >= 0.29 | ELF file parsing for symbol resolution |

### 1.3 External Tools

| Tool | Install Command | Purpose |
|------|----------------|---------|
| `addr2line` | `sudo apt install binutils` | Symbol resolution in Heap Profiler |
| `babeltrace2` | `sudo apt install babeltrace2` | CTF trace decoding |
| `qemu-system-aarch64` | `sudo apt install qemu-system-arm` | Cortex-A53 emulation |
| `west` | `pip install west` | Zephyr workspace management |

---

## 2. Local Environment Setup

### 2.1 Step 1 — Create the Workspace

```bash
export HOME_WORKSPACE=/local/mnt/workspace/$USER
export ZEPHYR_WORKSPACE=$HOME_WORKSPACE/zephyr_workspace

mkdir -p "$ZEPHYR_WORKSPACE"
cd "$ZEPHYR_WORKSPACE"

echo "export PATH=~/.local/bin:$PATH" >> ~/.bashrc
echo 'export HOME_WORKSPACE=/local/mnt/workspace/$USER' >> ~/.bashrc
echo 'export ZEPHYR_WORKSPACE=$HOME_WORKSPACE/zephyr_workspace' >> ~/.bashrc
source ~/.bashrc
```

> **Note:** `~/.local/bin` must be in your `PATH` before installing `west` with `pip`,
> otherwise the `west` command will not be found in new terminal sessions.

### 2.2 Step 2 — Install System Dependencies

```bash
sudo apt update
sudo apt install --no-install-recommends -y \
    git cmake ninja-build gperf ccache dfu-util \
    device-tree-compiler wget python3-dev python3-pip \
    python3-setuptools python3-tk python3-wheel \
    xz-utils file make gcc gcc-multilib g++-multilib \
    libsdl2-dev python3-venv babeltrace2 \
    qemu-system-arm binutils
```

> **Notes:**
> - `babeltrace2` is required for decoding CTF traces captured from zTracer.
> - `qemu-system-arm` installs both `qemu-system-arm` (32-bit) and `qemu-system-aarch64`
>   (64-bit, required for Cortex-A53).
> - `binutils` provides `addr2line` for symbol resolution in the Heap Profiler.

### 2.3 Step 3 — Install West (Zephyr's Meta-Tool)

Install `west` inside a Python virtual environment to avoid conflicts with system packages.

```bash
python3 -m venv "$ZEPHYR_WORKSPACE/zephyr_venv"
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
pip install west
```

### 2.4 Step 4 — Initialize the Zephyr Workspace

```bash
cd "$ZEPHYR_WORKSPACE"
west init -m https://github.com/zephyrproject-rtos/zephyr --mr v4.3.0 .
west update
pip install -r "$ZEPHYR_WORKSPACE/zephyr/scripts/requirements.txt"
west zephyr-export
```

> **Note:** `west update` downloads all Zephyr modules (HALs, libraries, etc.). This may
> take several minutes depending on your internet connection.
>
> `west zephyr-export` registers Zephyr with CMake so that `find_package(Zephyr)` works
> correctly in all builds. This step is required — skipping it causes `west build` to fail.

### 2.5 Step 5 — Download and Install the Zephyr SDK

```bash
cd "$ZEPHYR_WORKSPACE"
wget https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v0.17.4/zephyr-sdk-0.17.4_linux-x86_64.tar.xz
tar xvf zephyr-sdk-0.17.4_linux-x86_64.tar.xz
cd zephyr-sdk-0.17.4
sudo ./setup.sh
```

### 2.6 Step 6 — Configure SDK Environment Variables

```bash
export ZEPHYR_SDK_INSTALL_DIR=$ZEPHYR_WORKSPACE/zephyr-sdk-0.17.4
export ZEPHYR_TOOLCHAIN_VARIANT=zephyr
export ZEPHYR_BASE=$ZEPHYR_WORKSPACE/zephyr

echo 'export ZEPHYR_SDK_INSTALL_DIR=$ZEPHYR_WORKSPACE/zephyr-sdk-0.17.4' >> ~/.bashrc
echo 'export ZEPHYR_TOOLCHAIN_VARIANT=zephyr' >> ~/.bashrc
echo 'export ZEPHYR_BASE=$ZEPHYR_WORKSPACE/zephyr' >> ~/.bashrc
```

### 2.7 Step 7 — Source the Zephyr Environment

```bash
echo "source $ZEPHYR_WORKSPACE/zephyr/zephyr-env.sh" >> ~/.bashrc
source ~/.bashrc
```

### 2.8 Step 8 — Verify the Setup (Hello World)

```bash
cd "$ZEPHYR_WORKSPACE/zephyr/samples/hello_world"
west build -b qemu_cortex_a53
west build -t run
```

**Expected output:**
```
*** Booting Zephyr OS build v4.3.0 ***
Hello World! qemu_cortex_a53
```

### 2.9 Step 9 — Set Up zTracer

```bash
# Clone the zTracer repository
git clone https://github.com/qualcomm-zephyr/zephyr-tracer.git

# Copy zTracer and dummy_apps into the workspace
cp -r zephyr-tracer/zTracer zephyr-tracer/dummy_apps ./

# Install zTracer Python dependencies (now that zTracer/ exists)
pip install -r zTracer/ztracer_visualizer/requirements.txt

# Apply the CTF patch to Zephyr
git -C "$ZEPHYR_WORKSPACE/zephyr" apply "$ZEPHYR_WORKSPACE/zTracer/zephyr_patches/ztracer_ctf_changes.patch"
```

### 2.10 Environment Activation (Subsequent Sessions)

For subsequent sessions, activate the virtual environment before building or running the visualizer:

```bash
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
source "$ZEPHYR_WORKSPACE/zephyr/zephyr-env.sh"
```

> **Important:** Use `source`, not `bash`. The `source` command runs the script in the
> current shell, which is required for environment variable exports to take effect.

---

## 3. Firmware Build Process

### 3.1 Standard Build (SMP, 2 cores)

```bash
# Activate environment first
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"

cd zTracer

# Full clean build for QEMU Cortex-A53 SMP with PTY output
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
```

**Build flags explained:**
- `-b qemu_cortex_a53/qemu_cortex_a53/smp` — target board: QEMU Cortex-A53 SMP variant
- `-p always` — always clean before building
- `-- -DQEMU_PTY=y` — enable PTY output (required for trace capture)

### 3.2 Incremental Build

```bash
west build
```

### 3.3 Run in QEMU

```bash
west build -t run
```

**Expected QEMU output:**
```
[QEMU] CPU: Cortex-A53
[QEMU] PTY: /dev/pts/3
*** Booting Zephyr OS build v4.3.0 ***
zTracer probe started
```

Note the `/dev/pts/XX` number — you will need it for trace capture.

### 3.4 Kconfig Configuration

The active Kconfig configuration is in `zTracer/prj.conf`. Key options:

```kconfig
# Core tracing
CONFIG_TRACING=y
CONFIG_TRACING_CTF=y

# zTracer probe
CONFIG_ZTRACER_PROBE_MOD_ENABLED=y
CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS=1000   # Sampling period (ms)

# Async tracing (required for function tracing; see §8.3)
CONFIG_TRACING_ASYNC=y
CONFIG_TRACING_BUFFER_SIZE=4096

# SMP
CONFIG_MP_MAX_NUM_CPUS=2

# Memory tracking
CONFIG_HEAP_MEM_POOL_SIZE=32768
CONFIG_THREAD_MONITOR=y
CONFIG_FRAME_POINTER=y                    # Heap profiler + call-stack sampling
```

To change the sampling period (e.g., to 2000 ms for lower overhead):
```kconfig
CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS=2000
```

Then rebuild: `west build -p always . -- -DQEMU_PTY=y`

---

## 4. CTF Trace Capture

### 4.1 Two-Terminal Workflow

**Terminal 1 — Build and run QEMU:**
```bash
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
cd zTracer
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run
# Note the /dev/pts/XX number
```

**Terminal 2 — Capture the CTF trace:**
```bash
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
cd zTracer
rm -rf ctf/ && mkdir -p ctf/
cp "$ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata" ctf/
stty -F /dev/pts/XX raw -echo
cat /dev/pts/XX > ctf/channel0_0
```

**To stop capture:**
1. Press `Ctrl+C` in Terminal 2 to stop the capture.
2. Press `Ctrl+C` in Terminal 1 to stop QEMU.

> After starting `cat /dev/pts/XX > ctf/channel0_0`, the terminal will appear to hang —
> this is normal. Trace recording is active. Press `Ctrl+C` when you have captured enough data.

### 4.2 Decode the Trace (Optional)

The visualizer decodes `ctf/` directly in-process (see §5.1) — this manual
`babeltrace2` step is only needed for scripted use or to inspect the decoded
text yourself.

```bash
babeltrace2 ctf/ > trace.txt
wc -l trace.txt   # Should be thousands of lines
```

### 4.3 One-Command Capture

```bash
rm -rf ctf/ && mkdir -p ctf/ && \
cp "$ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata" ctf/ && \
stty -F /dev/pts/XX raw -echo && \
cat /dev/pts/XX > ctf/channel0_0
```

---

## 5. Visualizer Launch

### 5.1 Post-Process Mode (Offline Analysis)

```bash
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
cd zTracer

# Basic launch (opens file dialog to select trace)
python ztracer_visualizer/post_process/main.py

# Launch directly with a ctf/ capture directory — decoded in-process via
# ctf_decoder, no babeltrace2 required; an *.elf in the same folder is
# auto-detected for symbol resolution
python ztracer_visualizer/post_process/main.py ctf/

# Launch with a specific pre-decoded trace file
python ztracer_visualizer/post_process/main.py trace.txt

# Launch with trace file and ELF for symbol resolution
python ztracer_visualizer/post_process/main.py trace.txt --elf build/zephyr/zephyr.elf

# Alternative syntax
python ztracer_visualizer/post_process/main.py --file trace.txt --elf build/zephyr/zephyr.elf
```

### 5.2 Live Streaming Mode (Real-Time Dashboard)

```bash
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
cd zTracer
python ztracer_visualizer/live/main.py --ctf ctf/ --interval 2.0
```

**Arguments:**
- `--ctf ctf/` — path to the CTF directory (must contain `metadata` and `channel0_0`)
- `--interval 2.0` / `-i 2.0` — polling interval in seconds (default: 2.0, minimum: 0.5)
- `--trace-txt PATH` / `-t PATH` — save the decoded text to `PATH` on every refresh (optional)
- `--debug` — enable debug logging

**Decoding:** Live mode decodes `ctf/channel0_0` in-process via the same
pure-Python `ctf_decoder` used by Post-Process mode — `babeltrace2` is **not**
required in the common case. It is used only as an automatic fallback if the
pure-Python decode fails once (e.g. an unsupported multi-stream CTF layout).

**Not available in Live mode:** Events Grid, Range Selection, the Thread
State Timeline, and the Heap Profiler window — see
`docs/02-system-architecture.md` §2.7.3 for the full comparison.

---

## 6. Development Workflow

### 6.1 Typical Feature Development Cycle

1. Identify affected files (domain, application, infrastructure, presentation).
2. Write/modify domain logic (pure Python, no UI).
3. Write unit tests in `core/tests/`.
4. Run all 170 tests — all must pass.
5. Update the presentation layer (UI widgets).
6. Manual UI test (launch visualizer).

### 6.2 Branch and Commit Conventions

```bash
# Feature branch naming
git checkout -b feature/add-cpu-freq-section
git checkout -b fix/heap-replayer-negative-bytes
git checkout -b docs/update-developer-guide

# Commit message format
git commit -m "feat(strategies): add CPU 2 lane support"
git commit -m "fix(heap_replayer): guard against negative outstanding bytes"
git commit -m "test(parsers): add viewport query edge cases"
```

### 6.3 File Header Convention

All source files must include the SPDX license header:

```python
# SPDX-License-Identifier: Apache-2.0
```

### 6.4 Import Rules

```python
# Correct: domain imports nothing from other layers
from typing import List, Optional

# Correct: presentation imports domain models only
from core.domain.models.trace import Segment, TraceData
from core.presentation.themes.dark_theme import CPU_COLORS

# Correct: use td.n_cpus (trace-detected) not NUM_CPUS (UI default)
for cpu_id in range(td.n_cpus):   # auto-detected from trace
    ...

# Wrong: domain importing from presentation
from core.presentation.themes.dark_theme import NUM_CPUS  # WRONG
```

### 6.5 Adding a New Probe Event

**Step 1:** Add parsing in `line_tokenizer.py`:
```python
if name == 'perf_new_event':
    events['perf_new_event'].append((ts, int(arg0), int(arg1)))
```

**Step 2:** Add an accessor in `trace.py`:
```python
@property
def new_event_data(self) -> List[tuple]:
    return self.events.get('perf_new_event', [])
```

**Step 3:** Add a test in `test_parsers.py`.

**Step 4:** Use the accessor in the relevant dashboard widget.

### 6.6 Adding a New CPU Core

No visualizer code changes are required. The CPU core count is **auto-detected from the
trace** at parse time by `_detect_n_cpus()` in `strategies.py` and stored in
`TraceData.n_cpus`. All rendering loops use `td.n_cpus` or `cpu_segs.items()`.

To run a 3-core firmware:

1. **`prj.conf`:** Set `CONFIG_MP_MAX_NUM_CPUS=3`
2. **Rebuild and capture** a new trace.
3. **Load the trace** — the visualizer automatically renders 3 CPU lanes.

`dark_theme.py` keeps `NUM_CPUS = 2` as a UI default for initial widget sizing before
a trace is loaded. It does not need to be changed.

---

## 7. Testing

### 7.1 Running the Full Test Suite

Single command (recommended — runs all 7 test files at once):
```bash
cd zTracer/ztracer_visualizer
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s core/tests -t . -v
```

Or run each file individually:
```bash
cd zTracer/ztracer_visualizer

python core/tests/domain/test_parsers.py -v
python core/tests/domain/test_analytics.py -v
python core/tests/domain/test_thread_state.py -v
python core/tests/domain/test_call_chain_ledger.py -v
python core/tests/domain/test_live_fixes.py -v
python core/tests/domain/test_call_timeline.py -v
python core/tests/application/test_layout_manager.py -v
```

**Total: 170 tests. All must pass before any PR.**

### 7.2 Test Suite Overview

| Test File | Tests | What it Tests |
|-----------|-------|---------------|
| `test_parsers.py` | 30 | Timestamp parsing, tokenizer, all 6 strategies, viewport query, layout state, slab block size |
| `test_analytics.py` | 15 | `ExecutionProfiler.hot_functions`, `HeapReplayer.build_timeline`, edge cases |
| `test_thread_state.py` | 24 | State machine rules, `StateSegment` invariants, blocking event handling |
| `test_call_chain_ledger.py` | 27 | `CallChainLedger` build, cross-chain free attribution, `LedgerNode` accounting |
| `test_live_fixes.py` | 31 | Live-mode incremental update edge cases |
| `test_call_timeline.py` | 26 | `FunctionFrame`, `build_call_timeline()`, stack machine edge cases, query helpers |
| `test_layout_manager.py` | 17 | `LayoutManager` CRUD, `LayoutStoreAdapter` round-trip, JSON persistence |

### 7.3 Writing New Tests

Tests follow the standard `unittest.TestCase` pattern:

```python
import sys, os, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

from core.domain.parsers.strategies import build_trace_data

class TestMyNewFeature(unittest.TestCase):

    def test_my_feature(self):
        events = {
            'thread_switched_in':  [(0.0, 0x1000, 0)],
            'thread_switched_out': [(0.5, 0x1000, 0)],
            'perf_tid_map':        [(0.0, 0, 0x1000)],
            '_thread_names':       {0: 'main'},
        }
        td = build_trace_data('/fake/path', events)
        self.assertGreater(len(td.segments), 0)

if __name__ == '__main__':
    unittest.main()
```

### 7.4 Test Coverage Requirements

- All new domain logic must have unit tests.
- Tests must not import PySide6 or any UI dependencies.
- Tests must not require a running QEMU or real trace file.

---

## 8. Adding New Features

### 8.1 Adding a New Timeline Section

1. **Create a new `_TimelineSection` subclass** in `timeline_canvas.py`.
2. **Insert into the QSplitter** in `TimelineCanvas.__init__`.
3. **Add a data accessor** in `trace.py`.
4. **Add parsing** in `line_tokenizer.py`.

The QSplitter handles layout automatically — no Y-coordinate changes needed in other sections.

### 8.2 Adding a New Memory Metric

1. **Add a property** in `trace.py`.
2. **Add a new series** to the appropriate `_ChartWidget` in `memory_dashboard.py`.
3. **Add parsing** in `line_tokenizer.py`.
4. **Add a test** in `test_analytics.py`.

### 8.3 Adding a New Function-Trace Target File

The Tier 1 function tracing (`CONFIG_ZTRACER_FN_TRACE_APP=y`) instruments exactly one
source file with `-finstrument-functions`. To change the instrumented file:

**Step 1:** Edit `dummy_apps/CMakeLists.txt`. Change the `_NET_SRC` path and the
`CONFIG_DUMMY_*_ENABLED` condition to match the new target:

```cmake
# Example: instrument dummy_sensor.c instead of dummy_network.c
if(CONFIG_ZTRACER_FN_TRACE_APP AND CONFIG_DUMMY_SENSOR_ENABLED)
    set(_SENSOR_SRC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sensor/dummy_sensor.c)
    set_source_files_properties(${_SENSOR_SRC}
        DIRECTORY ${CMAKE_SOURCE_DIR}
        PROPERTIES COMPILE_OPTIONS "-finstrument-functions")
endif()
```

**Critical:** Always use `DIRECTORY ${CMAKE_SOURCE_DIR}`. Without it, the property is set
in the `dummy_apps/` scope and is invisible to the `app` target — the flag is silently
dropped from all compile commands.

**Step 2:** Rebuild and verify:
```bash
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y

# Verify the flag is applied
python3 -c "
import json
data = json.load(open('build/compile_commands.json'))
for e in data:
    if 'dummy_sensor.c' in e.get('file', ''):
        print('finstrument:', 'finstrument-functions' in e['command'])
"
# Expected: finstrument: True
```

**Step 3:** Update the comment in `dummy_apps/CMakeLists.txt` to reflect the new target.

**Rationale for scoping to one file:** High-frequency threads (`cam_encoder`, `cam_isp`,
`aud_decoder`) generate thousands of `perf_fn_enter/exit` events per second. Instrumenting
all of `dummy_apps/` floods the 4096-byte async trace buffer, causing `perf_tid_map` and
`perf_cs_thread` events to be dropped — resulting in unresolved thread names and an empty
CPU Flame Graph.

### 8.4 Adding a New Blocking Event

1. **Add to `BLOCKING_EVENTS`** in `thread_state.py`:
```python
BLOCKING_EVENTS: frozenset = frozenset({
    'mutex_lock_blocking',
    'semaphore_take_blocking',
    'k_sleep_enter',
    'my_new_blocking_event',   # add here
})
```

2. If the new event maps to a specific state (not `STATE_BLOCKED`), add it to
   `BLOCKING_EVENT_STATE` in the same file.

3. **Add a test** in `test_thread_state.py`.

---

## 9. Debugging and Diagnostics

### 9.1 Diagnostic Script

```python
# Run from zTracer/ztracer_visualizer/
import sys
sys.path.insert(0, '.')
from core.domain.parsers.line_tokenizer import tokenize_trace_file
from core.domain.parsers.strategies import build_trace_data

path = '../trace.txt'
events = tokenize_trace_file(path)
print('Event keys:', [k for k in events if not k.startswith('_')])

td = build_trace_data(path, events)
print('Total segments:', len(td.segments))
print('Detected CPUs:', td.n_cpus)
for cpu_id in range(td.n_cpus):   # auto-detected from trace
    segs = [s for s in td.segments if s.core_id == cpu_id]
    print(f'  CPU {cpu_id}: {len(segs)} segments')
```

---

## 10. CI and Code Quality

### 10.1 Pre-PR Checklist

Before submitting a pull request:

- [ ] All 170 tests pass (run all 7 test files — see §7.1).
- [ ] SPDX license header present in all new files.
- [ ] No hardcoded pixel values or color strings outside `dark_theme.py`.
- [ ] No PySide6 imports in `core/domain/` or `core/application/`.
- [ ] `thread_color()` imported from `trace.py` (not redefined).
- [ ] `CONFIG_MP_MAX_NUM_CPUS` updated in `prj.conf` if SMP core count changed (visualizer auto-detects from trace — no code changes needed).
- [ ] New probe events have corresponding accessors in `trace.py`.
- [ ] New domain logic has unit tests.

### 10.2 Code Style

- **Python:** Follow PEP 8. Use 4-space indentation.
- **Line length:** 100 characters maximum.
- **Type hints:** Required for all public functions and methods.
- **Docstrings:** Required for all public classes and methods.
- **Comments:** Use `# -- Section --` style for section headers.

---

## 11. Troubleshooting Setup Issues

### 11.1 `west` Command Not Found

**Cause:** `~/.local/bin` is not in `PATH`.

**Fix:**
```bash
echo "export PATH=~/.local/bin:$PATH" >> ~/.bashrc
source ~/.bashrc
```

### 11.2 `west build` Fails with "CMake Error: find_package(Zephyr)"

**Cause:** `west zephyr-export` was not run.

**Fix:**
```bash
cd $ZEPHYR_WORKSPACE
west zephyr-export
```

### 11.3 `west build -t run` Shows No PTY Output

**Cause:** The build was done without `-DQEMU_PTY=y`.

**Fix:**
```bash
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run
```

### 11.4 `babeltrace2 ctf/` Produces Empty Output

**Cause 1:** The `metadata` file was not copied to `ctf/`.

**Fix:**
```bash
cp "$ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata" ctf/
```

**Cause 2:** The CTF patch was not applied to Zephyr.

**Fix:**
```bash
git -C "$ZEPHYR_BASE" apply "$ZEPHYR_WORKSPACE/zTracer/zephyr_patches/ztracer_ctf_changes.patch"
west build -p always . -- -DQEMU_PTY=y
```

### 11.5 Visualizer Fails to Import PySide6

**Cause:** PySide6 is not installed in the active Python environment.

**Fix:**
```bash
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
pip install -r zTracer/ztracer_visualizer/requirements.txt
```

### 11.6 SDK Setup Script Fails Without sudo

**Cause:** The SDK setup script requires root privileges to install udev rules.

**Fix:**
```bash
cd zephyr-sdk-0.17.4
sudo ./setup.sh
```

### 11.7 Environment Variables Not Set After Activation

**Symptom:** Commands like `west` or `ZEPHYR_BASE` are not found after opening a new terminal.

**Cause:** The virtual environment and Zephyr environment were not sourced.

**Fix:** Run both source commands at the start of each session:
```bash
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"
source "$ZEPHYR_WORKSPACE/zephyr/zephyr-env.sh"
```
