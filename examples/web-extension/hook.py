"""Config hook of the example extension.

The hub imports this file once, at start, and calls ``build_config``
for every session started from its page. It runs with the hub's
privileges: it can read files, call out, or refuse a start by raising.
"""

from __future__ import annotations

from typing import Any


def build_config(config: dict[str, Any], fields: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """``config`` is the preset, parsed; ``fields`` the values of the
    fields this extension declared (already checked against the
    manifest); ``context`` has ``preset``, ``task``, ``session`` and
    ``store_dir``. Returns the config the session runs."""
    root = config.setdefault("root", {})
    notes = fields.get("notes")
    if notes:
        root["role_prompt"] = f"{root.get('role_prompt', '')}\n\n{notes}".strip()
    depth = fields.get("max_depth")
    if depth is not None:
        if depth < 0 or depth != int(depth):
            raise ValueError("the deepest level must be a whole number, 0 or more")
        config.setdefault("runtime", {})["max_depth"] = int(depth)
    return config
