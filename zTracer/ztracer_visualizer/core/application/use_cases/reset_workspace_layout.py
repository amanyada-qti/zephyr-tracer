# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

"""
@file reset_workspace_layout.py
@brief Use case: reset workspace layout to factory defaults.
"""

from __future__ import annotations

from core.application.services.layout_manager import LayoutManager
from core.infrastructure.storage.layout_store_adapter import LayoutStoreAdapter


def reset_workspace_layout(
    manager: LayoutManager,
    store:   LayoutStoreAdapter,
) -> None:
    """
    Reset the active WorkspaceState to factory defaults and persist the reset.

    Triggered by the user selecting "Reset Layout" from the View menu.
    """
    manager.reset_to_default()
    store.save(manager.state)