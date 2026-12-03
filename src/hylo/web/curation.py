"""Tool curation for the hub's new-session form.

The form offers two ways to decide what a session's agents may use,
both in terms hylo already has (``hylo.toolbase``): a *toolset* of
toolkit grants, the root's starting grant (``root.toolkits``) and the
ceiling on what can ever be granted (``toolbase.authority``).

- ``dynamic`` (the default): the preset is run as written. The root
  starts with the preset's grant and may take more, up to the preset's
  ceiling. Optionally the user narrows that ceiling.
- ``manual``: the user picks exactly what the root starts with. That
  selection becomes ``root.toolkits`` and the ceiling, so nothing
  beyond it can be granted.

The browser sends a selection as names only:

    {"toolkits": {"<toolkit>": {"all": true}
                               | {"bundles": [...], "tools": [...],
                                  "skills": [...] | null}}}

Every name is checked against the catalog this process loaded, then
the toolset is built with ``parse_toolkits`` and resolved with
``expand``; nothing in a selection is a path or a command. Loadouts
are read with toolbase's own resolver and written, by plain name, only
inside the project's loadouts directory.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from hylo.errors import ToolkitDenied
from hylo.toolbase import (
    Catalog,
    ToolbaseHub,
    ToolkitGrant,
    Toolset,
    _first_line,
    _read_manifest,
    attenuate,
    check_subset,
    expand,
    merge_toolsets,
    parse_toolkits,
    toolbase_available,
)

MODES = ("dynamic", "manual")
CATALOG_CACHE_S = 30.0
MAX_NAMES = 5000

# A toolkit, bundle, tool or skill name (toolbase's own rule): never a
# path, since it cannot hold a separator or start with a dot.
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}\Z")
# A loadout is saved as <name>.yaml: no dots, so no "..", no hidden
# file and no ".local" layer.
_LOADOUT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


class CurationError(ValueError):
    """A selection, mode or loadout name the hub refuses."""


class LoadoutExists(CurationError):
    """Saving would replace a loadout, and the request did not say to."""


def toolset_to_config(toolset: Toolset) -> dict[str, Any]:
    """A toolset in the mapping form ``root.toolkits`` and
    ``toolbase.authority`` take (``parse_toolkits`` reads it back)."""
    out: dict[str, Any] = {}
    for kit, grant in sorted(toolset.items()):
        body = grant.model_dump(exclude_none=True)
        out[kit] = body if body else "*"
    return out


def toolset_to_selection(toolset: Toolset) -> dict[str, Any]:
    """A toolset in the form the picker sends and loads."""
    out: dict[str, Any] = {}
    for kit, grant in sorted(toolset.items()):
        if grant.is_whole and grant.skills is None:
            out[kit] = {"all": True}
        else:
            out[kit] = {
                "all": grant.is_whole,
                "bundles": list(grant.bundles or []),
                "tools": list(grant.tools or []),
                "skills": None if grant.skills is None else list(grant.skills),
            }
    return {"toolkits": out}


def summarize(toolset: Toolset, catalog: Catalog) -> dict[str, int]:
    """Counts of what a toolset covers, for the form's summary line."""
    bundles = tools = skills = 0
    for kit, grant in toolset.items():
        held = expand(kit, grant, catalog)
        info = catalog.get(kit)
        tools += len(held.tools)
        skills += len(held.skills)
        if info is not None:
            bundles += sum(1 for members in info.bundles.values() if members and set(members) <= held.tools)
    return {"toolkits": len(toolset), "bundles": bundles, "tools": tools, "skills": skills}


def within(start: Toolset, ceiling: Toolset, catalog: Catalog) -> Toolset:
    """``start`` cut down to what ``ceiling`` covers: a toolkit the
    ceiling lacks is dropped, one it covers in part keeps the tools and
    skills both name."""
    narrowed, _notes = attenuate({k: g for k, g in start.items() if k in ceiling}, ceiling, catalog)
    out: Toolset = {}
    for kit, grant in narrowed.items():
        want, have = expand(kit, grant, catalog), expand(kit, ceiling[kit], catalog)
        if want.tools <= have.tools and want.skills <= have.skills:
            out[kit] = grant
            continue
        tools, skills = sorted(want.tools & have.tools), sorted(want.skills & have.skills)
        if tools or skills:
            out[kit] = ToolkitGrant(tools=tools, skills=skills)
    check_subset(out, ceiling, catalog)
    return out


def _names(value: Any, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_NAMES:
        raise CurationError(f"{what} must be a list of names")
    for name in value:
        if not isinstance(name, str) or not _NAME.match(name):
            raise CurationError(f"{what}: {name!r} is not a name")
    return list(value)


class Curation:
    """The catalog and loadouts of one toolbase project, and what the
    form may do with them. ``catalog_loader``, ``loadout_names`` and
    ``loadout_resolver`` default to toolbase's own and exist so tests
    can supply theirs."""

    def __init__(
        self,
        project_root: Path | str | None = None,
        *,
        catalog_loader: Callable[[], Catalog] | None = None,
        loadout_names: Callable[[], dict[str, str]] | None = None,
        loadout_resolver: Callable[[str], Toolset] | None = None,
        only: set[str] | None = None,
    ) -> None:
        # ``only``: the toolkits this hub offers at all. Others installed on
        # the machine are neither shown nor accepted in a selection.
        self.only = set(only) if only else None
        self._injected = catalog_loader is not None
        # One hub for the project, used only to read: the catalog (with
        # the project's config layers) and named loadouts.
        self._tb = ToolbaseHub(
            project_root=project_root, authority="all",
            catalog_loader=catalog_loader, loadout_resolver=loadout_resolver,
        ) if (self._injected or toolbase_available()) else None
        root = self._tb.project_root if self._tb is not None else None
        self.project_root = Path(root).resolve() if root else None
        self._loadout_names = loadout_names
        self._lock = threading.Lock()
        self._catalog: Catalog | None = None
        self._loaded_at = 0.0
        self._error: str | None = None

    # ----- catalog -----

    def cached(self) -> Catalog | None:
        """The catalog last read, without reading it or waiting for a read
        under way (one attribute, read as a whole): ``None`` when none has
        been read yet or the last read failed."""
        return self._catalog

    def catalog(self) -> Catalog | None:
        """The project's catalog, re-read at most every
        ``CATALOG_CACHE_S``; ``None`` when there is none to show."""
        if self._tb is None:
            self._error = "toolbase is not installed"
            return None
        with self._lock:
            if self._catalog is not None and time.monotonic() - self._loaded_at < CATALOG_CACHE_S:
                return self._catalog
            try:
                catalog = self._tb.catalog(refresh=True)
            except Exception as exc:
                self._catalog, self._error = None, f"the toolkit catalog could not be read: {exc}"
                return None
            if self.only is not None:
                catalog = Catalog(toolkits={k: v for k, v in catalog.toolkits.items() if k in self.only})
            if not catalog.toolkits:
                self._catalog, self._error = None, (
                    "none of the toolkits this hub offers is installed" if self.only else "no toolkits are installed")
                return None
            self._catalog, self._loaded_at, self._error = catalog, time.monotonic(), None
            return catalog

    def payload(self) -> dict[str, Any]:
        """What ``GET /hub/api/catalog`` answers."""
        catalog = self.catalog()
        if catalog is None:
            return {"ok": True, "available": False, "reason": self._error or "no catalog", "toolkits": []}
        kits = []
        for name, info in sorted(catalog.toolkits.items()):
            described = _bundle_descriptions(info)
            bundles = [
                {
                    "name": bundle,
                    "description": described.get(bundle, ""),
                    "tools": members,
                    "unavailable": (
                        _unavailable_reason(info.unavailable_bundles[bundle])
                        if bundle in info.unavailable_bundles else None
                    ),
                }
                for bundle, members in info.bundles.items()
            ]
            kits.append({
                "name": name,
                "version": info.version,
                "description": _first_line(info.description),
                "bundles": bundles,
                "tools": [
                    {"name": t.name, "description": _first_line(t.description), "bundles": list(t.bundles)}
                    for t in sorted(info.tools.values(), key=lambda t: t.name)
                ],
                "skills": [
                    {"name": s.slug, "description": _first_line(s.description), "bundle": s.bundle}
                    for s in sorted(info.skills.values(), key=lambda s: s.slug)
                ],
            })
        return {
            "ok": True,
            "available": True,
            "project": self.project_root.name if self.project_root else None,
            "can_save": self.loadouts_dir() is not None,
            "toolkits": kits,
        }

    # ----- selections -----

    def toolset(self, selection: Any) -> Toolset:
        """The toolset a browser selection names, every name checked
        against the catalog."""
        catalog = self.catalog()
        if catalog is None:
            raise CurationError(self._error or "no toolkit catalog")
        if not isinstance(selection, dict) or set(selection) - {"toolkits"}:
            raise CurationError("a selection is {\"toolkits\": {...}}")
        kits = selection.get("toolkits")
        if kits is None:
            kits = {}
        if not isinstance(kits, dict) or len(kits) > MAX_NAMES:
            raise CurationError("toolkits must be an object keyed by toolkit name")
        raw: dict[str, Any] = {}
        for kit, entry in kits.items():
            if not isinstance(kit, str) or not _NAME.match(kit):
                raise CurationError(f"{kit!r} is not a toolkit name")
            info = catalog.get(kit)
            if info is None:
                raise CurationError(f"toolkit {kit!r} is not in the catalog")
            if not isinstance(entry, dict) or set(entry) - {"all", "bundles", "tools", "skills"}:
                raise CurationError(f"{kit}: expected all, bundles, tools and skills")
            whole = entry.get("all", False)
            if not isinstance(whole, bool):
                raise CurationError(f"{kit}: all must be true or false")
            bundles = _names(entry.get("bundles"), f"{kit} bundles")
            tools = _names(entry.get("tools"), f"{kit} tools")
            skills = None if entry.get("skills") is None else _names(entry["skills"], f"{kit} skills")
            for group, known, label in (
                (bundles, info.bundles, "bundle"), (tools, info.tools, "tool"), (skills or [], info.skills, "skill"),
            ):
                for name in group:
                    if name not in known:
                        raise CurationError(f"toolkit {kit!r} has no {label} {name!r}")
            if whole:
                raw[kit] = {"skills": skills} if skills is not None else "*"
            elif bundles or tools or skills:
                # Skills on their own still need a (then empty) tool
                # list: a grant naming neither bundles nor tools is the
                # whole toolkit.
                raw[kit] = {
                    "bundles": bundles or None,
                    "tools": tools or (None if bundles else []),
                    "skills": skills,
                }
            # else: nothing of this toolkit was picked; leave it out.
        try:
            toolset = parse_toolkits(raw)
            for kit, grant in toolset.items():
                expand(kit, grant, catalog)
        except ToolkitDenied as exc:
            raise CurationError(str(exc)) from exc
        return toolset

    def apply(self, config: dict[str, Any], curation: Any) -> dict[str, Any] | None:
        """Write a curation choice into a preset's config (in place).
        Returns a summary for the response, or ``None`` when the preset
        runs as written."""
        if curation is None:
            return None
        if not isinstance(curation, dict) or set(curation) - {"mode", "selection"}:
            raise CurationError("curation is {mode, selection}")
        mode = curation.get("mode", "dynamic")
        if mode not in MODES:
            raise CurationError(f"curation mode must be one of {', '.join(MODES)}")
        selection = curation.get("selection")
        if selection is None:
            if mode == "manual":
                raise CurationError("choosing the tools yourself needs a selection")
            return None
        toolset = self.toolset(selection)
        catalog = self.catalog()
        assert catalog is not None  # ``toolset`` just read it
        section = config.get("toolbase")
        if section is None:
            section = config["toolbase"] = {}
        if not isinstance(section, dict) or not isinstance(config.get("root"), dict):
            raise CurationError("this preset's config cannot take a tool selection")
        if section.get("enabled") is False:
            raise CurationError("this preset turns toolkits off")
        root = config["root"]
        if mode == "manual":
            start = toolset
        else:
            # The preset's starting grant, cut down to the new ceiling.
            try:
                preset = parse_toolkits(root.get("toolkits"))
                named = root.get("toolbase_loadout")
                if named:
                    preset = merge_toolsets(self.loadout(str(named)), preset)
                start = within(preset, toolset, catalog)
            except ToolkitDenied as exc:
                raise CurationError(f"this preset's own toolkits: {exc}") from exc
        root["toolkits"] = toolset_to_config(start)
        root.pop("toolbase_loadout", None)
        section["authority"] = toolset_to_config(toolset)
        return {"mode": mode, **summarize(toolset, catalog)}

    # ----- loadouts -----

    def loadouts_dir(self) -> Path | None:
        """The project's loadouts directory, or ``None`` when there is
        no project to save into."""
        if self.project_root is None:
            return None
        try:
            from toolbase.serve.loadouts import project_loadouts_dir
        except Exception:
            return None
        return project_loadouts_dir(self.project_root)

    def loadout_list(self) -> dict[str, Any]:
        """Names (and scope) of the loadouts the project resolves."""
        try:
            if self._loadout_names is not None:
                found = self._loadout_names()
            elif self._tb is None:
                found = {}
            else:
                from toolbase.serve.loadouts import discover_loadouts

                found = {n: l.scope for n, l in discover_loadouts(self.project_root).items()}
        except Exception as exc:
            return {"ok": True, "loadouts": [], "error": str(exc)}
        rows = [{"name": n, "scope": s} for n, s in sorted(found.items()) if _LOADOUT_NAME.match(n)]
        return {"ok": True, "loadouts": rows, "can_save": self.loadouts_dir() is not None}

    def loadout(self, name: str) -> Toolset:
        if not isinstance(name, str) or not _LOADOUT_NAME.match(name):
            raise CurationError("a loadout name is letters, digits, - and _")
        if name not in {row["name"] for row in self.loadout_list()["loadouts"]}:
            raise CurationError(f"no loadout named {name}")
        assert self._tb is not None
        try:
            return self._tb._loadout_resolver(name)  # noqa: SLF001
        except Exception as exc:
            raise CurationError(f"loadout {name} could not be read: {exc}") from exc

    def loadout_selection(self, name: str) -> dict[str, Any]:
        toolset = self.loadout(name)
        catalog = self.catalog()
        # Leave out what this machine's catalog does not have, so the
        # picker never holds a name it could not send back.
        if catalog is not None:
            toolset = {k: g for k, g in toolset.items() if catalog.get(k) is not None}
        return {"ok": True, "name": name, "selection": toolset_to_selection(toolset)}

    def save_loadout(self, name: Any, selection: Any, *, overwrite: bool = False) -> dict[str, Any]:
        """Write a selection as ``<loadouts dir>/<name>.yaml``."""
        if not isinstance(name, str) or not _LOADOUT_NAME.match(name):
            raise CurationError("a loadout name is letters, digits, - and _ (at most 64)")
        toolset = self.toolset(selection)
        directory = self.loadouts_dir()
        if directory is None:
            raise CurationError("there is no toolbase project to save a loadout in")
        path = directory / f"{name}.yaml"
        # The name cannot hold a separator; this also refuses a
        # directory or file that is a link to somewhere else.
        try:
            folder = directory.resolve()
            inside = (
                self.project_root in folder.parents
                and path.resolve().parent == folder
                and not path.is_symlink()
            )
        except OSError:
            inside = False
        if not inside:
            raise CurationError("that loadout is not a plain file in the project's loadouts directory")
        if path.exists() and not overwrite:
            raise LoadoutExists(f"a loadout named {name} exists")
        body: dict[str, Any] = {}
        for kit, grant in sorted(toolset.items()):
            entry: dict[str, Any] = {}
            if grant.bundles is not None or grant.tools is not None:
                entry["bundles"] = list(grant.bundles or [])
                if grant.tools:
                    entry["tools"] = {"enabled": list(grant.tools)}
            if grant.skills is not None:
                entry["skills"] = {"enabled": list(grant.skills)}
            body[kit] = entry
        _write_loadout(path, name, body)
        return {"ok": True, "name": name, "replaced": bool(overwrite)}


def _write_loadout(path: Path, name: str, toolkits: dict[str, Any]) -> None:
    """Validate with toolbase's parser, write with toolbase's writer
    (keeping an existing file's ``versions:`` block and comments)."""
    from toolbase.serve.loadouts import parse_loadout

    parse_loadout({"toolkits": toolkits}, name, path, "project")
    try:
        from ruamel.yaml.comments import CommentedMap
        from toolbase.serve.loadout_scaffold import _load, _save
    except Exception:
        # A toolbase without the scaffold module: plain YAML.
        import yaml

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump({"toolkits": toolkits}, sort_keys=False), encoding="utf-8")
        return
    data = _load(path)
    block = CommentedMap()
    for kit, entry in toolkits.items():
        block[kit] = _commented(entry, CommentedMap)
    data["toolkits"] = block
    _save(path, data)


def _commented(value: Any, mapping: type) -> Any:
    if isinstance(value, dict):
        out = mapping()
        for key, inner in value.items():
            out[key] = _commented(inner, mapping)
        return out
    return value


def _bundle_descriptions(info: Any) -> dict[str, str]:
    """Bundle descriptions, where the toolkit's manifest gives them."""
    if info.path is None:
        return {}
    declared = _read_manifest(Path(info.path)).get("bundles")
    out: dict[str, str] = {}
    if isinstance(declared, dict):
        for name, body in declared.items():
            text = body.get("description") if isinstance(body, dict) else None
            if isinstance(name, str) and isinstance(text, str) and text.strip():
                out[name] = _first_line(text)
    return out


def _unavailable_reason(missing: list[str]) -> str:
    keys = ", ".join(str(k) for k in missing)
    return f"not set up on this machine (needs: {keys})" if keys else "not set up on this machine"
