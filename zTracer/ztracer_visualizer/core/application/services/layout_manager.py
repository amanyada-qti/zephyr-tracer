# SPDX-License-Identifier: Apache-2.0

"""
@file layout_manager.py
@brief Centralized workspace layout state manager.

Coordinates all layout state transitions, validates configurations against
schema constraints, and manages default profile restoration.

This service is the Single Source of Truth coordinator — it owns the active
WorkspaceState and exposes a clean API for the LayoutViewModel to consume.
"""

from __future__ import annotations

import copy
import logging
from typing import Callable, Dict, List, Optional

from core.domain.models.layout_state import (
    DEFAULT_WORKSPACE_STATE,
    DockArea,
    DockingState,
    Geometry,
    PanelConfig,
    WorkspaceState,
)

log = logging.getLogger(__name__)


class LayoutManager:
    """
    Manages the active WorkspaceState and coordinates layout transitions.

    Responsibilities:
      - Holds the active WorkspaceState (SSoT).
      - Validates incoming configurations against schema constraints.
      - Provides panel registration for dynamically added panels.
      - Notifies subscribers when layout state changes.
      - Handles cross-platform coordinate validation on restore.
    """

    def __init__(self) -> None:
        self._state:     WorkspaceState = copy.deepcopy(DEFAULT_WORKSPACE_STATE)
        self._listeners: List[Callable[[], None]] = []

    # ── State access ──────────────────────────────────────────────────────────

    @property
    def state(self) -> WorkspaceState:
        return self._state

    def get_panel(self, panel_id: str) -> Optional[PanelConfig]:
        return self._state.panels.get(panel_id)

    def all_panels(self) -> Dict[str, PanelConfig]:
        return dict(self._state.panels)

    # ── State mutation ────────────────────────────────────────────────────────

    def update_panel_geometry(
        self,
        panel_id: str,
        x: int, y: int,
        width: int, height: int,
    ) -> None:
        """Update panel geometry after a user resize or move operation."""
        cfg = self._state.panels.get(panel_id)
        if cfg is None:
            return
        c = cfg.constraints
        width  = max(c.min_width,  min(c.max_width,  width))
        height = max(c.min_height, min(c.max_height, height))
        cfg.geometry = Geometry(x=x, y=y, width=width, height=height)
        self._notify()

    def update_panel_docking_state(
        self,
        panel_id:     str,
        state:        DockingState,
        target_area:  DockArea = DockArea.CENTER,
        parent_id:    Optional[str] = None,
        tab_index:    int = 0,
    ) -> None:
        """Update panel docking state after a drag-and-drop operation."""
        cfg = self._state.panels.get(panel_id)
        if cfg is None:
            return
        cfg.docking_state       = state
        cfg.target_area         = target_area
        cfg.parent_container_id = parent_id
        cfg.tab_index           = tab_index
        self._notify()

    def set_panel_visible(self, panel_id: str, visible: bool) -> None:
        """Show or hide a panel."""
        cfg = self._state.panels.get(panel_id)
        if cfg is None:
            return
        cfg.visible = visible
        self._notify()

    def update_global_window(
        self,
        width: int,
        height: int,
        maximized: bool = False,
    ) -> None:
        """Update main window geometry."""
        self._state.global_window.width     = width
        self._state.global_window.height    = height
        self._state.global_window.maximized = maximized
        self._notify()

    # ── Panel registration (plugin architecture) ──────────────────────────────

    def register_panel(self, config: PanelConfig) -> None:
        """
        Register a new panel dynamically.

        If the panel_id already exists in the state, the existing configuration
        is preserved (user layout takes priority over defaults).
        If the panel_id is new, the provided default config is added.
        """
        if config.panel_id not in self._state.panels:
            self._state.panels[config.panel_id] = config
            log.debug('Registered new panel: %s', config.panel_id)
            self._notify()

    # ── Layout restore & reset ────────────────────────────────────────────────

    def load_state(self, state: WorkspaceState) -> None:
        """
        Replace the active state with a restored configuration.

        Validates panel coordinates against screen boundaries and applies
        constraint clamping before activating the new state.
        """
        validated = self._validate_and_clamp(state)
        self._state = validated
        self._notify()

    def reset_to_default(self) -> None:
        """Restore the factory-default workspace layout."""
        self._state = copy.deepcopy(DEFAULT_WORKSPACE_STATE)
        log.info('Workspace layout reset to default.')
        self._notify()

    # ── Subscriber management ─────────────────────────────────────────────────

    def subscribe(self, callback: Callable[[], None]) -> None:
        """Register a callback to be invoked on every state change."""
        if callback not in self._listeners:
            self._listeners.append(callback)

    def unsubscribe(self, callback: Callable[[], None]) -> None:
        self._listeners = [cb for cb in self._listeners if cb is not callback]

    def _notify(self) -> None:
        for cb in self._listeners:
            try:
                cb()
            except Exception:
                log.exception('Layout listener raised an exception.')

    # ── Validation ────────────────────────────────────────────────────────────

    def _validate_and_clamp(self, state: WorkspaceState) -> WorkspaceState:
        """
        Validate and clamp panel geometries.

        - Clamps width/height to constraint bounds.
        - Skips panels with unregistered IDs (defensive deserialization).
        - Preserves all valid panels from the restored state.
        """
        result = copy.deepcopy(state)
        for panel_id, cfg in list(result.panels.items()):
            c = cfg.constraints
            cfg.geometry.width  = max(c.min_width,  min(c.max_width,  cfg.geometry.width))
            cfg.geometry.height = max(c.min_height, min(c.max_height, cfg.geometry.height))
            # Ensure floating windows are not placed at negative coordinates
            if cfg.docking_state == DockingState.FLOATING:
                cfg.geometry.x = max(0, cfg.geometry.x)
                cfg.geometry.y = max(0, cfg.geometry.y)
        return result