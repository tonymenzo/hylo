# Example web extension

An extension brands and extends the hub (`hylo web --hub`) without changing
hylo. This one renames the UI, recolours it, adds a panel to the home page and
one to every session, and adds two fields to the new-session form.

```sh
hylo web --hub --presets examples --ext examples/web-extension
```

## Layout

```
web-extension/
  manifest.json     what the extension declares
  hook.py           build_config(config, fields, context) -> config
  static/           served at /ext/example/...
    theme.css
    overview.js     home-page panel
    summary.js      session panel
```

## manifest.json

| key | meaning |
| --- | --- |
| `id` | lowercase name (`a-z`, digits, `-`); the URL prefix is `/ext/<id>/` |
| `name` | shown in place of "hylo" in the top bar and the page title |
| `theme.css` | a stylesheet in `static/`, loaded after hylo's own |
| `theme.variables` | CSS custom properties set on the page (`--green`, `--bg`, ... as in hylo's `app.css`); plain values only, no `url()` |
| `panels[]` | `{id, title, where, module}`: `where` is `home` or `session`, `module` an ES module in `static/` |
| `fields[]` | `{name, label, type, options, default, required, help}`: `type` is `text`, `textarea`, `number`, `checkbox` or `select` |
| `hook` | a `.py` file in the extension directory defining `build_config` |

Only `id` is required. An unknown key, a file outside the extension directory,
or a value of the wrong type stops the hub at start with the reason.

## Panels

A panel module exports `mount(api)`. It is imported the first time its tab is
shown.

| | |
| --- | --- |
| `api.container` | an empty element; the panel fills it |
| `api.where` | `"home"` or `"session"` |
| `api.ext` | `{id, name, base}`, `base` being `/ext/<id>/` |
| `api.hub` | `{name, version}` |
| `api.session` | `null` on the home page; in a session `{name, base, live, meta}`, with the session API at `base + "/api/..."` |
| `api.fetch(path, init)` | `fetch` on the hub's origin with the token header |
| `api.json(path, init)` | the same, parsed; throws on an error status |

The hub's routes (`/hub/api/sessions`, `/hub/api/presets`, ...) are listed at
the top of `hylo/web/hub.py`, a session's at the top of `hylo/web/server.py`.

The page's Content-Security-Policy applies: scripts, styles, images and
requests from the hub's own origin only, no inline script, no `eval`, nothing
from another site. Ship what a panel needs in `static/`.

## Static files

Files under `static/` are served without a token, like hylo's own script, so
keep nothing private there. Served types: `.js`, `.mjs`, `.css`, `.json`,
`.txt`, `.svg`, `.png`, `.jpg`, `.gif`, `.webp`, `.ico`, `.woff2`. Anything
else, and any path that leaves `static/` (through `..` or a symlink), is a 404.

## The config hook

```python
def build_config(config: dict, fields: dict, context: dict) -> dict: ...
```

Called when a session is started from the hub. `config` is the chosen preset,
parsed (with `mode` and `initial_task` set when a task was typed); `fields`
holds this extension's field values, already checked against the manifest;
`context` has `preset`, `task`, `session` and `store_dir`. Return the config to
run, or raise to refuse the start (the message is shown in the browser). The
hub then points `runtime.store_dir` at its own store and validates the result
as it would any config file.

The hook runs inside the hub, with its privileges. That is why extensions are
named on the command line and nowhere else.
