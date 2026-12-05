"""A project's .ratchet.toml, as the server reads it. A thin shim: the one source is
skills/workflow/scripts/ratchet_config.py (stdlib only, so the skills folder works on its own when it is copied into
a checkout). Loaded once by path and registered as the module `ratchet_config`, so every importer shares its cache.

Read config per call, from the call's repository: load(repo) is cached by (root, the file's mtime); the values
worked out from git (project.name, github_repo, default_branch) are worked out again on every call.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "skills" / "workflow" / "scripts" / "ratchet_config.py"


def _load_module():
    mod = sys.modules.get("ratchet_config")
    if mod is not None and Path(getattr(mod, "__file__", "") or "").resolve() == SOURCE:
        return mod
    spec = importlib.util.spec_from_file_location("ratchet_config", SOURCE)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {SOURCE}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ratchet_config"] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop("ratchet_config", None)
        raise
    return mod


_mod = _load_module()

load = _mod.load
find_root = _mod.find_root
clear_cache = _mod.clear_cache
validate = _mod.validate
Config = _mod.Config
DEFAULTS = _mod.DEFAULTS
SCHEMA = _mod.SCHEMA
RECORDS = _mod.RECORDS
CLASS_IDS = _mod.CLASS_IDS
DEFAULT_CLASSES = _mod.DEFAULT_CLASSES
UI_CLASSES = _mod.UI_CLASSES
FEATURES = _mod.FEATURES
ENV_OVERRIDES = _mod.ENV_OVERRIDES
FILENAME = _mod.FILENAME
NO_FILE_NOTE = _mod.NO_FILE_NOTE
MAX_TIMEOUT_MINUTES = _mod.MAX_TIMEOUT_MINUTES
transcript_globs = _mod.transcript_globs

__all__ = ["load", "find_root", "clear_cache", "validate", "Config", "DEFAULTS", "SCHEMA", "RECORDS", "CLASS_IDS",
           "DEFAULT_CLASSES", "UI_CLASSES", "FEATURES", "ENV_OVERRIDES", "FILENAME", "NO_FILE_NOTE",
           "MAX_TIMEOUT_MINUTES", "transcript_globs"]
