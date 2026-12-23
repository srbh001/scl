# How scl talks to another machine

scl on your machine (the **local** side) shows and controls chats that run on
another machine (the **remote** side). This page describes exactly what passes
between them.

## The idea

- Both machines run the same scl. The remote keeps its own tmux server, its own
  Claude logins, its own hooks and its own `~/.scl/sessions.tsv`.
- The local side runs `scl` commands over SSH and reads their output. Remote
  SCL resolves and reads requested files using your remote login.
- SCL copies its own code at setup and update. Explicit clipboard image
  attachments are uploaded to the owning machine. Ctrl-clicking a remote file
  downloads it to the panel machine. Agent credentials and conversation history
  are not synchronized.
- There is no daemon and no open port. Everything rides on ssh, so access is
  whatever your ssh access already is.

## Transport

Every request is one ssh command:

    ssh -o ControlMaster=auto -o ControlPath=~/.scl/cm-%C -o ControlPersist=300 \
        -o ConnectTimeout=8 -o BatchMode=yes -- TARGET \
        'PATH="$HOME/.local/bin:$PATH" scl <command> <args>'

- `ControlMaster` keeps one connection per remote open and reuses it, so a
  request costs a few milliseconds instead of a full ssh login. It closes 5
  minutes after last use.
- `BatchMode=yes` means ssh never stops to ask for a password. Key or agent
  login must already work. Attaching to a chat does not use `BatchMode`.
- `--` stops a target from being read as an ssh option.
- Host key checking is whatever your ssh configuration says.

## Setup (`scl remote add NAME TARGET`)

1. The name and target are checked (a name is letters, digits, `.`, `_`, `-`;
   a target may not start with `-`) and saved in `~/.scl/remotes.tsv`.
2. The local scl packs its own `bin/` and `scl/` folders with tar and pipes
   them to the remote, which unpacks them into `~/.scl-src` and links
   `~/.local/bin/scl` to it. Both sides therefore run the same version.
3. The remote reports any of `tmux`, `python3`, `claude` it cannot find.
4. The local side runs `scl accounts` there and prints the result.

Updates use the same step. When the fingerprint in a `dump` reply differs from
the local code, the local panel repeats step 2 once (unless `auto_update=off`),
and `scl update` repeats it for every remote. The local copy is always the one
that wins.

## Requests

| Request | Sent when | Effect on the remote | Reply |
| --- | --- | --- | --- |
| `scl dump` | every 3 seconds | tidies its own records (see below) | the chat list |
| `scl new -d DIR [-a ACCOUNT] [--shell]` | `n`, `N`, `R`, `t` | starts a chat in `DIR` | the new chat id |
| `scl _read-file ID -- PATH` | Ctrl-clicking a remote file | reads a regular file relative to the owning chat | one JSON header line (`name`, `size`), then exactly `size` bytes |
| `scl _receive-image ID` | image attachment | saves PNG bytes from stdin and pastes the saved path into the running agent | JSON with owner `id` and absolute `path` |
| `scl attach ID` | opening a chat | shows that chat in the ssh terminal | the live screen |
| `scl switch ID ACCOUNT` | `a` | restarts the chat under another of the remote's logins | nothing, or an error |
| `scl close ID` | `x` | stops the chat | nothing, or an error |
| `scl accounts` | setup | none | account names and login emails |
| `scl lsdir PATH` | the folder picker | none | the absolute path, then one line per sub-folder (`g name` if it is a git repo, `- name` if not), or `! unreadable` if the folder may be entered but not listed. Exit code 1 if it is not a folder. |

Arguments are shell-quoted by the local side. A non-zero exit code means the
request failed, and the last line of stderr is shown in the panel.

## Opening remote files (`scl _read-file ID -- PATH`)

The local panel sends the owning chat ID and the clicked path over SSH. The
receiver resolves relative paths against that chat's current directory, refuses
non-regular files, and limits the transfer to 100 MiB. It writes a JSON header
with the filename and byte count, followed by the file's bytes. No shell command
from the chat output is evaluated.

The local side checks the header and byte count, writes a private temporary file,
and publishes it in Downloads only after a successful transfer. Filenames are
reduced to a single path component; existing files are never overwritten. Text
documents open in the local default app; PDFs and images remain in Downloads.

## Image attachments (`scl _receive-image ID`)

The panel reads its own machine's clipboard and sends PNG bytes on SSH stdin,
using the owning machine's chat ID. The receiver checks that the chat is open
and running an agent, limits input to 25 MiB, and stores a private file under
`~/.scl/attachments/ID/`. It pastes the quoted path directly into that agent's
tmux pane using bracketed paste when supported. It never sends Enter or resumes
a closed chat. The reply is JSON: `{"id":"abcdef","path":"/home/user/.scl/attachments/abcdef/clipboard-….png"}`.

The panel does not paste the returned path again. A timeout or malformed reply
may occur after insertion; check the chat before retrying. Saved attachments
remain on the owner so later turns can reference them.

## The chat list (`scl dump`)

Plain text, one record per line, fields separated by tabs:

    V   1   3f9c2a71b0de
    A   claude1  claude
    A   codex1   codex
    S   34b3cc  webapp  claude1  claude  Fix login redirect  /home/u/webapp  done  1797659400.33  0

| Line | Fields |
| --- | --- |
| `V` | protocol version, then a fingerprint of the remote's scl code. A reply that does not start with `V` is treated as "unreachable". |
| `A` | account name, then its agent (`claude` or `codex`); older remotes may omit the agent |
| `S` | chat id, project, account, kind (`claude`, `codex` or `shell`), title, folder, status, time the status last changed, limit flag (`1` if the screen shows a usage-limit message), agent typed by hand into a terminal (`claude`, `codex` or empty), draft flag (`1` if text is typed into the prompt and not sent) |

The local panel asks which remote agent/account to use before starting an agent
chat and passes that account explicitly with `-a`. If an older remote omits the
agent, the panel infers it from that account's open chats, or asks which agent
the account runs before offering flag presets. Older panels ignore the added
agent field.

Status is one of `idle`, `working`, `waiting` (the agent asked something),
`done` (finished).

Before answering, the remote does the housekeeping a side panel would do:
marks chats whose process has exited as closed, corrects a status from what is
on the chat's screen (for example an interrupted run), and removes viewers
whose ssh connection died. Only open chats are listed.

## What the local side does with the list

- Each `S` line becomes a row in the local `sessions.tsv` with kind `remote`,
  the remote's name as host, and the remote chat id. The project is shown as
  `NAME:project`.
- A status is copied to the local status file only when its timestamp changes.
  So when you look at a finished chat and the bullet clears, it stays cleared
  until the remote reports something new.
- A remote chat that is no longer listed is marked closed locally.
- A row you hid (`d`) is skipped: it stays hidden and the remote is not told.
  `scl remote unhide NAME` removes those markers.
- If a reply exceeds the 400-line limit, chats missing from the truncated list
  stay open locally until a complete reply confirms they have closed.
- A failed request marks the remote "offline" in the panel. Its rows stay.

## Opening a chat (`scl attach ID`)

The local pane runs `ssh -t TARGET scl attach ID`. On the remote, `attach`:

1. restarts the chat first if it had been closed (Claude resumes the saved
   conversation);
2. creates a throwaway tmux session `view-<pid>` and links the chat's window
   into it;
3. attaches to that session, so the chat is drawn at the size of your pane;
4. removes the throwaway session when you leave. The chat keeps running.

If the connection drops, the chat is unaffected; opening it again reattaches.

## Trust

- The remote trusts the local side completely: it is your ssh login.
- The local side treats replies as untrusted data. Chat ids must be six hex
  digits, statuses must be one of the four above, account names must match the
  name pattern, text is cut to 200 characters and stripped of control
  characters, and at most 400 lines are read. Download filenames are reduced
  to a single path component. Files explicitly clicked by the user are handed
  to the default app as literal arguments, never evaluated as shell commands.
- While attached, the remote draws inside that one pane, as in any ssh session.

## Versions

The `V` line is `1`. A change that alters the meaning of existing fields will
raise it; new fields are added at the end of a line and ignored by older
readers.
