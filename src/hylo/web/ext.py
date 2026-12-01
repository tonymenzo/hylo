"""Extensions to the web hub: branding, extra panels, extra form fields
and a config hook, from a directory the operator names at start
(``hylo web --hub --ext DIR``).

An extension is a directory holding ``manifest.json``:

    {
      "id": "example",                    lowercase name, used in URLs
      "name": "Example Lab",              shown in place of "hylo"
      "theme": {
        "css": "theme.css",               a stylesheet in static/
        "variables": {"--green": "#7aa2f7"}
      },
      "panels": [
        {"id": "notes", "title": "notes", "where": "session",
         "module": "notes.js"}            an ES module in static/
      ],
      "fields": [
        {"name": "effort", "label": "Effort", "type": "select",
         "options": ["low", "high"], "default": "low"}
      ],
      "hook": "hook.py"                   defines build_config(...)
    }

Every key but ``id`` is optional; an unknown key is an error. Files
under ``<dir>/static/`` are served, without a token (as the page's own
script is), at ``/ext/<id>/<path>``: only the types in ``STATIC_TYPES``,
and nothing that resolves outside that folder.

``hook`` names a Python file inside the extension directory. It is
imported once, when the hub starts, and must define

    build_config(config: dict, fields: dict, context: dict) -> dict

which gets the preset's parsed config, this extension's validated
field values, and ``{"preset", "task", "session", "store_dir"}``, and
returns the config to run. It runs with the hub's privileges, which is
why an extension only ever comes from the command line: nothing the
browser sends, and nothing in a replayed record, names code to load.
"""

from __future__ import annotations

import importlib.util
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

MANIFEST = "manifest.json"
STATIC_SUBDIR = "static"
MAX_STATIC_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_BYTES = 256 * 1024
MAX_TEXT = 20_000

# What an extension may serve. Anything else is a 404: no HTML, and no
# type a browser would have to guess at.
STATIC_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

FIELD_TYPES = ("text", "textarea", "number", "checkbox", "select")
PANEL_PLACES = ("home", "session")

_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_CSS_VAR = re.compile(r"^--[A-Za-z0-9_-]{1,64}$")
# A CSS value with nothing that could end the declaration or load a
# resource: colours, lengths, font stacks.
_CSS_VALUE = re.compile(r"^[A-Za-z0-9 #%.,()'\"+\-/_]{1,200}$")

Hook = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]]


class ExtensionError(ValueError):
    """A manifest that isn't valid, or field values that don't fit it."""


@dataclass
class Extension:
    id: str
    root: Path                 # the extension directory, resolved
    name: str | None = None
    theme_css: str | None = None
    theme_variables: dict[str, str] = field(default_factory=dict)
    panels: list[dict[str, str]] = field(default_factory=list)
    fields: list[dict[str, Any]] = field(default_factory=list)
    hook: Hook | None = None

    @property
    def static_root(self) -> Path:
        return self.root / STATIC_SUBDIR

    def url(self, rel: str) -> str:
        return f"/ext/{self.id}/{rel}"

    def public(self) -> dict[str, Any]:
        """What the page is told about this extension."""
        return {
            "id": self.id,
            "name": self.name,
            "base": f"/ext/{self.id}/",
            "theme": {
                "css": self.url(self.theme_css) if self.theme_css else None,
                "variables": dict(self.theme_variables),
            },
            "panels": [{**p, "module": self.url(p["module"])} for p in self.panels],
            "fields": [dict(f) for f in self.fields],
        }

    def static_file(self, rel: str) -> tuple[bytes, str] | None:
        """``(bytes, content type)`` of one served file, or ``None``:
        a type not in ``STATIC_TYPES``, a path that leaves ``static/``
        (through ``..`` or a symlink), a missing or oversized file."""
        path = _inside(self.static_root, rel)
        if path is None or not path.is_file():
            return None
        ctype = STATIC_TYPES.get(path.suffix.lower())
        if ctype is None:
            return None
        try:
            if path.stat().st_size > MAX_STATIC_BYTES:
                return None
            return path.read_bytes(), ctype
        except OSError:
            return None

    def clean_fields(self, values: Any) -> dict[str, Any]:
        """The submitted values for this extension's fields, checked
        against their declarations. Unknown names are refused."""
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise ExtensionError(f"{self.id}: fields must be an object")
        known = {f["name"]: f for f in self.fields}
        extra = sorted(set(values) - set(known))
        if extra:
            raise ExtensionError(f"{self.id}: unknown field {extra[0]!r}")
        out: dict[str, Any] = {}
        for name, spec in known.items():
            value = values.get(name, spec.get("default"))
            out[name] = _clean_value(self.id, spec, value)
        return out


def _inside(root: Path, rel: str) -> Path | None:
    """``rel`` under ``root``, resolved, or ``None`` when it would leave
    it. ``root`` must already be resolved."""
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        return None
    if rel.startswith("/") or any(part in ("", ".", "..") for part in rel.split("/")):
        return None
    try:
        root = root.resolve()
        target = (root / rel).resolve()
    except OSError:
        return None
    if root not in target.parents:
        return None
    return target


def _clean_value(ext_id: str, spec: dict[str, Any], value: Any) -> Any:
    name, kind = spec["name"], spec["type"]
    where = f"{ext_id}: field {name!r}"
    if kind == "checkbox":
        if value is None:
            value = False
        if not isinstance(value, bool):
            raise ExtensionError(f"{where} must be true or false")
        return value
    if value is None or value == "":
        if spec.get("required"):
            raise ExtensionError(f"{where} is required")
        return None
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ExtensionError(f"{where} must be a number")
        return value
    if not isinstance(value, str):
        raise ExtensionError(f"{where} must be text")
    if len(value) > MAX_TEXT:
        raise ExtensionError(f"{where} is too long")
    if kind == "select" and value not in spec["options"]:
        raise ExtensionError(f"{where} must be one of {', '.join(spec['options'])}")
    return value


def _keys(obj: Any, allowed: set[str], where: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ExtensionError(f"{where} must be an object")
    extra = sorted(set(obj) - allowed)
    if extra:
        raise ExtensionError(f"{where}: unknown key {extra[0]!r}")
    return obj


def _text(value: Any, where: str, *, limit: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ExtensionError(f"{where} must be a non-empty string of at most {limit} characters")
    return value.strip()


def _static_ref(root: Path, rel: Any, suffixes: tuple[str, ...], where: str) -> str:
    if not isinstance(rel, str):
        raise ExtensionError(f"{where} must be a path inside {STATIC_SUBDIR}/")
    path = _inside(root / STATIC_SUBDIR, rel)
    if path is None or not path.is_file() or path.suffix.lower() not in suffixes:
        raise ExtensionError(
            f"{where}: {rel!r} is not a {' or '.join(suffixes)} file inside {STATIC_SUBDIR}/"
        )
    return rel


def load_extension(directory: Path | str) -> Extension:
    """Read and validate ``<directory>/manifest.json`` and import its
    hook. Called once per ``--ext``, when the hub starts."""
    try:
        root = Path(directory).expanduser().resolve(strict=True)
    except OSError as exc:
        raise ExtensionError(f"extension directory {directory}: {exc}") from exc
    manifest = root / MANIFEST
    try:
        if manifest.stat().st_size > MAX_MANIFEST_BYTES:
            raise ExtensionError(f"{manifest} is too large")
        raw = json.loads(manifest.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ExtensionError(f"{manifest}: {exc}") from exc
    except ValueError as exc:
        raise ExtensionError(f"{manifest}: not valid JSON ({exc})") from exc
    where = str(manifest)
    data = _keys(raw, {"id", "name", "theme", "panels", "fields", "hook"}, where)

    ext_id = data.get("id")
    if not isinstance(ext_id, str) or not _ID.match(ext_id):
        raise ExtensionError(f"{where}: id must match {_ID.pattern}")
    ext = Extension(id=ext_id, root=root)
    if data.get("name") is not None:
        ext.name = _text(data["name"], f"{where}: name", limit=60)

    if data.get("theme") is not None:
        theme = _keys(data["theme"], {"css", "variables"}, f"{where}: theme")
        if theme.get("css") is not None:
            ext.theme_css = _static_ref(root, theme["css"], (".css",), f"{where}: theme.css")
        variables = theme.get("variables") or {}
        if not isinstance(variables, dict):
            raise ExtensionError(f"{where}: theme.variables must be an object")
        for key, value in variables.items():
            if not _CSS_VAR.match(str(key)):
                raise ExtensionError(f"{where}: theme variable {key!r} must look like --name")
            if not isinstance(value, str) or not _CSS_VALUE.match(value) or "url(" in value.lower():
                raise ExtensionError(f"{where}: theme variable {key} has a value that is not a plain CSS value")
            ext.theme_variables[key] = value

    panels = data.get("panels") or []
    if not isinstance(panels, list):
        raise ExtensionError(f"{where}: panels must be a list")
    seen: set[str] = set()
    for i, raw_panel in enumerate(panels):
        at = f"{where}: panels[{i}]"
        panel = _keys(raw_panel, {"id", "title", "where", "module"}, at)
        pid = panel.get("id")
        if not isinstance(pid, str) or not _ID.match(pid) or pid in seen:
            raise ExtensionError(f"{at}: id must be unique and match {_ID.pattern}")
        seen.add(pid)
        place = panel.get("where", "session")
        if place not in PANEL_PLACES:
            raise ExtensionError(f"{at}: where must be one of {', '.join(PANEL_PLACES)}")
        ext.panels.append({
            "id": pid,
            "title": _text(panel.get("title", pid), f"{at}: title", limit=40),
            "where": place,
            "module": _static_ref(root, panel.get("module"), (".js", ".mjs"), f"{at}: module"),
        })

    fields = data.get("fields") or []
    if not isinstance(fields, list):
        raise ExtensionError(f"{where}: fields must be a list")
    names: set[str] = set()
    for i, raw_field in enumerate(fields):
        at = f"{where}: fields[{i}]"
        spec = _keys(raw_field, {"name", "label", "type", "options", "default", "required", "help"}, at)
        name = spec.get("name")
        if not isinstance(name, str) or not _FIELD_NAME.match(name) or name in names:
            raise ExtensionError(f"{at}: name must be a unique identifier")
        names.add(name)
        kind = spec.get("type", "text")
        if kind not in FIELD_TYPES:
            raise ExtensionError(f"{at}: type must be one of {', '.join(FIELD_TYPES)}")
        out: dict[str, Any] = {
            "name": name,
            "label": _text(spec.get("label", name), f"{at}: label"),
            "type": kind,
            "required": bool(spec.get("required", False)),
        }
        if spec.get("help") is not None:
            out["help"] = _text(spec["help"], f"{at}: help", limit=500)
        if kind == "select":
            options = spec.get("options")
            if (
                not isinstance(options, list) or not options or len(options) > 100
                or not all(isinstance(o, str) and o and len(o) <= 200 for o in options)
            ):
                raise ExtensionError(f"{at}: a select needs options, a list of strings")
            out["options"] = list(options)
        elif spec.get("options") is not None:
            raise ExtensionError(f"{at}: only a select has options")
        if spec.get("default") is not None:
            out["default"] = spec["default"]
            try:
                _clean_value(ext_id, out, spec["default"])
            except ExtensionError as exc:
                raise ExtensionError(f"{at}: default: {exc}") from exc
        ext.fields.append(out)

    if data.get("hook") is not None:
        ext.hook = _load_hook(root, ext_id, data["hook"], where)
    return ext


def _load_hook(root: Path, ext_id: str, rel: Any, where: str) -> Hook:
    path = _inside(root, rel) if isinstance(rel, str) else None
    if path is None or not path.is_file() or path.suffix != ".py":
        raise ExtensionError(f"{where}: hook must be a .py file inside the extension directory")
    module_name = f"hylo_web_ext_{ext_id.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ExtensionError(f"{where}: cannot import hook {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise ExtensionError(f"{where}: hook {path.name} failed to import: {type(exc).__name__}: {exc}") from exc
    hook = getattr(module, "build_config", None)
    if not callable(hook):
        raise ExtensionError(f"{where}: hook {path.name} must define build_config(config, fields, context)")
    return hook


def load_extensions(directories: list[Path] | tuple[Path, ...]) -> list[Extension]:
    out: list[Extension] = []
    for directory in directories:
        ext = load_extension(directory)
        if any(e.id == ext.id for e in out):
            raise ExtensionError(f"two extensions share the id {ext.id!r}")
        out.append(ext)
    return out
