# hylo

**Agentic functional programming.** hylo is a multi-agent runtime built
on three primitives — **recursive agent spawning**, **addressable
mailboxes**, and **capability passing** — with a library of FP-style
combinators (`agent_map`, `agent_fold`, `agent_filter`, `agent_race`,
`agent_ensemble`, `agent_critic`, `agent_supervisor`) built on top.
Agents spawn agents; topology is ordinary code, not a framework choice.

The name is short for *hylomorphism*, the recursion scheme that unfolds a
structure and folds it back: a hylo run unfolds a tree of agents by
spawning, and folds their results back up through the mailboxes.

Most multi-agent frameworks bake in a topology — group chat,
supervisor/worker, DAG — and you fight the framework when your problem has
a different shape. hylo inverts that: the primitives are the substrate,
and topology is ordinary code. The composition vocabulary is borrowed from
functional programming, where these problems have decades of prior art.

## The three primitives

1. **Recursive spawning.** One root agent; every other agent is created by
   another agent via `spawn(spec) → address`. The spawn tree *is* the
   system's structure: callers own callees, lifecycle is parental,
   termination cascades.
2. **Addressable mailboxes.** Every live agent has a persistent, threaded,
   journaled inbox. Messages are async; parents are never blocked while
   children work. The user is just another address in the graph.
3. **Capability passing.** An agent can only message addresses it was
   given at spawn time or explicitly handed later. Possession of an
   address is permission — addresses compose like function references.

The load-bearing deviation from subagent-style frameworks: a spawned agent
does **not** vanish when it returns a value. It stays addressable — it can
be re-prompted, queried, and introduced to siblings — until its parent (or
the user) terminates it.

## Install

```bash
pip install hylo                 # core library + headless CLI (repl)
pip install "hylo[ui]"           # + the tmux/textual cockpit (hylo run)
pip install "hylo[claude_agent]" # + claude-agent-sdk engine
pip install "hylo[toolbase]"     # + agent-curated toolbase toolkits (Python ≥ 3.12)
```

The distribution, the import package and the CLI are all `hylo`.

### Upgrading from conjure

hylo was named conjure (distribution `conjure-agents`) before 0.3.0.
Uninstall `conjure-agents`, install `hylo`, and change `import conjure`
to `import hylo`. `CONJURE_*` variables, `~/.config/conjure/.env` and
sessions journaled in `./.conjure/store` still work, and the `conjure`
command runs hylo for one more release. Agents now see hylo's tools as
`mcp__hylo__<Name>`.

Requires Python ≥ 3.10 on POSIX (the daemon forks; Windows is unsupported).

## Quickstart — CLI

Point `hylo` at a YAML config describing the root agent:

```yaml
# agent.yaml
llms:
  default:
    provider: anthropic           # or openai / google / groq / ollama
    model: claude-haiku-4-5

root:
  role_prompt: |
    You are the root orchestrator. Spawn children when a specialist is
    warranted; otherwise just do the work.
  engine: orchestral
  llm: default
  tools: [primitive, combinator]
```

```bash
hylo config set ANTHROPIC_API_KEY sk-...   # stored in ~/.config/hylo/.env
hylo check agent.yaml                      # validate config + keys, no LLM calls
hylo repl agent.yaml                       # single-pane REPL, no tmux needed
hylo run agent.yaml                        # tmux cockpit (requires the [ui] extra)
```

Or skip tmux and use the browser (no extra dependencies):

```bash
hylo web agent.yaml                        # opens http://127.0.0.1:8765/?token=…
hylo web agent.yaml --detach               # as a daemon; `hylo web --attach` reprints the URL
hylo web --replay <session>                # read-only replay of a journaled session
hylo web agent.yaml --resume <session>     # continue a stopped session, with the config it ran with
hylo run agent.yaml --web                  # tmux cockpit and web UI on one session
hylo web --hub --presets configs/          # every session on one port (see below)
```

A reply appears as it is written. With Claude Code the text arrives a few
times a second (the CLI's partial messages, gathered into chunks about every
tenth of a second, so a long reply is some hundreds of events in the log and
not one per token), and the page asks for it at that pace while a turn is
under way; a formula still being written is held back until it closes, and
the view follows the text only while you are at the bottom. The log, a replay
and an export hold the same text as before. Codex's `exec` output gives a
reply only when it is complete. `runtime.stream_replies: false` in a config
gives whole messages on every engine.

The CLI behind a session's root agent, when it runs on Claude Code, is
started in the background as soon as the session exists, so the first
message usually finds it up. Workers start theirs at their first message, so
a team does not launch several at once and an idle worker holds no process.
`HYLO_WARM_CONNECT=0` leaves the root's to its first message too. If the CLI
cannot be started, the chat says so in one sentence when a message is sent
("Claude Code is not installed here: …"). `HYLO_TIMING=1` in
the environment of `hylo web` prints where a start and a first turn spend
their time, one line per phase, to the session's log.

The web UI has the cockpit's layout: an agent tree, an activity feed, and
streaming chat, with permission requests you can approve. It adds a few
views tmux can't show:

- side-by-side chats;
- a **graph** of spawn, message and introduction edges;
- a **timeline** of each agent's turns, tool calls and incoming messages;
- a sandbox **file browser**;
- **documents beside the chat**: a file path in a reply, a tool call or a
  result is a link that opens the file in a panel next to the conversation
  (a PDF, drawn by the page itself; an image; text),
  with reload, download and a jump to the file browser;
- **attachments**: files dropped on the composer, or picked with its paperclip,
  go with the message.

An attached file is written to `inbox/` in the agent's sandbox, and the
message the agent receives ends with the paths, so it reads them with its own
tools; a replay shows them as part of the message. The name is reduced to a
plain file name (a second `report.pdf` becomes `report-2.pdf`), nothing is
run or unpacked on the way, and a replay takes no upload. Limits: 50 MB a
file and 200 MB a message (`WebServer(max_attachment_bytes=...,
max_message_attachment_bytes=...)`), and files up to 64 MB open in the page.
Files are sent a piece at a time in both directions, so a large PDF is held
once, by the browser. A document an agent rewrites is the new one the next
time it is opened, and an open one offers a reload that keeps the place. A
message that fails to send takes the files it had uploaded back out of the
inbox.

PDFs do not depend on the browser having a PDF viewer (a desktop webview may
have none): the page draws them with [PDF.js](https://mozilla.github.io/pdf.js/),
vendored under `web/static/vendor/pdfjs` (4.7 MB, loaded the first time a PDF
is opened). Pages are one vertical scroll, drawn at the screen's pixel
density only near what is in view, so a paper of hundreds of pages opens at
once and holds a handful of canvases. There is page n of N with jump, zoom
and fit-width, find in the document, text that selects and copies, and
PageUp/PageDown/Home/End and +/- on the keyboard. A damaged or
password-protected PDF gets a plain message and can still be downloaded. The
files view uses the same viewer. It runs under the same
Content-Security-Policy as the rest of the page: the library and its worker
are scripts of the server itself, `eval` is off, fonts and character maps are
local files, and a document's own JavaScript is never run. Images inside a
PDF that are JPEG 2000 may not draw, since the decoder for them is
WebAssembly, which the policy does not allow.

With tooltrace (a separate package, optional) installed where hylo runs, a
session page has a fifth view, **trace** (`5`):
every tool call, shell command, message and file of the session, with what
each call read and wrote, drawn by tooltrace's own viewer in hylo's colours
and face. Its four views (agents, provenance, timeline, files) are a row
under hylo's bar. Opening a tool call in the chat shows its id and "open in
trace", which goes to that call there; "Copy link" on an entry gives the
session page's address at that entry. A running session's trace is current
when opened and follows the session while it is shown (it is asked for again
every five seconds, and rebuilt at most every ten; a click on the tab asks at
once). A replay shows the same trace. So does an exported record: `hylo
export` writes the trace into it as `trace.json` (names, sizes and hashes of
the files, paths scrubbed like the rest), since it is made where the files
are and a record does not hold an agent's work in a folder of its own
choosing; a record without one has its trace built from its own journal,
logs and copy of the files, and nothing outside a record is read. The
viewer's two files are served from the
installed package under `/static/trace/`, like hylo's own script; the data is
`GET /api/trace`, behind the token. Without tooltrace there is no tab and
nothing else changes. The file list is of the sandbox most of the agents
worked in; on a large session (12 agents, 900 calls and commands, 3,500
files) the first build took about 6 s, most of it hashing the files, and the
view shows the calls without files after 0.2 s while it waits.

`--replay` reopens any journaled session with a player, so you can watch
it unfold again: play it at any speed from ¼× to 2000×, skip the idle
stretches, step from event to event, or drag to any moment. It ends on
the same read-only view you started from.

A stopped session stays open. On a hub, its page keeps the message box:
writing to an agent continues the session and delivers the message. The
`continue` button in the top bar, and Continue in the session's menu, do it
without a message; without a hub, `hylo web <config> --resume <session>`.
The session comes back under its own id, whatever stopped it (you, a
restart, a crash):

- its agents, with their addresses, mailboxes, granted toolkits, the
  addresses they were introduced to and the tools allowed them for the
  session; agents that had been terminated stay terminated, except the root,
  which comes back so the session can go on;
- each agent's conversation, where the engine keeps one (Codex and Claude
  Code do; an agent on another engine starts a new conversation and is told);
- an agent whose turn was cut off by the stop is told so and starts again,
  with the messages that arrived while that turn was running.

A tool call that was running at the stop is not rerun: the agent decides
what to redo. The server binds to loopback, and every API call
needs the session token printed in the URL. On a remote host, use
`ssh -L 8765:localhost:8765`.

#### The hub: every session on one port

`hylo web <config>` serves one session. `hylo web --hub` serves a home page
for all of them, so nothing after the first command needs a terminal:

```bash
hylo web --hub --presets configs/ --records exports/
```

| flag | |
| --- | --- |
| `--presets DIR` | configs (`*.yaml`) a session can be started from |
| `--records DIR` | export folders and `.tar.gz` archives offered for replay |
| `--store DIR` | where sessions are journaled and listed (default `./.hylo/store`) |
| `--project DIR` | the toolbase project whose toolkits and loadouts the tool picker offers (default: found from the working directory) |
| `--doctor COMMAND` | a setup checklist (below) |
| `--doctor-set COMMAND` | lets the page change the checklist's editable rows (below) |
| `--ext DIR` | an extension: branding, panels, form fields (below); repeatable |

The home page has the sessions of the hub's store in a column at the left,
running ones first and then newest first, and the new-session form beside it.
An entry is the session's name after a dot (hollow when it has stopped, steady
while it runs, pulsing while one of its agents is in a turn) over its start
time and cost; it opens the session, live or as a replay, and its menu stops,
continues, renames or deletes it. The column scrolls on its own and folds away to a rail;
the choice is kept. The form's settings scroll above a composer that stays at
the bottom, as in a chat: type the first request and press Enter to start the
session with it and go to its page (Shift+Enter for a new line). With the box
empty, Enter does nothing and the button, which then reads Start, starts a
session that waits for its first request; files are attached on the session's
own page. Under 800 px the column sits above the form and the page scrolls as
a document. The hub lists, forwards to and stops only sessions journaled in
its own store; another project's sessions are not its business.

**Titles.** A session has a title apart from its id. The id (`hylo-92e723`)
is its folder in the store and part of its address; the title is a few words
to know it by, kept in `title.json` in that folder, so it goes with the session
through a rename, the trash and back, and an export. The column shows the title
as an entry's main line with the id small beneath it, and the session's page
is headed by it; a session with no title is shown by its id, as before. A
session takes its title from its first request: at once, the request's opening
words; shortly after, three to six words written by the smallest model of the
engine the session runs on, which replace them. That one request is made
outside the session, by a single run of the engine's own program with no tools
in an empty folder (`claude -p --model haiku --tools ""`, or `codex exec -s
read-only --ephemeral`), with a 30 s limit: it is not in the session's
journal, logs, cost or trace. It is sent the first request's text and a fixed
instruction that the text is to be titled, not followed, and what comes back
is kept only as one short line of plain text. If it fails, the opening words
stay. A title you type is never replaced: "Edit title" in an entry's menu, or
a click (or Enter) on the title in the session's header, edits it in place at
any time, running or not; an empty title removes it. `HYLO_SESSION_TITLES`
chooses how far this goes: `model` (the default), `first-request` (no model
step) or `off`; an extension can set the same with `session_titles` in its
manifest, unless the variable is set.

**Renaming and deleting.** Each row of the sessions list and of the records
list ends in a small button that opens a menu with Rename (for a session,
"Rename id…", beside "Edit title") and Delete. A
session must be stopped first: a running one's folder and address are in use,
and its menu says so. Rename edits the name where it stands; a name is 1 to 64
letters, digits, dots, dashes or underscores, and a name in use is refused.
The session's folder in the store is its name, so its page, its replay, its
export and its trace are under the new name at once, and the old address no
longer answers; the manifest keeps the earlier names under `previous_names`.
Delete asks first, naming the session and what goes: the conversation (journal
and logs) and the agents' working files that are in the store. Working files
in a folder of the agents' own (a `sandbox_dir` outside the store) are never
touched, and the dialog lists them as left where they are. What is deleted is
moved to a trash folder, `<store>/trash` for sessions and `<records>/.trash`
for records, and the "trash" button under each list puts an entry back or
deletes it for good; only that last step removes anything from the disk.
Nothing outside the store or the records directory is moved or deleted, and a
session or record that is a symbolic link is left alone. The same from a
terminal:

```sh
hylo sessions ls                 # the store's sessions (--store DIR before the subcommand)
hylo sessions mv old-name new-name
hylo sessions rm name            # to the trash
hylo sessions trash              # what is in it
hylo sessions restore name       # or its trash id
hylo sessions empty-trash        # for good; asks first (--yes to skip)
```

**Presets.** A preset is a hylo config, one of the `.yaml` files directly in
the presets directory (files in folders below it are not presets, so parts
that presets are composed from can live there). Its name and one-line description on
the form come from two comment lines at the top of the file, and from nothing
else:

```yaml
# title: A team, supervised
# description: A lead that spawns workers and asks before commands and writes.
```

Without a title the file's name is used, tidied up (`two_agents.yaml` is shown
as "Two agents"). Each preset is a compact card; the file name and a few facts
read from the config (engine, model, starting toolkits) sit behind a "details"
disclosure. Sessions started from the hub are journaled in the hub's store, and
relative paths in a preset are relative to the directory the hub was started
in.

**Harness and model.** The form's *Harness* row chooses the engine the root
runs on: the engines with a sign-in whose program is installed (Claude Code,
Codex), plus the preset's own engine when it is another, such as `orchestral`
on provider API keys. The preset's engine is the default; when the preset
leaves it open, the first signed-in one. An engine that is not signed in is
marked and can still be chosen. Codex's list is asked of its program in the
background the first time (the menu reads "Loading models…" in its place
until it has it) and again at once after a sign-in or a sign-out, which also
brings the form up to date when it is returned to from the setup tab, with no
reload. *Model* lists that engine's models as hylo
knows them (`hylo.models`: the Claude aliases, Codex's own list, the API models
of the preset's `llms:`), with the preset's or the engine's default first;
where hylo lists none it is a plain text field. A model gateway
(`llms.<entry>.discover`) is asked for its list only when the Harness is the
engine that uses it. The hub checks the engine
against its own table and each model against the catalogue it built, then
writes `root.engine` and `root.model` before any extension hook runs.

**Advanced.** Behind a disclosure, for one session, with the preset's value
shown where a field is empty:

| group | settings |
| --- | --- |
| Workers | default model and models allowed (`models.default`, `models.allow`), Codex worker model (`codex.child_model`), workers at once (`max_workers`), delegation depth (`max_depth`) |
| Limits | tool rounds per turn (`max_tool_iterations`), time limit (`wall_clock_s`), longest wait (`max_wait_s`), tool output handed to a model (`tool_output_max_chars`) |
| Codex | reasoning effort, web search (when the root runs on Codex) |
| Approvals | whether tools that ask first run without asking (`auto_approve`) |

Each value is range-checked by the hub and anything else is refused. Not
offered, on purpose: paths and commands (`store_dir`, `sandbox_dir`, Codex's
`bin`, `sandbox` and `permissions`, toolbase's `project_root`, `config` and
`trace_dir`), provider settings and keys (`llms:`), and the role prompt,
which is what a preset is.

**Tools.** When hylo's toolbase support is installed and the project has
toolkits, the form asks who decides what the agents may use:

- *Dynamic* (the default) runs the preset as written: the root starts
  with the preset's `root.toolkits` and may give itself and its workers more,
  up to the preset's ceiling (`toolbase.authority`). You can narrow that
  ceiling with the picker; the starting toolkits are then kept where they fit
  under it.
- *Manual* makes your selection both `root.toolkits` and the ceiling, so the
  root starts with exactly that and nothing beyond it can be granted. A root
  with workers can still hand parts of it to them.

The picker lists each toolkit's bundles with their tool counts, a bundle's
tools when expanded, tools in no bundle, and skills (on unless you switch them
off, as in a toolbase loadout). Bundles this machine cannot serve are shown
disabled with what they need. It has a search box, all/none per toolkit and a
running count. You can start from nothing, everything or one of the project's
loadouts, and save the selection as a loadout in the project
(`<project>/.toolbase/loadouts/<name>.yaml`; replacing one asks first). The
browser sends names only; the hub checks each against the catalog it loaded,
builds the toolset with hylo's own parser and writes it into the config before
any extension hook runs. Without toolbase or a catalog the section is replaced
by a one-line note and sessions start as the preset says.

Everything is reached through the hub's one port: a session's page is at
`/s/<session>/` and a record's at `/r/<id>/`. A live session is the same
detached daemon `hylo web <config> --detach` starts, listening on loopback on
a port of its own; the hub forwards that session's API calls to it. So a
session outlives the hub, `hylo quit <session>` still stops it, and a hub
started later finds it again. Replays are served by the hub itself.

`--doctor` names a command that prints JSON rows
`{"name", "ok", "detail", "required"}` (an array, or one object per line;
`required` defaults to true). The hub runs it and shows the rows as a
checklist on a **setup** tab. It is run in the background when the hub starts,
as are the engines' sign-in states, so the tab has them when it is opened;
"Check again" runs it again the same way, the rows keeping their place while
they are filled in. One run at a time.

A row can be made editable from the page, so a program's path can be set
without a terminal. The row carries
`"edit": {"key": "<name>", "value": "<current value or empty>", "kind": "path"}`
(`key` a lowercase name like `solver_path`; `path` is the only kind, and a row
with another is shown read-only), and the hub is started with
`--doctor-set COMMAND` beside `--doctor`. The row then shows its value in a
field; Enter, or leaving the field, saves what was typed (an emptied field
clears the value) and Escape puts the saved value back. An edit's `"hint"` (up to 120
characters, such as `path/to/solver`) is what the empty field shows. An edit that also names
`"pick": "file"` or `"folder"` gets Choose…, which opens the file dialog of the
machine the hub runs on (an AppKit panel through `osascript` on macOS; `zenity` or `kdialog` on Linux
with a display) and saves the path chosen: offered only where that dialog
would appear in front of you, so not in a container, over SSH or with
`HYLO_FILE_DIALOG=off`. To apply an edit the hub runs `COMMAND <key> <value>`:
the command is split once when the hub starts and the key and the value are
added as two arguments, with no shell, so nothing typed is interpreted. An
empty value means clear. The command prints `{"ok": true}` and exits 0 when it
has applied the edit; `{"ok": false, "error": "<one line>"}` or a non-zero exit
is a refusal, shown on the row. After a success the checks run again. The hub
takes only a key the last result offered, and a value of one line of at most
4096 characters; without `--doctor-set` every row is read-only.

**API keys.** The setup tab has a pane for the provider keys: Anthropic,
OpenAI, Google and Groq (the keys of `hylo.llm`), the `api_key_env` of any
`llms` entry in the presets, and any an extension declares. Each row says
whether the key is set, where it comes from and what uses it, and never shows
a value, in part or in length. A key is looked for in three places, the first
that has it winning: the environment the hub was started in, the `.env` of
the folder it was started in, and hylo's own `~/.config/hylo/.env`. The page
writes only the last, the file `hylo config set` writes, kept readable by its
owner alone; a key that comes from either of the other two is shown as set
and is not changed from the page. Set, Replace and Remove take effect for
sessions started from then on, without restarting the hub; sessions already
running keep what they started with. The field a key is typed into is a
password field that is emptied as it is sent, and no answer from the server
carries a value. When an extension limits the Harness row, only keys an
offered harness can use are listed.

**An account first, a key as the fallback.** This is the same for Claude Code
and Codex. A key can be given for either whether or not it is signed in; the
Anthropic key serves Claude Code and the OpenAI key serves Codex (one row a
provider, which the API keys harness reads too). An engine signed in to an
account always runs on the account, and its key is then withheld from it; only
an engine that is not signed in to an account runs on its key. Each row says
which holds in a few words ("set · in use", "set · not used while signed
in"), with the reason as its tooltip. hylo holds the key in its own `.env` and
never writes it into an engine's sign-in: Codex is given it for one command at
a time, as `CODEX_API_KEY` in that command's environment (the variable `codex
exec` reads), and Claude Code reads `ANTHROPIC_API_KEY`. So that the account
is seen, each program's status is asked without the key in its environment:
with one there, the Claude CLI reports the key, and would run on it, even when
a subscription is signed in.

A session that would run on a key is not started without a yes. The Harness
row says "API key" with the key's name before the button is pressed, and
pressing it opens one dialog naming the engine and the key, saying that a key
is billed per use by the provider and is not covered by a subscription, with
Start and Cancel. The hub enforces it: `POST /hub/api/sessions` for such a
session answers 409 with `needs: "api_key_ok"` and the engines and key names
in `engines`, and starts it only when the request carries `api_key_ok: true`.
This holds when the engine's state cannot be read and a key is set. The
engines counted are the root's and the one of the workers' default model when
that is another; a worker given some other model later is the agent's choice
at run time and is not asked about, though the same rule, account first,
applies to it. An engine with neither an account nor a key is refused with
"Sign in on the setup tab". A key given to Codex's own command outside hylo
(`codex login --with-api-key`) keeps working: Codex then reads "signed in ·
API key", the session is asked about as for any key, hylo's own key is set
aside while it is there, and Sign out removes it.

**Signing in to an engine.** The setup tab also lists the engines that run on
an account their own program signs in to (Claude Code for `engine:
claude_agent`, Codex for `engine: codex`), each as signed in, not signed in or
not installed, with a Sign in or Sign out button. This works where the hub has
no terminal and no browser of its own, such as in a container: the hub runs
the engine's own login command (`claude auth login`, `codex login`), the page
shows the link that command printed and, for a device-code sign-in, the code
to type there, and a code the provider hands back is pasted into the page and
passed to the command. The sign-in pane is for accounts only (Claude: a
subscription or an Anthropic Console account; Codex: a ChatGPT account). The
step under way is one block in the engine's row: the page to open, as a button
with "Copy link" beside it; the code to enter there, set large, with a Copy
that confirms in place (and falls back to the older copy command, then to
selecting the code, where a webview refuses the clipboard); or a field for a
code to bring back; and a spinner with the time left. A sign-in that fails for
a reason the engine is known to give shows that reason and one line of what
to do; any other failure is one plain sentence, and what the program printed
is never passed on. An extension can add a line of its own under a failed
sign-in (manifest `signin_hints: {"<engine>": "<one line>"}`).

Keys are given in the API keys pane, not here. The tab
is shown when there is a doctor command or at least one engine program on
`PATH`; an engine whose program is missing is listed without controls.

What that involves, plainly. The login is stored by the engine's own program
wherever it keeps it (a file under the home directory in a container, the
system keychain on a Mac), with the hub's privileges; the hub never reads or
stores the credential. The command lines are fixed in hylo
(`hylo/web/logins.py`): a request names an engine and a way to sign in by id
and supplies nothing else but the pasted code or key, which is checked (plain
characters, no spaces), written once to the login command's input, and not
logged, returned or kept. The page is told only what the hub extracts from
the command's output: a link, which must be `https`, on that engine's list of
sign-in hosts (`claude.ai`, `platform.claude.com`; `auth.openai.com`) and
free of credentials, and the device code. The output itself is not relayed or
written anywhere. One sign-in at a time per engine; it is stopped, with
everything it started, when it completes, is cancelled, takes more than five
minutes, or the hub closes. Agents on provider API keys (`engine: orchestral`)
are not part of this: they use the keys in hylo's `.env`
(`hylo config set`).

The security rules are the single-session server's, with one token for the
hub: loopback by default, the token in a header on every API call (proxied
ones included), the `Host` check, the same Content-Security-Policy, and
replays that refuse every write. The browser never holds a session daemon's
own token. The page can name a preset or record only by a path inside the
directory you configured; `..`, absolute paths and symlinks out of it are
refused. The doctor command and the extensions are fixed on the command line.
Records are treated as untrusted: archives are unpacked with tarfile's `data`
filter under a size limit, nothing in one is imported or run, and a record's
file view cannot leave the record. The hub's URL is printed and written,
owner-only, to `~/.hylo/hub.url`.

An **extension** (`--ext DIR`) brands and extends the hub without forking
hylo. It is a directory with a `manifest.json` that can set a display name
and theme, serve static files under `/ext/<id>/`, add panels to the home page
and to every session (each an ES module handed a container, the session's
details and a `fetch` that carries the token), and add fields to the
new-session form whose values go to a Python hook that turns the preset into
the config to run. It can also replace the preset cards with `preset_axes`
(a few named choices, such as how the agent works and how it is organized,
each combination mapped to a preset or marked unavailable, so the form shows
one control per choice and no file names) and put a toolkit's bundles under
headings in the picker with `bundle_groups`, and say which engines the Harness
row offers and which it starts on with `harness` (`offer`, and `default`: an
engine, or `"signed-in"` for the first offered one the user is signed in to).
With `report` (`{"url": "https://<host>/<path>/issues/new", "label": "Report a
problem"}`) the hub shows "Report a problem" links: one in the top bar, and
one after the line that says a session could not start, which carries that
error. A link opens, in a new tab, the tracker's own page for a new issue with
a `title` and a `body` filled in: a template for what happened, what was
expected and the steps, the error if any, and a collapsed "Environment" (the
extension's name and its toolkits' versions, hylo's version, the browser, the
hub's platform, the setup check's rows not in place). The hub builds it
(`hylo/web/report.py`, `POST /hub/api/report`) with file paths, addresses,
e-mail addresses, keys, tokens and the user's and machine's names taken out,
never with a session's request, messages or files, and under 6,000
characters. Nothing is sent from the hub: the user reads the issue there and
submits it under their own account. The address must be `https` on a public
host with no credentials, port, query or fragment.
Extensions work inside the page's Content-Security-Policy:
same-origin scripts only. The hook runs with the hub's privileges, which is
why an extension is only ever named on the command line.
[`examples/web-extension`](examples/web-extension) is a working one, with the
manifest and panel API written out.

In tmux mode the session is daemonized: window 0 is your prompt to the
root agent, every spawned agent gets its own live window, and `Ctrl+B M`
opens a meta-view popup (spawn tree + inboxes + cost). Detach with
`Ctrl+B d`, reattach with `hylo run --attach`, stop with `hylo quit`.

## Quickstart — library

The runtime is a plain Python object; engines are pluggable. This example
uses the deterministic `ScriptedEngine` (no API key needed) to show the
mechanics — swap in the `orchestral` or `claude_agent` engine factories
for LLM-backed agents (see `examples/`):

```python
from hylo import AgentSpec, BehaviorRegistry, Runtime, agent_map
from hylo.tools.primitives import send_impl

def squarer(engine, prompt, envelopes):
    for env in envelopes:
        body = env.body
        if isinstance(body, dict) and "item" in body:
            send_impl(token=engine.token, to=body["reply_to"], body=body["item"] ** 2)
    return "ok"

reg = BehaviorRegistry()
reg.register("idle", lambda *a, **kw: "idle")
reg.register("squarer", squarer)

rt = Runtime(engine_factory=reg.factory())
root = rt.root(AgentSpec(role_prompt="idle"))

squares = agent_map(
    rt, root,
    lambda _item: AgentSpec(role_prompt="squarer"),
    [1, 2, 3, 4, 5],
    timeout_s=5.0,
)
assert squares == [1, 4, 9, 16, 25]   # workers spawned, gathered, terminated
rt.shutdown()
```

## Combinators

All of these are ordinary code over the three primitives — and LLM-callable
tools, so agents can invoke them on their own subtrees:

| Combinator          | Shape                                                        |
|---------------------|--------------------------------------------------------------|
| `agent_map`         | Fan out one worker per item in parallel; gather in order     |
| `agent_fold`        | Thread an accumulator sequentially through workers           |
| `agent_filter`      | Classification swarm; keep items that pass                   |
| `agent_fixed_point` | Iterate an agent on its own output until it stabilizes       |
| `agent_race`        | Speculative execution: first reply wins, losers terminated   |
| `agent_ensemble`    | Best-of-N: gather all replies, synthesize via an aggregator  |
| `agent_critic`      | Generator/critic refinement loop with principled termination |
| `agent_supervisor`  | A map whose failed workers are restarted                     |
| `agent_pipeline`    | Stages in sequence, each a different spec                    |
| `agent_verify`      | Independent answers compared by a judge: agree or not        |
| `agent_divide`      | A splitter lists the parts, workers take them, one combines  |

As tools they are `AgentMap`, `AgentFold`, `AgentFilter`, `AgentFixedPoint`, `AgentRace`,
`AgentEnsemble`, `AgentCritic`, `AgentSupervisor`, `AgentPipeline`, `AgentVerify` and `AgentDivide`. Each takes a worker spec with the fields `Spawn`
takes (`role_prompt`, `model`, `engine`, `tools`, `toolkits`, `budget`, ...), so a worker's toolkits are
drawn from the caller's and its model is the caller's choice. `runtime.combinators: false` in a config
(or "Combinators" under Advanced in the web form) serves them to no agent.

For large maps, set `max_concurrency` to limit active workers while preserving
input order. The same option is available on the `AgentMap` tool:

```python
results = agent_map(rt, root, spec_factory, items,
                    max_concurrency=8, timeout_s=120)
```

The default (`None`) preserves unlimited fan-out. The timeout is a single
deadline for the whole map, including startup and gathering. A worker slot
is reused after its reply and turn cleanup; a slow worker does not hold up
slots freed by other workers. Timeout results include partial outputs in
input order, including `None` for items not yet started.

`Send` delivers identical bodies as independent messages by default. For
retry-safe delivery, supply an `idempotency_key`, scoped to the sender and
recipient for that mailbox's lifetime. Retrying the same key and payload
returns the original message ID with `deduplicated: true`; using that key
with a different body, thread, reply target, or kind returns
`idempotency_conflict`. Use a fresh key for a new request.

## Engines

- **`orchestral`** — wraps `orchestral.Agent`; multi-provider out of the
  box (Anthropic, OpenAI, Google, Groq, Ollama).
- **`claude_agent`** (`pip install "hylo[claude_agent]"`) — agents run
  as `claude-agent-sdk` sessions with Claude Code's full tool surface
  (Bash, Edit, Grep, …), per-agent sandbox directories, and permission
  routing.
- **`codex`** — agents run as Codex CLI threads (`codex exec --json`,
  resumed turn to turn) on your ChatGPT subscription, with Codex's own
  sandbox for shell and edits. hylo's tools and granted toolkits
  reach them over a loopback MCP server. Children left on `auto` stay
  on Codex. See `examples/codex_agent.yaml`.
- API models behind a **model access gateway** or any OpenAI-compatible
  endpoint: an `openai_compatible` LLM with `base_url`, optionally
  `discover: true` to list every model the endpoint serves. See
  `examples/gateway_agent.yaml`.

Agents see every model they may spawn on through `ModelCatalog` (API,
gateway, Claude and Codex subscription models, with notes), and pick
one with `Spawn(model="<id>")`; the id picks the engine. A `models:`
section sets the policy (`allow` globs, `default`, `notes`).

- **`ScriptedEngine`** — deterministic behaviors for tests and offline
  development.

## Run records and export

Every session writes a manifest (frozen config, software and toolkit
versions) and journals which engine and model each agent actually ran
on. `hylo export <session> --archive` packs a session into a portable,
read-only record: per-agent rows (`agents.jsonl`), totals, the raw
journal and event logs, and the agents' working files, with paths
scrubbed. `hylo web --replay run.tar.gz` opens it in the browser with
the full scrubber, graph, timeline and files; the **run** panel shows the
totals, versions and config, and exports from the UI.

## Toolkits (toolbase)

With [toolbase](https://github.com/alexr314/toolbase) installed, agents
curate domain toolkits for the agents they spawn. Toolkits are
capabilities too: a child's toolkits must be covered by its parent's,
the same way addresses and budgets work.

```yaml
toolbase:
  authority: [heptapod]   # what the root may grant; default: your active toolbase loadout
root:
  role_prompt: ...
  toolkits: [heptapod/units]   # the root's own tools (optional)
```

- `ToolCatalog()` lists what the caller holds, so it can grant from it.
- `Spawn(..., toolkits=["heptapod/llp", "calculator__add"])` serves the
  child that slice. The grammar is `tb activate`'s: `toolkit`,
  `toolkit/bundle`, or `toolkit__tool`. `Call` and the combinator
  `spec`s take the same field.
- `GrantToolkits(child, toolkits)` widens a live descendant's toolset.
  The child picks it up at its next turn, and its conversation is kept.
- `RequestToolkits(toolkits, reason)` lets a child ask its parent for
  tools. The parent grants them, escalates to its own parent, or
  declines.
- `ReloadToolkits(agent)` restarts an agent's toolkit servers on the
  current code of a linked checkout (`tb install -e`), for a session that
  works on a toolkit and is served its own working copy. It reloads the
  caller, or a descendant; the reload takes effect from that agent's next
  turn, conversation intact, and tool lists, descriptions and skills are
  re-read. It is refused (`not_reloadable`) when none of the agent's
  toolkits is a linked checkout, so a session that pins releases keeps
  the tools it started with.

Each agent's toolkits are served in-process from toolbase's cache.
Nothing is written to your loadouts. File-aware tools are scoped to
the agent's sandbox. The servers start on the agent's first turn and
stop when it terminates. Version pins and `serve.yaml` blocklists come
from the project's active loadout. See
[`examples/toolbase_agent.yaml`](examples/toolbase_agent.yaml).

**Provenance trace.** `toolbase.trace: true` (or `TOOLBASE_TRACE=1`)
records every toolkit call (agent, tool, toolkit version, arguments,
outcome, files) in `<project>/.toolbase/traces/<session>/`, using
toolbase's trace (a toolbase with `toolbase.trace`). hylo registers each
agent at spawn with its parent, engine and model (`agents.jsonl`), ends it
when it terminates, and logs spawns with their briefs, sends and
terminations (`messages.jsonl`). `.hylo/run.json` then also carries
`trace` (the directory) and `toolkits` (each served toolkit and its
version). `toolbase.trace_dir` or `TOOLBASE_TRACE_DIR` moves it;
`TOOLBASE_TRACE=0` turns it off. Off by default.

## Persistence & replay

Every spawn, send, and terminate is journaled to an append-only JSONL log
per session. `Runtime.replay(session_dir)` reconstructs the spawn tree and
all inbox contents for post-hoc inspection — every interaction in a
session is auditable.

## Limitations (v0.1)

Honest boundaries, documented rather than discovered:

- Single-process runtime; one OS thread per live agent.
- Termination does not interrupt an in-flight LLM call; it takes effect
  after the current step.
- Per-inbox FIFO ordering only — no global message order.
- Cost is tracked but not yet enforced as a ceiling.
- `agent_fixed_point` uses strict output equality, which stochastic LLMs
  rarely satisfy — prefer `agent_critic` for refinement loops.

## Development

```bash
git clone <repo-url> && cd hylo
pip install -e ".[test,ui]"
pytest -q
```

## License

[AGPL-3.0-only](LICENSE). You can use, modify, and redistribute hylo
freely — but any distributed or network-served derivative must publish its
source under the same terms. For commercial licensing outside the AGPL,
contact the author.
