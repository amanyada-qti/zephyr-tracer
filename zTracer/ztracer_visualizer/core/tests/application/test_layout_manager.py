# SPDX-License-Identifier: Apache-2.0

"""
@file test_layout_manager.py
@brief Unit tests for the LayoutManager application service and storage adapter.
"""

import sys
import os
import json
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

from core.application.services.layout_manager import LayoutManager
from core.domain.models.layout_state import (
    DEFAULT_WORKSPACE_STATE, DockArea, DockingState,
    Geometry, PanelConfig, Constraints, WorkspaceState,
)
from core.infrastructure.storage.layout_store_adapter import LayoutStoreAdapter


class TestLayoutManager(unittest.TestCase):

    def setUp(self):
        self.manager = LayoutManager()

    def test_initial_state_matches_default(self):
        state = self.manager.state
        self.assertEqual(state.version, DEFAULT_WORKSPACE_STATE.version)
        self.assertIn('panel.timeline', state.panels)

    def test_update_panel_geometry_clamps_to_constraints(self):
        # panel.timeline has min_width=400
        self.manager.update_panel_geometry('panel.timeline', 0, 0, 10, 10)
        cfg = self.manager.get_panel('panel.timeline')
        self.assertGreaterEqual(cfg.geometry.width, cfg.constraints.min_width)
        self.assertGreaterEqual(cfg.geometry.height, cfg.constraints.min_height)

    def test_update_panel_geometry_valid(self):
        self.manager.update_panel_geometry('panel.timeline', 0, 0, 800, 400)
        cfg = self.manager.get_panel('panel.timeline')
        self.assertEqual(cfg.geometry.width, 800)
        self.assertEqual(cfg.geometry.height, 400)

    def test_set_panel_visible_false(self):
        self.manager.set_panel_visible('panel.timeline', False)
        cfg = self.manager.get_panel('panel.timeline')
        self.assertFalse(cfg.visible)

    def test_set_panel_visible_true(self):
        self.manager.set_panel_visible('panel.timeline', False)
        self.manager.set_panel_visible('panel.timeline', True)
        cfg = self.manager.get_panel('panel.timeline')
        self.assertTrue(cfg.visible)

    def test_update_docking_state(self):
        self.manager.update_panel_docking_state(
            'panel.timeline', DockingState.FLOATING, DockArea.NONE)
        cfg = self.manager.get_panel('panel.timeline')
        self.assertEqual(cfg.docking_state, DockingState.FLOATING)

    def test_reset_to_default_restores_state(self):
        self.manager.set_panel_visible('panel.timeline', False)
        self.manager.reset_to_default()
        cfg = self.manager.get_panel('panel.timeline')
        self.assertTrue(cfg.visible)

    def test_subscriber_notified_on_change(self):
        calls = []
        self.manager.subscribe(lambda: calls.append(1))
        self.manager.set_panel_visible('panel.timeline', False)
        self.assertEqual(len(calls), 1)

    def test_unsubscribe_stops_notifications(self):
        calls = []
        cb = lambda: calls.append(1)
        self.manager.subscribe(cb)
        self.manager.unsubscribe(cb)
        self.manager.set_panel_visible('panel.timeline', False)
        self.assertEqual(len(calls), 0)

    def test_register_new_panel(self):
        new_cfg = PanelConfig(
            panel_id='panel.custom',
            title='Custom Panel',
            visible=True,
            docking_state=DockingState.DOCKED,
            target_area=DockArea.BOTTOM,
            parent_container_id=None,
            tab_index=0,
            geometry=Geometry(0, 0, 400, 200),
            constraints=Constraints(min_width=200, min_height=100),
        )
        self.manager.register_panel(new_cfg)
        self.assertIn('panel.custom', self.manager.all_panels())

    def test_register_existing_panel_does_not_overwrite(self):
        # panel.timeline already exists — registration should be a no-op
        original_title = self.manager.get_panel('panel.timeline').title
        new_cfg = PanelConfig(
            panel_id='panel.timeline',
            title='OVERWRITTEN',
            visible=False,
            docking_state=DockingState.HIDDEN,
            target_area=DockArea.NONE,
            parent_container_id=None,
            tab_index=0,
            geometry=Geometry(0, 0, 100, 100),
            constraints=Constraints(min_width=10, min_height=10),
        )
        self.manager.register_panel(new_cfg)
        self.assertEqual(self.manager.get_panel('panel.timeline').title, original_title)

    def test_unknown_panel_id_is_ignored(self):
        # Should not raise
        self.manager.update_panel_geometry('panel.nonexistent', 0, 0, 400, 300)
        self.manager.set_panel_visible('panel.nonexistent', False)


class TestLayoutStoreAdapter(unittest.TestCase):

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.store = LayoutStoreAdapter(config_dir=Path(self.tmpdir))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_save_and_load_round_trip(self):
        state = DEFAULT_WORKSPACE_STATE
        self.store.save(state)
        loaded = self.store.load()
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.version, state.version)
        self.assertEqual(set(loaded.panels.keys()), set(state.panels.keys()))

    def test_load_returns_none_when_no_file(self):
        result = self.store.load()
        self.assertIsNone(result)

    def test_load_returns_none_on_corrupt_json(self):
        self.store._config_path.parent.mkdir(parents=True, exist_ok=True)
        self.store._config_path.write_text('{ invalid json }', encoding='utf-8')
        result = self.store.load()
        self.assertIsNone(result)

    def test_delete_removes_file(self):
        self.store.save(DEFAULT_WORKSPACE_STATE)
        self.assertTrue(self.store.config_path.is_file())
        self.store.delete()
        self.assertFalse(self.store.config_path.is_file())

    def test_save_creates_directory(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)
        self.store.save(DEFAULT_WORKSPACE_STATE)
        self.assertTrue(self.store.config_path.is_file())


if __name__ == '__main__':
    unittest.main()