# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

"""
@file save_workspace_layout.py
@brief Use case: serialize and persist the active workspace layout to disk.
"""

from __future__ import annotations

from core.application.services.layout_manager import LayoutManager
from core.infrastructure.storage.layout_store_adapter import LayoutStoreAdapter


def save_workspace_layout(
    manager: LayoutManager,
    store:   LayoutStoreAdapter,
) -> None:
    """
    Serialize the active WorkspaceState and write it to local storage.

    Called after every user-initiated layout change (resize, dock, float,
    hide/show) via a debounced timer to avoid excessive disk writes.
    """
    store.save(manager.state)