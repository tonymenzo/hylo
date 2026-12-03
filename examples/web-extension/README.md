# Example web extension

An extension brands and extends the hub (`hylo web --hub`) without changing
hylo. This one renames the UI, recolours it, adds a panel to the home page and
one to every session, adds a field to the new-session form, replaces the
preset list with two choices, and groups a toolkit's bundles in the tool
picker.

```sh
hylo web --hub --presets examples/web-extension/presets --ext examples/web-extension
```

## Layout

```
web-extension/
  manifest.json     what the extension declares
  hook.py           build_config(config, fields, context) -> config
  presets/          the presets its axes choose between
  static/           served at /ext/example/...
    theme.css
    mark.svg        the brand mark, shown before the name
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
| `theme.mark` | an image in `static/` (`.svg`, `.png`, `.webp`, `.jpg`, `.gif`) shown before the name in place of the dot: `"mark.svg"` (a mask in the name's colour) or `{"file": "logo.png", "as": "image"}` (as drawn) |
| `panels[]` | `{id, title, where, module}`: `where` is `home` or `session`, `module` an ES module in `static/` |
| `fields[]` | `{name, label, type, options, default, required, help}`: `type` is `text`, `textarea`, `number`, `checkbox` or `select` |
| `preset_axes` | `{axes, presets}`: choose a preset by a few named choices (below) |
| `bundle_groups` | `{toolkit: [{label, bundles}]}`: headings for a toolkit's bundles in the tool picker (below) |
| `harness` | `{offer, default}`: which engines the form's Harness row shows, and which it starts on (below) |
| `api_keys` | `{extra, offer}`: `extra` adds keys of the extension's own to the setup page's "API keys" pane, each `{env, label, purpose}` with `env` a variable name like `LAB_SEARCH_KEY`; `offer` lists the variables the pane shows, in order (`[]` hides it). Left out, the pane shows the provider keys that an offered harness can use |
| `signin_hints` | `{engine: line}`: one line of plain text shown under a sign-in to that engine that failed, for another way in that this deployment offers |
| `session_titles` | `"model"` (the default), `"first-request"` or `"off"`: how sessions started from the hub get their titles; the `HYLO_SESSION_TITLES` variable, when set, wins |
| `report` | `{"url", "label"}`: where problems are reported. `url` is an `https` page on a public host (no user, password, port, query or fragment) that opens a new issue and takes `title` and `body`; `label` (default "Report a problem") is the links' words. The hub then shows the links and builds their addresses, with paths, keys and session content left out |
| `hook` | a `.py` file in the extension directory defining `build_config` |

Only `id` is required. An unknown key, a file outside the extension directory,
or a value of the wrong type stops the hub at start with the reason.

## Theme: colours, fonts and sizes

`theme.css` is loaded after hylo's own stylesheets on the hub page and on
every session page, so it can set the tokens hylo's styles are written in.
The colours are the `--bg`, `--fg`, `--green`, ... of hylo's `app.css`. The
type is these, every one the same face and size unless a theme says otherwise:

| token | what it is for | default |
| --- | --- | --- |
| `--mono` | code and data wherever they appear: code blocks and inline code, tool calls with their arguments and results, paths and file names, ids, versions, model names, times, counts and costs, the file browser and a file's contents | hylo's monospace stack |
| `--chat` | the conversation and the agents: a chat's stream and its composer's text, the activity feed, the agent tree, the graph's agent cards, the timeline's lane labels, what the inspector says about an agent | `var(--mono)` |
| `--ui` | the application's own chrome: bars, pane titles, labels, buttons and other controls, descriptions, hints, tooltips, toasts, empty states | `var(--mono)` |
| `--font-bar` | the top bar's brand name and its tabs, on both pages, and nothing else in the bar | `var(--ui)` |
| `--fs` | the size of conversation, agents, code and data | `13px` |
| `--fs-ui` | the size of the chrome's text; its smaller steps, paddings, row heights and the form's label column are multiples of it | `var(--fs)` |
| `--fs-bar` | the size of the brand name and the tabs; the bar's height and the tabs' padding follow it | `var(--fs-ui)` |

So a theme that wants a proportional face only on the brand name and the tabs
sets two tokens and leaves the rest of the page exactly as it is:

```css
:root { --font-bar: "My Sans", system-ui, sans-serif; --fs-bar: 15px; }
```

### The top bar

The bar has tokens of its own, so a skin restyles it without overriding
hylo's selectors:

| token | what it is for | default |
| --- | --- | --- |
| `--fs-tab` | the tabs' text size, apart from the name's; a tab's padding stays the bar's | `var(--fs-bar)` |
| `--bar-name-dy`, `--bar-tab-dy`, `--bar-text-dy`, `--bar-small-dy` | how far text is moved up (negative) or down inside its own box, in whole or half pixels: the name; the tabs; the rest of the bar's text (session name, cost, buttons, "?"); its small text (the run button, the version, the live/replay badge). A tab's pill, a button's border and a badge stay centred | `-1px`, `-1px`, `-1px`, `0px` (what hylo's monospace face needs at 13px) |
| `--mark-w`, `--mark-h` | the brand mark's box, when the extension ships a mark | 18/13 of `--fs-bar`, square |
| `--switch-size`, `--switch-line`, `--switch-color` | the theme switch, which hylo draws (a disc, half filled): its diameter, its line and its colour | `8px`, `1px`, the button's colour |

A face sits higher or lower in its line than hylo's does, and by an amount
that depends on its size, so a skin that changes `--font-bar` or `--fs-bar`
looks at the bar and sets the nudges until each kind of text is on the
centre line. hylo makes the bar and every line in it a whole number of
pixels, which is what puts its own face in the same place in Chrome and in
WebKit; with another face the two can still differ by a pixel, since each
rounds a baseline that falls between pixels its own way.

`theme.mark` in the manifest names an image in `static/` shown before the
name, in place of the dot. As `"mark": "mark.svg"` its shape is used as a
mask and filled with the name's colour, so one file serves the dark and the
light theme; as `"mark": {"file": "logo.png", "as": "image"}` it is shown as
drawn.

The dot at the bar's right is hylo's and has no token: it is steady in the
accent while connected with nothing working, pulses while an agent is in a
turn (on the hub page, while any session has one), and is red when the
server cannot be reached. Its tooltip says which.

### Fonts

A theme may ship font files in its `static/` folder and declare them:

```css
@font-face {
  font-family: "My Sans"; font-weight: 400;
  src: url("/ext/<id>/fonts/my-sans-400.woff2") format("woff2");
}
```

`.woff2` is among the types an extension's static files are served as (the
list is under "Static files" below); the page's Content-Security-Policy allows
fonts from the hub's own origin and no other, so a font must be shipped, not
linked from elsewhere. hylo itself bundles no font. This example sets the bar
to the system's own sans-serif, which needs no file.

## Preset axes

With many presets that differ along a few lines, the form can ask for those
lines instead of showing a list:

```json
"preset_axes": {
  "axes": [
    {"id": "oversight", "label": "Oversight", "options": [
      {"id": "supervised", "label": "Supervised", "description": "The agent asks you before ..."},
      {"id": "independent", "label": "Independent", "description": "The agent works without asking ..."}]},
    {"id": "organization", "label": "Organization", "options": [ ... ]}
  ],
  "presets": [
    {"when": {"oversight": "supervised", "organization": "solo"}, "preset": "solo-supervised.yaml"},
    {"when": {"oversight": "independent", "organization": "team"}, "unavailable": "Not offered in this example."}
  ]
}
```

The form shows one segmented control per axis, with the selected option's
`description` beside it, and no file names. Up to 4 axes of 2 to 8 options.
`presets` must give every combination of options exactly once, with either the
`preset` it starts (a path inside the hub's `--presets` directory; the hub
refuses to start if one is missing) or the reason it is `unavailable` (shown
when picked, with the start button disabled). Only one extension may declare
axes. The preset's own `# title:` and `# description:` lines still supply the
line under the controls.

## Bundle groups

```json
"bundle_groups": {
  "example-toolkit": [
    {"label": "Reading", "bundles": ["search", "fetch"]},
    {"label": "Writing", "bundles": ["notes"]}
  ]
}
```

In the tool picker the named toolkit's bundles are shown under these headings,
each with a switch for the whole group; bundles in no group come under
"Other". A bundle may be in one group only. Names that the installed toolkit
does not have are ignored, so a manifest can describe a toolkit that is not
installed everywhere. (`example-toolkit` is a stand-in: put a toolkit of yours
there.)

## Harness

```json
"harness": {
  "offer": ["claude_agent", "codex", "orchestral"],
  "default": "signed-in"
}
```

Without this block the form's Harness row shows the engines with a sign-in
that are installed plus the preset's own engine, and starts on the preset's.
With it:

- `offer` lists the engines to show, in that order; any other is hidden, the
  preset's own included. The ids are hylo's engine names (`claude_agent`,
  `codex`, `orchestral`).
- `default` is the engine the row starts on: an id from `offer`, or
  `"signed-in"` for the first offered engine the user is signed in to (the
  first offered one when none is). It is also what a session gets when a
  request names no engine.

This is for presets that all say one engine (`engine: orchestral`, say) in a
product where people usually sign in to another: the form then starts where
they are signed in. An id hylo cannot run on the machine (its program is not
installed, or the name is not an engine) is left out with a note in the hub's
log; it is not an error, since the same manifest serves machines with and
without each program. Only one extension may declare the block.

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
parsed (with `mode` and `initial_task` set when a task was typed, and the tool
selection, if one was made, already in `root.toolkits` and
`toolbase.authority`); `fields`
holds this extension's field values, already checked against the manifest;
`context` has `preset`, `task`, `session`, `store_dir` and `engine`. The
form's own choices are already in `config` when the hook runs: the engine in
`config["root"]["engine"]` (so a hook that sets up engine-specific blocks
reads it there rather than declaring an engine field of its own), the model in
`config["root"]["model"]`, the worker models in `config["models"]`, and the
Advanced limits in `config["runtime"]`. Return the config to
run, or raise to refuse the start (the message is shown in the browser). The
hub then points `runtime.store_dir` at its own store and validates the result
as it would any config file.

The hook runs inside the hub, with its privileges. That is why extensions are
named on the command line and nowhere else.

`toolkits` (a list of toolkit names) limits the tool picker to those toolkits. Without it every installed toolkit is offered.
