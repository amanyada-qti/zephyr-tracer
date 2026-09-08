# SPDX-License-Identifier: Apache-2.0

"""
@file layout_store_adapter.py
@brief Disk I/O adapter for workspace layout persistence.

Serializes WorkspaceState to JSON and restores it on application startup.
Stored at: %APPDATA%/ztracer/workspace_layout.json (Windows)
           ~/.config/ztracer/workspace_layout.json (Linux/macOS)

Fault-recovery:
  - If the file is missing, returns None (caller uses default layout).
  - If the file is corrupt or schema-invalid, logs a warning and returns None.
  - Never raises exceptions to the caller.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional

from core.domain.models.layout_state import WorkspaceState

log = logging.getLogger(__name__)

_CONFIG_FILENAME = 'workspace_layout.json'
_APP_NAME        = 'ztracer'


def _default_config_dir() -> Path:
    """Return the platform-appropriate configuration directory."""
    if sys.platform == 'win32':
        base = os.environ.get('APPDATA', Path.home())
    elif sys.platform == 'darwin':
        base = Path.home() / 'Library' / 'Application Support'
    else:
        base = os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')
    return Path(base) / _APP_NAME


class LayoutStoreAdapter:
    """
    Persists and restores WorkspaceState as a JSON file on local disk.

    The config directory is created automatically on first save.
    """

    def __init__(self, config_dir: Optional[Path] = None) -> None:
        self._config_dir  = config_dir or _default_config_dir()
        self._config_path = self._config_dir / _CONFIG_FILENAME

    @property
    def config_path(self) -> Path:
        return self._config_path

    def save(self, state: WorkspaceState) -> None:
        """Serialize and write WorkspaceState to disk."""
        try:
            self._config_dir.mkdir(parents=True, exist_ok=True)
            data = json.dumps(state.to_dict(), indent=2, ensure_ascii=False)
            self._config_path.write_text(data, encoding='utf-8')
            log.debug('Workspace layout saved to: %s', self._config_path)
        except Exception:
            log.exception('Failed to save workspace layout.')

    def load(self) -> Optional[WorkspaceState]:
        """
        Deserialize WorkspaceState from disk.

        Returns None if the file does not exist or cannot be parsed.
        """
        if not self._config_path.is_file():
            return None
        try:
            raw  = self._config_path.read_text(encoding='utf-8')
            data = json.loads(raw)
            state = WorkspaceState.from_dict(data)
            log.debug('Workspace layout loaded from: %s', self._config_path)
            return state
        except json.JSONDecodeError:
            log.warning(
                'Workspace layout file is corrupt (JSON parse error): %s',
                self._config_path,
            )
            return None
        except Exception:
            log.exception(
                'Unexpected error loading workspace layout from: %s',
                self._config_path,
            )
            return None

    def delete(self) -> None:
        """Remove the persisted layout file (used by tests and reset flows)."""
        try:
            if self._config_path.is_file():
                self._config_path.unlink()
        except Exception:
            log.exception('Failed to delete workspace layout file.')