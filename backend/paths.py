"""Where local state lives.

Development keeps everything under the project's ``var/`` directory. The
packaged desktop app sets ``ECOLM_DATA_DIR`` to a per-user folder (for example
``%LOCALAPPDATA%/ecolm``) because an installed program directory is not
writable. Resolved at call time so tests and the desktop shell can override it.
"""

from os import environ
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = PROJECT_ROOT / "var"


class DataDirError(ValueError):
    """ECOLM_DATA_DIR is set but unusable; the message never echoes the value."""


def data_root() -> Path:
    configured = environ.get("ECOLM_DATA_DIR", "").strip()
    if not configured:
        return DEFAULT_DATA_DIR
    path = Path(configured)
    if not path.is_absolute() or ".." in path.parts:
        raise DataDirError("ECOLM_DATA_DIR must be an absolute path without '..'")
    return path
