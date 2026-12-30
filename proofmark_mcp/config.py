"""A project's .proofmark.toml, as the server reads it. A thin shim: the one source is
skills/gates/scripts/proofmark_config.py (stdlib only, so the skills folder works on its own when it is copied into
a checkout). Loaded once by path and registered as the module `proofmark_config`, so every importer shares its cache.

Read config per call, from the call's repository: load(repo) is cached by (root, the file's content); the values
worked out from git (project.name, github_repo, default_branch) are worked out again on every call.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "skills" / "gates" / "scripts" / "proofmark_config.py"


def _load_module():
    mod = sys.modules.get("proofmark_config")
    if mod is not None and Path(getattr(mod, "__file__", "") or "").resolve() == SOURCE:
        return mod
    spec = importlib.util.spec_from_file_location("proofmark_config", SOURCE)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {SOURCE}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["proofmark_config"] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop("proofmark_config", None)
        raise
    return mod


_mod = _load_module()

load = _mod.load
find_root = _mod.find_root
clear_cache = _mod.clear_cache
validate = _mod.validate
parses = _mod.parses
NOT_TOML = _mod.NOT_TOML
committed_file = _mod.committed_file
coverage_loosened = _mod.coverage_loosened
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
COMMAND_KEYS = _mod.COMMAND_KEYS
TRUST_FILE_ENV = _mod.TRUST_FILE_ENV
file_hash = _mod.file_hash
is_trusted = _mod.is_trusted
trust = _mod.trust
trust_file = _mod.trust_file
trust_listing = _mod.trust_listing
TRUST_SETTING_KEYS = _mod.TRUST_SETTING_KEYS
GITHUB_SLUG = _mod.GITHUB_SLUG
values_at = _mod.values_at
GAP_DAYS = _mod.GAP_DAYS
last_stretch = _mod.last_stretch
HARMLESS_KEYS = _mod.HARMLESS_KEYS
approvals_file = _mod.approvals_file
settings_change = _mod.settings_change
approve_change = _mod.approve_change
approve_command = _mod.approve_command
approval_listing = _mod.approval_listing

__all__ = ["GAP_DAYS", "last_stretch", "load", "find_root", "clear_cache", "validate", "Config", "DEFAULTS", "SCHEMA", "RECORDS", "CLASS_IDS",
           "DEFAULT_CLASSES", "UI_CLASSES", "FEATURES", "ENV_OVERRIDES", "FILENAME", "NO_FILE_NOTE",
           "MAX_TIMEOUT_MINUTES", "transcript_globs", "COMMAND_KEYS", "TRUST_FILE_ENV", "file_hash", "is_trusted",
           "trust", "trust_file", "trust_listing", "TRUST_SETTING_KEYS", "GITHUB_SLUG", "values_at",
           "HARMLESS_KEYS", "approvals_file", "settings_change", "approve_change", "approve_command", "approval_listing"]
