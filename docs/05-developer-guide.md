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
| `PySide6` | ≥ 6.5.0 | Qt6 Python bindings for the visualizer UI |
| `pyelftools` | ≥ 0.29 | ELF file parsing for symbol resolution |
| `matplotlib` | Any recent | Chart rendering (optional, for some utilities) |
| `numpy` | Any recent | Numerical operations (optional) |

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
# Set workspace environment variables
export HOME_WORKSPACE=/local/mnt/workspace/$USER
export ZEPHYR_WORKSPACE=$HOME_WORKSPACE/zephyr_workspace

# Create the workspace directory
mkdir -p "$ZEPHYR_WORKSPACE"
cd "$ZEPHYR_WORKSPACE"

# Persist variables across sessions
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

```bash
# Create a virtual environment
python3 -m venv "$ZEPHYR_WORKSPACE/zephyr_venv"

# Activate the virtual environment
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"

# Install west inside the virtual environment
pip install west
```

### 2.4 Step 4 — Initialize the Zephyr Workspace

```bash
cd "$ZEPHYR_WORKSPACE"

# Clone Zephyr v4.3.0 and initialize the workspace
west init -m https://github.com/zephyrproject-rtos/zephyr --mr v4.3.0 .
west update

# Install Python requirements for Zephyr scripts
pip install -r "$ZEPHYR_WORKSPACE/zephyr/scripts/requirements.txt"

# Export the Zephyr CMake package (required — skipping causes west build to fail)
west zephyr-export
```

> **Note:** `west update` downloads all Zephyr modules (HALs, libraries, etc.). This may
> take several minutes depending on your internet connection.

### 2.5 Step 5 — Download and Install the Zephyr SDK

```bash
cd "$ZEPHYR_WORKSPACE"

# Download SDK v0.17.4
wget https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v0.17.4/zephyr-sdk-0.17.4_linux-x86_64.tar.xz

# Extract the archive
tar xvf zephyr-sdk-0.17.4_linux-x86_64.tar.xz

# Run the SDK setup script (requires sudo)
cd zephyr-sdk-0.17.4
sudo ./setup.sh
```

### 2.6 Step 6 — Configure SDK Environment Variables

```bash
export ZEPHYR_SDK_INSTALL_DIR=$ZEPHYR_WORKSPACE/zephyr-sdk-0.17.4
export ZEPHYR_TOOLCHAIN_VARIANT=zephyr
export ZEPHYR_BASE=$ZEPHYR_WORKSPACE/zephyr

# Persist across sessions
echo 'export ZEPHYR_SDK_INSTALL_DIR=$ZEPHYR_WORKSPACE/zephyr-sdk-0.17.4' >> ~/.bashrc
echo 'export ZEPHYR_TOOLCHAIN_VARIANT=zephyr' >> ~/.bashrc
echo 'export ZEPHYR_BASE=$ZEPHYR_WORKSPACE/zephyr' >> ~/.bashrc
```

### 2.7 Step 7 — Source the Zephyr Environment

```bash
# Add to ~/.bashrc to source automatically in every new terminal
echo "source $ZEPHYR_WORKSPACE/zephyr/zephyr-env.sh" >> ~/.bashrc
source ~/.bashrc
```

### 2.8 Step 8 — Verify the Setup (Hello World)

```bash
# Build for single-core QEMU Cortex-A53
cd "$ZEPHYR_WORKSPACE/zephyr/samples/hello_world"
west build -b qemu_cortex_a53

# Run in QEMU
west build -t run
```

**Expected output:**
```
*** Booting Zephyr OS build v4.3.0 ***
Hello World! qemu_cortex_a53
```

### 2.9 Step 9 — Set Up zTracer

```bash
# Install zTracer Python dependencies
pip install PySide6 matplotlib numpy pyelftools

# Clone the zTracer repository
git clone git@github.com:qualcomm/Zephyr-Tracer.git

# Copy zTracer and dummy_apps into the workspace
cp -r Zephyr-Tracer/zTracer Zephyr-Tracer/dummy_apps ./

# Apply the CTF patch to Zephyr
# This adds cpu_id/prio to thread switch events and the named_event_ext type.
git -C "$ZEPHYR_WORKSPACE/zephyr" apply "$ZEPHYR_WORKSPACE/zTracer/zephyr_patches/ztracer_ctf_changes.patch"
```

### 2.10 Environment Activation Script

For subsequent sessions, use the provided `env43.sh` script instead of manually setting
all variables:

```bash
# Activate the full zTracer development environment
source env43.sh
```

`env43.sh` sets `ZEPHYR_BASE`, `ZEPHYR_SDK_INSTALL_DIR`, `ZEPHYR_TOOLCHAIN_VARIANT`,
activates `ztracer_thread_states_venv`, and sources `zephyr-env.sh`.

> **Important:** Use `source env43.sh`, not `bash env43.sh`. The `source` command runs
> the script in the current shell, which is required for environment variable exports to
> take effect.

---

## 3. Firmware Build Process

### 3.1 Standard Build (SMP, 3 cores)

```bash
# Activate environment first
source env43.sh

cd zTracer

# Full clean build for QEMU Cortex-A53 SMP with PTY output
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
```

**Build flags explained:**
- `-b qemu_cortex_a53/qemu_cortex_a53/smp` — target board: QEMU Cortex-A53 SMP variant
- `-p always` — always clean before building (equivalent to `make clean`)
- `-- -DQEMU_PTY=y` — enable PTY output (required for trace capture)

### 3.2 Incremental Build

```bash
# Rebuild only changed files (faster for iterative development)
west build
```

### 3.3 Run in QEMU

```bash
# Start QEMU (note the /dev/pts/XX number printed in the output)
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
CONFIG_ZTRACER_PROBE=y
CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS=2000   # Sampling period (ms)

# SMP
CONFIG_SMP=y
CONFIG_MP_MAX_NUM_CPUS=3

# Memory tracking
CONFIG_HEAP_MEM_POOL_SIZE=65536
CONFIG_THREAD_STACK_INFO=y
CONFIG_THREAD_MONITOR=y
```

To change the sampling period (e.g., to 1000 ms for higher resolution):
```kconfig
CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS=1000
```

Then rebuild: `west build -p always . -- -DQEMU_PTY=y`

---

## 4. CTF Trace Capture

### 4.1 Two-Terminal Workflow

**Terminal 1 — Build and run QEMU:**
```bash
source env43.sh
cd zTracer
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run
# Note the /dev/pts/XX number
```

**Terminal 2 — Capture the CTF trace:**
```bash
source env43.sh
cd zTracer

# Set up the CTF directory
rm -rf ctf/ && mkdir -p ctf/
cp "$ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata" ctf/

# Start capture (replace XX with the actual PTY number)
stty -F /dev/pts/XX raw -echo
cat /dev/pts/XX > ctf/channel0_0
```

**To stop capture:**
1. Press `Ctrl+C` in Terminal 2 to stop the capture.
2. Press `Ctrl+C` in Terminal 1 to stop QEMU.

### 4.2 Decode the Trace

```bash
# Decode CTF binary to human-readable text
babeltrace2 ctf/ > trace.txt

# Verify the trace was captured correctly
wc -l trace.txt   # Should be thousands of lines
head -20 trace.txt
```

### 4.3 One-Command Capture

```bash
# Combined setup and capture (replace XX with PTY number)
rm -rf ctf/ && mkdir -p ctf/ && \
cp "$ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata" ctf/ && \
stty -F /dev/pts/XX raw -echo && \
cat /dev/pts/XX > ctf/channel0_0
```

---

## 5. Visualizer Launch

### 5.1 Post-Process Mode (Offline Analysis)

```bash
source env43.sh
cd zTracer

# Basic launch (opens file dialog to select trace)
python ztracer_visualizer/post_process/main.py

# Launch with a specific trace file
python ztracer_visualizer/post_process/main.py trace.txt

# Launch with trace file and ELF for symbol resolution
python ztracer_visualizer/post_process/main.py trace.txt --elf build/zephyr/zephyr.elf

# Alternative syntax
python ztracer_visualizer/post_process/main.py --file trace.txt --elf build/zephyr/zephyr.elf
```

### 5.2 Live Streaming Mode (Real-Time Dashboard)

```bash
source env43.sh
cd zTracer

# Start live dashboard (while QEMU is running)
python ztracer_visualizer/live/main.py --ctf ctf/ --interval 2.0
```

**Arguments:**
- `--ctf ctf/` — path to the CTF directory (must contain `metadata` and `channel0_0`)
- `--interval 2.0` — polling interval in seconds (default: 2.0)

### 5.3 Utility Scripts

```bash
# Dump all parsed events to stdout (for debugging)
python dump_events.py trace.txt

# Convert trace to Perfetto JSON (for Chrome tracing UI)
python perfetto_json.py trace.txt > trace.json
# Open trace.json at https://ui.perfetto.dev
```

---

## 6. Development Workflow

### 6.1 Typical Feature Development Cycle

```mermaid
flowchart LR
    A["1. Read PROJECT_GUIDELINES.md\nand TASK_CONTEXT.md"] --> B
    B["2. Identify affected files\n(domain, application, infrastructure,\npresentation)"] --> C
    C["3. Write/modify domain logic\n(pure Python, no UI)"] --> D
    D["4. Write unit tests\n(core/tests/)"] --> E
    E["5. Run tests\n(all 85 must pass)"] --> F
    F["6. Update presentation layer\n(UI widgets)"] --> G
    G["7. Manual UI test\n(launch visualizer)"] --> H
    H["8. Update TASK_CONTEXT.md\nif significant changes"]
```

### 6.2 Branch and Commit Conventions

```bash
# Feature branch naming
git checkout -b feature/cpu-3-lane-support
git checkout -b fix/heap-replayer-negative-bytes
git checkout -b docs/update-developer-guide

# Commit message format
git commit -m "feat(strategies): add CPU 2 lane support (NUM_CPUS=3)"
git commit -m "fix(heap_replayer): guard against negative outstanding bytes"
git commit -m "test(parsers): add 6 CPU 2 lane tests"
```

### 6.3 File Header Convention

All source files must include the SPDX license header:

```python
# SPDX-License-Identifier: Apache-2.0
```

### 6.4 Import Rules

```python
# ✅ Correct: domain imports nothing from other layers
# core/domain/models/trace.py
from typing import List, Optional
# No PySide6, no subprocess, no infrastructure imports

# ✅ Correct: presentation imports domain models only
# core/presentation/screens/components/timeline_canvas.py
from core.domain.models.trace import Segment, TraceData
from core.presentation.themes.dark_theme import NUM_CPUS, CPU_COLORS

# ❌ Wrong: domain importing from presentation
# core/domain/parsers/strategies.py
from core.presentation.themes.dark_theme import NUM_CPUS  # WRONG!
```

### 6.5 Adding a New Probe Event

When the firmware probe emits a new event type, follow these steps:

**Step 1:** Add parsing in `line_tokenizer.py`:
```python
# In tokenize_trace_file(), add a new named_event handler:
if name == 'perf_new_event':
    events['perf_new_event'].append((ts, int(arg0), int(arg1)))
```

**Step 2:** Add an accessor in `trace.py`:
```python
@property
def new_event_data(self) -> List[tuple]:
    return self.events.get('perf_new_event', [])
    # Each event: (ts: float, arg0: int, arg1: int)
```

**Step 3:** Add a test in `test_parsers.py`:
```python
def test_new_event_extracted(self):
    lines = [
        '[00:00:00.100000000] zephyr:named_event: { name = "perf_new_event", arg0 = 42, arg1 = 100 }',
    ]
    events = self._make_trace(lines)
    self.assertIn('perf_new_event', events)
    ts, a0, a1 = events['perf_new_event'][0]
    self.assertEqual(a0, 42)
    self.assertEqual(a1, 100)
```

**Step 4:** Use the accessor in the relevant dashboard widget.

### 6.6 Adding a New CPU Core

To increase the number of CPU cores from 3 to 4:

1. **`dark_theme.py`:** Change `NUM_CPUS = 3` → `NUM_CPUS = 4`
2. **`strategies.py`:** Change `NUM_CPUS = 3` → `NUM_CPUS = 4`
3. **`prj.conf`:** Change `CONFIG_MP_MAX_NUM_CPUS=3` → `CONFIG_MP_MAX_NUM_CPUS=4`
4. **Run all 85 tests** to verify no regressions.

No other code changes are needed — all rendering loops and parsing guards use
`range(NUM_CPUS)` and `0 <= cpu_id < NUM_CPUS`.

---

## 7. Testing

### 7.1 Running the Full Test Suite

```bash
cd zTracer/ztracer_visualizer

# Run all test suites
python core/tests/domain/test_parsers.py -v
python core/tests/domain/test_analytics.py -v
python core/tests/domain/test_thread_state.py -v
python core/tests/application/test_layout_manager.py -v
```

**Expected output:**
```
Ran 29 tests in 7.982s
OK
Ran 15 tests in 0.028s
OK
Ran 24 tests in 0.030s
OK
Ran 17 tests in 0.034s
OK
```

**Total: 85 tests. All must pass before any PR.**

### 7.2 Test Suite Overview

| Test File | Tests | What it Tests |
|-----------|-------|---------------|
| `test_parsers.py` | 29 | Timestamp parsing, tokenizer, all 6 strategies, CPU 2 lane, viewport query, layout state |
| `test_analytics.py` | 15 | `ExecutionProfiler.hot_functions`, `HeapReplayer.build_timeline`, edge cases |
| `test_thread_state.py` | 24 | State machine rules, `StateSegment` invariants, blocking event handling |
| `test_layout_manager.py` | 17 | `LayoutManager` CRUD, `LayoutStoreAdapter` round-trip, JSON persistence |

### 7.3 Writing New Tests

Tests follow the standard `unittest.TestCase` pattern:

```python
# core/tests/domain/test_parsers.py
import sys, os, unittest, tempfile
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
- Use `tempfile.NamedTemporaryFile` for trace file tests.

---

## 8. Adding New Features

### 8.1 Adding a New Timeline Section

To add a new section to the CPU Dashboard (e.g., a CPU Frequency section):

1. **Create a new `_TimelineSection` subclass** in `timeline_canvas.py`:
```python
class CpuFreqSection(_TimelineSection):
    def __init__(self, vm: TimelineViewModel, parent=None):
        super().__init__(vm, _FREQ_H_SU, parent)
        # ... initialize Y-axis and scene view

    def load_trace(self, td: TraceData) -> None:
        # Build frequency series from td.cpu_freq_events
        pass

    def _repaint_scene(self) -> None:
        # Draw step-function frequency lines
        pass
```

2. **Insert into the QSplitter** in `TimelineCanvas.__init__`:
```python
self._splitter.addWidget(CpuFreqSection(vm, self))
```

3. **Add a data accessor** in `trace.py`:
```python
@property
def cpu_freq_events(self) -> List[tuple]:
    return self.events.get('perf_cpu_freq', [])
```

4. **Add parsing** in `line_tokenizer.py`.

No Y-coordinate changes are needed in other sections — the QSplitter handles layout
automatically.

### 8.2 Adding a New Memory Metric

To add a new metric to the Memory Dashboard:

1. **Add a property** in `trace.py`:
```python
@property
def new_memory_events(self) -> List[tuple]:
    return self.events.get('perf_new_memory', [])
```

2. **Add a new series** to the appropriate `_ChartWidget` in `memory_dashboard.py`:
```python
def _refresh_new_chart(self):
    series = []
    for ts, value in self._trace_data.new_memory_events:
        series.append(('New Metric', [(ts, value)], '#bc8cff'))
    self._new_chart.set_data(series, self._trace_data.total_duration)
```

3. **Add parsing** in `line_tokenizer.py`.

4. **Add a test** in `test_analytics.py`.

### 8.3 Adding a New Blocking Event

To add a new blocking event to the thread state machine:

1. **Add to `BLOCKING_EVENTS`** in `thread_state.py`:
```python
BLOCKING_EVENTS: frozenset = frozenset({
    'mutex_lock_blocking',
    'semaphore_take_blocking',
    'thread_sched_pend',
    'k_sleep_enter',
    'my_new_blocking_event',   # ← Add here
})
```

2. **Add a test** in `test_thread_state.py`:
```python
def test_new_blocking_event_transitions_to_blocked(self):
    # ... test that the new event causes BLOCKED state
```

---

## 9. Debugging and Diagnostics

### 9.1 Dump Parsed Events

```bash
# Dump all parsed events to stdout for inspection
python dump_events.py zTracer/trace.txt

# Filter to specific event types
python dump_events.py zTracer/trace.txt | grep perf_cpu_load
python dump_events.py zTracer/trace.txt | grep thread_switched_in | head -20
```

### 9.2 Diagnostic Script

To check what the parser produces for a specific trace:

```python
# Run from zTracer/ztracer_visualizer/
import sys
sys.path.insert(0, '.')
from core.domain.parsers.line_tokenizer import tokenize_trace_file
from core.domain.parsers.strategies import build_trace_data, NUM_CPUS

path = '../trace.txt'
events = tokenize_trace_file(path)

print('Event keys:', [k for k in events if not k.startswith('_')])
print('thread_switched_in count:', len(events.get('thread_switched_in', [])))

td = build_trace_data(path, events)
print('Total segments:', len(td.segments))
for cpu_id in range(NUM_CPUS):
    segs = [s for s in td.segments if s.core_id == cpu_id]
    print(f'  CPU {cpu_id}: {len(segs)} segments')
```

### 9.3 Perfetto Export

```bash
# Convert trace to Perfetto JSON for Chrome tracing UI
python perfetto_json.py zTracer/trace.txt > trace.json

# Open in Chrome: chrome://tracing
# Or at: https://ui.perfetto.dev
```

### 9.4 Common Debug Patterns

**Check which strategy was selected:**
```python
# Add temporary debug print to build_trace_data()
print(f"Strategy: {'1' if native_in and native_out and tid_map_events and native_has_cpu else '...'}")
```

**Check CPU ID distribution:**
```python
cpu_ids = set(e[2] for e in events.get('thread_switched_in', []))
print(f'CPU IDs in trace: {sorted(cpu_ids)}')
```

**Check thread name resolution:**
```python
print('Thread name map:', td.thread_name_map)
```

---

## 10. CI and Code Quality

### 10.1 Pre-PR Checklist

Before submitting a pull request:

- [ ] All 85 tests pass: `python core/tests/domain/test_parsers.py -v` etc.
- [ ] SPDX license header present in all new files.
- [ ] No hardcoded pixel values or color strings outside `dark_theme.py`.
- [ ] No PySide6 imports in `core/domain/` or `core/application/`.
- [ ] `thread_color()` imported from `trace.py` (not redefined).
- [ ] `NUM_CPUS` updated in both `dark_theme.py` and `strategies.py` if SMP config changed.
- [ ] New probe events have corresponding accessors in `trace.py`.
- [ ] New domain logic has unit tests.
- [ ] `TASK_CONTEXT.md` updated if significant architectural changes were made.

### 10.2 CI Pipeline

The CI pipeline (`.github/workflows/qcom-preflight-checks.yml`) runs:

| Check | Tool | What it Verifies |
|-------|------|-----------------|
| **Semgrep** | `semgrep` | Static analysis for security and code quality |
| **Dependency review** | GitHub Actions | License compliance for Python dependencies |
| **Copyright check** | Custom script | SPDX header present in all source files |

### 10.3 Code Style

- **Python:** Follow PEP 8. Use 4-space indentation.
- **Line length:** 100 characters maximum.
- **Type hints:** Required for all public functions and methods.
- **Docstrings:** Required for all public classes and methods.
- **Comments:** Use `# ── Section ──` style for section headers (UTF-8 box-drawing).

---

## 11. Troubleshooting Setup Issues

### 11.1 `west` Command Not Found

**Symptom:** `west: command not found` after `pip install west`.

**Cause:** `~/.local/bin` is not in `PATH`.

**Fix:**
```bash
echo "export PATH=~/.local/bin:$PATH" >> ~/.bashrc
source ~/.bashrc
```

### 11.2 `west build` Fails with "CMake Error: find_package(Zephyr)"

**Symptom:** CMake cannot find the Zephyr package.

**Cause:** `west zephyr-export` was not run.

**Fix:**
```bash
cd $ZEPHYR_WORKSPACE
west zephyr-export
```

### 11.3 `west build -t run` Shows No PTY Output

**Symptom:** QEMU starts but no `/dev/pts/XX` is printed.

**Cause:** The build was done without `-DQEMU_PTY=y`.

**Fix:**
```bash
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run
```

### 11.4 `babeltrace2 ctf/` Produces Empty Output

**Symptom:** `trace.txt` is empty or very short.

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

**Symptom:** `ModuleNotFoundError: No module named 'PySide6'`

**Cause:** PySide6 is not installed in the active Python environment.

**Fix:**
```bash
source env43.sh   # Activate the correct virtual environment
pip install PySide6>=6.5.0
```

### 11.6 SDK Setup Script Fails Without sudo

**Symptom:** `./setup.sh` fails with permission errors.

**Cause:** The SDK setup script requires root privileges to install udev rules.

**Fix:**
```bash
cd zephyr-sdk-0.17.4
sudo ./setup.sh
```

### 11.7 `source env43.sh` vs `bash env43.sh`

**Symptom:** Environment variables are not set after running `env43.sh`.

**Cause:** `bash env43.sh` runs the script in a subshell; exports do not propagate to
the parent shell.

**Fix:** Always use `source env43.sh` (or `. env43.sh`):
```bash
source env43.sh   # ✅ Correct
bash env43.sh     # ❌ Wrong — variables lost after script exits