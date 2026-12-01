"""Deprecated compatibility shim for ``atlas.compass``."""
from __future__ import annotations

import sys
import warnings

from atlas.compass import *  # noqa: F401,F403
from atlas.compass import __all__ as __all__
from atlas.compass import actions_api, cli, compute, engine, models, plan_cache, safety, site_registry

warnings.warn(
    "atlas.triager is deprecated; use atlas.compass",
    DeprecationWarning,
    stacklevel=2,
)

for _module_name, _module in {
    "actions_api": actions_api,
    "cli": cli,
    "compute": compute,
    "engine": engine,
    "models": models,
    "plan_cache": plan_cache,
    "safety": safety,
    "site_registry": site_registry,
}.items():
    sys.modules.setdefault(f"{__name__}.{_module_name}", _module)

del _module_name, _module
