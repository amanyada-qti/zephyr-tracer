# SPDX-License-Identifier: Apache-2.0

"""
@file layout_state.py
@brief Domain models for the centralized workspace layout state (Single Source of Truth).

Defines WorkspaceState, PanelConfig, Geometry, and Constraints — the complete
schema for all panel positions, sizes, docking states, and visibility flags.

All UI components consume layout configuration exclusively through these models.
No hard-coded dimensions exist anywhere in the presentation layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


class DockingState(str, Enum):
    """Possible docking states for a panel."""
    DOCKED    = 'docked'
    FLOATING  = 'floating'
    COLLAPSED = 'collapsed'
    HIDDEN    = 'hidden'


class DockArea(str, Enum):
    """Target dock area within the main workspace splitter."""
    LEFT   = 'left'
    RIGHT  = 'right'
    TOP    = 'top'
    BOTTOM = 'bottom'
    CENTER = 'center'
    NONE   = 'null'


@dataclass
class Geometry:
    """Absolute pixel geometry for a panel (used when floating or for initial placement)."""
    x:      int = 0
    y:      int = 0
    width:  int = 400
    height: int = 300

    def to_dict(self) -> dict:
        return {'x': self.x, 'y': self.y, 'width': self.width, 'height': self.height}

    @staticmethod
    def from_dict(d: dict) -> 'Geometry':
        return Geometry(
            x=d.get('x', 0),
            y=d.get('y', 0),
            width=d.get('width', 400),
            height=d.get('height', 300),
        )


@dataclass
class Constraints:
    """Size constraints enforced by the layout engine."""
    min_width:  int = 100
    min_height: int = 80
    max_width:  int = 99999
    max_height: int = 99999

    def to_dict(self) -> dict:
        return {
            'min_width':  self.min_width,
            'min_height': self.min_height,
            'max_width':  self.max_width,
            'max_height': self.max_height,
        }

    @staticmethod
    def from_dict(d: dict) -> 'Constraints':
        return Constraints(
            min_width=d.get('min_width', 100),
            min_height=d.get('min_height', 80),
            max_width=d.get('max_width', 99999),
            max_height=d.get('max_height', 99999),
        )


@dataclass
class PanelConfig:
    """
    Complete configuration for a single dockable panel.

    This is the SSoT record consumed by the docking engine to position,
    size, and configure every panel in the workspace.
    """
    panel_id:            str
    title:               str
    visible:             bool
    docking_state:       DockingState
    target_area:         DockArea
    parent_container_id: Optional[str]
    tab_index:           int
    geometry:            Geometry
    constraints:         Constraints

    def to_dict(self) -> dict:
        return {
            'panel_id':            self.panel_id,
            'title':               self.title,
            'visible':             self.visible,
            'docking_state':       self.docking_state.value,
            'target_area':         self.target_area.value,
            'parent_container_id': self.parent_container_id,
            'tab_index':           self.tab_index,
            'geometry':            self.geometry.to_dict(),
            'constraints':         self.constraints.to_dict(),
        }

    @staticmethod
    def from_dict(d: dict) -> 'PanelConfig':
        return PanelConfig(
            panel_id=d['panel_id'],
            title=d.get('title', d['panel_id']),
            visible=d.get('visible', True),
            docking_state=DockingState(d.get('docking_state', 'docked')),
            target_area=DockArea(d.get('target_area', 'center')),
            parent_container_id=d.get('parent_container_id'),
            tab_index=d.get('tab_index', 0),
            geometry=Geometry.from_dict(d.get('geometry', {})),
            constraints=Constraints.from_dict(d.get('constraints', {})),
        )


@dataclass
class GlobalWindowConfig:
    """Main application window geometry."""
    width:     int  = 1600
    height:    int  = 900
    maximized: bool = False

    def to_dict(self) -> dict:
        return {'width': self.width, 'height': self.height, 'maximized': self.maximized}

    @staticmethod
    def from_dict(d: dict) -> 'GlobalWindowConfig':
        return GlobalWindowConfig(
            width=d.get('width', 1600),
            height=d.get('height', 900),
            maximized=d.get('maximized', False),
        )


@dataclass
class WorkspaceState:
    """
    Complete workspace layout state — the Single Source of Truth.

    Serialized to / deserialized from JSON by the layout store adapter.
    Consumed by the LayoutViewModel to configure all panels on startup
    and after every user-initiated layout change.
    """
    version:                str
    active_layout_profile:  str
    global_window:          GlobalWindowConfig
    panels:                 Dict[str, PanelConfig] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            'version':               self.version,
            'active_layout_profile': self.active_layout_profile,
            'global_window':         self.global_window.to_dict(),
            'panels': {
                pid: cfg.to_dict() for pid, cfg in self.panels.items()
            },
        }

    @staticmethod
    def from_dict(d: dict) -> 'WorkspaceState':
        panels = {
            pid: PanelConfig.from_dict(cfg)
            for pid, cfg in d.get('panels', {}).items()
        }
        return WorkspaceState(
            version=d.get('version', '1.0'),
            active_layout_profile=d.get('active_layout_profile', 'default'),
            global_window=GlobalWindowConfig.from_dict(d.get('global_window', {})),
            panels=panels,
        )


# ── Default workspace layout profile ─────────────────────────────────────────
#
# This is the factory-default layout applied when no saved configuration exists
# or when the user triggers "Reset Layout".
#
# All dimensions are in logical pixels (device-independent).
# The layout engine scales these values for high-DPI displays automatically.

DEFAULT_WORKSPACE_STATE = WorkspaceState(
    version='1.0',
    active_layout_profile='default',
    global_window=GlobalWindowConfig(width=1600, height=900, maximized=False),
    panels={
        'panel.timeline': PanelConfig(
            panel_id='panel.timeline',
            title='CPU Timeline',
            visible=True,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.CENTER,
            parent_container_id=None,
            tab_index=0,
            geometry=Geometry(x=0, y=63, width=1200, height=480),
            constraints=Constraints(min_width=400, min_height=180),
        ),
        'panel.cpu_load': PanelConfig(
            panel_id='panel.cpu_load',
            title='CPU Load',
            visible=True,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.CENTER,
            parent_container_id='panel.timeline',
            tab_index=1,
            geometry=Geometry(x=0, y=63, width=1200, height=480),
            constraints=Constraints(min_width=300, min_height=120),
        ),
        'panel.thread_legend': PanelConfig(
            panel_id='panel.thread_legend',
            title='Thread Representation',
            visible=True,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.RIGHT,
            parent_container_id=None,
            tab_index=0,
            geometry=Geometry(x=1200, y=63, width=240, height=240),
            constraints=Constraints(min_width=180, min_height=100, max_width=420),
        ),
        'panel.details': PanelConfig(
            panel_id='panel.details',
            title='Selection Details',
            visible=True,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.RIGHT,
            parent_container_id=None,
            tab_index=1,
            geometry=Geometry(x=1200, y=303, width=240, height=240),
            constraints=Constraints(min_width=200, min_height=100, max_width=500),
        ),
        'panel.events': PanelConfig(
            panel_id='panel.events',
            title='Events',
            visible=True,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.BOTTOM,
            parent_container_id=None,
            tab_index=0,
            geometry=Geometry(x=0, y=543, width=1440, height=220),
            constraints=Constraints(min_width=400, min_height=100),
        ),
        'panel.memory': PanelConfig(
            panel_id='panel.memory',
            title='Memory Dashboard',
            visible=False,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.BOTTOM,
            parent_container_id='panel.events',
            tab_index=1,
            geometry=Geometry(x=0, y=543, width=1440, height=220),
            constraints=Constraints(min_width=400, min_height=150),
        ),
        'panel.heap_profiler': PanelConfig(
            panel_id='panel.heap_profiler',
            title='Heap Profiler',
            visible=False,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.BOTTOM,
            parent_container_id='panel.events',
            tab_index=2,
            geometry=Geometry(x=0, y=543, width=1440, height=220),
            constraints=Constraints(min_width=400, min_height=150),
        ),
    },
)