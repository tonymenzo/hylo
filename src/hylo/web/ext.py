"""Extensions to the web hub: branding, extra panels, extra form fields
and a config hook, from a directory the operator names at start
(``hylo web --hub --ext DIR``).

An extension is a directory holding ``manifest.json``:

    {
      "id": "example",                    lowercase name, used in URLs
      "name": "Example Lab",              shown in place of "hylo"
      "theme": {
        "css": "theme.css",               a stylesheet in static/
        "variables": {"--green": "#7aa2f7"},
        "mark": "mark.svg"                an image in static/, shown before
                                          the name in place of the dot: in
                                          the text's colour (its shape is
                                          used as a mask), or as drawn with
                                          {"file": "logo.png", "as": "image"};
                                          sized by --mark-w and --mark-h
      },
      "panels": [
        {"id": "notes", "title": "notes", "where": "session",
         "module": "notes.js"}            an ES module in static/
      ],
      "fields": [
        {"name": "effort", "label": "Effort", "type": "select",
         "options": ["low", "high"], "default": "low"},
        {"name": "passes", "label": "Passes", "type": "number", "default": 2,
         "where": "advanced", "heading": "Review",   under Advanced, below this heading
         "when": {"pace": "steady"}}      offered only for these axis choices
      ],
      "preset_axes": {                    choose a preset by axes
        "axes": [
          {"id": "pace", "label": "Pace", "options": [
            {"id": "steady", "label": "Steady", "description": "..."},
            {"id": "quick", "label": "Quick", "description": "..."}]},
          {"id": "checks", "label": "Checks", "when": {"pace": "steady"},
           "options": [...]},             a row only under these earlier choices
          {"id": "target", "label": "Target", "value": "lab",
           "description": "..."}          a row that states something, no choice
        ],
        "presets": [
          {"when": {"pace": "steady"}, "preset": "steady.yaml"},
          {"when": {"pace": "quick"}, "unavailable": "Not offered yet."}
        ]
      },
      "toolkits": ["lab", "notes"],       the only toolkits the tool picker offers
      "harness": {                        which engines the form offers
        "offer": ["claude_agent", "codex"],   in this order; others are hidden
        "default": "signed-in"            or an engine id
      },
      "api_keys": {                       the setup page's "API keys" pane
        "extra": [{"env": "LAB_SEARCH_KEY", "label": "Lab search",
                   "purpose": "the lab's search tool"}],
        "offer": ["ANTHROPIC_API_KEY", "LAB_SEARCH_KEY"]   only these, in
      },                                  this order; [] hides the pane
      "session_titles": "first-request",  "model" (the default), or "off":
                                          how a session gets its title
      "signin_hints": {                   a line under a failed sign-in
        "codex": "Or sign in on this computer and restart."
      },
      "bundle_groups": {                  headings in the tool picker
        "<toolkit>": [{"label": "Lookup", "bundles": ["search", "fetch"]}]
      },
      "report": {                         where problems are reported: the
        "url": "https://tracker.example.org/lab/issues/new",
        "label": "Report a problem"       hub's "Report a problem" links open
      },                                  this address with ``title`` and
                                          ``body`` added (hylo.web.report)
      "nested": "trials",                 a folder of a session's root workspace
                                          where its agents keep sessions they
                                          start: shown in its tree (web/nested.py)
      "hook": "hook.py"                   defines build_config(...)
    }

With ``preset_axes`` the new-session form shows one control per axis
in place of the preset list. An axis with ``when`` (earlier axis id to
an option id or a list of them) is a row only under those choices, and
is part of a combination only then. An axis with a ``value`` in place of
``options`` is a row that states something and takes no part in the
combinations. ``presets`` must name every combination of the options
that apply exactly once. An option may name a text ``field``
of the extension: the field's input is then shown in the option's row
while it is chosen, in place of the description, and nowhere else. The
choices are given to the hook as ``context["choices"]``. ``presets`` then
names each such combination once, each with the preset it starts (a path inside the
hub's presets directory, checked when the hub starts) or the reason it
is ``unavailable``. ``bundle_groups`` names, per toolkit, groups of its
bundles; bundles in no group are listed under "Other".

A field is a row of the form, after the harness. With ``"where":
"advanced"`` it is a row of the Advanced section instead, under its
``heading`` (the extension's name when none is given); a textarea has
no place there. With ``when``, an object of axis id to an option id or
a list of them, the field is offered only while every named axis is on
one of those options; a field not offered is not sent, and takes its
default.

Every key but ``id`` is optional; an unknown key is an error. Files
under ``<dir>/static/`` are served, without a token (as the page's own
script is), at ``/ext/<id>/<path>``: only the types in ``STATIC_TYPES``,
and nothing that resolves outside that folder.

``hook`` names a Python file inside the extension directory. It is
imported once, when the hub starts, and must define

    build_config(config: dict, fields: dict, context: dict) -> dict

which gets the preset's parsed config, this extension's validated
field values, and ``{"preset", "task", "session", "store_dir",
"engine", "choices"}`` (``choices``: axis id to the option chosen), and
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
FIELD_PLACES = ("form", "advanced")
PANEL_PLACES = ("home", "session")

_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}\Z")
_FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_ENGINE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
_TOOL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}\Z")   # toolkit or bundle
MAX_AXES = 6
MAX_OPTIONS = 8
_CSS_VAR = re.compile(r"^--[A-Za-z0-9_-]{1,64}\Z")
# A CSS value with nothing that could end the declaration or load a
# resource: colours, lengths, font stacks.
_CSS_VALUE = re.compile(r"^[A-Za-z0-9 #%.,()'\"+\-/_]{1,200}\Z")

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
    theme_mark: dict[str, str] | None = None   # {"file": rel, "as": "mask" | "image"}
    panels: list[dict[str, str]] = field(default_factory=list)
    fields: list[dict[str, Any]] = field(default_factory=list)
    preset_axes: dict[str, Any] | None = None
    bundle_groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    toolkits: list[str] = field(default_factory=list)
    # {"offer": [engine ids] | None, "default": engine id | "signed-in" | None}
    harness: dict[str, Any] | None = None
    # {"offer": [variables] | None, "extra": [{"env", "label", "purpose"}]}
    api_keys: dict[str, Any] | None = None
    # {engine id: one line shown under a sign-in to that engine that failed}
    signin_hints: dict[str, str] | None = None
    # How sessions get their titles: "model", "first-request" or "off" (hylo.titles)
    session_titles: str | None = None
    # {"url": an https address that takes ``title`` and ``body``, "label": its words}
    report: dict[str, str] | None = None
    nested: str | None = None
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
                "mark": {"url": self.url(self.theme_mark["file"]), "as": self.theme_mark["as"]}
                if self.theme_mark else None,
            },
            "panels": [{**p, "module": self.url(p["module"])} for p in self.panels],
            "fields": [dict(f) for f in self.fields],
            "preset_axes": self.preset_axes,
            "bundle_groups": self.bundle_groups,
            "toolkits": list(self.toolkits),
            # The page is told only that there is one, and its words: the hub builds the address.
            "report": {"label": self.report["label"]} if self.report else None,
            "nested": self.nested,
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


_MARK_SUFFIXES = (".svg", ".png", ".webp", ".jpg", ".jpeg", ".gif")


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
    data = _keys(
        raw, {"id", "name", "theme", "panels", "fields", "preset_axes", "bundle_groups", "toolkits", "harness", "api_keys", "signin_hints", "session_titles", "report", "nested", "hook"}, where
    )

    ext_id = data.get("id")
    if not isinstance(ext_id, str) or not _ID.match(ext_id):
        raise ExtensionError(f"{where}: id must match {_ID.pattern}")
    ext = Extension(id=ext_id, root=root)
    if data.get("name") is not None:
        ext.name = _text(data["name"], f"{where}: name", limit=60)

    if data.get("theme") is not None:
        theme = _keys(data["theme"], {"css", "variables", "mark"}, f"{where}: theme")
        if theme.get("mark") is not None:
            mark = theme["mark"]
            if isinstance(mark, str):
                mark = {"file": mark}
            mark = _keys(mark, {"file", "as"}, f"{where}: theme.mark")
            how = mark.get("as", "mask")
            if how not in ("mask", "image"):
                raise ExtensionError(f"{where}: theme.mark.as must be \"mask\" or \"image\"")
            ext.theme_mark = {
                "file": _static_ref(root, mark.get("file"), _MARK_SUFFIXES, f"{where}: theme.mark"),
                "as": how,
            }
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
        spec = _keys(raw_field, {"name", "label", "type", "options", "option_labels", "default", "required", "help", "where", "heading", "when"}, at)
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
        place = spec.get("where", "form")
        if place not in FIELD_PLACES:
            raise ExtensionError(f"{at}: where must be one of {', '.join(FIELD_PLACES)}")
        if place == "advanced":
            if kind == "textarea":
                raise ExtensionError(f"{at}: a textarea has no place under Advanced")
            out["where"] = place
            out["heading"] = _text(spec.get("heading") or ext.name or ext.id, f"{at}: heading", limit=40)
        elif spec.get("heading") is not None:
            raise ExtensionError(f"{at}: only a field under Advanced has a heading")
        if spec.get("when") is not None:
            out["when"] = spec["when"]          # checked against the axes below
        if kind == "select":
            options = spec.get("options")
            if (
                not isinstance(options, list) or not options or len(options) > 100
                or not all(isinstance(o, str) and o and len(o) <= 200 for o in options)
            ):
                raise ExtensionError(f"{at}: a select needs options, a list of strings")
            out["options"] = list(options)
            labels = spec.get("option_labels")
            if labels is not None:
                if (
                    not isinstance(labels, dict) or set(labels) - set(options)
                    or not all(isinstance(v, str) and 0 < len(v) <= 60 for v in labels.values())
                ):
                    raise ExtensionError(f"{at}: option_labels maps options to short labels")
                out["option_labels"] = dict(labels)
        elif spec.get("options") is not None or spec.get("option_labels") is not None:
            raise ExtensionError(f"{at}: only a select has options")
        if spec.get("default") is not None:
            out["default"] = spec["default"]
            try:
                _clean_value(ext_id, out, spec["default"])
            except ExtensionError as exc:
                raise ExtensionError(f"{at}: default: {exc}") from exc
        ext.fields.append(out)

    if data.get("preset_axes") is not None:
        ext.preset_axes = _preset_axes(data["preset_axes"], f"{where}: preset_axes", ext.fields)
    for i, spec in enumerate(ext.fields):
        if "when" in spec:
            spec["when"] = _field_when(spec["when"], ext.preset_axes, f"{where}: fields[{i}]: when")
    if data.get("bundle_groups") is not None:
        ext.bundle_groups = _bundle_groups(data["bundle_groups"], f"{where}: bundle_groups")
    if data.get("toolkits") is not None:
        kits = data["toolkits"]
        if (
            not isinstance(kits, list) or not 1 <= len(kits) <= 50 or len(set(map(str, kits))) != len(kits)
            or not all(isinstance(k, str) and _TOOL_NAME.match(k) for k in kits)
        ):
            raise ExtensionError(f"{where}: toolkits must be a list of distinct toolkit names")
        ext.toolkits = list(kits)
    if data.get("harness") is not None:
        ext.harness = _harness(data["harness"], f"{where}: harness")
    if data.get("session_titles") is not None:
        if data["session_titles"] not in ("model", "first-request", "off"):
            raise ExtensionError(f"{where}: session_titles must be \"model\", \"first-request\" or \"off\"")
        ext.session_titles = data["session_titles"]
    if data.get("signin_hints") is not None:
        ext.signin_hints = _signin_hints(data["signin_hints"], f"{where}: signin_hints")
    if data.get("report") is not None:
        ext.report = _report(data["report"], f"{where}: report")
    if data.get("nested") is not None:
        folder = _text(data["nested"], f"{where}: nested", limit=200).strip("/")
        if not folder or ".." in folder.split("/") or "\\" in folder:
            raise ExtensionError(f"{where}: nested must be a folder inside the workspace")
        ext.nested = folder
    if data.get("api_keys") is not None:
        from hylo.web import keys

        ext.api_keys = keys.clean_extra(data["api_keys"], f"{where}: api_keys", ExtensionError)
    if data.get("hook") is not None:
        ext.hook = _load_hook(root, ext_id, data["hook"], where)
    return ext


SIGNED_IN = "signed-in"

REPORT_LABEL = "Report a problem"
MAX_REPORT_URL = 300
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)\Z")
_URL_PATH = re.compile(r"^(/[A-Za-z0-9._~!$&'()*+,;=:@%-]*)*\Z")


def _report(raw: Any, where: str) -> dict[str, str]:
    """Where the hub's "Report a problem" links go: ``{"url", "label"}``.
    The address is the page of a public tracker that opens a new issue
    and takes its ``title`` and ``body`` as query parameters; the hub
    adds them. It must be ``https``, on a named host (no address, no
    port, no user or password), with a plain path and no query or
    fragment of its own. The label is one short line of plain text."""
    from urllib.parse import urlsplit

    data = _keys(raw, {"url", "label"}, where)
    url = data.get("url")
    if not isinstance(url, str) or not url or len(url) > MAX_REPORT_URL or any(not ch.isprintable() or ch.isspace() for ch in url):
        raise ExtensionError(f"{where}: url must be an https address of at most {MAX_REPORT_URL} characters")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise ExtensionError(f"{where}: url is not a valid address ({exc})") from exc
    host = parts.hostname or ""
    labels = host.split(".")
    if parts.scheme != "https" or parts.netloc != host or port is not None:
        raise ExtensionError(f"{where}: url must be https://<host>/..., with no user, password or port")
    if (
        len(labels) < 2 or not all(_HOST_LABEL.match(label) for label in labels)
        or labels[-1].isdigit() or host == "localhost" or host.endswith(".localhost")
    ):
        raise ExtensionError(f"{where}: url must name a public host, not {host!r}")
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise ExtensionError(f"{where}: url must have no query or fragment: the hub adds title and body")
    if not parts.path or not _URL_PATH.match(parts.path):
        raise ExtensionError(f"{where}: url must have a plain path, such as /owner/project/issues/new")
    label = data.get("label", REPORT_LABEL)
    if (
        not isinstance(label, str) or not label.strip() or len(label) > 40
        or any(not ch.isprintable() for ch in label) or any(ch in "<>" for ch in label)
    ):
        raise ExtensionError(f"{where}: label must be one line of plain text, at most 40 characters")
    return {"url": url, "label": " ".join(label.split())}


def _signin_hints(raw: Any, where: str) -> dict[str, str]:
    """``{engine id: hint}``: one line of plain text the setup page adds
    under a sign-in to that engine that failed (another way in that this
    deployment offers, say). Text only: it is shown as text, never as a
    link or markup."""
    if not isinstance(raw, dict) or not raw or len(raw) > 16:
        raise ExtensionError(f"{where} must be an object of engine id to one line of text")
    out = {}
    for engine, hint in raw.items():
        if not isinstance(engine, str) or not _ENGINE.match(engine):
            raise ExtensionError(f"{where}: {engine!r} is not an engine id")
        if (
            not isinstance(hint, str) or not hint.strip() or len(hint) > 240
            or any(not ch.isprintable() for ch in hint)
        ):
            raise ExtensionError(f"{where}: the hint for {engine} must be one line of plain text, at most 240 characters")
        out[engine] = " ".join(hint.split())
    return out


def _harness(raw: Any, where: str) -> dict[str, Any]:
    """Which engines the form's Harness row offers, in what order, and
    which one it starts on. Ids are plain names; whether hylo can run
    each one here is known only when the hub runs (a CLI may not be
    installed), so an id is not checked against a list at this point."""
    data = _keys(raw, {"offer", "default"}, where)
    offer = data.get("offer")
    if offer is not None:
        if (
            not isinstance(offer, list) or not 1 <= len(offer) <= 16
            or not all(isinstance(e, str) and _ENGINE.match(e) for e in offer) or len(set(offer)) != len(offer)
        ):
            raise ExtensionError(f"{where}: offer must be a list of distinct engine ids")
    default = data.get("default")
    if default is not None:
        if not isinstance(default, str) or not (default == SIGNED_IN or _ENGINE.match(default)):
            raise ExtensionError(f"{where}: default must be an engine id or \"{SIGNED_IN}\"")
        if offer is not None and default != SIGNED_IN and default not in offer:
            raise ExtensionError(f"{where}: default {default!r} is not among the engines offered")
    if offer is None and default is None:
        raise ExtensionError(f"{where}: give offer, default or both")
    return {"offer": list(offer) if offer is not None else None, "default": default}


def _field_when(raw: Any, axes: dict[str, Any] | None, where: str) -> dict[str, list[str]]:
    """The axis choices a field is offered for: axis id to option ids."""
    options = {a["id"]: {o["id"] for o in a["options"]} for a in (axes or {}).get("axes", []) if "options" in a}
    if not isinstance(raw, dict) or not raw:
        raise ExtensionError(f"{where} must be an object of axis id to option id")
    out: dict[str, list[str]] = {}
    for axis, wanted in raw.items():
        if axis not in options:
            raise ExtensionError(f"{where}: {axis!r} is not an axis of preset_axes")
        ids = [wanted] if isinstance(wanted, str) else wanted
        if not isinstance(ids, list) or not ids or not all(isinstance(o, str) and o in options[axis] for o in ids):
            raise ExtensionError(f"{where}: {axis!r} names an option the axis does not have")
        out[axis] = list(ids)
    return out


def _preset_axes(raw: Any, where: str, fields: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Axes, and the preset (or the reason there is none) for every
    combination of their options."""
    import itertools

    data = _keys(raw, {"axes", "presets"}, where)
    raw_axes = data.get("axes")
    if not isinstance(raw_axes, list) or not 1 <= len(raw_axes) <= MAX_AXES:
        raise ExtensionError(f"{where}: axes must be a list of 1 to {MAX_AXES} axes")
    axes: list[dict[str, Any]] = []
    for i, raw_axis in enumerate(raw_axes):
        at = f"{where}: axes[{i}]"
        axis = _keys(raw_axis, {"id", "label", "options", "value", "description", "when"}, at)
        axis_id = axis.get("id")
        if not isinstance(axis_id, str) or not _ID.match(axis_id) or any(a["id"] == axis_id for a in axes):
            raise ExtensionError(f"{at}: id must be unique and match {_ID.pattern}")
        row: dict[str, Any] = {"id": axis_id, "label": _text(axis.get("label", axis_id), f"{at}: label", limit=60)}
        if axis.get("when") is not None:
            row["when"] = _field_when(axis["when"], {"axes": [a for a in axes if "options" in a]}, f"{at}: when")
        raw_options = axis.get("options")
        if axis.get("value") is not None:
            # A row that states something and offers no choice.
            if raw_options is not None:
                raise ExtensionError(f"{at}: give either options or a value")
            row["value"] = _text(axis["value"], f"{at}: value", limit=120)
            row["description"] = (_text(axis["description"], f"{at}: description", limit=300)
                                  if axis.get("description") is not None else "")
            axes.append(row)
            continue
        if axis.get("description") is not None:
            raise ExtensionError(f"{at}: only a row with a value has a description of its own")
        if not isinstance(raw_options, list) or not 2 <= len(raw_options) <= MAX_OPTIONS:
            raise ExtensionError(f"{at}: options must be a list of 2 to {MAX_OPTIONS} options")
        options: list[dict[str, str]] = []
        for j, raw_option in enumerate(raw_options):
            ot = f"{at}: options[{j}]"
            option = _keys(raw_option, {"id", "label", "description", "field"}, ot)
            option_id = option.get("id")
            if not isinstance(option_id, str) or not _ID.match(option_id) or any(o["id"] == option_id for o in options):
                raise ExtensionError(f"{ot}: id must be unique and match {_ID.pattern}")
            options.append({
                "id": option_id,
                "label": _text(option.get("label", option_id), f"{ot}: label", limit=40),
                "description": _text(option["description"], f"{ot}: description", limit=300)
                if option.get("description") is not None else "",
            })
            if option.get("field") is not None:
                # The option asks for a line of text: its field is shown in the row, where
                # the description would be, while the option is chosen, and nowhere else.
                spec = next((f for f in fields or [] if f["name"] == option["field"]), None)
                if spec is None or spec["type"] != "text" or "where" in spec or "when" in spec or spec.get("hosted"):
                    raise ExtensionError(f"{ot}: field must name a text field of this extension, with no place or "
                                         "condition of its own, that no other option shows")
                spec["hosted"] = True
                options[-1]["field"] = spec["name"]
        axes.append({**row, "options": options})

    raw_presets = data.get("presets")
    if not isinstance(raw_presets, list):
        raise ExtensionError(f"{where}: presets must be a list")
    choices = [a for a in axes if "options" in a]
    if not choices:
        raise ExtensionError(f"{where}: axes must hold at least one axis with options")

    def combos(i: int, chosen: dict[str, str]) -> Any:
        """Every combination of the axes that apply: an axis with ``when``
        is part of a combination only under the choices it names."""
        if i == len(choices):
            yield tuple(sorted(chosen.items()))
            return
        axis = choices[i]
        if "when" in axis and not all(chosen.get(k) in ids for k, ids in axis["when"].items()):
            yield from combos(i + 1, chosen)
            return
        for option in axis["options"]:
            yield from combos(i + 1, {**chosen, axis["id"]: option["id"]})

    known = {a["id"]: {o["id"] for o in a["options"]} for a in choices}
    wanted = set(combos(0, {}))
    seen: set[tuple[tuple[str, str], ...]] = set()
    presets: list[dict[str, Any]] = []
    for i, raw_entry in enumerate(raw_presets):
        at = f"{where}: presets[{i}]"
        entry = _keys(raw_entry, {"when", "preset", "unavailable"}, at)
        when = entry.get("when")
        if not isinstance(when, dict) or set(when) - set(known):
            raise ExtensionError(f"{at}: when must give one option for each axis")
        if not all(isinstance(v, str) and v in known[k] for k, v in when.items()):
            raise ExtensionError(f"{at}: when names an option its axis does not have")
        combo = tuple(sorted(when.items()))
        if combo not in wanted:
            raise ExtensionError(f"{at}: when must give one option for each axis that applies")
        if combo in seen:
            raise ExtensionError(f"{at}: this combination is given twice")
        seen.add(combo)
        preset, unavailable = entry.get("preset"), entry.get("unavailable")
        if (preset is None) == (unavailable is None):
            raise ExtensionError(f"{at}: give either preset or unavailable")
        out: dict[str, Any] = {"when": {a["id"]: when[a["id"]] for a in choices if a["id"] in when}}
        if preset is not None:
            if (
                not isinstance(preset, str) or not preset.endswith((".yaml", ".yml")) or "\\" in preset
                or "\x00" in preset or preset.startswith("/")
                or any(part in ("", ".", "..") for part in preset.split("/"))
            ):
                raise ExtensionError(f"{at}: preset must be a .yaml path relative to the presets directory")
            out["preset"] = preset
        else:
            out["unavailable"] = _text(unavailable, f"{at}: unavailable", limit=300)
        presets.append(out)
    missing = sorted(wanted - seen)
    if missing:
        raise ExtensionError(f"{where}: no preset (or unavailable) for {' / '.join(v for _, v in missing[0])}")
    return {"axes": axes, "presets": presets}


def _bundle_groups(raw: Any, where: str) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(raw, dict):
        raise ExtensionError(f"{where} must be an object keyed by toolkit")
    out: dict[str, list[dict[str, Any]]] = {}
    for kit, raw_groups in raw.items():
        at = f"{where}: {kit}"
        if not isinstance(kit, str) or not _TOOL_NAME.match(kit):
            raise ExtensionError(f"{where}: {kit!r} is not a toolkit name")
        if not isinstance(raw_groups, list) or not 1 <= len(raw_groups) <= 50:
            raise ExtensionError(f"{at} must be a list of groups")
        groups: list[dict[str, Any]] = []
        placed: set[str] = set()
        for i, raw_group in enumerate(raw_groups):
            gt = f"{at}[{i}]"
            group = _keys(raw_group, {"label", "bundles"}, gt)
            label = _text(group.get("label"), f"{gt}: label", limit=60)
            if any(g["label"] == label for g in groups):
                raise ExtensionError(f"{gt}: label {label!r} is used twice")
            bundles = group.get("bundles")
            if (
                not isinstance(bundles, list) or not bundles or len(bundles) > 200
                or not all(isinstance(b, str) and _TOOL_NAME.match(b) for b in bundles)
            ):
                raise ExtensionError(f"{gt}: bundles must be a list of bundle names")
            twice = [b for b in bundles if b in placed or bundles.count(b) > 1]
            if twice:
                raise ExtensionError(f"{gt}: bundle {twice[0]!r} is in more than one group")
            placed.update(bundles)
            groups.append({"label": label, "bundles": list(bundles)})
        out[kit] = groups
    return out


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
