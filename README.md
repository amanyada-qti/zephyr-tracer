# zTracer — Zephyr System-Wide Profiling & Tracing

A lightweight, passive, zero-dependency profiling and tracing system for Zephyr RTOS,
implemented in C (probe) and Python (visualizer), running on QEMU Cortex-A53 (QEMU SMP).

It captures CPU load, thread scheduling, memory usage, and heap allocations as a continuous
CTF binary stream over UART — with no application code changes required.

---

## Branches

- **main** — Primary development branch. Contributors should develop submissions based on this
  branch and submit pull requests to this branch.

---

## Requirements

| Component | Requirement |
|-----------|-------------|
| Zephyr RTOS | v4.3.0+ |
| Zephyr SDK | v0.17.4 (`zephyr-sdk-0.17.4_linux-x86_64`) |
| QEMU | `sudo apt install qemu-system-arm` |
| babeltrace2 | `sudo apt install babeltrace2` |
| Python | 3.10+ with `pip install PySide6 matplotlib numpy` |
| OS | Linux (required for PTY capture and babeltrace2) |

> For a complete step-by-step environment setup, see [`zTracer/SETUP.md`](zTracer/SETUP.md).

---

## Installation Instructions

For a complete, step-by-step installation guide covering Zephyr SDK setup, west workspace
initialization, CTF patch application, and Python environment configuration, see:

**[`zTracer/SETUP.md`](zTracer/SETUP.md)**

Quick summary:
1. Set up Zephyr workspace with `west init` / `west update`
2. Apply `zTracer/zephyr_patches/ztracer_ctf_changes.patch` to the Zephyr source tree
3. Install Python dependencies: `pip install PySide6 matplotlib numpy`
4. Install system tools: `sudo apt install qemu-system-arm babeltrace2`

---

## Usage

### Step 1 — Build and Flash

```bash
# From the zTracer/ directory
cd zTracer
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run
# QEMU prints: char device redirected to /dev/pts/XX — note this path
```

### Step 2 — Capture the CTF Trace (Terminal 2)

```bash
# Copy the TSDL metadata schema required by babeltrace2
rm -rf ctf/ && mkdir -p ctf/
cp $ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata ctf/

# Start capturing the binary CTF stream from QEMU's PTY
stty -F /dev/pts/XX raw -echo && cat /dev/pts/XX > ctf/channel0_0
# Press Ctrl+C to stop capture, then stop QEMU in Terminal 1
```

### Step 3 — Visualize

**Option A — Post-process Qt viewer (recommended, after capture):**
```bash
babeltrace2 ctf/ > trace.txt
python zTracer/ztracer_visualizer/post_process/run_post_process.py --file trace.txt
```

**Option B — Live real-time dashboard (while QEMU is running):**
```bash
python zTracer/ztracer_visualizer/live/run_live.py --ctf ctf/ --interval 2.0
```

For full technical documentation — architecture, CTF events reference, dashboard panels,
heap profiler, and Kconfig options — see **[`zTracer/README.md`](zTracer/README.md)**.

---

## Development

Contributions are welcome. Please read [`CONTRIBUTING.md`](CONTRIBUTING.md) before submitting
a pull request.

---

## Getting in Contact

- [Report an Issue on GitHub](../../issues)
- [Open a Discussion on GitHub](../../discussions)

---

## License

zTracer is licensed under the BSD-3-clause License. See [`LICENSE.txt`](LICENSE.txt) for the
full license text.
