<p align="center">
  <img src="docs/scl.svg" alt="scl: a side panel listing agent chats with status bullets, next to the selected chat" width="820">
</p>

# scl

A side panel for many agent chats in one terminal. The left pane lists your
chats with a status bullet; the right pane is the chat you picked. Chats keep
running when you look at another one or quit the panel.

Needs `tmux` (3.2+), `python3` (3.8+, standard library only) and `claude`.

## Install

    ln -s "$PWD/bin/scl" ~/.local/bin/scl

## Use

    scl                    # every project, chats grouped by project
    scl -p terraview       # only that project's chats
    scl -p .               # only the project of the current directory
    scl -a claude2         # new chats start on the claude2 login
    scl ls [-p PROJECT] [-a]   # list chats (-a includes closed ones)
    scl resume [-p PROJECT] [ID]   # list closed chats, or reopen one
    scl import             # add past Claude conversations as closed chats
    scl accounts           # show logins; `scl accounts NAME DIR` adds one
    scl update             # git pull here, then push the same code to every remote
    scl kill-server        # stop every chat

### Keys

In the panel: `j`/`k` or the mouse wheel move, `enter` or a click opens, `n`
new Claude chat in the same folder, `N` new chat in a directory, `t` terminal
tab, `c` start Claude in that terminal, `S` ssh, `r` rename, `d` close, `a` move the chat to
another account, `A` account for new chats, `p`/`P` project filter, `m` move
the chat to a project, `/` filter, `H` closed chats, `?` help, `q` quit.

From anywhere, the leader (`C-w` by default) then: `w` panel <-> chat,
`j`/`k` next/previous chat, `n` new chat, `t` new terminal, `c` start Claude
in the terminal you are in, `a` switch account, `z` hide the
panel, `[` scroll, `q` quit, `backspace` send a real `C-w`.

A chat's project is the git repository its directory is in (else the folder
name). `n` starts a chat in the project of the selected chat; `N` asks for a
directory, which is how a new project appears.

Starting a Claude chat (`n`, `N`, `R`) asks for extra `claude` flags first, for
example `--dangerously-skip-permissions` or `--model opus`. The box is
prefilled with what you typed last time; `enter` starts the chat, `ctrl-u`
clears the box. The flags are kept with the chat, so they still apply when it
is resumed or moved to another account. Set `ask_flags=off` in `~/.scl/config`
to skip the question. Flags that should apply to every chat can go in
`claude_cmd` there instead.

A terminal tab is a normal shell. `cd` wherever you like, then leader `c` (or
type `scl claude`) starts Claude there with full tracking; the tab moves to
that folder's project. When Claude exits you are back at the shell and the
conversation is kept as a closed chat.

The tag on each row (`c1`, `c2`, ...) is the account the chat runs on. New
chats use the account shown top right; `A` changes it and it is remembered.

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

Everything the panel asks (flags, a new name, which account, "close this
chat?", the key list) appears as a float in the middle of the window. Only the
`/` filter is typed in the panel itself, because it narrows the list as you
type. With tmux 3.3 or newer the floats have rounded borders; on 3.2 they use
tmux's plain frame.

Change the leader, panel width or the claude command in `~/.scl/config`.

### Bullets

| bullet | meaning |
| --- | --- |
| spinner | working |
| green ● | finished, you have not looked yet |
| yellow ● | asked you something (permission, question, dialog) |
| red ! | hit a usage limit |
| ○ | idle |

## How it works

- One private tmux server (`tmux -L scl`), separate from your own tmux. Each
  chat is a pane; opening a chat swaps its pane into the right-hand slot.
- Local Claude chats report status through Claude Code hooks, passed with
  `--settings ~/.scl/hooks-settings.json`. Your own settings are not edited.
- Every chat's screen is also read once a second. That is what makes shell and
  ssh chats work: an agent running on a remote machine still draws "esc to
  interrupt" or a permission prompt in the local pane, and sets the pane title,
  so nothing has to be installed on the remote.
- `~/.scl/sessions.tsv` has one row per chat: id, project, account, kind, title,
  directory, Claude session id, timestamps, open/closed. Closed chats stay
  there so they can be resumed.

## Other machines

    scl remote add prod user@prod.example.com   # NAME, then any ssh target
    scl remote ls
    scl remote rm prod
    scl remote unhide prod                      # bring back chats you hid

`remote add` copies scl to the remote (`~/.scl-src`, linked from
`~/.local/bin/scl`). The remote needs tmux, python3 and its own logged-in
`claude`. After that the remote's chats appear in your panel under
`prod:project`, with the same bullets.

- `enter` attaches to the chat over ssh. `n` on a remote chat starts another in
  the same folder there; `N` then `prod:/some/dir` starts one anywhere.
- `a` switches between the remote's own accounts.
- `d` hides the chat in your panel and leaves it running on the remote. `x`
  stops it on the remote.

`R` (or leader `r`) starts a Claude chat on a remote: pick the machine, then
the folder in a popup. `N` uses the same popup for local folders: type to
filter, `enter` goes into the highlighted folder, `enter` on "use this folder"
chooses it, backspace goes up.

Remotes stay on your version: when the panel sees a remote running different
scl code it pushes its own copy there (set `auto_update=off` in `~/.scl/config`
to stop that). `scl update` does it by hand after a `git pull`.

Each machine keeps its own logins, chats and files. scl only reads the remote's
chat list and sends it commands over ssh; no credentials or conversations move
between machines. Chats keep running on the remote if your connection drops. The
exact exchange is in [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Accounts

`~/.scl/accounts.tsv` maps a name to a Claude config directory. Each one is a
normal `claude` login made with `CLAUDE_CONFIG_DIR=<dir> claude`, which is the
way Claude Code documents running several accounts side by side.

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
- scl never reads Claude credentials. `scl accounts` reads only the login email
  from each config directory.
- Hooks record a status and the first 60 characters of a chat's first prompt
  (as a provisional title). Replies are not stored.
- What a remote sends back is treated as untrusted: ids, statuses and account
  names are checked, text is stripped of control characters, and it is never
  used to build a local command.
- ssh host key checking is left at your ssh defaults. One connection per remote
  is kept open for 5 minutes after last use (`~/.scl/cm-*`).
- `scl remote add` replaces `~/.local/bin/scl` on the remote.
