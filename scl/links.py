"""Open clicked links on the panel's machine; fetch files from their owner."""
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import mux, remote, render, store

MAX_BYTES = 100 * 1024 * 1024
TIMEOUT = 60
MEDIA = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".avif",
         ".heic", ".heif", ".tif", ".tiff", ".bmp", ".ico"}
TEXT = {".md", ".markdown", ".mdx", ".txt", ".rst", ".log", ".csv", ".tsv",
        ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
        ".xml", ".html", ".htm"}
WEB = {"http", "https"}


class LinkError(Exception):
    pass


def clean_reference(value):
    value = value.strip()
    if not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise LinkError("No usable link at that position")
    if len(value) > 8192:
        raise LinkError("Link is too long")
    if value.startswith("www."):
        value = "https://" + value
    # Agent citations often append a line or line/column to a file path.
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        value = re.sub(r"(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$", "", value)
    scheme = urlsplit(value).scheme.lower()
    if scheme and scheme not in WEB | {"file"}:
        raise LinkError("Only web links and file paths can be opened")
    if scheme in WEB and not urlsplit(value).hostname:
        raise LinkError("This web link has no host")
    return value


def trim_token(value):
    value = value.strip("`\"'<>“”‘’").rstrip(".,;!")
    for left, right in (("(", ")"), ("[", "]"), ("{", "}")):
        while value.endswith(right) and value.count(right) > value.count(left):
            value = value[:-1]
    return value


def clicked_reference(word, line="", column=0, hyperlink=""):
    if hyperlink:
        return clean_reference(hyperlink)
    # Mouse columns count terminal cells, not Python characters.
    width, index = 0, len(line)
    for i, char in enumerate(line):
        width += render.width(char)
        if width > column:
            index = i
            break
    # A rendered/raw Markdown link may have spaces or nested parentheses.
    for match in re.finditer(r"!?\[[^\]\n]*\]\(", line):
        depth, end = 1, match.end()
        while end < len(line) and depth:
            if line[end] == "(" and (end == 0 or line[end - 1] != "\\"):
                depth += 1
            elif line[end] == ")" and (end == 0 or line[end - 1] != "\\"):
                depth -= 1
            end += 1
        if depth == 0 and match.start() <= index < end:
            dest = line[match.end():end - 1].strip()
            dest = re.sub(r'\s+["\'][^"\']*["\']$', '', dest).strip()
            return clean_reference(dest.strip("<>"))
    for match in re.finditer(r'`([^`]+)`|"([^"\n]+)"|\'([^\'\n]+)\'', line):
        if match.start() <= index < match.end():
            return clean_reference(next(x for x in match.groups() if x is not None))
    for match in re.finditer(r"\S+", line):
        if match.start() <= index < match.end():
            word = match.group()
            break
    value = trim_token(word)
    filename = value.partition("#")[0]
    if not (re.match(r"(?:https?://|file://|www\.)", value, re.I)
            or "/" in value or re.search(r"\.[\w+-]+(?::\d+(?::\d+)?)?$", filename)
            or value in ("README", "LICENSE", "CHANGELOG", "Dockerfile", "Makefile")):
        raise LinkError("No link or file path at that position")
    return clean_reference(value)


def file_reference(value):
    if urlsplit(value).scheme.lower() == "file":
        parts = urlsplit(value)
        value = unquote(parts.path)
    return clean_reference(value)


def owner_file(id_, value):
    if not remote.RID.fullmatch(id_):
        raise LinkError("Invalid chat ID")
    row = store.get(id_)
    if not row or row["kind"] in ("remote", "ssh"):
        raise LinkError("This chat has no local file context")
    value = file_reference(value)
    path = Path(value).expanduser()
    if not path.is_absolute():
        pane = mux.pane_of(id_)
        cwd = (pane or {}).get("path") or row["cwd"]
        if not cwd or not Path(cwd).is_absolute():
            raise LinkError("Could not determine this chat's folder")
        path = Path(cwd) / path
    if "#" in path.name and not path.exists():
        path = path.with_name(path.name.partition("#")[0])
    return path.resolve()


def open_regular(path):
    # Opening a pipe/device must not block a click handler indefinitely.
    fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
        stream.close()
        raise LinkError("Choose a regular file smaller than 100 MiB")
    return stream, info.st_size


def send_file(id_, value, output):
    path = owner_file(id_, value)
    stream, size = open_regular(path)
    with stream:
        output.write((json.dumps({"name": path.name, "size": size}) + "\n").encode())
        remaining = size
        while remaining:
            block = stream.read(min(65536, remaining))
            if not block:
                raise LinkError("File changed during download; retry")
            output.write(block)
            remaining -= len(block)


def copy_stream(source, output, limit=MAX_BYTES):
    count, deadline = 0, time.monotonic() + TIMEOUT
    while True:
        block = source.read(min(65536, limit - count + 1))
        if not block:
            return count
        count += len(block)
        if count > limit:
            raise LinkError("File exceeds the 100 MiB download limit")
        if time.monotonic() > deadline:
            raise LinkError("Download timed out")
        output.write(block)


def fetch_remote(row, value, output):
    host, id_ = row["host"], row["sid"]
    target = remote.remotes().get(host)
    if not target or not remote.RID.fullmatch(id_):
        raise LinkError("This chat has no configured remote machine")
    command = f"{remote.RSCL} " + shlex.join(["_read-file", id_, "--", value])
    with tempfile.TemporaryFile() as errors:
        proc = subprocess.Popen([remote.SSH, *remote.opts(), "-o", "BatchMode=yes", "--", target, command],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors)
        expired = threading.Event()

        def timeout():
            expired.set()
            proc.kill()

        timer = threading.Timer(TIMEOUT, timeout)
        timer.daemon = True
        timer.start()
        try:
            header = proc.stdout.readline(8193)
            try:
                info = json.loads(header)
                size, name = info["size"], info["name"]
                if type(size) is not int or not 0 <= size <= MAX_BYTES or not isinstance(name, str):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                raise LinkError("Remote did not return a file")
            count = copy_stream(proc.stdout, output, size)
            if proc.wait() or count != size:
                raise LinkError("Remote download was incomplete")
            return name
        except Exception as e:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            errors.seek(0)
            error = errors.read(4096).decode(errors="replace").strip().splitlines()
            if expired.is_set():
                raise LinkError("Remote download timed out") from e
            if error:
                detail = error[-1]
                if "invalid choice" in detail or "unrecognized" in detail:
                    detail = "run scl update to update this machine and its remotes"
                raise LinkError(f"{host}: {detail}") from e
            raise
        finally:
            timer.cancel()
            proc.stdout.close()


class WebRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme.lower() not in WEB:
            raise LinkError("Download redirected to an unsupported address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def web_request(url, method="GET"):
    return build_opener(WebRedirects).open(
        Request(url, method=method, headers={"User-Agent": "scl", "Accept-Encoding": "identity"}),
        timeout=5 if method == "HEAD" else 15)


def media_response(response):
    content = response.headers.get_content_type()
    return content == "application/pdf" or content.startswith("image/")


def web_filename(response, url):
    name = response.headers.get_filename() or Path(unquote(urlsplit(response.geturl()).path)).name
    if not name:
        name = Path(unquote(urlsplit(url).path)).name or "download"
    if not Path(name).suffix:
        content = response.headers.get_content_type()
        extensions = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png",
                      "image/gif": ".gif", "image/webp": ".webp", "image/svg+xml": ".svg"}
        name += extensions.get(content, "")
    return name


def safe_name(name):
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join("_" if ord(c) < 32 or ord(c) == 127 else c for c in name).strip(" .")
    name = name or "download"
    suffix = Path(name).suffix[:20]
    stem = name[:-len(suffix)] if suffix else name
    while len((stem + suffix).encode()) > 200:
        stem = stem[:-1]
    return stem + suffix


def save_download(fetch):
    directory = Path(os.environ.get("SCL_DOWNLOAD_DIR", "~/Downloads")).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".scl-download-", dir=str(directory))
    try:
        with os.fdopen(fd, "wb") as output:
            name = safe_name(fetch(output))
        stem, suffix = Path(name).stem, Path(name).suffix
        for n in range(10000):
            path = directory / (name if n == 0 else f"{stem} ({n}){suffix}")
            try:
                os.link(temporary, str(path))  # Atomic, and never replaces a file.
                return path.resolve()
            except FileExistsError:
                continue
        raise LinkError("Too many downloads with that filename")
    finally:
        os.unlink(temporary)


def open_default(value):
    if sys.platform == "darwin":
        command = ["/usr/bin/open", str(value)]
    elif shutil.which("xdg-open"):
        command = ["xdg-open", str(value)]
    else:
        raise LinkError("No desktop opener here; run SCL on your laptop")
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    if result.returncode:
        raise LinkError(f"Could not open {value} in the default app")


def open_reference(row, value):
    value = clean_reference(value)
    parts = urlsplit(value)
    if parts.scheme in WEB:
        extension = Path(unquote(parts.path)).suffix.lower()
        download = extension in MEDIA | (TEXT - {".html", ".htm"})
        if not download:
            try:
                with web_request(value, "HEAD") as response:
                    download = media_response(response)
            except (HTTPError, URLError, OSError):
                pass  # The browser can handle login pages and servers without HEAD.
        if not download:
            open_default(value)
            return "Opened link in your browser"

        def fetch(output):
            with web_request(value) as response:
                copy_stream(response, output)
                return web_filename(response, value)

        path = save_download(fetch)
    else:
        if not row:
            raise LinkError("Click a file path inside an SCL chat")
        if row["kind"] == "ssh":
            raise LinkError("Add this machine with scl remote add to open its files")
        if row["kind"] == "remote":
            path = save_download(lambda output: fetch_remote(row, value, output))
        else:
            path = owner_file(row["id"], value)
            stream, _ = open_regular(path)
            with stream:
                if path.suffix.lower() not in TEXT and path.name not in ("README", "LICENSE", "CHANGELOG"):
                    def fetch(output):
                        copy_stream(stream, output)
                        return path.name
                    path = save_download(fetch)
    if path.suffix.lower() in TEXT or path.name in ("README", "LICENSE", "CHANGELOG"):
        open_default(path)
        return f"Opened {path.name}"
    return f"Saved to {path}"


def notify(client, message):
    message = " ".join(message.split())[:350].replace("#", "##")
    args = ["display-message", "-d", "6000"]
    if client:
        args += ["-c", client]
    mux.tmux(*args, "--", message)


def open_click(args):
    try:
        value = clicked_reference(args.word, args.line, args.x - args.left, args.hyperlink)
        pane = next((p for p in mux.panes() if p["pane"] == args.pane), None)
        row = store.get(pane["id"]) if pane and pane["id"] else None
        notify(args.client, "Opening link…")
        notify(args.client, open_reference(row, value))
    except (LinkError, OSError, ValueError, subprocess.SubprocessError) as e:
        notify(args.client, str(e))
    # run-shell must not replace the chat with a tmux error/output view.
    return 0
