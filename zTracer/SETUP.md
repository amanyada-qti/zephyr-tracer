### Zephyr Environment Setup Guide

This guide walks through setting up a complete Zephyr RTOS development environment from scratch, including the SDK, workspace, and Python tooling required for zTracer.
Prerequisites: Ubuntu 20.04 or newer (or equivalent Debian-based Linux distribution).

## Step 1. Create the Workspace
Every user's base workspace is at `/local/mnt/workspace/<username>`.

# 1a. Set workspace environment variables
export HOME_WORKSPACE=/local/mnt/workspace/$USER
export ZEPHYR_WORKSPACE=$HOME_WORKSPACE/zephyr_workspace

# 1b. Create the workspace directory
mkdir -p "$ZEPHYR_WORKSPACE"
cd "$ZEPHYR_WORKSPACE"

# 1c. Persist the variables and ensure `~/.local/bin` is in your `PATH`:
echo "export PATH=~/.local/bin:$PATH" >> ~/.bashrc
echo 'export HOME_WORKSPACE=/local/mnt/workspace/$USER' >> ~/.bashrc
echo 'export ZEPHYR_WORKSPACE=$HOME_WORKSPACE/zephyr_workspace' >> ~/.bashrc
source ~/.bashrc

Note: `~/.local/bin` must be in your `PATH` before installing `west` with `pip`, otherwise the `west` command will not be found in new terminal sessions.

## Step 2. Install System Dependencies
sudo apt update
sudo apt install --no-install-recommends -y \
    git cmake ninja-build gperf ccache dfu-util \
    device-tree-compiler wget python3-dev python3-pip \
    python3-setuptools python3-tk python3-wheel \
    xz-utils file make gcc gcc-multilib g++-multilib \
    libsdl2-dev python3-venv babeltrace2 \
    qemu-system-arm

Notes:
    `babeltrace2` is required for decoding CTF traces captured from zTracer.
    `qemu-system-arm` is required for running Zephyr on QEMU. The Zephyr SDK provides the cross-compilation toolchain but does **not** include the QEMU emulator. This package installs both `qemu-system-arm` (32-bit) and `qemu-system-aarch64` (64-bit, required for Cortex-A53).

## Step 3. Install West (Zephyr's Meta-Tool)
West is Zephyr's workspace management tool. Install it inside a Python virtual environment to avoid conflicts with system packages.

# 3a. Create a virtual environment
python3 -m venv "$ZEPHYR_WORKSPACE/zephyr_venv"

# 3b. Activate the virtual environment
source "$ZEPHYR_WORKSPACE/zephyr_venv/bin/activate"

# 3c. Install west inside the virtual environment
pip install west


## Step 4. Initialize the Zephyr workspace

# 4a. Clone Zephyr and Install the SDK 
cd "$ZEPHYR_WORKSPACE"
west init -m https://github.com/zephyrproject-rtos/zephyr --mr v4.3.0 .
west update

Note: `west update` downloads all Zephyr modules (HALs, libraries, etc.). This may take several minutes depending on your internet connection.

# 4b. Install Python requirements for Zephyr scripts
pip install -r "$ZEPHYR_WORKSPACE/zephyr/scripts/requirements.txt"

# 4c. Export the Zephyr CMake package
west zephyr-export

Note: This step registers Zephyr with CMake so that `find_package(Zephyr)` works correctly in all builds.This step is required — skipping it will cause `west build` to fail.

## Step 5. Download and install the Zephyr SDK

# 5a. Download the SDK (version 0.17.4)
cd "$ZEPHYR_WORKSPACE"
wget https://github.com/zephyrproject-rtos/sdk-ng/releases/download/v0.17.4/zephyr-sdk-0.17.4_linux-x86_64.tar.xz

# 5b. Extract the archive
tar xvf zephyr-sdk-0.17.4_linux-x86_64.tar.xz

# 5c. Run the SDK setup script
cd zephyr-sdk-0.17.4
sudo ./setup.sh
Note : ./setup is failing without sudo.

## Step 6. Configure SDK Environment Variables
export ZEPHYR_SDK_INSTALL_DIR=$ZEPHYR_WORKSPACE/zephyr-sdk-0.17.4
export ZEPHYR_TOOLCHAIN_VARIANT=zephyr
export ZEPHYR_BASE=$ZEPHYR_WORKSPACE/zephyr

# 6a. Persist across sessions
echo 'export ZEPHYR_SDK_INSTALL_DIR=$ZEPHYR_WORKSPACE/zephyr-sdk-0.17.4' >> ~/.bashrc
echo 'export ZEPHYR_TOOLCHAIN_VARIANT=zephyr' >> ~/.bashrc
echo 'export ZEPHYR_BASE=$ZEPHYR_WORKSPACE/zephyr' >> ~/.bashrc


## Step 7. Source the Zephyr Environment

# 7a. Add to ~/.bashrc to source automatically in every new terminal
echo "source $ZEPHYR_WORKSPACE/zephyr/zephyr-env.sh" >> ~/.bashrc
source ~/.bashrc

## Step 8. Build Your First Zephyr App (Hello World)
Verify the setup by building and running the classic Hello World sample on QEMU Cortex-A53.

# 8a. Build for single-core QEMU Cortex-A53
cd "$ZEPHYR_WORKSPACE/zephyr/samples/hello_world"
west build -b qemu_cortex_a53

# 8b. Run in QEMU
west build -t run

Expected output:
*** Booting Zephyr OS build v4.3.0 ***
Hello World! qemu_cortex_a53

## Step 9. Setup for zTracer

Prerequisites: Zephyr environment is set up (Steps 1–8), virtual environment is active (`zephyr_venv`), and current directory is `$ZEPHYR_WORKSPACE`.

# 9a. Install zTracer Python dependencies
pip install PySide6 matplotlib numpy

# 9b. Clone the zTracer repository
git clone git@github.com:qualcomm/Zephyr-Tracer.git

# 9c. Copy zTracer and dummy_apps into the workspace
cp -r Zephyr-Tracer/zTracer Zephyr-Tracer/dummy_apps ./

# 9d. Apply the CTF patch to Zephyr
# This adds cpu_id/prio to thread switch events and the named_event_ext type.
git -C "$ZEPHYR_WORKSPACE/zephyr" apply "$ZEPHYR_WORKSPACE/zTracer/zephyr_patches/ztracer_ctf_changes.patch"

# 9e. Terminal 1 — Build and run QEMU
cd "$ZEPHYR_WORKSPACE/zTracer"
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run

Note the `/dev/pts/XX` number printed by QEMU.

# 9f. Terminal 2 — Capture the CTF trace
# Prerequisites: zephyr_venv active, current directory is $ZEPHYR_WORKSPACE
rm -rf ctf/ && mkdir -p ctf/ && \
cp "$ZEPHYR_WORKSPACE/zephyr/subsys/tracing/ctf/tsdl/metadata" ctf/ && \
stty -F /dev/pts/XX raw -echo && \
cat /dev/pts/XX > ctf/channel0_0

# -> Trace recording started
# -> Press Ctrl+C when trace collection is done

# Go to Terminal 1 and stop QEMU with Ctrl+C

# 9g. Visualizer
# Post-process analyzer (after capture):
babeltrace2 ctf/ > trace.txt
python ztracer_visualizer/post_process/main.py --file trace.txt

# Live real-time dashboard (while QEMU is running):
python ztracer_visualizer/live/main.py --ctf ctf/ --interval 2.0
