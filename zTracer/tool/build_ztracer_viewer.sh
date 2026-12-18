#!/usr/bin/env bash
# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear
# build_ztracer_viewer.sh — build a standalone ztracer_viewer executable
# (PyInstaller) from ztracer_visualizer/.  Requires zephyr-tracer already
# cloned (ztracer_visualizer/ must be a sibling of tool/).  No babeltrace2
# needed — decode captures first with: python3 ztrace_decode.py ztrace/
# Usage:   bash build_ztracer_viewer.sh
# Output:  zephyr-tracer/executable/linux/ztracer_viewer (replaced on each run)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VIS_DIR="${SCRIPT_DIR}/../ztracer_visualizer"
ENTRY_POINT="${VIS_DIR}/post_process/main.py"
BUILD_VENV_DIR="${SCRIPT_DIR}/.ztrace_build_venv"
DIST_DIR="${SCRIPT_DIR}/../../executable/linux"
BUILD_WORK_DIR="${SCRIPT_DIR}/.pyinstaller_build"
SPEC_DIR="${SCRIPT_DIR}/.pyinstaller_spec"
BIN_NAME="ztracer_viewer"

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            sed -n '2,10p' "$0"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

echo "=== 1. Checking for ztracer_visualizer/ ==="
if [[ ! -f "${ENTRY_POINT}" ]]; then
    echo "ERROR: ztracer_visualizer/ not found at ${VIS_DIR}" >&2
    echo "  Clone zephyr-tracer first: git clone git@github.com:qualcomm-zephyr/zephyr-tracer.git" >&2
    exit 1
fi
echo "Found: ${VIS_DIR}"

echo
echo "=== 2. Build virtual environment (temporary, build-time only) ==="
python3 -m venv "${BUILD_VENV_DIR}"
"${BUILD_VENV_DIR}/bin/pip" install --upgrade pip --quiet
"${BUILD_VENV_DIR}/bin/pip" install -r "${VIS_DIR}/requirements.txt"
"${BUILD_VENV_DIR}/bin/pip" install pyinstaller

echo
echo "=== 3. Running PyInstaller ==="
rm -rf "${BUILD_WORK_DIR}" "${SPEC_DIR}"
mkdir -p "${DIST_DIR}"

"${BUILD_VENV_DIR}/bin/pyinstaller" \
    --onefile \
    --name "${BIN_NAME}" \
    --distpath "${DIST_DIR}" \
    --workpath "${BUILD_WORK_DIR}" \
    --specpath "${SPEC_DIR}" \
    --paths "${VIS_DIR}" \
    --add-data "${VIS_DIR}/core:core" \
    --collect-submodules elftools \
    "${ENTRY_POINT}"

echo
echo "=== 4. Cleaning up build artifacts ==="
rm -rf "${BUILD_WORK_DIR}" "${SPEC_DIR}" "${BUILD_VENV_DIR}"

BIN_PATH="${DIST_DIR}/${BIN_NAME}"
if [[ ! -x "${BIN_PATH}" ]]; then
    echo "ERROR: Expected executable not found at ${BIN_PATH}" >&2
    exit 1
fi

echo
echo "=== Build complete ==="
echo "Executable   : ${BIN_PATH} ($(du -h "${BIN_PATH}" | cut -f1))"
echo "Decode first : python3 ztrace_decode.py ztrace/        (produces ztrace/trace.txt)"
echo "Run with     : ${BIN_PATH} --file ztrace/trace.txt --elf zephyr.elf"
