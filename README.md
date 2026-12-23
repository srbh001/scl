<p align="center">
  <img src="docs/scl.svg" alt="SCL: agent chats in a sidebar beside the selected conversation" width="820">
</p>

# scl

All your agent chats in one terminal. Switch between Claude Code, Codex, and
Antigravity CLI (`agy`), on your laptop or over SSH. Chats keep running when
you switch away or close SCL.

## Get started

You'll need **tmux 3.2+**, **Python 3.8+**, and at least one agent installed and
signed in. SCL has no Python dependencies to install.

```sh
git clone https://github.com/srbh001/scl.git
cd scl
mkdir -p ~/.local/bin
ln -s "$PWD/bin/scl" ~/.local/bin/scl
export PATH="$HOME/.local/bin:$PATH"
scl
```

Keep `~/.local/bin` on your `PATH` in your shell configuration.

Press **`n`** to start a chat. Pick the agent/account, then choose flags or a
model preset. **`N`** lets you choose a different folder first.

## Get around

The sidebar groups chats by machine and folder. Click a heading or press Enter
on it to fold it. Use `j`/`k`, arrow keys, or the mouse to browse; Enter opens a
chat. Press `!` for an activity view, with chats needing your attention first.

**Ctrl-click** a link or file to open it on your laptop; PDFs and images go to
Downloads. [iTerm2 setup](docs/GUIDE.md#opening-links-and-files).

Inside a chat, shortcuts start with **Ctrl-w**, followed by the next key.

| Action | In the sidebar | Inside a chat |
| --- | --- | --- |
| Switch between sidebar and chat | `Ctrl-w w` | `Ctrl-w w` |
| New chat | `n` | `Ctrl-w n` |
| Find a chat across all machines | `f` | `Ctrl-w p` |
| Search commands | `:` | `Ctrl-w Space` |
| Next chat needing attention | `]` | `Ctrl-w ]` |
| Back / forward | `b` / `B` | `Ctrl-w b` / `Ctrl-w B` |
| Attach a clipboard image | `i` | `Ctrl-w i` |
| Toggle full screen | `Ctrl-w F` | `Ctrl-w F` |
| Quit SCL, keep chats running | `q` | `Ctrl-w q` |

Press **`?`** in the sidebar for all shortcuts. Finished chats stay marked unread
until you visit them; they won't notify you again for the same completion.
A chat where you typed something and left without sending it shows
**✎ draft** until you send or clear it.

## Connect another machine

```sh
scl remote add work user@your-server
```

The server needs tmux, Python, and a signed-in agent. SCL installs itself there
and adds that machine's chats to your sidebar. Press **`R`** to start a remote
chat, or **`n`** on an existing one to start another in the same folder.

Each machine uses its own agent accounts. Remote chats keep running if your
connection drops.

## Share a screenshot

Copy an image, then press **`Ctrl-w i`** in the chat. On Mac,
**Control-Command-Shift-4** captures a screenshot to the clipboard.

SCL saves the image on the chat's machine and inserts its path into your draft.
Add your instructions and send when ready. Run SCL on your laptop to use its
clipboard, including for remote chats.

## Update

```sh
scl update
```

This updates SCL locally and on connected machines. Reopen SCL afterward.

## More

- [User guide](docs/GUIDE.md) — accounts, models and presets, copy/paste, closed chats, configuration.
- [Remote protocol](docs/PROTOCOL.md) — how SCL communicates over SSH.
- Inspired by [Rex](https://www.superlogical.com/rex/) and [LazyVim](https://www.lazyvim.org/).

[MIT license](LICENSE).
