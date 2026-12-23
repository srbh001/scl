# SCL user guide

[← Back to the README](../README.md)

- [Chats and navigation](#chats-and-navigation)
- [Accounts](#accounts)
- [Models and flag presets](#models-and-flag-presets)
- [Remote machines](#remote-machines)
- [Copy, paste, and images](#copy-paste-and-images)
- [Configuration](#configuration)
- [How SCL works](#how-scl-works)

## Chats and navigation

Press `n` to start a chat in the selected folder, `N` to choose a folder, or
`R` to choose a remote machine. Each new chat asks for an agent/account before
launching. The selected chat supplies the folder, not the agent.

A project's name comes from its Git repository, or its folder name if it isn't
in a repository. To start SCL with a project filter:

```sh
scl -p my-project
scl -p .                 # project in the current directory
```

### Finding and folding

`f` searches open chats across all machines by title, folder, account, or agent.
Recent chats appear first. `/` filters the sidebar, while `p` cycles projects
and `P` lets you enter a project name. `:` opens the command palette.

Click or press Enter on a machine or folder heading to fold it. `h`/Left folds
or moves to the parent; `l`/Right expands or enters the group. From a chat,
`z` folds its folder and `Z` folds its machine. SCL remembers your folds.
Search and `]` open the destination's group for you.

`b` and `B` go back and forward through chats visited in this panel session.
Prefix these with `Ctrl-w` when you're inside a chat.

### Status and attention

| Indicator | Meaning |
| --- | --- |
| Spinner | Working |
| Green ● | Finished; you haven't visited yet |
| Yellow ● | Waiting for an answer or permission |
| Red ! | Usage limit reached |
| ○ | Idle |

`!` switches between the machine tree and activity view. `]` jumps to a chat
needing attention, prioritizing questions and limits over unread completions.

Visiting a finished chat clears that completion on the machine running it,
including in other connected SCL panels. Folding a group or browsing search
results doesn't mark chats as read.

### Closing, deleting, and resuming

| Key | Local chat | Remote chat |
| --- | --- | --- |
| `d` | Close; delete the row if already closed | Hide here; keep running remotely |
| `D` | Stop and remove from SCL | Stop remotely and remove from SCL |
| `x` | Same as `d` | Stop remotely |
| `H` | Show closed chats; Enter resumes | Show closed chats; Enter resumes |

`v` starts a selection. Extend it with `j`/`k` or a click, then use `d`, `D`,
`x`, or `m` (move to a project). Escape cancels selection.

Removing a chat from SCL leaves the conversation in the agent's own history.
To bring past Claude or Codex conversations into SCL:

```sh
scl import
scl import -a codex       # only Codex
scl import --all          # include conversations removed from SCL
scl resume               # list closed chats
scl resume CHAT_ID
```

`scl ls` lists open chats; `scl ls -a` includes closed ones.
**`scl kill-server` stops every chat on the local SCL server.**

## Accounts

Each account points to an agent's configuration directory. Manage the login
with the agent itself, then register that directory with SCL:

```sh
scl accounts
scl accounts work ~/.claude-work claude
scl accounts code ~/.codex-work codex
scl accounts agy ~/.gemini/antigravity-cli agy
```

For separate Claude logins, launch Claude with `CLAUDE_CONFIG_DIR` set to the
account's directory. For Codex, use `CODEX_HOME` when logging in. SCL discovers
the default Codex login and AGY installation automatically.

`A` in the sidebar sets the preferred account in the new-chat chooser. You
still choose an account for each new chat. `scl -a work` sets that preference
when opening the panel.

`a` moves an existing chat to another account of the same agent, restarting it
with its saved conversation. Answer any account-transfer prompt in the agent.
SCL doesn't switch accounts automatically when you hit a usage limit.

### Antigravity CLI

Install and sign in to `agy` on each machine where you use it, then choose its
account with `n`. SCL tracks and resumes AGY chats started through SCL.
Importing older conversations with `scl import` supports Claude and Codex.

AGY manages authentication through `agy login`. Extra SCL profiles can supply
settings and environment variables; they don't create separate Google logins.

### DeepSeek and other providers

`scl deepseek` asks for your API key and sets up a Claude Code account using
DeepSeek. Its environment settings live in `~/.scl/env/deepseek`.

For another Anthropic-compatible provider, register a Claude account and put
its environment variables in `~/.scl/env/ACCOUNT`, one `KEY=VALUE` per line.
These can include `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, and
`ANTHROPIC_MODEL`. Keep this file private with `chmod 600`.

## Models and flag presets

After choosing an account, choose flags for the new chat. Pick `none`, select
a saved preset, or use **type flags…** to enter flags such as `--model MODEL`.
Space selects several entries to combine. Model names and supported flags
depend on the chosen agent.

A preset can have different flags for each agent:

```sh
scl presets
scl presets plan claude='--permission-mode plan' agy='--mode plan'
scl presets fast --model haiku          # Claude only
scl presets -a codex low -c model_reasoning_effort=low
scl presets rm fast
```

Typing `name=--flags` in the flags prompt also saves a preset. Remote chats
use the remote machine's presets. Presets live in `~/.scl/presets.tsv` and
also work on the command line: `scl new --flags=@plan`.

Flags stay with a chat when you resume it or switch accounts. To skip the
flags chooser, set `ask_flags=off` in `~/.scl/config`; the agent/account chooser
still appears.

## Remote machines

```sh
scl remote add work user@server
scl remote ls
scl remote unhide work    # restore chats hidden with d
scl remote rm work        # disconnect this machine from the local list
```

SSH aliases work too: `scl remote add work my-ssh-alias`. Key or SSH-agent login
must already work. SCL uses your normal SSH host verification.

Setup copies SCL to `~/.scl-src` and links `~/.local/bin/scl` on the remote,
replacing an existing SCL link there. The remote needs its own tmux, Python,
and agent logins. Its accounts appear when you create a chat there.

SCL normally syncs its code to connected machines when their versions differ.
Set `auto_update=off` to disable that background sync; `scl update` still
updates the local checkout and connected machines explicitly.

Agent credentials stay on their machines. Images are uploaded when attached;
files are downloaded when you Ctrl-click them. See the
[remote protocol](PROTOCOL.md) for details.

## Copy, paste, and images

Drag over text in a chat to copy it, then paste with your terminal's usual
shortcut. For keyboard selection, press `Ctrl-w [`, move with Vim keys, press
`v` to start selecting, then `y` to copy.

To select with the terminal itself, hold Option in iTerm2 or Fn in Terminal.app
while dragging. That selection can span both panes.

If remote text copying doesn't work in iTerm2, enable **Settings → General →
Selection → Applications in terminal may access clipboard**. Remote copying
uses OSC 52, which Apple Terminal.app doesn't support.

### Opening links and files

**Ctrl-click** a link or file path inside a chat. Web pages open in your browser;
Markdown and text documents open in your default app. PDFs and images are saved
to `~/Downloads`. Remote files are fetched from the clicked chat's machine first.
Text documents fetched from a remote are local copies: editing one doesn't
change the original on the server.

In iTerm2, enable **Report ctrl-click to apps instead of opening menu**, and keep
**Profiles → Terminal → Report mouse clicks & drags** enabled.
See [iTerm2's mouse settings](https://iterm2.com/help/).

Run SCL on your laptop so it can open your apps and save files there. Use
`scl remote add` for remote files; SCL can't resolve files inside a plain SSH tab.
Visible paths and Markdown links work with tmux 3.2+. Links whose destination is
hidden behind a label need tmux 3.4+ on the laptop and any remote involved.

Relative paths use the chat's working directory. File citations such as
`notes.md:42` open the file; the default app chooses the starting position.
Downloads run in the background, have a 100 MiB limit, and never replace an
existing file. A duplicate gets a numbered name such as `report (1).pdf`.
Set `SCL_DOWNLOAD_DIR` before starting SCL to choose a different download folder.

### Images

Press `i` on a sidebar chat or `Ctrl-w i` inside the displayed chat to attach a
clipboard image. SCL inserts the saved path without pressing Enter. If you
switch chats during the upload, it still goes to the original destination.

- Run SCL on the machine whose clipboard you want to read. A panel running
  over SSH can't read your laptop's clipboard.
- macOS uses built-in tools. Linux needs `wl-paste` or `xclip` and a desktop session.
- The agent chat must already be running. Images are limited to 25 MiB.
- Files remain in `~/.scl/attachments/CHAT_ID/` on the chat's machine, so later
  turns can still reference them.

To attach a saved PNG:

```sh
scl attach-image CHAT_ID --file /path/to/image.png
```

## Configuration

Edit `~/.scl/config`, then reopen SCL. Useful settings include:

```ini
leader=C-w
sidebar_width=34
ask_flags=on
auto_update=on
```

`claude_cmd`, `codex_cmd`, and `agy_cmd` set the command used for each agent.
Extra tmux settings go in `~/.scl/tmux.extra.conf`.

### Terminal tabs

`t` opens a terminal in the selected folder; `T` lets you choose a local or
remote folder. `c` starts a tracked agent in the terminal after asking for an
account. `S` opens a plain SSH tab.

To track agents you launch by typing their commands, add this to `~/.zshrc` or
`~/.bashrc`:

```sh
[ -n "$SCL_ID" ] && eval "$(scl shell-init)"
```

It takes effect only inside SCL terminal tabs and supports Claude, Codex,
and AGY. Restart the shell after adding it.

## How SCL works

SCL uses a private tmux server (`tmux -L scl`), separate from your usual tmux.
Each chat stays in its own pane; SCL brings it into view when you open it.
Chat records are stored in `~/.scl/sessions.tsv`.

Claude and Codex report status through hooks supplied at launch. Codex may ask
you to trust those hooks on first use. AGY reports through a per-session title
command. SCL also reads agent screens to recognize activity and prompts.

SCL keeps `~/.scl` private to your user. Hooks record status and a short first
prompt excerpt as a provisional chat title; replies aren't stored. Provider
API keys in `~/.scl/env/` are stored as plain text with private permissions and
passed to agents through their environment.

To run the regression tests from the repository:

```sh
python3 -m unittest discover tests
```
