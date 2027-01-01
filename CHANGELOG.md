# Changelog

All notable changes to hylo (named conjure before 0.3.0) are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions
follow [Semantic Versioning](https://semver.org/) (pre-1.0: a minor
version may change behavior). Each GitHub release carries its section of
this file as its notes.

## [Unreleased]

## [0.4.27] — 2026-12-31

### Added

- Optional public worker responsibilities in the live and replayed agent tree, agent
  details and run records. Workers without a description retain the compact layout.

## [0.4.26] — 2026-12-31

### Added
- Context compactions are recorded. When Claude Code or Codex replaces an agent's earlier context with a
  summary, the agent's log gets a `compaction` event: the context's size before and after, whether it was
  automatic, how long it took, and the summary the agent continues from. Codex keeps its summary encrypted,
  so its event says the summary is withheld and counts the messages carried over.
- The session view marks the place in the agent's conversation ("context compacted · 249k → 22k tokens"),
  which opens to the summary. The agent tree shows how many times each agent was compacted.
- The run record and an export count compactions for each agent and for the session (`compactions`, and
  `compaction_log` with the time and sizes of each), and an export's README says how many there were.
- Engine settings. A config takes a `claude:` block with `effort` (low, medium, high, xhigh, max) and
  `auto_compact_window` (the context size, in tokens, Claude Code compacts within), and `codex:` takes
  `auto_compact_token_limit` (the size at which Codex compacts) and `service_tier`. The start form's Advanced
  section shows the settings of the engine selected: for Claude Code the effort and the compaction window, for
  Codex the effort, web search, compaction limit and service tier. The run record lists what was set.

## [0.4.25] — 2026-12-31

### Fixed
- The test of the bridge's tool list names `AgentPipeline`, `AgentVerify` and `AgentDivide`. It failed the
  0.4.24 release workflow, so 0.4.24 has a tag and no release; this release carries the same code.

### Changed
- The README no longer has the section on upgrading from the earlier name.

## [0.4.24] — 2026-12-30

### Added

- `runtime.combinators` (on by default; "Combinators" under Advanced in the new-session form). Off, no
  agent on any engine is served or told of the combinator tools, and a call to one is refused with
  `combinators_off`. `Call` is a primitive and stays.
- A combinator's worker spec takes what `Spawn` takes: `model`, `engine`, `budget`, `sandbox_dir` and
  `permissions`, besides `tools` and `toolkits`. Before, a combinator's workers could not be given a model.
- `AgentCritic` returns every critic's notes as `critiques`, and the critic receives the task with the
  output (`task` beside `item`), so it can judge one against the other. `keep_generator` keeps one
  generator across rounds, so long work keeps its context; the critic is new each round.
- Three combinators, as functions and as tools. `AgentPipeline` runs stages in sequence, each a different
  spec. `AgentVerify` has two or more workers answer one task apart from each other and a judge say whether
  they agree, returning the verdict with every answer. `AgentDivide` has a splitter list the parts of a
  task, one worker take each, and a combiner make one result.

### Fixed

- A combinator whose spawn the runtime refuses for depth, sandbox or a terminated caller returns
  `depth_exceeded`, `invalid_sandbox` or `terminated`, where it raised; a bad argument is `invalid_argument`.
- `AgentCritic` and `AgentFixedPoint` end the worker they were waiting on when the wait times out. It was
  left running.
- An agent's prompt describes the combinators only when it is served them. An orchestral agent whose tool
  groups left them out was told of tools it did not have.
- A combinator's worker is told that its caller waits and can grant it nothing meanwhile, so it reports a
  missing tool in its reply and does not wait on `RequestToolkits`.

## [0.4.23] — 2026-12-29

### Added

- Sessions an agent started are in the tree of the session it belongs to. An extension names
  the folder of the root agent's workspace where they are kept (`"nested"` in its manifest); the
  sessions found there are read as replays, their agents are listed under the root, each
  session named for where it is kept, and an agent of one opens in the chat view like any
  other, read-only. A session still running is read as far as it is written. The graph, the
  timeline, the trace and the cost are of the outer session alone.

## [0.4.22] — 2026-12-29

### Added

- An extension's session panel can show toolbench's dashboard: `api.bench(dir)` draws it in the
  panel over the runs in `dir`, a folder of the root agent's workspace, in the page's colours
  and theme. toolbench is optional, as tooltrace is: where it is installed beside hylo, a
  session's `/api/meta` names the dashboard's files under `bench`, they are served at
  `/static/bench/`, and `/api/bench/<route>?dir=` answers the dashboard behind the token; where
  it is not, `api.bench` resolves to null. `pip install 'hylo[bench]'` installs it. Nothing of
  the dashboard is kept in hylo. A session
  started on an earlier hylo has the routes once it is started again.

## [0.4.21] — 2026-12-29

### Fixed

- **A grant of tools the session cannot serve says so.** `GrantToolkits` answered "nothing new: already held" for a bundle whose program is not set up, which read as "already callable". The reply now carries `not_served`, naming each such bundle and the settings it lacks, and its note opens with it.
- **A tool search is recorded with what it found.** On Claude Code, the result of `ToolSearch` is a list of tool references, which the record kept as an empty text. Each is now a line `tool_reference: <name>`.

## [0.4.20] — 2026-12-28

### Added

- **Signing in to GitHub from the setup page.** Under the engines, the sign-in pane lists code-hosting accounts: GitHub, through the `gh` program's own device sign-in where `gh` is installed. The page shows the one-time code and the link, as for an engine. No session runs on such an account and the hub neither reads nor stores its token: `gh` keeps it, and what on the machine uses `gh`'s login (a push the user asks for, an extension's command) is signed by it. A token in the environment (`GH_TOKEN`, `GITHUB_TOKEN`) is not taken for the account.
- Web hub extensions: a form field may name its place and the axis choices it is offered for.
  `"where": "advanced"` puts it in the Advanced section under its `heading`, and `"when"` (axis
  id to an option id or a list of them) offers it only for those choices. A field not offered
  is not sent and takes its default.

- Web hub extensions: an axis of `preset_axes` may carry `when` (earlier axis id to option ids),
  which makes it a row of the form, and part of a combination, only under those choices; and an
  axis may give a `value` in place of `options`, a row that states something and offers no
  choice. `presets` then names every combination of the options that apply. Up to six axes.
- Web hub extensions: an axis option may name a text `field` of the extension, whose input is
  shown in the option's row while it is chosen. The form sends the axis choices with a start
  (`choices`), checked against the preset they lead to, and a hook reads them as
  `context["choices"]`.

### Changed
- Web hub, new-session form: the preset axes are settled in order. Choosing an option moves a
  later axis off a combination that has no preset, and an option the earlier choices rule out
  is shown disabled with the reason as its title, so the form no longer inserts a line to say
  a combination cannot be had. That line remains only where no option of an axis can be had.
- Web hub, new-session form: an extension's text, number and long select fields are rows of the
  same grid as the model, with the help beside them, in place of inputs across the whole form.

### Fixed

- **A tool's reported failure is an error in the reply.** A toolbase tool served to a Claude Code or Codex agent returned its failure (Orchestral's `ToolError`) as an ordinary result: the engine saw a successful call whose text read like an error. The in-process server and the HTTP server now mark that reply as an error.

## [0.4.19] — 2026-12-28

### Fixed
- Claude Code engine: an agent spawned with a `sandbox_dir` of its own, below the root's, ran
  without the session's `.claude/settings.json` (Claude Code reads project settings from the
  directory a session starts in and none above), so the rules its operator set there, such as
  what its shell may read, did not apply to it. The root sandbox's settings file is now handed
  to such an agent's session directly.
- Claude Code engine: an agent granted no skills loaded the user's own `~/.claude` settings and
  memory. Every agent now loads the session's project settings only, as agents with skills
  already did.

## [0.4.18] — 2026-12-24

### Fixed
- A call made after `ReloadToolkits`, in the turn that asked for it, no longer runs the code from
  before the edit. The servers restart only when the next turn starts, and until then a call
  reached the old ones with nothing in its reply to show it. Such a call to a tool of a linked
  checkout is now refused with `reload_pending` and runs nothing; tools of an installed release
  are unaffected. The tool's reply and description say so.
- Several reloads asked for during one turn start the next turn with one reload notice, the last,
  where each one was pushed, an already read one included.
- `GrantToolkits` to an agent that is mid-turn tells the granter to grant before sending the work
  next time, since a message starts a turn with the tools held when it arrives.

## [0.4.17] — 2026-12-23

### Added
- `ReloadToolkits(agent)`: restart an agent's toolkit servers on the current code of a linked
  checkout (a toolkit installed with `tb install -e`). An agent that edits a toolkit it is served
  can try the edit itself, where before only an agent spawned after the edit ran it. It reloads the
  caller, or one of its descendants. As with a grant, a running turn keeps its tools: the servers
  restart when the agent's next turn starts, which a `toolkit_reload` notice from `@system` starts,
  and the conversation carries over. The catalog is re-read, so tool lists, descriptions and skills
  are the current ones. It is refused with `not_reloadable` when none of the agent's toolkits is a
  linked checkout, so a session that pins released versions cannot have its tools change under it.

### Fixed
- The toolkit catalog reads the installs the session's loadout pins. A loadout's `versions:` chose
  what an agent's servers ran only when the process was started in the loadout's own project, and
  never what the catalog described: `ToolCatalog`, the skills and the bundle lists came from
  whatever toolbase resolved for the current directory, usually the highest installed version. The
  hub now hands the loadout's pins to toolbase's discovery on every catalog load, a refresh
  included, so the catalog and the servers name the same install. This is what lets a session be
  served a linked checkout of a toolkit (`editable`, or `editable-<label>`) while other directories
  keep a released version. It needs toolbase 0.21 or later; with an older one the catalog is read
  as before.

## [0.4.16] — 2026-12-22

### Added
- `runtime.script_tool_calls` (off by default; "Programmatic tool calling" under Advanced in the new-session
  form). With it on, a script an agent runs in its shell can call the agent's toolkit tools itself
  (`tb call`, or `from toolbase_client import call`; toolbase 0.20 or later), so a scan over many
  points is one command and one summary for the model. The script reaches the runtime's own endpoint
  with a token of its own: it sees the agent's toolkit tools only (never Spawn or the grant tools),
  each call runs the same mounted tool the agent's would, and the trace records it as the agent's
  with `origin` saying it came from a script. `runtime.max_script_calls` (500) caps one agent's
  script calls over the session and `runtime.script_calls_at_once` (4) how many run at a time.
  While it is on, an agent's instructions say how a script calls a tool, and the skills a preset
  names in `toolbase.script_call_skills` are served (they are held back otherwise).
  A script's call that fails, or never reaches the toolkit, is answered with MCP's `isError`, so
  the script, `tb call`'s exit status and the trace's `ok` agree. The count of calls is kept with the
  session and carries over a resume. Each call a script makes is shown in the agent's chat as a
  tool call and its result, grouped under the command that ran the script and marked with a hollow
  diamond, so the conversation stays a full account of what was run; the group's line gives the
  number of calls and the tools called. The model is sent none of that. With a toolbase that has no client the setting does nothing
  and says so.

### Changed
- In the new-session form, "Tools that ask first" and "Programmatic tool calling" under Advanced
  are two-way switches that show the selected preset's value. They had a third "Preset" choice.

### Fixed
- The runtime's loopback MCP endpoint is closed when the runtime shuts down; its listener thread
  used to outlive it.

## [0.4.15] — 2026-12-16

### Added
- Setup shows the installed version of each engine's command-line program beside its name.

### Fixed
- After Codex was upgraded, its model list stayed the one the older version had cached, so models
  the service offers only to newer versions were missing from the model menu until Codex next ran.
  A cached list written by another version than the one installed is now replaced by what the
  installed program lists.

## [0.4.14] — 2026-12-14

### Added
- An export carries the trace toolbase captured for the session, in `capture/`, so a record's trace
  can be built again from the record alone with every call in it.
- `hylo export --sandbox <dir> --trace-dir <dir>` (and `export_session(sandbox=, trace_dir=)`) exports
  a session that was moved since it ran, an archived run say: where its files are now, and where
  its captured trace is. The record is the same as one exported in place.

### Changed
- An export also scrubs the home path written with dashes for slashes (`-Users-ada-…`, as in the
  name of a temporary folder), to `-HOME`.

### Fixed
- A session's trace, in the trace view and in an export, now includes the calls a tool made inside
  a background job. Those are only in the trace toolbase captured for the session, which hylo did
  not hand to tooltrace; it is now found where the run or the session's manifest puts it. A record
  from elsewhere is still built from its own logs alone.

## [0.4.13] — 2026-12-13

### Added
- A stopped session stays open. It could only be replayed, so a session that ended early (its process killed, the machine restarted, an engine that failed) could not be taken further. On a hub, a stopped session's page keeps its message box: writing to an agent continues the session and delivers the message. The `continue` button in the top bar, and Continue in the session's menu in the list, do it without a message; without a hub, `hylo web <config> --resume <session>`. The session comes back under the same id and folder, and its journal and logs are added to. The replay player is still there.
  - Its agents come back with their addresses, mailboxes, granted toolkits, the addresses they were introduced to and the tools allowed them for the session. Agents that had been terminated stay terminated, except the root: a session whose root had ended comes back with its root alive (journaled as `revive`).
  - Codex and Claude Code agents pick their conversations up: each agent's thread is recorded in the journal (`agent_meta.resume`) and handed back to its engine. For a Codex session recorded before this release, the thread is the latest one in the agent's `CODEX_HOME`. An agent on another engine, or one whose conversation is no longer on disk, starts a new conversation.
  - An agent whose turn was cut off by the stop gets a `@system` message saying so and starts again, with the messages that arrived while that turn was running. An agent that was idle stays idle until it is written to. A tool call that was running is not rerun.
  - Each agent's next prompt opens with one line saying the session was stopped and continued, and whether its conversation was kept.
  - The hub continues a session with the config its manifest recorded; no extension hook runs. A session that opened with a request does not make it again.
- The journal records `Introduce` (`introduce`) and a tool allowed for the session (`allow`), so a replay shows the first and a continued session keeps both.
- `Runtime.resume()`, `Runtime.introduce()`, `start_session(cfg, name, resume=True)` and `build_runtime(..., resume=True)` for a harness that embeds hylo. An engine takes part by defining `resume_state()` and `restore(state, meta)`.

### Changed
- Hub: a stopped session is listed as stopped, not finished, and stopping one says it can be gone on with.

## [0.4.12] — 2026-12-07

### Changed
- Top bar: a theme can set `--tab-box-dy` to move a tab's pill up or down around its word, for a face whose tall letters would otherwise sit off the pill's middle. The word itself stays on the bar's line with the names beside it. Unset, nothing changes.

### Fixed
- Top bar: the live/replay badge has equal space above and below its text. With more above, "replay" sat toward the bottom of its outline.

## [0.4.11] — 2026-12-07

### Fixed
- Session page: a document opened beside the chat keeps its 12px from the chat at every width. Where the panel was as wide as the page allows (dragged wide, or a narrow window), the two met and their edges overlapped: the panel's width and the chat's were worked out against two different widths.
- Session page: the text of the top bar's small outlined controls (the `run` button, the live/replay badge) stays in the middle of its outline when the page is zoomed. It was placed by a one-pixel nudge, which is not one pixel at 110% or 125%, and rode high.
- A session ends when its root agent is terminated, by you or by itself: its server stops a few seconds later and the hub lists it as finished, to replay. It was left running, and listed as running, with nothing that could happen in it.

## [0.4.10] — 2026-12-07

### Fixed
- Session page: a chat pane's top edge is level with the agents pane and with a document opened beside it. It sat 6px lower.
- Session page: the files view's panes are level with the side panel's; they sat 8px lower.
- Session page: math in a short field of a message between agents is typeset. A value under 100 characters was shown as code, so `$\Gamma = 5\times10^{-8}$ GeV` stayed raw; longer text and plain-text messages were already typeset.
- Session page: the arrows that open folders in the file tree are a little larger.

### Added
- Session page: the side panel folds away, from the arrow at the head of its agents pane, and comes back from a small tab at the page's left edge. It stays as you left it.
- Hub: the list of sessions folds with the same control: the same arrow at the head of the pane, and the same tab once it is folded. Its arrow was drawn a different way and sat off-centre in its box.
- Session page: the side panel's lower pane shows the activity feed or the files of the selected agent's workspace: its title is the two names, and a click on the other one switches. A folder opens in place; a file opens in the document panel beside the chat. The listing is asked for again every few seconds while a run is live.
- Session page: the document panel's left edge drags to resize it, and it keeps the width. The chat always keeps room of its own.

### Changed
- Hub: the records tab is shown only when the records directory holds an export to replay. A project with none had a tab that led to an empty page.
- Session page: what an agent says stands apart from what it runs. Its text has more room above and below it.
- Session page: a tool is shown by its own name. `mcp__toolbase__heptapod__MadGraph` reads `MadGraph`, with its toolkit (`heptapod`) small and dim after it; the full name is the name's tooltip. The engine's own tools and hylo's carry no such tag, so a toolkit's tool can be told from a shell command at a glance. Records and the trace keep the full names.
- Session page: six or more tool calls in a row, with no text between them, fold to one line once the agent has moved on: how many calls, which tools with their counts, and how many failed. It opens to the calls as they were. A shorter run, and the run the agent is working on, stay as they are.
- Session page: when the tools an agent can call change, one line says what was added or taken away (`⚒ toolkits · +9 tools …`), and opens to everything it holds, tools under their toolkits. Each change used to list the whole set again, skills included, most of it unchanged from the time before.

## [0.4.9] — 2026-12-07

### Changed
- Hub: the Claude model menu lists every model the account offers. After the aliases come the models it lists by their own names (earlier versions), which were left out. Until the account's own list is known the menu says "Loading models…", as Codex's does; it used to open on a fixed list of aliases and change a few seconds later. That fallback list now includes `fable`.

### Added
- Hub: a setup row may carry `url`, an https address its name then links to (a program's home page). Anything that is not a plain https address is dropped.

## [0.4.8] — 2026-12-06

### Added
- An agent that holds tools it is not served is told so in its system prompt: a section lists each bundle it holds in full, by the one-line `description` the toolkit gives the bundle in `toolkit.yaml` (toolbase 0.18.1 accepts the key) or, without one, by its tools. A root that starts with few tools had no sign the rest existed until it called `ToolCatalog`. The list is made when the agent starts, from what it holds in that session.

## [0.4.7] — 2026-12-04

### Changed
- Hub: a new session's settings sit at the foot of the form, directly above the request, where they were at its top with the space below them empty. Settings taller than the form (Advanced or the tool picker open) start at the top and scroll, as before.
- Hub: the form's section heading ("Configuration") is a small uppercase label with a rule to the edge, apart from the rows' own labels.

## [0.4.6] — 2026-12-03

### Added
- Setup tab: Choose… on a row that holds a path. A row's `edit` may name `"pick": "file"` or `"folder"`; the hub then opens the file dialog of the machine it runs on (an AppKit panel on macOS, in front of the window that asked; `zenity` or `kdialog` on Linux with a display) and the page saves the path chosen. `POST /hub/api/doctor/choose {key}` answers `{path}` (null when the dialog was closed) and saves nothing; `GET /hub/api/doctor` carries `choose`. Not offered in a container, over SSH, without a display, or with `HYLO_FILE_DIALOG=off`.
- Setup tab: a row's `edit` may carry `"hint"`, shown in the empty field in place of the kind.

### Changed
- Top bar: "Report a problem" is in the text's colour and stands clear of the version; while a session is working the dot sends out a ring, where it faded in and out, and takes a theme's `--ok` colour where it took the accent.
- Setup tab: an editable row has no Save or Clear. Enter, or leaving the field, saves what was typed, and an emptied field clears the value. The text after the field wraps where it was cut off at the pane's edge.

## [0.4.5] — 2026-12-03

### Added
- "Report a problem", when an extension names where problems are reported (manifest `report: {"url", "label"}`, an `https` page on a public host that takes `title` and `body`). The hub's top bar has the link, and the line saying a session could not start has one that carries the error. `POST /hub/api/report {where, error, client}` answers with the address of a new issue: a template (what happened, what was expected, the steps), the error, and a collapsed environment (the extension's toolkits' versions, hylo's version, the browser, the hub's platform, the setup check's rows not in place), with paths, addresses, e-mail addresses, keys, tokens and the user's and machine's names taken out (`hylo.web.report.scrub`), and under 6,000 characters, the environment shortened first. Nothing is posted: the page opens the address in a new tab. `info` says only that an extension has one, and its label.

### Changed
- Session form behind axes: the "Details" disclosure under the axes is gone. What it listed (the deepest level, the starting loadout and toolkits) is shown and set by the rows below it. Preset cards keep theirs.
- Keys and accounts work the same for Claude Code and Codex: a key can be given for either whether or not it is signed in, an engine signed in to an account always runs on the account, and the key is the fallback. hylo holds the OpenAI key in its own `.env` (one `OPENAI_API_KEY` row, serving Codex and the API keys harness) and gives it to Codex for one command at a time as `CODEX_API_KEY`, only when Codex has no sign-in of its own; it is never written into Codex's sign-in. The row an engine kept for itself (`@codex` in `POST /hub/api/keys/set|unset`) and the hub's use of `codex login --with-api-key` are gone; a key stored that way before keeps working, reads "signed in · API key", and is removed by Sign out. Each key's row says what is in use ("set · in use", "set · not used while signed in"); rows carry `engine`, `shared`, `use`, `why` and `checking`.
- A session that would run on an API key is started only once that is accepted: the hub's form asks in one dialog naming the engine and the key, and `POST /hub/api/sessions` answers 409 with `needs: "api_key_ok"` until the request carries `api_key_ok: true`. The Harness row says "API key" with the key's name beforehand; `GET /hub/api/models` rows carry `access` (`account`, `key`, `none`, `unknown`), `key` and `loading`.

### Fixed
- Claude Code ran on `ANTHROPIC_API_KEY` when a subscription was signed in as well: with the key in its environment the CLI's status reports the key, so the subscription was not seen and the key was not set aside. The status is now asked without the key (in the engine, for session titles and on the setup tab), and a Console account sets the key aside too.
- Codex's models did not appear on the form after signing in. Its CLI was first asked while signed out, its refusal was held for a minute, an empty list was kept for the form, and a list it gave without writing its cache was dropped. The list is now kept, a sign-in or sign-out asks again at once, the form says "Loading models…" in the menu's place and asks until it has it, and it picks up the new sign-in state when returned to.
- Submit and Cancel in the sign-in step had their words at the left of the box, not the middle.

## [0.4.4] — 2026-12-03

### Added
- Session titles, apart from ids. A title is kept in `title.json` in the session's folder (`hylo.titles`), shown as the main line of its entry in the hub's column with the id beneath, and in the session page's header. A session takes it from its first request: the opening words at once, then three to six words from the engine's smallest model, asked for outside the session by one run of the engine's own program with no tools (30 s limit; nothing of it in the journal, cost or trace). A title the user types is never replaced: "Edit title" in the entry's menu, or the title in the header, at any time. `POST /hub/api/sessions/title {name, title}` and, on a running session's own server, `POST /api/title {title}`; `title` and `title_source` are in the hub's session rows and in a session's `meta` and `snapshot`. `HYLO_SESSION_TITLES=model|first-request|off`, and a manifest's `session_titles`. An export carries `title.json` (one more file in the record).

### Changed
- API keys pane: an engine's own key is shown by its usual name (`OPENAI_API_KEY` for Codex) where it read "kept by Codex"; that the engine stores it is a tooltip.
- Codex is not asked for a title when it is not signed in (it would try for a quarter of a minute first).
- The session entry's "Rename" reads "Rename id…", beside "Edit title".

## [0.4.3] — 2026-12-02

### Added
- The sign-in step on the hub's setup page is one block in the engine's row: "Open sign-in page" with "Copy link", the code to enter set large with a Copy that says "Copied" in the button's own width (the clipboard API, then `execCommand("copy")`, then selecting the code and saying what to press), or a field for a code to bring back, a spinner with the minutes left, and Cancel. An attempt's row carries `expires_in` and `hints`.
- A sign-in that fails for a reason an engine is known to give (`Adapter.failures`; Codex's device-code sign-in not being enabled for a workspace) shows that reason and one line of what to do. An extension's `signin_hints: {engine: line}` adds a line under a failed sign-in to that engine.
- A spinner in the hub composer's foot while a session starts.
- The hub does not start a session on an engine that is installed but not signed in: it says so and names the setup tab. Claude Code with `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` set is let through, as is an engine whose state cannot be read.

### Changed
- The sign-in pane offers account sign-ins only, and no menu when an engine has one. Codex's "API key" method is gone from it (asked for by name it is refused); the key Codex keeps is set and removed in the API keys pane, in a row of its own (`@codex` in `POST /hub/api/keys/set|unset`), and is refused while Codex is signed in to an account. Claude's Console sign-in is labelled "Anthropic Console account".
- The setup tab's buttons, menus and fields are one height and type size, with one least width for buttons. The API keys pane keeps only each key's name, variable, state and controls: what uses a key is a tooltip on its name, and where keys are saved is said when one is stored.

### Fixed
- Codex on a new installation: its models are known. Codex writes its model list the first time it runs, so before that every Codex model was "unknown" and no Codex session could start. The list is now asked of the CLI (`codex debug models`) when a session is built, and in the background for the hub's model menu; no page waits on it.
- Session form: an extension's field sits at the same distance below the model row as every other row.

## [0.4.2] — 2026-12-02

### Added
- A setup (doctor) row can be edited from the hub's setup page. A row that carries `"edit": {"key", "value", "kind": "path"}` shows its value in a field with Save and Clear when the hub was started with `--doctor-set COMMAND`; the hub applies an edit by running `COMMAND <key> <value>` (an argument vector, no shell, no stdin, a 30 s limit), reads `{"ok": true}` or `{"ok": false, "error"}` from it, and runs the checks again after a success. `POST /hub/api/doctor/set {key, value}` takes only a key the last result offered and a one-line value of at most 4096 characters; a refusal is shown on the row. `GET /hub/api/doctor` says `editable`, and passes a row's `edit` on only when the hub can apply one.

## [0.4.1] — 2026-12-01

### Added
- A setup (doctor) row may carry `group`; the hub's setup page shows each group under its heading with how many of its rows are in place. Rows without a group are shown as before. A missing optional row is drawn quietly, and only required rows are labelled.

### Fixed
- Trace: a Codex agent's commands are counted across all its turns. The count restarted on each turn, so two commands with the same Codex item id from the same agent within one second got the same id and were one entry in the trace.

## [0.4.0] — 2026-12-01

### Added
- A Claude Code agent's reply is shown as it is written: the adapter asks the CLI for partial messages (`include_partial_messages`) and emits the text deltas as `chunk` events, gathered to about ten a second, then takes from the complete message only what the deltas did not carry, so nothing is repeated and the turn's text, the log, a replay and an export are as before. Tool calls, thinking and usage accounting are unchanged. `runtime.stream_replies` (default true) turns it off. The web page asks for an agent's log every 120 ms while one of its turns is under way (400 ms otherwise), redraws the growing reply no more often than its last rendering could afford, and holds back a display formula until it has closed. The Codex adapter shows a reply as it grows if the CLI reports it that way (`item.updated`); `codex exec --json` does not today.
- `HYLO_TIMING=1`: one line per phase of a session's start and first turn (hylo imported, config loaded, runtime built, web server up, CLI connected, message arrived, first event of the reply; in a hub, config built and session process up), with the time since the start and since the previous line.
- An "API keys" pane on the hub's setup tab: one row per provider key hylo knows (Anthropic, OpenAI, Google, Groq), per `api_key_env` the presets' `llms` entries name, and per key an extension declares (manifest `api_keys: {extra: [{env, label, purpose}], offer}`). A row says set or not set, where the key comes from (the hub's environment, the project's `.env`, hylo's own `.env`) and what uses it, and never a value. `POST /hub/api/keys/set {env, value}` and `/hub/api/keys/unset {env}` write only hylo's own `~/.config/hylo/.env`, for the listed variables only, one line of at most 4096 characters; a key from the environment or the project's `.env` is refused (409). A change is in force for sessions started afterwards, with no restart. `GET /hub/api/keys` lists the rows. With a harness policy, only keys an offered engine can use are listed.
- Renaming and deleting past sessions and records from the hub. Each row of the two lists ends in a menu with Rename and Delete; a running session is stopped first. Rename is inline and validated (`POST /hub/api/sessions/rename {name, to}`, `POST /hub/api/records/rename {id, to}`); the session's folder is renamed, so its page, replay, export and trace follow, and the manifest keeps `previous_names`. Delete is confirmed in a dialog that says what goes and what is left (`GET /hub/api/sessions/removal?name=`) and moves the session and its agents' folders in the store to `<store>/trash`, a record to `<records>/.trash` (`POST /hub/api/sessions/delete`, `/hub/api/records/delete`); `GET /hub/api/trash`, `POST /hub/api/trash/restore` and `/hub/api/trash/purge` list, put back and delete for good. Working files outside the store are never touched, nor anything that is a symbolic link. `hylo sessions ls | mv | rm | trash | restore | empty-trash` does the same from a terminal (`hylo.housekeeping`).
- A trace view on a session page, live or replayed, and on a record, when tooltrace (a separate, optional package) is installed where hylo runs: every tool call, command, message and file, drawn by tooltrace's viewer with hylo's tokens (so it follows the theme and a skin), its four views as a row under hylo's bar. The viewer's stylesheet and script are served from the installed package at `/static/trace/` (only the files it lists, only as a stylesheet and a script); `GET /api/trace?files=0|1&rev=` gives the data, built in memory from the journal and the agents' logs, kept per session and rebuilt when they change (a running session's at most every 2 s without the file list, every 10 s with it). An opened tool call in the chat shows its id and "open in trace"; `#trace/<agent>/<entry>` opens an entry. `hylo export` writes the trace into the record as `trace.json` (`export_session(..., trace=True)`; `export.contents.trace` in the manifest says whether it did), built where the files are and scrubbed like the rest, and a replay of the record shows it; a record without one has its trace built from the record alone: the sandbox handed to the builder is the one hylo resolved, so a journal that names a folder on this machine gets no file list of it. Without tooltrace the tab is absent, `meta.trace` is null and nothing else changes. `5` opens the view.
- Top-bar tokens for skins: `--fs-tab` (the tabs' text size apart from the name's), `--bar-name-dy`, `--bar-tab-dy`, `--bar-text-dy` and `--bar-small-dy` (text moved up or down inside its own box), `--mark-w` and `--mark-h`, `--switch-size`, `--switch-line` and `--switch-color`. An extension's `theme.mark` names an image shown before the name in place of the dot, as a mask in the name's colour or as drawn.
- `hylo web --hub`: a home page for every session, on one port. It lists the sessions in its store, running and finished (start time, agent count, cost, starting toolkits), opens a running session, replays a finished one or a record from `--records DIR` (export folders and `.tar.gz`), starts a new session from a preset in `--presets DIR` with an optional first task, and stops a running one. It lists, forwards to and stops only sessions journaled in its own store. A preset is a config file; its title and one-line description come from `# title:` and `# description:` comment lines at its top (else the file name, tidied), and the form shows presets as compact cards with the details behind a disclosure.
- PDFs are drawn by the page, so they show in any webview, including ones with no PDF viewer of their own (WebKitGTK). PDF.js 4.10.38 (legacy build) is vendored under `web/static/vendor/pdfjs` (4.7 MB, loaded when a PDF is first opened) and `static/pdfview.js` wraps its page viewer: continuous scroll with pages rendered only near the viewport at the device pixel ratio, page n of N with jump, zoom and fit-width, find, a text layer for select and copy, PageUp/PageDown/Home/End and +/-, and a reload that keeps the reading position. A damaged or password-protected PDF gets a plain message with download still offered; closing a document destroys it and its worker. The document panel and the files view share it. The Content-Security-Policy is unchanged (scripts and the worker from the server itself, no eval, local fonts and character maps); `.mjs` is served as a script.
- An extension's `harness` block (`offer`, `default`) says which engines the hub form's Harness row shows, in what order, and which it starts on; `"signed-in"` picks the first offered engine the user is signed in to. The hub applies the same default to a request that names no engine. An id that cannot run on the machine is left out with a note in the log.
- `POST /api/attach/discard` removes uploads whose message was not sent, and a send that fails removes the files it had uploaded.
- Font and size tokens for skins, all resolving to today's face and sizes by default: `--ui` (the chrome), `--chat` (the conversation and the agents) and `--mono` (code and data wherever they appear) for the face; `--fs-ui` for the chrome's size, with its smaller steps and spacing as multiples of it; and `--font-bar` / `--fs-bar` for the top bar's brand name and tabs alone, the bar's height and the tabs' padding following the size. An extension's `theme.css` may set them and declare `@font-face` rules for `.woff2` files it ships in `static/`. hylo bundles no font.
- Documents open beside the chat. A file path in an agent's reply, a tool call or a result is a link that opens the file in a panel next to the conversation: a PDF in the browser's own viewer, an image, or text, with reload, download and "files view". It works in a single session, under a hub (live and replayed) and for a record; a workspace path recorded on another machine is recognised by hylo's own `sandboxes/<agent>/` layout. Each open reads the file again, and an open document that changes offers a reload.
- Attach files to a message, by the composer's paperclip or by drag and drop. `POST /api/attach?addr=&name=` takes one file's bytes into `inbox/` in the agent's sandbox, and `POST /api/send` takes `attachments`; the message the agent receives ends with their paths, the journal keeps them with it, and the chat shows them as chips that open in the same panel. The stored name is the given one reduced to a plain file name (numbered when taken), created exclusively inside an inbox that must resolve inside the sandbox; 50 MB a file and 200 MB a message by default (`WebServer` arguments); refused on a replay; proxied by the hub; nothing is run, unpacked or rendered server-side.
- The hub's form chooses the harness and the models. *Harness* offers the engines with a sign-in that are installed plus the preset's own engine; *Model* lists that engine's models from `hylo.models` (free text where hylo lists none); Advanced sets the workers' default and allowed models and, on Codex, the worker model, reasoning effort and web search. `GET /hub/api/models?preset=` returns the engines and models; `POST /hub/api/sessions` takes `harness: {engine, model, workers, codex}`, checks the engine against the hub's table and every model against the catalogue it built, and writes `root.engine`, `root.model`, `models` and the `codex` fields before extension hooks run (a hook also gets `context["engine"]`).
- More of hylo's own settings in the form's Advanced section, each range-checked, with the preset's value as the placeholder: time limit (`wall_clock_s`), longest wait (`max_wait_s`) and tool output cap (`tool_output_max_chars`), beside workers at once, delegation depth, tool rounds and approvals.
- Tool curation on the hub's new-session form, when toolbase support is installed and the project (`--project DIR`, else found from the working directory) has toolkits. "The agent chooses" runs the preset as written, optionally with a narrower ceiling; "I choose" makes the selection both `root.toolkits` and `toolbase.authority`. The picker shows toolkits, bundles (with tool counts, and disabled with the reason when this machine cannot serve them), tools and skills, with search, all/none per toolkit and a running count; it can start from nothing, everything or a project loadout, and save the selection as a project loadout (never replacing one unasked). The browser sends names only: the hub checks each against the catalog it loaded and builds the toolset with `parse_toolkits`, before extension hooks run. Routes: `GET /hub/api/catalog`, `GET /hub/api/loadouts`, `GET /hub/api/loadout?name=`, `POST /hub/api/loadouts`. A session's page and API are under `/s/<session>/` and a record's under `/r/<id>/`. A live session is the detached daemon `hylo web <config> --detach` starts, on a loopback port of its own, and the hub forwards its API calls; it outlives the hub and `hylo quit` still stops it. Replays are served by the hub. The hub has its own token, required on every hub and proxied call; the Host check, response headers and read-only replays are the single-session server's, and the browser never holds a session daemon's token. Presets and records are named by a path inside the configured directory, and `..`, absolute paths and symlinks out of it are refused. The hub's URL is also written, owner-only, to `~/.hylo/hub.url`.
- `hylo web --hub --doctor COMMAND`: a setup tab showing the rows `{name, ok, detail, required}` the command prints as JSON, as a checklist. The command is fixed when the hub starts; no request changes it.
- Web extensions, `hylo web --hub --ext DIR` (repeatable): a directory with a `manifest.json` that sets a display name and theme, serves static files under `/ext/<id>/` (a fixed list of types, nothing outside its `static/` folder), adds panels to the home page and to sessions (ES modules given a container, the session's details and a `fetch` carrying the token), and adds fields to the new-session form whose values go to a Python hook, `build_config(config, fields, context)`, that returns the config to run. `preset_axes` replaces the preset cards with one control per axis (every combination of options mapped to a preset, checked when the hub starts, or marked unavailable), and `bundle_groups` puts a toolkit's bundles under headings in the tool picker. Extensions work inside the existing Content-Security-Policy, and hooks are loaded only from the directories named on the command line. `examples/web-extension` is a working one.
- A record opened through the hub cannot show files outside itself: a sandbox path its journal names that is not inside the record is shown as missing, a record folder holding a symlink out of itself is refused, and an archive that would unpack past a size limit is refused.
- Signing in to an engine from the hub's setup tab, for hubs with no terminal and no browser of their own (a container). The tab lists Claude Code (`engine: claude_agent`) and Codex (`engine: codex`) as signed in, not signed in or not installed. Sign in runs the engine's own login command, shows the link it printed (and, for Codex's device sign-in, the code to type there), and passes the code the user pastes back to the command; Codex can also take an API key; Sign out runs the engine's logout. The command lines are fixed in `hylo/web/logins.py`; a request supplies only an engine and method id and the pasted code, which is validated, written once to the command's stdin and never logged, returned or kept. The page gets only an `https` link on the engine's list of sign-in hosts, with no credentials in it; the command's output is not relayed. One attempt per engine, killed with its process group on completion, cancel, timeout (five minutes) and hub shutdown. The credential is stored by the engine's own program, not by the hub. Routes: `GET /hub/api/engines`, `POST /hub/api/engines/login`, `/code`, `/cancel`, `/logout`.
- An extension's `toolkits` list limits the tool picker to those toolkits: others installed on the machine are neither listed nor accepted in a selection.

### Changed
- A hub with an extension serves its two pages with the extension's look already in the HTML (`hylo.web.skin`): the theme's stylesheet after hylo's own, its variables and brand mark on the root element, the dot's classes, the name and the title, all escaped. The first paint is the skin's; before, hylo's own look and name showed until the page had loaded and asked. `ext.js` finds it applied and adds nothing. The pages are still sent `no-store`. A mark shown in its own colours (`"as": "image"`) is the tab's icon too. The session page applies the remembered light or dark theme before its first paint (`prefs.js`), as the hub page does. With no extension the pages are the files as they are.
- Starting a session with a Claude Code root no longer starts the CLI to ask for its model table before the session is up: a model named by alias (`haiku`, `sonnet`, `opus`, the default) is resolved without it, and only an exact model name waits for the table. The root agent's CLI is connected in the background as soon as it exists (its tool servers started with it), so the first message does not wait for that either, and that one connect also supplies the model table, where there were up to three CLI starts before. Workers connect at their first message, as before. `HYLO_WARM_CONNECT=0` (the default is on) has the root connect at its first message too. A CLI that cannot be started is reported in the chat in one sentence (`EngineStartError`), and an error written for the user is shown without its exception's name. A detached start's readiness is polled every 20 ms, not 100.
- The hub's sessions tab is laid out as a chat: the sessions are a column at the left (two lines each: the name after a state dot that pulses while an agent is working, then start time and cost; the entry opens the session; its menu stops, renames or deletes it), scrolling on its own and folding to a rail, the choice kept and applied before the page is first drawn (`static/prefs.js`, which also sets the theme). The form's settings scroll above a composer that takes the first request: Enter starts the session with it and opens it, Shift+Enter is a new line, an empty box starts nothing on Enter and the button then reads Start for a session that waits. A failed start is said in the composer's foot and keeps the text; a second Enter cannot start a second session; Enter in another field of the form no longer starts one. Stopping a session asks in a dialog instead of a button that changed its words. Under 800 px the column is above the form.
- `hylo config set` and `unset` leave the user `.env` readable by its owner only (0600), also when the file existed with wider permissions.
- The sign-in pane has no footnote.
- The dot at the right of the top bar says three things: steady in the accent while connected with nothing working, pulsing while an agent is in a turn (on the hub page, while any session has one: each running session's row carries `working`), red when the server cannot be reached. Its tooltip and its text for assistive technology say which ("2 sessions working", "idle", "connection lost"); with reduced motion a working dot has a ring and no pulse. A replay is never working. On a session page the dot now also turns red when a request gets no answer at all, which it did not before.
- The theme switch is drawn (a disc, half filled) instead of the "◐" character, whose size and place depended on the font.
- The top bar and each line of text in it are a whole number of pixels tall where the browser can round (`round()`), which puts the bar's text in the same place in Chrome and in WebKit; in WebKit it was a pixel lower. In Chrome the default look is unchanged but for the theme switch and the run button's border (a pixel).
- The hub runs the doctor command and the engines' sign-in checks in the background when it starts, and `GET /hub/api/doctor` and `GET /hub/api/engines` answer at once with what is known (`running`, `checking`); "Check again" (`POST /hub/api/doctor`) starts a run without waiting for it, and two runs never overlap.
- `GET /hub/api/models` asks a model gateway (`llms.<entry>.discover`) for its list only when `engine=` names the engine that uses it; until then that engine's row carries `more: true`.
- `/api/files/raw` sends a file a piece at a time, and the hub's proxy passes request and response bodies through in pieces, so a large file is no longer held whole by the session server and again by the hub.
- The hub's presets are the `.yaml` files directly in the presets directory; files in folders below it are no longer listed or startable.
- The session page reads its API from the path it is served under (`/api/...` for `hylo web <config>`, `/s/<session>/api/...` under a hub), and shows a link back to the hub there. `hylo web <config>`, `--detach`, `--attach` and `--replay` are unchanged.
### Fixed
- `hylo export` left out the working files of an agent whose `sandbox_dir` is outside the store (a root that works in its project's own directory). It looked only in the store's `sandboxes/`, so the record of such a run held the conversation and no files. It now also takes the directory the journal records for each agent, when it is still there: copied once when several agents share it (the manifest's `shared_sandboxes` says who shares whose), never a directory that holds the store or the export, a filesystem root or a home directory, and without hylo's own `.hylo/` bookkeeping.

## [0.3.5] — 2026-11-24

### Fixed
- Claude engine: a turn the CLI ends on a failed API call (no network, an outage, HTTP 429/529) is an errored turn. The CLI prints "API Error: ..." as the reply and ends the turn as if it had finished, so an agent that did no work was marked idle and a run with no network was recorded as completed. The engine now raises `ClaudeAPIError`, so the driver marks the agent errored, tells its parent, and the root's supervisor can retry.
- A grant-notice test compared tool names after stripping one prefix too many; it compares the toolkit and tool names now.

## [0.3.4] — 2026-11-23

### Changed
- The system prompt follows what the agent can do. An agent that cannot create agents (its depth is at `max_depth`, such as a root with `max_depth: 0` or a worker at the limit) no longer gets the `Spawn`, `Call` and combinator sections, the patterns for them, child supervision, the advice on when to spawn, the model guidance or the toolkit guide's parts about children; it gets a short note on working without children instead, and the toolkit guide tells it to grant itself what the current step needs. Messaging (`Send`, `Recv`, `WaitFor`, `ListInbox`) is unchanged. `agent.md` and `TOOLKIT_GUIDANCE` mark the parts with `<!-- spawn -->` / `<!-- nospawn -->`.
- The toolkit guide no longer says toolkits are mainly for the agents you spawn or to spawn an agent for each piece of work, which contradicted the advice to be conservative about spawning; it says what to give an agent when you do spawn one.

### Fixed
- A Codex agent terminated mid-turn kept no token usage: the stream sum counts only turns that reach `turn.completed`. Its usage now falls back on the running total in the thread's session file (`total_token_usage`), so a writer stopped by its parent after replying no longer records 0 tokens.

## [0.3.3] — 2026-11-18

### Changed
- A live toolkit grant is delivered explicitly. No engine can add tools to a running turn, so the grantee now gets a `toolkit_grant` system message naming the new tools (as its engine calls them) and saying they are callable from its next turn; that turn starts as soon as the current one ends, or at once if the grantee is idle, even when the notice was read with `Recv`. A grant that adds nothing sends no notice. `GrantToolkits` returns `new_tools` and a note saying when they become callable (mid-turn, idle, self).

## [0.3.2] — 2026-11-18

### Added
- `codex.permissions`: a Codex filesystem permission profile in place of `codex.sandbox`. Each key is a path (`~` expanded, absolute) or a special root (`:minimal`, `:project_roots`, `:tmpdir`, ...), each value `read`, `write` or `none`; anything not listed is unreadable and the network stays off. hylo passes it as a named profile (`permissions.hylo.filesystem`, `default_permissions`) on every `codex exec` and `exec resume`, without `-s`, which Codex refuses beside it. Lets a run keep each agent out of the rest of the disk (an evaluation's expected values, other runs).

## [0.3.1] — 2026-11-17

### Changed
- The name is written lowercase, hylo, as heptapod and phenomaton are: in
  prose, the agents' prompts, and the run record's `harness` (`"hylo"`), so a
  note's "Prepared with" reads `hylo@0.3.1`.

## [0.3.0] — 2026-11-17

conjure is now hylo, short for hylomorphism: the recursion scheme that
unfolds a structure and folds it back, as a run unfolds a tree of agents
by spawning and folds their results back through the mailboxes.

### Changed
- **Renamed.** The distribution is `hylo` (was `conjure-agents`), the
  import package `hylo`, the commands `hylo`, `hylo-main`, `hylo-chat`,
  `hylo-files`, `hylo-mcp`, `hylo-render` and `hylo-input`, the
  environment variables `HYLO_*`, the project directory `.hylo/` (store,
  tool output, `run.json`), `~/.hylo/sessions` and `~/.config/hylo/.env`.
- Agents see hylo's tools as `mcp__hylo__<Name>` (was `mcp__conjure__`),
  so traces from 0.3.0 on carry the new names.

### Deprecated
- The `conjure` command still runs, says it is now `hylo`, and goes
  away in a later release.

### Compatibility
- `CONJURE_*` variables are read as their `HYLO_*` names when those are
  unset.
- `~/.config/conjure/.env` is read when hylo's is absent, and copied into
  place before hylo first writes its own.
- `hylo web --replay` and `hylo export` look in `./.conjure/store` when
  there is no `./.hylo/store`, so sessions journaled before the rename
  stay reachable.

## [0.2.33] — 2026-11-16

File edits join shell commands in the trace.

### Added
- **File edits in the trace.** Claude's `Write`, `Edit`, `MultiEdit` and
  `NotebookEdit` and Codex's file changes are logged to `commands.jsonl`
  with `writes`, the paths they write, so a record can say which agent
  wrote each file.

### Fixed
- Codex command ids are salted with the agent's count of logged commands
  as well, so two commands with the same item id in the same millisecond
  stay distinct.

## [0.2.32] — 2026-11-16

Runs can be traced: every agent, toolkit call, message and shell command
lands in toolbase's trace, so a run can be exported and its notes can cite
what produced each result.

### Added
- **Provenance trace** (`toolbase.trace: true`, `toolbase.trace_dir`, or
  `TOOLBASE_TRACE` / `TOOLBASE_TRACE_DIR`, which override them as for
  `tb serve`). Each agent is registered in toolbase's trace at spawn (id,
  label, parent, engine, model, harness `conjure`) and ended when it
  terminates or the session ends; every orchestrator built for an agent gets
  that agent's `Trace` handle, so each toolkit call is recorded for it.
  Spawns (with briefs and initial messages), sends and terminations go to
  `messages.jsonl` in the same directory. `.conjure/run.json` gains `trace`
  and `toolkits` (served toolkits and versions). Off by default; a toolbase
  without `toolbase.trace` runs untraced with a warning.
- **Shell commands in the trace.** With tracing on, each shell command an
  agent runs (Claude's `Bash`, Codex's `shell`) is appended to
  `commands.jsonl` when its result arrives: id, agent, tool, times, text,
  ok. Claude's ids match tooltrace's transcript ids; Codex's, which repeat
  across threads and turns, are salted with the agent and start time.
- **Each Claude turn's full token usage** (input with the cache, cache reads
  and writes, output) is logged as a `turn_usage` event; the streamed
  `usage` events carry only output.

### Changed
- A passive mailbox (a call's collector) is registered with no model or
  engine, and `run.json` marks it `passive`, so it adds no model to a run's
  list.
- The agent prompt's terseness rule is about what an agent writes for
  others (replies, messages, documents); short progress updates when
  something has changed are welcome.

## [0.2.31] — 2026-11-14

Grants narrow what a request leaves implicit, and agents are not left
waiting on wake-ups that never come.

### Changed
- **A whole-toolkit grant from a partial holder** (`["heptapod"]` when the
  parent holds some of its bundles) is now the parent's own grant of the
  toolkit, instead of a `toolkit_denied`.
- **Implicit skills** (a grant with no `skills`, meaning the skills of what
  it grants) keep only the skills the parent holds, so a bundle grant is no
  longer refused over a skill the caller never named. Anything named
  explicitly beyond the parent's grant is still refused.
- **The spawn result reports the grant as stored**, so a narrowing is visible.
- **Claude Code's session-bound tools are disallowed** for conjure agents:
  `Monitor`, `ScheduleWakeup`, `CronCreate`, `CronDelete`, `CronList` and
  `RemoteTrigger`. Their notifications reach only a CLI session still in its
  turn, and only a message starts a conjure agent's turn.
- **`Bash` with `run_in_background` is refused** by a `PreToolUse` hook, which
  says why.
- **The agent prompt** says only a message wakes an agent, so one with work
  still running waits inside its turn or reports what is pending before it
  stops.

## [0.2.30] — 2026-11-13

A loadout's disabled skills are no longer served.

### Fixed
- **Disabled skills in a named loadout** (`toolkits.<kit>.skills.disabled`)
  were ignored, so agents were still served them. They are now folded into
  the grant's skill allow-list, and a disabled skill wins over an enabled one.
- **Disabling a tool** in a named loadout no longer drops the skills of the
  remaining tools' bundles.

## [0.2.29] — 2026-11-12

Codex's own web search can be turned off.

### Added
- **`codex.web_search`** (`disabled`, `cached` or `live`) is passed to every
  `codex exec` turn. Left unset, Codex keeps its default and searches the live
  web, outside the session's tools; a run that withholds sources from its
  agents should set `disabled`. Checked against Codex 0.162.1: with `disabled`
  (and the apps connector off, as Conjure always sets) an agent has no web
  search at all.

## [0.2.28] — 2026-11-12

A model policy by spawn depth.

### Added
- **`models.by_depth`: a model policy by spawn depth.** Keys are a depth
  (`"1"`) or a depth and everything below it (`"2+"`), each with its own
  `allow` and `default`; a depth no key covers uses `models.allow` and
  `models.default`. The root's children can run on strong models while
  their own children are held to cheaper ones. `ModelCatalog` shows each
  caller the models it may give its children.

## [0.2.27] — 2026-11-10

A large tool result no longer ends a Claude agent.

### Fixed
- The Claude engine accepts messages from the Claude Code CLI up to 64 MiB
  (`max_buffer_size`). The SDK's default of 1 MiB ended any agent whose turn
  carried a larger message, such as a Read of a figure or a PDF, with
  `CLIJSONDecodeError`.

## [0.2.26] — 2026-11-10

Every agent can reply.

### Fixed
- An orchestral agent always holds `Send`, `Recv`, `ListInbox` and `Peek`
  (the new `mailbox` tool group), whatever groups its spawn named. A child
  spawned with `tools=["filesystem"]` had no `Send`, so it could not answer
  its parent and used `RequestToolkits` as a message channel instead. The
  Claude and Codex engines already bridged every primitive.

## [0.2.25] — 2026-11-09

An agent's toolkits show from spawn.

### Fixed
- An agent's `toolkits` event (the web UI's "toolkits now") is sent when its
  toolkit servers start at spawn and on each later grant, for every engine. It
  came from the Codex and Claude engines at the start of a turn, so it appeared
  only after an agent's first message; the orchestral engine never sent it.

## [0.2.24] — 2026-11-09

A Codex agent's context is its context.

### Fixed
- A Codex agent's context size is the last model request's input, read from
  Codex's session file during the turn. It came from `turn.completed`'s
  `input_tokens`, which sums every request in the turn, so a root working
  through one long turn showed many times its window.
- The event that triggered the first read of a Codex session file is no longer
  skipped.

## [0.2.23] — 2026-11-06

Agents delegate only through conjure's Spawn.

### Fixed
- Codex agents have no native subagents. Codex enables `multi_agent` by
  default, which gives each agent its own `spawn_agent`, `wait_agent` and
  `send_message`; a Codex root used them instead of conjure's `Spawn`, so its
  helpers ran inside its own process, absent from the UI and the run record
  and outside the session's toolkit grants and `models.allow`. Every Codex
  agent now runs with `features.multi_agent=false` and
  `features.multi_agent_v2=false`, so delegation goes through `Spawn`.
- Claude agents cannot use Claude Code's own subagent tools (`Task`, `Agent`),
  which are disallowed for every agent whatever its tool list, for the same
  reason.

## [0.2.22] — 2026-11-06

A Claude agent's turn has no fixed ceiling.

### Fixed
- A Claude agent's turn has no fixed ceiling. The engine waited at most 600 s
  for a turn and then reported a timeout, but a delegating root's turn waits on
  its children and routinely runs longer: the root was marked errored ten
  minutes in, while the abandoned turn went on running in the background. A
  turn now runs to its end, bounded only by the run's deadline when one is set,
  and is interrupted, not abandoned, when that passes.

## [0.2.21] — 2026-11-06

`models.allow` governs spawned agents, not the root.

### Changed
- `models.allow` governs the models agents spawn on, not the root's. The root
  runs on the operator's configuration, so a session can run an Opus root
  while its children are held to Sonnet (`allow: ["claude/sonnet"]`); before,
  the allow list refused the root's own model too, and allowing it let every
  child choose it.

## [0.2.20] — 2026-11-06

`max_workers` is enforced, and the first user message shows in the chat.

### Fixed
- The first user message of a run shows in the web UI's chat. Only a message
  typed in the UI wrote the `user_input` event the chat replays; a one-shot
  `initial_task` and a message from an embedding harness (`send_external`)
  showed in the summary but not in the chat. `send_external` now writes it for
  every user message, once.
- `runtime.max_workers` is enforced. It was read from the config and never
  used, so any number of agents could be spawned at once. It now caps the
  agents below the root that are working: idle, finished, errored and passive
  ones (a collector) don't count. A spawn past it, from `Spawn` or a
  combinator, is refused with `workers_busy`, naming the working agents, so
  the parent waits for one or gives the work to an idle one. The default stays
  32.

## [0.2.19] — 2026-11-05

The run record names each model as soon as it is known.

### Changed
- An agent's model reaches its record, the journal and `.conjure/run.json` as
  soon as the engine names it (the first reply of a Claude Agent SDK session,
  the session file of a Codex thread), not at the end of the turn. A root that
  does its whole task in one turn was recorded under its configured alias
  (`opus`) until it finished, so a tool reading the run record mid-turn named
  it by alias beside its helpers' full ids.
- `ToolCatalog`'s summary gives each toolkit's version.

### Fixed
- The run record is written through a temporary file unique to the process
  and thread, so two engines noting a model at once cannot collide.

## [0.2.18] — 2026-11-05

A run says what it is: the run record.

### Added
- The runtime keeps `.conjure/run.json` in the root agent's sandbox: the
  harness and its version, the session, and every agent with its engine and
  model (the model the engine reported, else the spec's). It is rewritten when
  an agent is spawned or reports its engine or model, so a tool working in the
  sandbox can say what ran without being told. `Runtime.run_record()` returns
  the same dict. A run without a sandbox writes nothing.

## [0.2.17] — 2026-11-05

An agent's toolkits are mainly for the agents it spawns.

### Changed
- The toolkit guidance in the system prompt says what an agent's toolkits are
  mainly for: spawning agents with the tools their work needs, telling them what
  they cannot know, and checking what they return. An agent may still take
  tools itself with `GrantToolkits(child="self", ...)`.
- `ToolCatalog`'s note to a root that holds toolkits but calls none points to
  spawning agents with curated grants first, and to granting itself second.

## [0.2.16] — 2026-10-23

A single agent told it may not spawn hears that first.

### Fixed
- **The depth limit is checked before other spawn refusals.** A spawn past
  `max_depth` is refused for its depth before its toolkit grants or the
  engine's spec checks are examined, since neither could make it possible.
  A single agent (`max_depth: 0`) asking for a worker with tools beyond its
  own grant was told about the grant first.

## [0.2.15] — 2026-10-22

A loadout can pin a skill pack beside the toolkits it documents.

### Fixed
- **A skill pack in a grant no longer aborts serving.** A toolkit that
  ships guides and no tools (toolbase's skill pack) has nothing to serve
  over MCP, and toolbase refuses to start a server for one. The hub now
  starts servers only for the granted toolkits that have tools; a skill
  pack's guides still reach the agent through the catalog (`ToolCatalog`,
  `LoadSkill`). A loadout may therefore pin a skill pack beside the
  toolkits it documents.

## [0.2.14] — 2026-10-22

A session's record accounts for every agent: which call each tool result
answers, how many tokens it used with the cache counted, and how it was
paid for.

### Added

- **Tool results name their call.** Every engine's `stream_end` tool
  calls carry the call's `id`, and each `tool` event the `tool_call_id`
  it answers, so a result pairs with its call without relying on order.
- **Token counts with the cache.** Each agent's `agent_meta` journals
  `token_usage`: `input` (every input token, cached ones included),
  `output`, `cache_read` and `cache_creation`, the same for every provider
  (`conjure.provenance.token_usage`). The Claude and Codex engines now
  count tokens too, from each turn's totals.
- **How an agent was paid for.** `agent_meta` journals `access`, `api` or
  `subscription`, and, for the Claude engine, `api_equivalent_cost_usd`:
  what the tokens cost at API prices even when a subscription paid.

## [0.2.13] — 2026-10-19

A replay plays back smoothly, at any speed, from a proper player.

### Added

- **Replay plays back smoothly.** The bar under a replay is now a player.
  It plays at any speed from ¼× to 2000× (a slider, presets, or `<` `>`).
  **Skip idle** hurries through stretches where nothing happens, such as
  model calls and long tools, and the track lights up the stretches
  where something does. `←` `→` step from event to event, and `Home`
  `End` jump to either end. While it plays, each chat reads its log
  ahead of the playhead and shows replies streaming in, scrolling to
  follow unless you scroll up. The tree, activity feed, graph and
  timeline keep pace, and an agent mid-turn shows as running. Reaching
  the end leaves the read-only view exactly as it was before playing.

### Fixed

- **Replays answer quickly.** Every moment of a replay shares one parse
  of the logs, and paths recorded on another machine are looked up
  once. Each lookup used to take about a quarter of a second, so
  scrubbing a run copied from a cluster stuttered.
- The agent tree updates when only an agent's token count changes, as
  on a model with no known price.

## [0.2.12] — 2026-10-18

Messages between agents, toolkit calls and the timeline read clearly, and
the run record's tokens agree with the agent tree.

### Changed

- **Messages read as messages.** In the activity feed and the chat, a
  message between agents sent as JSON shows as labelled fields under
  its kind (`handoff`, `correction_request`), with paths relative to the
  team's workspace (a file path opens in the files view) and long
  hashes shortened. `Send` calls preview and show their message the
  same way, and tool calls name agents instead of their addresses.
- **Toolkit calls preview their arguments.** Under a collapsed call, the
  preview lists the arguments its line had no room for (`initial t ·
  final W+, b`): required ones first, and none that only repeat the
  tool's default. Engines report each tool's argument order, required
  arguments and defaults, journaled with the agent's provenance so a
  replay previews the same way (runs from before this release list the
  arguments as passed). A result that reports `valid`, `success`,
  `passed` or `converged` false, or an error status, shows as failed.
- **The activity feed** has one line per event, plus a summary line for a
  message; click a message to read it in place. Filters show or hide
  messages, tool calls and lifecycle events.
- **The timeline** draws the agent tree in its lanes, turns as bars with
  tool calls as a strip inside them (failures in red), and messages as
  arrows between lanes. It sits in a titled pane with zoom controls,
  and its rows grow to fill the pane for a small team.
- **The replay scrubber** marks where messages, errors and failed tool
  calls happened.
- Agents that share a name are numbered (`specialist #1`, `#2`) wherever
  they are named.
- The agent tree no longer prints "default model" on every agent whose
  model isn't known, and the chat and graph say so when they're empty.

### Fixed

- **The run record's tokens match the agent tree's.** Its tokens were
  output only, so an agent that read 2.3M tokens and wrote 6.7k showed
  6.7k beside the tree's 2.3M. It now shows tokens in and out (as the
  tree counts them) with an output column, and marks tokens on a model
  with no known price as "unpriced" instead of $0. A live run's record
  includes its latest spawns and messages.

## [0.2.11] — 2026-10-18

The files tab browses every workspace in the run and previews what the
agents wrote, and the graph shows the whole team.

### Added

- **A files view worth opening.** The web UI's files tab shows every
  workspace in the run: the root's, shared by the agents that work in
  it, with any nested workspace (an agent given `sandbox_dir`) under it,
  each labelled with its agents.
  - A tree that opens folders in place, with keyboard navigation
    (arrows, Enter, `/` to search), search across the workspace, the
    recently modified files, and dotfiles on request
    (`.conjure/tool-output` holds full tool outputs).
  - Previews: code highlighted with line numbers; markdown rendered,
    its relative images shown and its links opening the files they
    name; CSV and TSV as tables; Jupyter notebooks as cells with their
    outputs; PNG, JPEG, GIF, WebP and SVG images; PDFs in the browser's
    viewer. Copy a path or download any file.
  - Live runs refresh the tree and the open file as agents write;
    `#files/<agent>/<path>` links to a file.
  - Read-only: listing never creates a workspace, and no path (through
    `..` or a symlink) leaves one. Images and PDFs load as blobs, so
    no file an agent wrote is opened as a page.

### Changed

- **The graph shows the whole team.** It fits the team to the pane on
  load and pans and zooms (scroll or pinch, drag, `f` to fit, `+` `−`
  `0`), with a minimap once the team is larger than the view.
  - An org-chart layout: a parent's leaf workers stack in a column
    under it, so a wide team stays narrow; top-down or left-to-right,
    chosen to fit the pane unless set.
  - Messages between a parent and a child ride on the connector between
    them with a count each way (`↓2 ↑5`); messages across branches and
    introductions are arcs above the row.
  - Agent cards show status, model, cost and toolkits; subtrees
    collapse (`c`, or the fold under a card); hovering an agent lights
    its connections; `/` finds an agent and brings it into view.
  - The agent's details slide over the graph's right edge when you click
    it (`Esc` closes), instead of taking width from the graph.

### Removed

- The web server's `/api/sandbox` and `/api/sandbox_recent` routes, which
  created a missing sandbox when asked to list it. The files view uses
  the read-only `/api/files/*` routes.

## [0.2.10] — 2026-10-18

Collapsed tool calls preview what they do, and a parent waiting on
workers that have stopped hears so at once.

### Changed

- **A glance at each tool call.** A collapsed call shows a line or two of
  what it does under its summary: a written file's first lines, an
  edit's first removed and added line, a Send's or Spawn's message, a
  tool's code argument (`code`, `proc_card`). Opening the call replaces
  the preview with the full blocks. Shell, Read and search calls keep
  their one line, which already says it.
- `Spawn` calls name the child and its model; the result chip is the
  child's address.

### Fixed

- **A wait on stopped agents ends.** `WaitFor` returns as soon as the
  agents it depends on (the named sender, or all of the caller's children
  and their workers) have ended their turns with nothing unread, with
  `child_idle` naming them, instead of sitting out the timeout for a
  reply that will not come. Each such state is reported once.
- **A refused toolkit grant says what can be granted.** Asking to give a
  child tools beyond your own grant names the refused tools (the first
  eight), the bundles you hold in full, and how to grant those instead.

## [0.2.9] — 2026-10-17

Agents' code reads as code in the web UI, delegated workers share their
parent's sandbox, and agents' shells no longer see credentials.

### Added

- **Code in the chat.** A tool call is one line with a status chip
  (`exit 0 · 4 lines`, `✓`, a red `exit 1`); opening it shows:
  - `Bash` / shell: the command highlighted as bash, with heredoc bodies
    in their own language (`python3 - <<'EOF'` as Python);
  - `Write`: the file, highlighted by extension, with line numbers;
  - `Edit`, `MultiEdit` and Codex file changes: a red/green diff;
  - the command's output as a terminal block with an exit badge,
    stderr in red, and a capped output's truncation notice set apart.

  Other tools show labelled fields; results that are dicts show their
  key fields on the line. Code fences in replies, the files view and
  permission prompts are highlighted too, with copy buttons and long
  blocks collapsed. Highlighting is highlight.js 11.9.0, vendored
  (BSD-3) so it works offline, coloured from the theme in light and
  dark.
- **Relative paths.** Paths and commands in tool calls show relative to
  the agent's sandbox (`cd work/ufo_sm`, not
  `cd /home/.../run/workspace/work/ufo_sm`), including in replays of
  runs recorded on another machine. File contents, copied text and
  permission prompts keep the exact paths; the full path is on hover.
  The agent detail API lists the sandbox's paths (`sandbox_paths`).
- **TUI previews.** The terminal chat shows a command, the first lines
  of a written file, or an edit's diff under each call, highlighted,
  and a command result's exit status and last lines.

### Changed

- **A child spawned without `sandbox_dir` shares its parent's
  sandbox.** It used to get an empty sandbox of its own, so every
  relative path its parent gave it failed (a worker from `AgentMap`
  found none of its inputs). A relative `sandbox_dir` still gives it
  its own directory inside the parent's. Every agent's system prompt
  states its working directory.

### Security

- **Agents' `Bash` runs without credentials.** Its environment drops
  every variable whose name contains `KEY`, `TOKEN`, `SECRET`,
  `PASSWORD`, `CREDENTIAL` or `AUTH`, and every configured provider's
  `api_key_env` whatever its name; the conjure process keeps them to
  call providers.

## [0.2.8] — 2026-10-17

Harness fixes from auditing a 24-trial benchmark campaign.

### Added

- **Run deadline and bounded waits.** `runtime.deadline` (Unix epoch
  seconds) and `runtime.wall_clock_s` (seconds from when the runtime is
  built; the earlier wins) let an embedding harness say when the run
  ends; `Runtime.deadline` can also be set on a live runtime. `WaitFor`,
  `Recv`, `Call`, combinator gathers and `Bash` are clipped to the time
  left. `runtime.max_wait_s` (default 1800) caps one `WaitFor`/`Recv`:
  a wait cut short returns `timed_out: true` with a `note` telling the
  agent to check its workers with `Peek`.
- **Tool-result cap.** `runtime.tool_output_max_chars` (default 40000;
  0 or null disables) caps every tool result an orchestral agent gets
  back (conjure tools, toolbase toolkits and MCP tools alike). A longer
  result keeps its head and tail around a `[... N chars truncated; full
  output ... saved to .conjure/tool-output/<file>]` notice; the full
  text is saved in the agent's sandbox, and the cut is logged as a
  `tool_output_truncated` event.
- `Read` takes `offset` and `limit` (lines) to page through long files.

### Fixed

- **One huge tool output killed the run.** A script printed 16M
  characters, all of it went into the agent's context, and the next
  model call failed with "prompt is too long". See the cap above.
- **`Bash` ran under `/bin/sh`.** Process substitution (`<(...)`) and
  other bash syntax failed with "syntax error near unexpected token".
  Commands now run under bash when there is one (`$CONJURE_SHELL`
  overrides), falling back to `/bin/sh`.
- **A worker's reply to "caller" went to `@system`.** `Spawn`'s
  `initial_message` was sent from `@system`, so a worker told to reply
  with `Send(to="caller")` replied into the void while its parent
  waited forever. The task now comes from the parent; `"caller"` falls
  back to the parent when the last sender was `@system`; a `Send` to
  `@system` is refused with a hint; the system prompt says how a
  spawned agent delivers its result.
- **A relative `Spawn(sandbox_dir=...)` landed outside the workspace.**
  It resolved against the process's working directory. It now resolves
  against the parent's sandbox, and a `sandbox_dir` outside the
  parent's sandbox is refused (`code=invalid_sandbox`) before the child
  is recorded or journaled.
- **A run cut off mid-turn recorded no cost.** Agent meta (cost,
  tokens, model) was journaled only at turn end, so an agent stopped
  inside a turn (a harness timeout while it blocked in `WaitFor`)
  recorded nothing. `Runtime.shutdown` now records every agent's meta
  first, and orchestral agents journal it every minute during a turn.

## [0.2.7] — 2026-10-16

Replays of finished runs show their cost and files, and a refused spawn
no longer leaves a ghost child.

### Fixed

- **A replayed session showed $0 and no tokens.** The web UI read cost
  and tokens from each agent's engine, and a replay has none. It now
  reads the cost each agent's turns journaled (`agent_meta.cost_usd`)
  and the tokens journaled beside it, which turns now record. Older
  journals (0.2.6 and before) take tokens from the event log's `usage`
  events. Tokens of a gateway model with no configured or list price
  show as unpriced, as they do live.
- **A replay of a run copied from another machine couldn't open its
  agents' files.** An agent whose sandbox was set to a path in the run
  directory (`<run>/workspace/...` beside `<run>/conjure-native`)
  recorded that machine's absolute path, and the Files view failed on
  it (`Operation not supported: '/home/...'` on macOS). Replay now
  maps such a path onto this copy of the run: the path's place relative
  to the recorded store, applied to the local store. Only paths inside
  the run directory, and only ones that exist locally, are mapped.
- **Every orchestral agent's event log carried its system prompt as an
  `unknown` event** (since 0.2.6, whose display-hook call logs the
  conversation from its first message). The hook now skips the system
  message; provenance keeps the prompt, and a child's log still opens
  with its role prompt.
- **A spawn refused for unknown tool groups no longer leaves a ghost
  child.** Tool groups were checked only while the child's engine was
  built, after the spawn had been recorded and journaled, so the refused
  spawn left a terminated (`spawn-failed`) record and a `spawn` journal
  entry. A benchmark that counts workers from the journal counted it: five
  of five FeynTable coordinated trials failed their one-worker gate after
  the root passed Claude Code tool names (`Read`, `Bash`) to an orchestral
  child and immediately retried with groups. Engine factories may now
  expose `validate_spec(spec, parent)`; `Runtime._spawn_batch` calls it
  with the model and toolkit checks, before any registry mutation. The
  orchestral factory checks tool-group names there (`check_tool_groups`,
  also used by `build_tools`), and `build_runtime`'s dispatcher routes the
  check to the engine each spec will run on, so `claude_agent` children,
  whose `tools` are Claude Code tool names, are unaffected. The error
  message is unchanged; a batch with one bad spec creates no children.
- **`Spawn`'s `tools` parameter says what it takes**: tool groups on the
  orchestral engine (`primitive`, `combinator`, `filesystem`, `toolkit`,
  `models`, `all`), Claude Code tool names on `claude_agent`, toolbase
  toolkits in `toolkits`. It said "names of tools", which is how an agent
  ended up passing `Read`.

## [0.2.6] — 2026-10-16

### Fixed

- **Tool results were missing from streaming orchestral agents' logs.**
  With an event log (every agent in the web UI and the TUI), an
  orchestral agent streams its replies by running orchestral's tool loop
  itself. That loop never called the display hook, which `Agent.run()`
  calls after each round of tool calls and which writes tool results to
  the event log. The model still got its results, but the log didn't:
  the web UI and the TUI showed tool calls without their results, and
  the activity timeline and tool-error counts missed them. Each round's
  results are now logged before the next reply streams, once each.

## [0.2.5] — 2026-10-16

### Fixed

- **`models.default` replaced the root's model.** It's meant for
  children spawned without a model, but it also applied to the root,
  overriding the `llms` entry's `model`. A config with
  `model: claude-opus-5-5` on its gateway entry and
  `models.default: amsc/claude-haiku-5-5` ran its root on Haiku. The root
  now runs on its own configuration, and `models.default` covers
  children only.

## [0.2.4] — 2026-10-16

Prices and token counts for model-gateway runs.

### Fixed

- **Gateway models showed as free.** An `openai_compatible` entry (a
  model access gateway, vLLM, LiteLLM) runs on orchestral's vLLM client,
  which prices every call at $0. Its calls are now priced from their
  token counts:
  - by the entry's new `pricing:` (USD per million tokens, by model id,
    id prefix, or `default`);
  - else by the public list price where orchestral's tables know the
    model (`claude-sonnet-5-5` takes `claude-sonnet-5`'s);
  - else counted as unpriced tokens, shown as such rather than as $0.
- **Orchestral agents reported no tokens.** They now emit per-turn
  `usage` events, so turn headers, the timeline and the run record count
  their tokens.

### Added

- The web UI shows tokens next to cost: the header reads
  `$1.35 · 290.0k tok`, or `unpriced` when no price is known, with a hint
  on how to set one. Each agent shows its cost, or its tokens when
  unpriced.
- `ModelCatalog` shows each API model's `price_per_mtok` where known, so
  agents can weigh cost when choosing a child's model.

## [0.2.3] — 2026-10-15

Agents stop when they're terminated, orchestral agents get a coding
harness's core tools, and safeguards against looping and against
releasing broken builds.

### Added

- **Orchestral agents get the core tools by default:** orchestration,
  combinators, and `Read`, `Write`, `Edit`, `Bash`, `Grep`, `Glob` in
  their sandbox, like a coding harness. A spec that lists `tools` keeps
  exactly that list. `Bash`, `Write` and `Edit` ask first, as on Claude
  Code agents; `runtime.auto_approve: true` starts a session with
  auto-approve on (for unattended runs; F6 toggles it live). The
  orchestral engine's permission check now honors auto-approve and
  "allow always", as the Claude engine's does.
- **Loop breaker.** An orchestral turn that calls a tool that doesn't
  exist three times, or gets the same tool error four times in a row,
  ends with a notice in the chat instead of another round.
- **Startup tool-name check.** An orchestral agent whose tools would be
  offered to the model under one name and dispatched under another (as
  in 0.2.1), or under duplicate names, refuses to start with an error
  naming them.
- **Tests run in CI** on every pull request and push to `main`, and the
  release workflow publishes only after they pass.
- `AgentMap` / `agent_map` take `max_concurrency` (default unlimited).
  Slots refill as workers finish, and one timeout covers the whole map.
- `Send` takes an optional `idempotency_key`. Retrying with the same key
  and message returns the original; the same key with a different
  message returns `idempotency_conflict`.

### Changed

- **Terminating an agent stops its work.**
  - Orchestral agents are now interrupted, as Claude and Codex agents
    already were: no further tool calls or model calls in the current
    turn.
  - Every agent's running `Bash` commands are stopped, including
    whatever they started (the whole process group).
  - Tool calls from an agent whose turn outlived its termination get
    `code=terminated` with its address, instead of a puzzling
    `no_runtime`.
- `Bash` runs each command in its own process group. A timeout stops the
  group, not just the shell, and reports the output so far. The default
  timeout is 120 s (was 30 s).
- `Send` no longer silently drops a message identical to one sent within
  the last 5 seconds. Identical messages are delivered as independent
  messages unless they share an `idempotency_key`.

### Fixed

- Drivers drain mailbox backlogs larger than 1,024 messages without
  waiting for another send to wake them.
- Sequence assignment and journal writes are serialized, so readers never
  see a message before it's journaled. Replay sorts out-of-order sends
  from older journals.
- A failed batch spawn terminates every child in the batch, revokes their
  tokens, and cleans up engines and logs already started. The records stay
  for inspection.
- Bounded mailbox reads no longer copy the remaining backlog, and the web
  UI parses only newly appended log lines.

## [0.2.2] — 2026-10-15

### Fixed

- **Every conjure tool call failed on the orchestral engine** in 0.2.1
  ("Tool 'catalog' not found!"). 0.2.1 renamed orchestral tools to
  match the prompt (`ToolCatalog`), but orchestral builds the tool list
  sent to the model with its own naming, so the model was offered
  `catalog`, `spawn` and `waitfor` while calls were routed under the
  new names. The tool list now carries the routed name. A new test
  drives a real tool call through an OpenAI-compatible gateway. Claude
  and Codex agents were not affected.

## [0.2.1] — 2026-10-15

Fixes from running on a model access gateway: requests capped and
retried, `Recv` / `WaitFor` no longer hang an agent, and one system
prompt for every engine.

### Added

- **Gateway-friendly LLM calls.** Each `llms:` entry takes
  `max_concurrency`: the most requests in flight at once across every
  agent on it. Set it under a gateway's parallel-request limit, e.g. 16
  for a limit of 20. A slot is held only while a request or stream is
  in flight, so a parent waiting on its children can't starve them.
- **Retries of transient failures** (dropped connections, broken
  streams, timeouts, 429, 5xx), with backoff, up to `max_retries`
  (default 5) per entry. A 429 waits for the gateway's stated reset
  time. A stream that breaks midway is re-requested; the conversation
  is untouched, since a reply is only recorded once its stream
  completes. Each retry shows in the chat, and a terminated agent stops
  retrying.

### Changed

- **One system prompt for every engine.** `system_prompts/agent.md` is
  the prompt for Claude, Codex and orchestral agents alike. Each engine
  fills in only its name, its file and shell tools, and how its tool
  names appear. The orchestral engine's separate prompt had drifted: it
  still said "Spawn framework", named tools that don't exist, and
  advised spawning children without the tools they need to reply. The
  shared prompt no longer assumes Claude models: spawn defaults come
  from the model catalog, and `Spawn`'s `initial_message` is documented.
- **Orchestral tools use the same names as everywhere else**
  (`WaitFor`, `GrantToolkits`, `ToolCatalog`, ...). orchestral had
  lowercased them and stripped every "Tool" (`waitfor`, `grantkits`,
  `catalog`), so prompts named tools that agents couldn't find.
- **Orchestral turns allow 50 tool rounds** (was 8). It's configurable
  as `runtime.max_tool_iterations`, and a turn that reaches it says so
  in the chat instead of ending silently mid-work.
- An agent's engine error prints one line on the console. The full
  traceback goes to the session's `conjure.log`.
- `openai_compatible` clients leave retries to conjure (one visible
  layer), instead of the OpenAI SDK's silent ones.

### Fixed

- **`Recv` and `WaitFor` could hang an agent.**
  - `Recv()` with no arguments always returned the inbox's first
    message, often the agent's own original task, so an agent waiting
    for results looped on it.
  - `WaitFor()` waited out its whole timeout even after the reply had
    arrived, and returned old messages along with new ones.
  - Both now return only messages the agent hasn't seen, and `WaitFor`
    returns as soon as one arrives (`max_n=N` still waits for N, for
    fan-in). Sender filters accept a child's label, `parent` or
    `caller`, and an unknown name fails at once instead of waiting
    out the timeout. Passing `since_seq` still pages through the whole
    inbox.

### Removed

- The design document is no longer part of the repository.

## [0.2.0] — 2026-10-15

A browser UI, a Codex engine, agent-curated toolbase toolkits, a model
catalog with gateway support, and auditable run records.

### Added

- **Web UI.** `conjure web <config>` serves a session in the browser,
  with no tmux needed. `conjure run --web` adds it next to the tmux
  cockpit, and `conjure web --replay <session>` reopens any journaled
  session read-only, with a time scrubber.
  - Side-by-side agent chats (split and close, tmux-style), an agent
    tree with live status, an activity feed, and the permission panel.
    Approvals for agents whose chat isn't open appear as toasts.
  - Graph, timeline and file-browser views, an agent inspector, and a
    model chip on every agent.
  - Markdown tables and LaTeX in chat (vendored KaTeX, works offline).
  - A run-record panel (`r`) and a keyboard-shortcuts dialog (`?`).
    Plus a light theme, a narrow layout, and deep links.
  - Every API call needs the session token, sent in a header. The
    server binds to loopback, and the URL file is readable only by you.
    Reach a remote session through an SSH tunnel.
- **Codex engine** (`engine: codex`). Agents run on the Codex CLI under
  your ChatGPT subscription. Each turn is a `codex exec --json` run that
  resumes the agent's thread. Each agent has its own `CODEX_HOME` with
  a link to your login and nothing else of `~/.codex`. Children left on
  `auto` stay on Codex. Configure it under `codex:`, and see
  `examples/codex_agent.yaml`.
- **Agent-curated toolbase toolkits.** Agents grant toolkit slices to
  the agents they spawn (`toolkits` on `Spawn`, `Call` and combinator
  specs, in `tb activate` grammar). Grants attenuate like addresses and
  budgets: a child's toolkits must be covered by its parent's.
  - Tools: `ToolCatalog`, `GrantToolkits` (live, additive) and
    `RequestToolkits`.
  - Servers run in-process through toolbase's orchestrator, scoped to
    the agent's sandbox. Each toolkit's config is resolved against the
    session's project.
  - Configure under `toolbase:` (`authority`, `project_root`,
    `loadout`, `config`, `prestart`), plus `root.toolkits`.
- **Toolkit skills travel with grants.** Claude and Codex agents get them
  as native skills. Orchestral agents read them with `LoadSkill`.
- **Model catalog.** `ModelCatalog` lists every model an agent may
  spawn on:
  - API LLMs from your config.
  - Every model an OpenAI-compatible gateway serves.
  - Claude subscription aliases, with the exact model each one
    resolves to.
  - Codex models.

  `Spawn(model="<id>")` picks the engine for you. A `models:` policy
  (`allow`, `default`, `notes`) bounds and guides the choice.
- **OpenAI-compatible provider** (`provider: openai_compatible`) for
  model access gateways (MAG), vLLM, LiteLLM and institutional proxies.
  Set `base_url`, plus `api_key_env`, `headers` and `discover: true`.
  See `examples/gateway_agent.yaml`.
- **Run records.** Every session writes `manifest.json` at start: the
  frozen config, software and toolkit versions, and the start time. It
  also journals what each agent actually ran on: engine, exact model,
  system prompt and cost.
- **`conjure export <session>`** writes a portable, read-only record.
  - Contents: per-agent rows (`agents.jsonl`), totals, the journal, the
    event logs, and the agents' working files.
  - Paths are scrubbed, and credentials are never included.
  - `--archive` also writes a `.tar.gz`, which
    `conjure web --replay` opens.
- **Inbox notices.** Any conjure tool result can carry
  `"inbox": {"unread": N, ...}` when messages are waiting. A parent busy
  in a long turn sees its workers' results without waiting for the turn
  to end.
- `Runtime.replay(until=…)` rebuilds a session as it stood at an instant.

### Changed

- **The root's toolkit authority defaults to your active toolbase
  loadout** (what you've `tb activate`-d), not every installed toolkit.
  `toolbase.authority: all` restores the old behavior, and a toolset
  such as `[heptapod]` pins it exactly.
- Each agent's prompt names its toolkit tools exactly as its engine
  shows them, and tells it to use them rather than the underlying
  programs. `ToolCatalog` separates what you can call from what you can
  grant. The root may grant itself toolkits
  (`GrantToolkits(child="self")`).
- A child's toolkit servers start at spawn, in the background
  (`toolbase.prestart: false` turns this off).
- The `toolbase_profile` spec field is now `toolbase_loadout`. The old
  key is still accepted.
- The claude_agent engine names the exact model before the first reply,
  from the CLI's model table.
- Prompts tell agents to wait for workers through their inbox rather
  than by reading worker files, and explain how steering reaches a busy
  worker.

### Fixed

- The toolbase hook launched `toolbase serve --profile`, which toolbase
  0.12+ rejects.
- Workers that had already delivered their reply were interrupted
  mid-`Send` during `Call` / `AgentMap` cleanup. The Claude CLI
  reported this to the model as a user refusal.
- Messages an agent had already read with `Recv` were pushed to it again
  on its next turn.
- The daemon's tool registry was missing `agent_race`, `agent_ensemble`,
  `agent_critic` and `agent_supervisor`.
- The claude_agent engine registered its tool server under a name that
  didn't match its pre-approval list.
- `conjure check` ignored an LLM's `api_key_env`, and required API keys
  that a Claude or Codex root never uses.

## [0.1.2] — 2026-06-10

### Added

- **`agent_supervisor`**: supervised fan-out. It's `agent_map` with
  one-for-one restarts. Errored workers are respawned on the same item
  up to `max_restarts` times. Items that exhaust the budget come back in
  `failed` instead of sinking the whole fan-out.
- **Hierarchical cost ceilings.** `AgentSpec.budget` (USD) caps an agent
  plus its whole subtree. Budgets attenuate like capabilities.
  - Spawning under an exhausted subtree raises `BudgetExceeded` (tool
    code `budget_exceeded`).
  - Drivers skip further steps, and the parent gets a one-time
    `budget_exceeded` event.

### Changed

- **Terminate interrupts in-flight steps.** `Runtime.terminate` calls
  `engine.interrupt()`, so killing a claude_agent aborts its in-flight
  LLM call instead of draining it.
- The control-plane snapshot behind the 2 Hz UI tick takes one registry
  lock per walk, not one per node. Idle agents now cost a `stat()`, not
  a log read and parse.
- Hero banner removed pending final art.

### Fixed

- Engine errors on already-terminated agents no longer emit spurious
  `errored` supervision events.

## [0.1.1] — 2026-06-09

### Fixed

- The README hero image uses an absolute URL, so the PyPI project page
  renders it.

### Added

- Project URLs (repository, changelog) in the package metadata.

## [0.1.0] — 2026-05-20

First release: the v0.1 substrate. It provides recursive spawn, addressable mailboxes and capability
passing, with FP-style combinators on top.

### Added

- **Value types:**
  - `Address`, `Envelope` and `CapabilitySet`.
  - A thread-safe `Mailbox` with per-inbox sequencing and one `read`
    primitive.
- **Runtime:** the spawn tree, agent registry and capability sets, plus
  an append-only JSONL journal that replays the spawn tree and inbox
  contents.
- **Driver, Agent and Engine:** a per-agent thread loop around a
  pluggable `Engine`. Production engines wrap `orchestral.Agent`, and
  tests use `ScriptedEngine`.
- **Primitive tools:** `spawn`, `send`, `recv`, `wait_for`,
  `terminate`, `introduce` and `list_inbox`. Capabilities are enforced
  in the tool layer.
- **Combinator tools:**
  - The FP core: `agent_map`, `agent_fold`, `agent_filter` and
    `agent_fixed_point`.
  - Patterns on top: `agent_race`, `agent_ensemble` and
    `agent_critic`.
- **Toolbase hook:** `AgentSpec.toolbase_profile` serves a toolbase
  profile to a claude_agent child.
- **Packaging:**
  - AGPL-3.0-only, typed (`py.typed`).
  - `textual` and `libtmux` are in the `[ui]` extra, and `mcp` is
    declared directly.
- **Tests:** 121 offline tests, plus toy programs covering recursion,
  map, tree decomposition, shared state, fixed points, capability
  violations, termination cascades and replay.

### Fixed

- `Spawn`'s optional fields were marked required by orchestral's schema
  generator.

[Unreleased]: https://github.com/tonymenzo/conjure/compare/v0.2.29...HEAD
[0.2.29]: https://github.com/tonymenzo/conjure/compare/v0.2.28...v0.2.29
[0.2.28]: https://github.com/tonymenzo/conjure/compare/v0.2.27...v0.2.28
[0.2.27]: https://github.com/tonymenzo/conjure/compare/v0.2.26...v0.2.27
[0.2.26]: https://github.com/tonymenzo/conjure/compare/v0.2.25...v0.2.26
[0.2.25]: https://github.com/tonymenzo/conjure/compare/v0.2.24...v0.2.25
[0.2.24]: https://github.com/tonymenzo/conjure/compare/v0.2.23...v0.2.24
[0.2.23]: https://github.com/tonymenzo/conjure/compare/v0.2.22...v0.2.23
[0.2.22]: https://github.com/tonymenzo/conjure/compare/v0.2.21...v0.2.22
[0.2.21]: https://github.com/tonymenzo/conjure/compare/v0.2.20...v0.2.21
[0.2.20]: https://github.com/tonymenzo/conjure/compare/v0.2.19...v0.2.20
[0.2.19]: https://github.com/tonymenzo/conjure/compare/v0.2.18...v0.2.19
[0.2.18]: https://github.com/tonymenzo/conjure/compare/v0.2.17...v0.2.18
[0.2.17]: https://github.com/tonymenzo/conjure/compare/v0.2.16...v0.2.17
[0.2.16]: https://github.com/tonymenzo/conjure/compare/v0.2.15...v0.2.16
[0.2.15]: https://github.com/tonymenzo/conjure/compare/v0.2.14...v0.2.15
[0.2.14]: https://github.com/tonymenzo/conjure/compare/v0.2.13...v0.2.14
[0.2.13]: https://github.com/tonymenzo/conjure/compare/v0.2.12...v0.2.13
[0.2.12]: https://github.com/tonymenzo/conjure/compare/v0.2.11...v0.2.12
[0.2.11]: https://github.com/tonymenzo/conjure/compare/v0.2.10...v0.2.11
[0.2.10]: https://github.com/tonymenzo/conjure/compare/v0.2.9...v0.2.10
[0.2.9]: https://github.com/tonymenzo/conjure/compare/v0.2.8...v0.2.9
[0.2.8]: https://github.com/tonymenzo/conjure/compare/v0.2.7...v0.2.8
[0.2.7]: https://github.com/tonymenzo/conjure/compare/v0.2.6...v0.2.7
[0.2.6]: https://github.com/tonymenzo/conjure/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/tonymenzo/conjure/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/tonymenzo/conjure/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/tonymenzo/conjure/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/tonymenzo/conjure/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/tonymenzo/conjure/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/tonymenzo/conjure/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/tonymenzo/conjure/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/tonymenzo/conjure/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/tonymenzo/conjure/releases/tag/v0.1.0
