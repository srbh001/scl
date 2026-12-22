<p align="center">
  <img src="docs/scl.svg" alt="scl: a side panel listing agent chats with status bullets, next to the selected chat" width="820">
</p>

# scl

A side panel for many agent chats in one terminal. The left pane lists your
chats with a status bullet; the right pane is the chat you picked. Chats keep
running when you look at another one or quit the panel.

Needs `tmux` (3.2+), `python3` (3.8+, standard library only), and an agent:
`claude`, `codex`, or Antigravity CLI (`agy`). DeepSeek chats run through
`claude` with a DeepSeek API key.

## Install

    ln -s "$PWD/bin/scl" ~/.local/bin/scl

## Use

    scl                    # every project, machines, then folders, then chats
    scl -p terraview       # only that project's chats
    scl -p .               # only the project of the current directory
    scl -a claude2         # highlight claude2 in the new-chat chooser
    scl ls [-p PROJECT] [-a]   # list chats (-a includes closed ones)
    scl resume [-p PROJECT] [ID]   # list closed chats, or reopen one
    scl import             # add past Claude and Codex conversations as closed chats
    scl accounts           # show logins; `scl accounts NAME DIR [codex]` adds one
    scl deepseek           # add an account that runs Claude Code on DeepSeek
    scl presets            # named flags, one name for every agent (see below)
    scl update             # git pull here, then push the same code to every remote
    scl kill-server        # stop every chat

### Keys

In the panel: `j`/`k` or the mouse wheel move, `enter` or a click opens, `n`
new chat in the same folder, `N` new chat in a directory, `t` terminal
tab, `T` terminal in a folder you pick or on a remote machine, `c` start the agent in that terminal, `S` ssh, `r` rename, `d` close, `D` delete, `v` select several, `a` move the chat to
another account, `A` preferred account in the chooser (Claude, Codex, AGY, DeepSeek), `p`/`P` project filter, `m` move
the chat to a project, `/` filter, `H` closed chats, `?` help, `q` quit.

From anywhere, the leader (`C-w` by default) then: `w` panel <-> chat,
`j`/`k` next/previous chat, `n` new chat, `t` new terminal, `c` start Claude
in the terminal you are in, `a` switch account, `F` full mode (the chat
fills the window; `F` again brings the panel back), `[` scroll, `q` quit, `backspace` send a real `C-w`.

### Find chats and get around

The default sidebar groups chats by machine (local first, then other machines
alphabetically), with folders nested alphabetically underneath. Combined project
labels keep the `machine:folder` format.

Machine headings are blue and folder headings are cyan. Click a heading or
select it with `j`/`k` and press Enter to fold or expand it. `h`/Left goes to
the parent or folds a heading; `l`/Right expands it or enters its children.
From a chat, `z` folds its folder and `Z` folds its machine. Fold choices
survive reopening SCL. Folded headings keep working, unread, and attention
counts visible; folding does not mark chats as visited.

Search, back/forward and `]` reveal the destination's machine and folder.
Number shortcuts and visual selection operate only on visible chats. Pressing
`n` on a folder uses that folder and its machine, with the usual harness chooser.

The sidebar separates workspace context, grouped chats, selection details and
a bottom status line. Each chat reserves space for its status; the selected
chat's account, directory and flags appear below the list. A left rail marks
selection, while `‹` identifies the chat currently displayed. The status line
shows the current interaction mode, machine and position in the list.

Scrolling stays still until the selection reaches an edge. Only changed screen
rows are repainted, with keyboard feedback drawn before background status
polling. Blue/cyan accents follow your terminal palette; 256-colour terminals
use subdued dark surfaces for selection, popups and the status line. No special
font is required.

Search windows use compact rows, highlighted matching text, shortcut labels and
a separate area for the selected result's details. Their layout and the sidebar
take cues from [LazyVim's UI](https://www.lazyvim.org/plugins/ui).

| In the panel | From inside a chat | Action |
| --- | --- | --- |
| `f` | `C-w p` | Find an open chat across all machines |
| `:` | `C-w Space` | Search commands |
| `!` | Command palette → activity | Toggle activity / machine tree |
| `]` | `C-w ]` | Open the next chat needing attention |
| `b` / `B` | `C-w b` / `C-w B` | Back / forward through visited chats |

The chat finder searches titles, machines, directories, accounts and harnesses.
Recent chats appear first before you type; matching titles rank above matching
metadata. Type words in any order, use arrows to choose, Enter to open, and
Escape to cancel. Browsing results does not mark completions as visited. The
finder and next-attention shortcut also reach chats outside your project filter.

Activity view groups chats into **Needs you**, **Finished · unread**, **Working**,
**Idle**, and **Offline · cached** (plus closed chats when `H` is enabled).
New panels start with the machine tree; `!` switches to activity for that panel. `]` prioritizes questions and usage
limits, then unread completions; offline chats are skipped. Back/forward history
lasts for the current panel session and skips closed or hidden chats.

The command palette exposes navigation, new chats and terminals, project filters,
remote refresh, full-screen mode and help. Creating a chat through it still asks
for the harness/account and flags. These navigation patterns are inspired by
[Rex's Go to Anything, command palette and activity actions](https://www.superlogical.com/rex/docs/reference/mac-actions).

A chat's project is the git repository its directory is in (else the folder
name). `n` starts a chat in the project of the selected chat; `N` asks for a
directory, which is how a new project appears.

Every new chat (`n`, `N`, or `R`) first asks which harness/account to use,
even with one configured account or `ask_flags=off`. The menu shows each
account alongside its harness (Claude, Codex, or AGY). Canceling starts nothing.
Then choose flags or a model preset; `--model MODEL` can be entered under
`type flags…`. The selected chat supplies the folder, not the harness.

Remote chats use the accounts on their own machine; the local `A` preference
does not choose the remote agent. Starting an agent with `c` in a terminal
also asks for an account.

Starting a chat then asks which flags it gets, as a menu:

- `none`
- your named presets: first the ones that work with every agent (highlighted),
  then the ones only this account's agent has
- flags you typed by hand lately
- `type flags…`

`enter` takes the line you are on (it starts on the one you used last) and a
number key picks directly. `space` ticks several lines to combine them, and
`type flags…` adds typed flags to whatever is ticked.

A preset is one name that means the right thing for each agent, and for a
single account when that account needs its own:

    scl presets yolo claude=--dangerously-skip-permissions \
                     codex=--dangerously-bypass-approvals-and-sandbox \
                     deepseek='--dangerously-skip-permissions --model deepseek-v4-pro'
    scl presets fast --model haiku          # for Claude accounts only
    scl presets -a codex low -c model_reasoning_effort=low
    scl presets rm fast

`yolo` then starts a Claude, Codex or DeepSeek chat without permission prompts,
whichever account is selected. Remote chats use the chosen remote agent's
presets, so choosing Codex does not send Claude flags. scl starts with `yolo`
(Claude and Codex) and `plan` (Claude). They live in `~/.scl/presets.tsv`: name, where (an agent or
an account), flags. In the menu, typing `fast=--model haiku` under
`type flags…` also saves a preset. Presets work outside the menu as
`scl new --flags=@yolo` and `scl claude @yolo`.

The flags are kept with the chat, so they still apply when it is resumed or
moved to another account; the row shows them as `@yolo`. Set `ask_flags=off`
in `~/.scl/config` to skip the question. Flags that should apply to every chat
can go in `claude_cmd` or `codex_cmd` there instead.

### Closing and deleting

- `d` closes a running chat (it asks first). On a chat that is already closed
  it deletes the row at once.
- `D` deletes a chat in one go: closes it if it is running and drops the row.
- `v` starts selecting; `j`/`k` (or a click) extend the selection, and `d`,
  `D`, `x` or `m` (move to a project) then apply to all of it. `esc` stops.
- For a chat on a remote machine `d` only hides it here; `x` or `D` stops it
  there.

Deleting only removes the chat from scl. The conversation stays in Claude's or
Codex's own history. `scl import` leaves out what you deleted;
`scl import --all` brings it back. `scl import -a codex` imports one agent or
account only.

A terminal tab is a normal shell. `cd` wherever you like, then leader `c` (or
type `scl claude`, or `scl codex`) starts the agent there with full tracking; the tab moves to
that folder's project. When Claude exits you are back at the shell and the
conversation is kept as a closed chat.

The tag on each row (`c1`, `c2`, ...) is the account the chat runs on. The
account shown top right is initially highlighted in the local new-chat chooser;
`A` changes that preference. New chats still ask every time.

### Copy and paste

Drag over text in a chat with the mouse; on release it is copied to the system
clipboard. Paste with your terminal's usual paste key. From the keyboard:
leader `[`, move with vim keys, `v` to start selecting, `y` to copy.

On macOS this uses `pbcopy`. For remote chats, and on Linux without a clipboard
program, the copy goes through the terminal itself (OSC 52), so the terminal
must allow it: in iTerm2 turn on Settings > General > Selection > "Applications
in terminal may access clipboard". Apple's Terminal.app does not support it.

To select with your terminal instead of scl, hold Option (iTerm2) or Fn
(Terminal.app) while dragging; that selection spans both panes.

### Image attachments

Copy a screenshot to your clipboard (on Mac: Control-Command-Shift-4), then
press `i` on a chat in the sidebar, or leader `i` (`Ctrl-w i` by default)
from the chat. The command palette also has **Attach clipboard image**.
The leader shortcut uses the displayed chat, even if another row is highlighted.

SCL saves the image on the chat's machine and pastes its path into the draft.
For remote chats it uploads over SSH first. Add your instructions and send when
ready; SCL does **not** press Enter. Uploads run in the background. If you move
to another chat during an upload, the image still goes to the original chat.

Run SCL on your Mac to use the Mac clipboard; an SCL panel running over SSH
cannot read the laptop's clipboard. macOS uses built-in tools, including TIFF
to PNG conversion. Linux supports `wl-paste` or `xclip` with a desktop session.
Images must fit within 25 MiB. The chat must already be running an agent.
Use `scl update` to update both the local panel and its remotes, then reopen SCL.

Files stay in `~/.scl/attachments/CHAT_ID/` on the owning machine so the agent
can keep reading them. To attach a saved PNG instead of the clipboard:

    scl attach-image CHAT_ID --file /path/to/image.png

Everything the panel asks (flags, a new name, which account, "close this
chat?", the key list) appears as a float in the middle of the window. Only the
`/` filter is typed in the panel itself, because it narrows the list as you
type. With tmux 3.3 or newer the floats have rounded borders; on 3.2 they use
tmux's plain frame.

Change the leader, panel width or the `claude_cmd`, `codex_cmd`, and `agy_cmd` commands in
`~/.scl/config`.

### Antigravity CLI (AGY)

Install and sign in to `agy` on each machine where it will run. SCL discovers
it when `agy` is on PATH or `~/.gemini/antigravity-cli` exists. You can also
register it explicitly:

    scl accounts agy ~/.gemini/antigravity-cli agy
    scl agy                     # from an SCL terminal tab
    scl presets plan agy='--mode plan'
    scl presets fast agy='--model YOUR_MODEL'

Press `n` and choose the AGY account. AGY supports the same local/remote chat
flow and flag presets. `scl shell-init` includes `agy` tracking; restart your
shell or evaluate it again to pick up the new function. Login, update, models,
server management, and headless AGY calls pass through normally.

SCL uses AGY's per-session `--settings` title command to receive its conversation
ID, title, and live state. This leaves global AGY hooks and settings files alone.
Closing and reopening an SCL chat resumes its recorded `--conversation` ID.
Repeated idle reports do not generate another finished notification.

AGY authentication remains managed by AGY (`agy login`). Additional SCL AGY
profiles can supply a `settings.json` directory and account environment settings;
they do not create separate Google logins. Existing-conversation import remains
available for Claude and Codex; AGY conversations started in SCL are tracked
and resumable directly.

References: [AGY CLI flags](https://antigravity.google/docs/cli/reference/),
[title scripts](https://antigravity.google/docs/cli/title/),
[state payload](https://antigravity.google/docs/cli/statusline/).

### Bullets

| bullet | meaning |
| --- | --- |
| spinner | working |
| green ● | finished, you have not looked yet |
| yellow ● | asked you something (permission, question, dialog) |
| red ! | hit a usage limit |
| ○ | idle |

Finished notifications belong to the machine running the chat. Opening and
focusing a finished chat acknowledges that completion there; the visit survives
closing/reopening SCL and is reflected in other connected panels. A later
completion still appears as unread. Remote visits clear immediately in the
panel and are sent in the background, with retries saved on disk if the
connection drops. Remote machines need the updated SCL code (normally copied
by automatic sync). Existing asking/permission indicators remain visible until
resolved.

## How it works

- One private tmux server (`tmux -L scl`), separate from your own tmux. Each
  chat is a pane; opening a chat swaps its pane into the right-hand slot.
- Local Claude chats report status through Claude Code hooks, passed with
  `--settings ~/.scl/hooks-settings.json`. Your own settings are not edited.
- Codex chats report through Codex's hooks in the same way, passed with `-c`
  on its command line.
- If you type `claude` or `codex` (or an alias of them) into a terminal tab
  yourself, scl notices by the program running in the tab: the row takes the
  agent's title and shows `claude` instead of `terminal`, and goes back to
  `term <folder>` when the agent exits. Such a chat has no hooks, so its state
  is read off the screen, a second or two behind. To give hand-typed chats
  hooks as well, add this line to `~/.zshrc` or `~/.bashrc`:

      [ -n "$SCL_ID" ] && eval "$(scl shell-init)"

  It only does anything inside scl's terminal tabs. There, `claude` and
  `codex` (and aliases such as `claude2` that set `CLAUDE_CONFIG_DIR`) start
  as tracked chats on the matching account, with your flags passed through.
  `claude -p`, `claude mcp ...` and the like run untouched.
- Screen reading is checked against saved screens of the real agents:
  `python3 -m unittest discover tests`.
- Every chat's screen is also read once a second. That is what makes shell and
  ssh chats work: an agent running on a remote machine still draws "esc to
  interrupt" or a permission prompt in the local pane, and sets the pane title,
  so nothing has to be installed on the remote.
- `~/.scl/sessions.tsv` has one row per chat: id, project, account, kind, title,
  directory, session id, timestamps, open/closed. Closed chats stay
  there so they can be resumed.

## Other machines

    scl remote add prod user@prod.example.com   # NAME, then any ssh target
    scl remote ls
    scl remote rm prod
    scl remote unhide prod                      # bring back chats you hid

`remote add` copies scl to the remote (`~/.scl-src`, linked from
`~/.local/bin/scl`). The remote needs tmux, python3 and its own logged-in
`claude`, `codex`, and/or `agy`. After that the remote's chats appear in your panel under
`prod:project`, with the same bullets.

- `enter` attaches to the chat over ssh. `n` on a remote chat starts another in
  the same folder there; `N` then `prod:/some/dir` starts one anywhere.
- `a` switches between the remote's own accounts.
- `d` hides the chat in your panel and leaves it running on the remote. `x`
  stops it on the remote.

`R` (or leader `r`) starts an agent chat on a remote: pick the machine, then
the folder in a popup, its agent/account, and flags. `N` uses the same popup
for local folders: type to filter, `enter` goes into the highlighted folder, `enter` on "use this folder"
chooses it, backspace goes up.

Remotes stay on your version: when the panel sees a remote running different
scl code it pushes its own copy there (set `auto_update=off` in `~/.scl/config`
to stop that). `scl update` does it by hand after a `git pull`.

Each machine keeps its own logins, chats and files. scl only reads the remote's
chat list and sends it commands over ssh. Explicit image attachments are uploaded
to the chat's machine; no credentials or conversations move between machines.
Chats keep running on the remote if your connection drops. The
exact exchange is in [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Accounts

`~/.scl/accounts.tsv` has one login per line: a name, a config directory and
the agent (`claude` or `codex`). `A` in the panel picks the account new chats
use, and the account decides which agent runs.

- **Claude.** Each one is a normal `claude` login made with
  `CLAUDE_CONFIG_DIR=<dir> claude`, which is the way Claude Code documents
  running several accounts side by side. `scl accounts work ~/.claude-work`
  adds it.
- **Codex.** A Codex login in `~/.codex` is added by itself as `codex`. More
  logins are `CODEX_HOME=<dir> codex login`, then
  `scl accounts codex2 <dir> codex`. The first time a Codex account starts
  under scl, Codex shows "Hooks need review": choose "Trust all and continue",
  once per login. Those hooks only tell scl when Codex starts, works, asks and
  finishes. If you decline, the chat still works and scl reads its state off
  the screen, but it cannot be resumed from scl.
- **DeepSeek.** `scl deepseek` asks for your DeepSeek API key and adds an
  account named `deepseek`. Its chats are Claude Code talking to DeepSeek's
  Anthropic-compatible API, with the variables DeepSeek's guide gives. The key
  and model names live in `~/.scl/env/deepseek`, readable only by you; edit
  that file to change models.
- **Any other provider with an Anthropic-compatible API** works the same way:
  `scl accounts NAME DIR`, then put `KEY=VALUE` lines (`ANTHROPIC_BASE_URL`,
  `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_MODEL`, ...) in `~/.scl/env/NAME` and
  `chmod 600` it.

A chat can move between accounts of the same agent only, so a Claude chat can
go to another Claude login or to DeepSeek, and a Codex chat to another Codex
login.

`a` restarts the selected chat under another login with `--resume`. Claude Code
then shows "This session belongs to another account"; choose "Copy to ... and
continue". scl does not answer that for you and never rotates accounts on its
own.

On terms of service, as read in December 2026:

- One person holding several paid subscriptions is not prohibited, and separate
  config directories are the documented way to use them. Nothing in the terms
  explicitly approves switching accounts to get past a usage limit, so that
  part is tolerated, not guaranteed.
- Several people using one Pro/Max login is prohibited: the Consumer Terms say
  you may not share account credentials or "make your Account available to
  anyone else". scl therefore organises chats by project, not by person. Each
  person should use their own subscription, or a Team/Enterprise seat.

## License

MIT, see [LICENSE](LICENSE).

## Security notes

- `~/.scl` is kept readable and writable by its owner only. It holds the hook
  command Claude Code runs, the tmux config, chat titles and ssh connection
  sockets.
- scl never reads Claude or Codex credentials. `scl accounts` reads only the
  login email from a Claude config directory and whether a Codex one has a
  login.
- An API key given to `scl deepseek` is stored in `~/.scl/env/<account>`
  (mode 600) in plain text. It is handed to the agent through its environment,
  not on a command line, and is never sent to another machine.
- Hooks record a status and the first 60 characters of a chat's first prompt
  (as a provisional title). Replies are not stored.
- What a remote sends back is treated as untrusted: ids, statuses and account
  names are checked, text is stripped of control characters, and it is never
  used to build a local command.
- ssh host key checking is left at your ssh defaults. One connection per remote
  is kept open for 5 minutes after last use (`~/.scl/cm-*`).
- `scl remote add` replaces `~/.local/bin/scl` on the remote.
