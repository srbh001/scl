"""Clipboard PNGs, private attachment storage, and draft-only path insertion."""
import json
import os
import secrets
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from . import mux, remote, store, track

MAX_BYTES = 25 * 1024 * 1024
PNG = b"\x89PNG\r\n\x1a\n"

# AppKit reads the image, not the clipboard's text representation. TIFF is
# common for macOS screenshots; the built-in sips tool converts it below.
MAC_CLIPBOARD = r'''
ObjC.import('AppKit');
function run(argv) {
    var board = $.NSPasteboard.generalPasteboard;
    var data = board.dataForType('public.png');
    var format = 'png';
    if (data.isNil()) {
        data = board.dataForType('public.tiff');
        format = 'tiff';
    }
    if (data.isNil()) throw new Error('Copy an image to the clipboard first');
    if (data.length > 104857600) throw new Error('Clipboard image is too large');
    if (!data.writeToFileAtomically(argv[0], true))
        throw new Error('Could not read the clipboard image');
    return format;
}
'''


class AttachmentError(Exception):
    pass


def validate(data):
    if len(data) > MAX_BYTES:
        raise AttachmentError("Image exceeds the 25 MiB attachment limit")
    if (len(data) < 45 or not data.startswith(PNG) or data[8:16] != b"\x00\x00\x00\rIHDR"
            or data[-12:] != b"\x00\x00\x00\x00IEND\xaeB`\x82"):
        raise AttachmentError("Clipboard does not contain a complete PNG image")
    w, h = struct.unpack(">II", data[16:24])
    if not w or not h or w > 32768 or h > 32768 or w * h > 100_000_000:
        raise AttachmentError("Image dimensions are too large or invalid")
    return data


def read_png(path):
    with open(path, "rb") as stream:
        return validate(stream.read(MAX_BYTES + 1))


def clipboard_image():
    """Read once, leaving the clipboard unchanged. No shell interpolation."""
    try:
        with tempfile.TemporaryDirectory(prefix="scl-clipboard-") as temp:
            raw, png = Path(temp) / "clipboard", Path(temp) / "image.png"
            if sys.platform == "darwin":
                result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", MAC_CLIPBOARD, str(raw)],
                                        capture_output=True, timeout=20)
                if result.returncode:
                    error = result.stderr.decode(errors="replace").strip()
                    raise AttachmentError(error or "Could not read the Mac clipboard")
                kind = result.stdout.decode().strip()
                if kind == "png":
                    return read_png(raw)
                if kind != "tiff":
                    raise AttachmentError("Clipboard reader returned an unknown image format")
                result = subprocess.run(["/usr/bin/sips", "-s", "format", "png", str(raw), "--out", str(png)],
                                        capture_output=True, timeout=20)
                if result.returncode:
                    raise AttachmentError("Could not convert the clipboard image to PNG")
                return read_png(png)
            if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
                command = ["wl-paste", "--no-newline", "--type", "image/png"]
            elif os.environ.get("DISPLAY") and shutil.which("xclip"):
                command = ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"]
            else:
                raise AttachmentError("No image clipboard here; run SCL on your Mac, or use scl attach-image ID --file image.png")
            with png.open("wb") as output:
                result = subprocess.run(command, stdout=output, stderr=subprocess.PIPE, timeout=15)
            if result.returncode:
                raise AttachmentError("Copy an image to the clipboard first")
            return read_png(png)
    except subprocess.TimeoutExpired as e:
        raise AttachmentError("Clipboard read timed out; copy the image again and retry") from e
    except OSError as e:
        raise AttachmentError(f"Could not read clipboard image: {e}") from e


def target(id_):
    """Resolve the actual agent on the machine that owns the chat."""
    if not remote.RID.fullmatch(id_):
        raise AttachmentError("Invalid chat ID")
    row = store.get(id_)
    if not row or row["state"] != "open":
        raise AttachmentError("Choose an open agent chat")
    pane = mux.pane_of(id_)
    if not pane or pane["dead"]:
        raise AttachmentError("That chat is not running; open it before attaching an image")
    agent = row["kind"] if row["kind"] in store.AGENTS else (
        track.agent_in(row, pane) if row["kind"] == "shell" else None)
    if agent not in store.AGENTS:
        raise AttachmentError("Choose an agent chat, not a plain terminal or SSH tab")
    return pane


def paste_path(pane, path):
    text = f" {shlex.quote(str(path))} "
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise AttachmentError("Attachment path contains unsupported control characters")
    name = "scl-image-" + secrets.token_hex(8)
    mux.tmux("set-buffer", "-b", name, "--", text, check=True)
    try:
        # Named buffer avoids replacing the user's tmux buffer/OS clipboard.
        # -p uses bracketed paste when supported. There is deliberately no Enter.
        mux.tmux("paste-buffer", "-p", "-d", "-b", name, "-t", pane, check=True)
    except Exception:
        mux.tmux("delete-buffer", "-b", name)
        raise


def receive(id_, data):
    validate(data)
    original = target(id_)
    store.private()
    directory = store.HOME / "attachments" / id_
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / ("clipboard-" + secrets.token_hex(12) + ".png")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
    # The agent may have closed/restarted during a clipboard read or transfer.
    try:
        current = target(id_)
        if current["pane"] != original["pane"]:
            raise AttachmentError("Chat restarted while attaching; retry the attachment")
        paste_path(current["pane"], path.resolve())
    except (AttachmentError, RuntimeError, OSError) as e:
        raise AttachmentError(f"Image saved at {path}, but path was not inserted: {e}") from e
    return str(path.resolve())


def attach(row, data=None):
    """Clipboard is read on the panel's machine; insertion happens on the owner."""
    if row["state"] != "open":
        raise AttachmentError("Choose an open agent chat")
    if row["kind"] == "remote":
        if not remote.RID.fullmatch(row["sid"]) or row["host"] not in remote.remotes():
            raise AttachmentError("This chat has no configured remote machine")
    else:
        target(row["id"])
    data = clipboard_image() if data is None else validate(data)
    if row["kind"] != "remote":
        return receive(row["id"], data)
    rc, out, err = remote.sh(row["host"],
                            f"{remote.RSCL} _receive-image {shlex.quote(row['sid'])}", 60, data)
    if rc:
        if "invalid choice" in err or "unrecognized" in err:
            raise AttachmentError("Update SCL on this machine and the remote with scl update")
        if rc == 124:
            raise AttachmentError("Image transfer timed out; check the chat before retrying")
        raise AttachmentError(f"{row['host']}: {err or 'image transfer failed'}")
    try:
        reply = json.loads(out)
        path = reply["path"]
        if reply["id"] != row["sid"] or not isinstance(path, str) or not path.startswith("/"):
            raise ValueError()
    except (ValueError, KeyError, TypeError) as e:
        raise AttachmentError("Remote did not confirm the attachment; check the chat before retrying") from e
    return path
