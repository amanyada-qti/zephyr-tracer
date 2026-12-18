# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

"""
@file load_workspace_layout.py
@brief Use case: restore workspace layout from local storage on application startup.
"""

from __future__ import annotations

import logging

from core.application.services.layout_manager import LayoutManager
from core.infrastructure.storage.layout_store_adapter import LayoutStoreAdapter

log = logging.getLogger(__name__)


def load_workspace_layout(
    manager: LayoutManager,
    store:   LayoutStoreAdapter,
) -> None:
    """
    Attempt to restore a previously saved WorkspaceState from local storage.

    If no saved configuration exists or the configuration is corrupt/invalid,
    the LayoutManager retains its factory-default state silently.
    """
    state = store.load()
    if state is not None:
        manager.load_state(state)
        log.info('Workspace layout restored from: %s', store.config_path)
    else:
        log.info('No saved workspace layout found — using default.')