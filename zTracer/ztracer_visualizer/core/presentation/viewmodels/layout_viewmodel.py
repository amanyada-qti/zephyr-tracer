# SPDX-License-Identifier: Apache-2.0

"""
@file layout_viewmodel.py
@brief Reactive ViewModel for the workspace layout engine.

Bridges the LayoutManager (application service) and the PySide6 dock widgets.
Emits Qt signals when layout state changes so that all registered panels
can update their geometry, visibility, and docking state reactively.

Responsibilities:
  - Exposes panel configuration to the dock engine.
  - Translates user drag/resize/float events into LayoutManager mutations.
  - Debounces disk persistence to avoid excessive I/O on rapid resize operations.
  - Coordinates layout save/restore/reset workflows.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal

from core.application.services.layout_manager import LayoutManager
from core.application.use_cases.load_workspace_layout import load_workspace_layout
from core.application.use_cases.reset_workspace_layout import reset_workspace_layout
from core.application.use_cases.save_workspace_layout import save_workspace_layout
from core.domain.models.layout_state import DockArea, DockingState, PanelConfig
from core.infrastructure.storage.layout_store_adapter import LayoutStoreAdapter


class LayoutViewModel(QObject):
    """
    Reactive ViewModel for the workspace layout engine.

    Signals:
        layout_changed()  — emitted after any layout state mutation.
                            Dock engine listens to this to re-apply geometry.
    """

    layout_changed = Signal()

    def __init__(
        self,
        manager: LayoutManager,
        store:   LayoutStoreAdapter,
        parent:  Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._store   = store

        # Debounce timer: persist layout 500 ms after the last change
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._persist)

        # Subscribe to LayoutManager state changes
        self._manager.subscribe(self._on_state_changed)

    # ── Startup ───────────────────────────────────────────────────────────────

    def restore_on_startup(self) -> None:
        """Restore the saved workspace layout from disk on application startup."""
        load_workspace_layout(self._manager, self._store)

    # ── Panel configuration access ────────────────────────────────────────────

    def get_panel(self, panel_id: str) -> Optional[PanelConfig]:
        return self._manager.get_panel(panel_id)

    def all_panels(self) -> dict:
        return self._manager.all_panels()

    # ── Layout mutation API (called by dock engine on user interactions) ───────

    def on_panel_resized(
        self,
        panel_id: str,
        x: int, y: int,
        width: int, height: int,
    ) -> None:
        """Called when the user resizes a panel."""
        self._manager.update_panel_geometry(panel_id, x, y, width, height)

    def on_panel_docked(
        self,
        panel_id:    str,
        state:       DockingState,
        target_area: DockArea = DockArea.CENTER,
        parent_id:   Optional[str] = None,
        tab_index:   int = 0,
    ) -> None:
        """Called when the user docks, undocks, or floats a panel."""
        self._manager.update_panel_docking_state(
            panel_id, state, target_area, parent_id, tab_index)

    def on_panel_visibility_changed(self, panel_id: str, visible: bool) -> None:
        """Called when the user shows or hides a panel."""
        self._manager.set_panel_visible(panel_id, visible)

    def on_window_resized(self, width: int, height: int, maximized: bool) -> None:
        """Called when the main window is resized or maximized."""
        self._manager.update_global_window(width, height, maximized)

    # ── Layout reset ──────────────────────────────────────────────────────────

    def reset_layout(self) -> None:
        """Reset the workspace to factory defaults and persist."""
        reset_workspace_layout(self._manager, self._store)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _on_state_changed(self) -> None:
        """Invoked by LayoutManager on every state mutation."""
        self.layout_changed.emit()
        # Restart the debounce timer — persist after 500 ms of inactivity
        self._save_timer.start()

    def _persist(self) -> None:
        """Write the current layout state to disk (debounced)."""
        save_workspace_layout(self._manager, self._store)