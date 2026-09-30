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

Zephyr v4.3.0+, Zephyr SDK v0.17.4, Python 3.10+, Linux host.

For the full requirements list with version floors and install commands, see
**[`docs/05-developer-guide.md`](docs/05-developer-guide.md) §1**.

---

## Installation Instructions

For a complete, step-by-step installation guide covering Zephyr SDK setup, west workspace
initialization, CTF patch application, and Python environment configuration, see:

**[`docs/05-developer-guide.md`](docs/05-developer-guide.md)**

Quick summary:
1. Set up Zephyr workspace with `west init` / `west update`
2. Apply `zTracer/zephyr_patches/ztracer_ctf_changes.patch` to the Zephyr source tree
3. Install Python dependencies: `pip install -r zTracer/ztracer_visualizer/requirements.txt`
4. Install system tools: `sudo apt install qemu-system-arm babeltrace2 binutils`

---

## Usage

### Step 1 — Build and Flash

```bash
cd zTracer
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run
# QEMU prints: char device redirected to /dev/pts/XX — note this path
```

### Step 2 — Capture the CTF Trace (Terminal 2)

```bash
rm -rf ctf/ && mkdir -p ctf/
cp $ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata ctf/
stty -F /dev/pts/XX raw -echo && cat /dev/pts/XX > ctf/channel0_0
# Press Ctrl+C to stop capture, then stop QEMU in Terminal 1
```

### Step 3 — Visualize

**Option A — Post-process analyzer (recommended, after capture):**
```bash
babeltrace2 ctf/ > trace.txt
python zTracer/ztracer_visualizer/post_process/main.py --file trace.txt
```

**Option B — Live real-time dashboard (while QEMU is running):**
```bash
python zTracer/ztracer_visualizer/live/main.py --ctf ctf/ --interval 2.0
```

For full technical documentation — architecture, CTF events reference, dashboard panels,
heap profiler, and Kconfig options — see **[`zTracer/README.md`](zTracer/README.md)**.

For the full documentation set, see **[`docs/README.md`](docs/README.md)**.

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

zTracer is licensed under the BSD-3-Clause License. See [`LICENSE`](LICENSE) for the
full license text.