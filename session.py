#!/usr/bin/env python3
"""Transfer Codex sessions over a connection initiated by this host."""

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
import zlib
from pathlib import Path

from compression import zstd

if __name__ == "__main__":
    os.umask(0o077)
win = os.name == "nt"
local = "windows" if win else socket.gethostname().split(".")[0]
base = Path.home() / (".codex/session-move" if win else ".local/share/codex-move")
home = Path.home() / ".codex"


def connect(write=False):
    c = sqlite3.connect(
        (home / "state_5.sqlite").as_uri() + ("?mode=rw" if write else "?mode=ro"),
        uri=True,
    )
    c.row_factory = sqlite3.Row
    return c


def check(cond, reason):
    if not cond:
        raise ValueError(reason)


def get(i):
    check(str(uuid.UUID(i)) == i, "invalid id")
    c = connect()
    try:
        r = c.execute("select * from threads where id=?", (i,)).fetchone()
    finally:
        c.close()
    return dict(r) if r else None


def path(r):
    p = Path(r["rollout_path"])
    if not p.exists():
        p = Path(str(p) + ".zst")
    # Codex may store local drives with the Windows extended-length prefix.
    if win and re.fullmatch(r"\\\\\?\\[A-Za-z]:", p.drive) and p.is_absolute():
        local_path = Path(str(p)[4:])
        check(
            ".." not in p.parts
            and p.is_file()
            and local_path.is_file()
            and local_path.samefile(p),
            "missing or unsafe rollout",
        )
        p = local_path
    p = p.resolve()
    check(
        any(p.is_relative_to((home / d).resolve()) for d in ("sessions", "archived_sessions"))
        and p.name.removesuffix(".zst").endswith(r["id"] + ".jsonl")
        and p.is_file(),
        "missing or unsafe rollout",
    )
    return p


def data(p):
    if p.suffix != ".zst":
        return p.read_bytes()
    with zstd.open(p, "rb") as stream:
        return stream.read()


def digest(b):
    return hashlib.sha256(b).hexdigest()


def busy(i):
    if (home / "thread-writer-locks" / (i + ".lock")).exists():
        return True
    if not win:
        return False
    import msvcrt

    try:
        with path(get(i)).open("rb") as f:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBRLCK, 1)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        return True
    return False


def handles():
    if win:
        return set()
    p = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-Fn", "-u", str(os.getuid())],
        capture_output=True,
        check=True,
    )
    return set(
        re.findall(
            r"/\.codex/sessions/.*?-([0-9a-f-]{36})\.jsonl",
            p.stdout.decode(errors="replace"),
        )
    )


class Server:
    def __init__(self):
        self.p = subprocess.Popen(
            [
                shutil.which("codex") if win else str(Path.home() / ".local/bin/codex"),
                "app-server",
                "--listen",
                "stdio://",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        self.n = 0
        self.req(
            "initialize",
            {
                "clientInfo": {"name": "session-move", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        self.send({"method": "initialized", "params": {}})

    def send(self, msg):
        self.p.stdin.write(json.dumps(msg).encode() + b"\n")
        self.p.stdin.flush()

    def req(self, method, params):
        self.n += 1
        self.send({"id": self.n, "method": method, "params": params})
        while True:
            msg = json.loads(self.p.stdout.readline())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise ValueError(method + " error " + str(msg["error"].get("code")))
                return msg["result"]

    def read(self, i):
        t = self.req("thread/read", {"threadId": i, "includeTurns": True})["thread"]
        check(t["id"] == i and t["turns"], "no turns")
        return [len(t["turns"]), sum(len(v.get("items", [])) for v in t["turns"])]

    def close(self):
        self.p.terminate()
        self.p.wait(timeout=10)


def state(i):
    r = get(i)
    return [r["archived"], digest(data(path(r))), busy(i)] if r else None


def archive(s, i, h, opened):
    r = get(i)
    check(r and not r["archived"] and i not in opened and not busy(i), "busy or absent")
    p = path(r)
    b = data(p)
    check(digest(b) == h and not r["is_pinned"], "changed or pinned")
    backup = base / "copies" / (i + "-" + h + ".zst")
    backup.parent.mkdir(parents=True, exist_ok=True)
    if not backup.exists():
        tmp = backup.with_suffix("." + uuid.uuid4().hex)
        tmp.write_bytes(zstd.compress(b, level=1))
        tmp.replace(backup)
    check(
        digest(data(backup)) == h and not busy(i) and digest(data(p)) == h,
        "backup or recheck failed",
    )
    s.req("thread/archive", {"threadId": i})
    check(state(i)[:2] == [1, h], "archive verification")
    with (base / "moves.jsonl").open("a") as log:
        print(json.dumps([int(time.time()), i, h]), file=log)


def restore(s, i, h):
    check(state(i) == [1, h, False], "archived history changed")
    s.req("thread/unarchive", {"threadId": i})
    check(state(i)[:2] == [0, h], "restore verification")
    return s.read(i)


def batch(todo):
    s = Server()
    out = {}
    opened = handles()
    try:
        for k, (i, h) in enumerate(todo.items()):
            if k and k % 100 == 0:
                opened = handles()
            try:
                archive(s, i, h, opened)
                out[i] = "ok"
            except (
                OSError,
                ValueError,
                RuntimeError,
                sqlite3.Error,
                subprocess.SubprocessError,
            ) as e:
                out[i] = str(e)[:80]
                if sum(v != "ok" for v in out.values()) >= 4:
                    break
    finally:
        s.close()
    return out


def worker(op, args):
    if op == "state":
        return state(*args)
    if op == "batch":
        return batch(args)
    if op == "list":
        return [
            list(r)
            for r in connect().execute(
                "select id,updated_at,coalesce(nullif(name,''),title),cwd from threads where archived=0 and source in ('cli','vscode') order by updated_at desc"
            )
            if args[0].casefold() in (r[0] + " " + r[2] + " " + r[3]).casefold()
        ][: args[1]]
    s = Server()
    try:
        if op == "export":
            return export(s, *args)
        if op == "import":
            return receive(s, *args)
        raise ValueError("unknown operation")
    finally:
        s.close()


def valid_host(host):
    return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", host)) and (
        host != "windows" or win
    )


def call(host, op, args):
    check(valid_host(host), "use a short hostname; initiate Windows transfers on Windows")
    if host == local:
        return worker(op, args)
    cmd = [
        "ssh",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=8",
        "-oServerAliveInterval=15",
        "-oServerAliveCountMax=2",
        host,
        "/opt/homebrew/bin/python3 ~/.local/share/codex-move/session.py worker " + host,
    ]
    result = subprocess.run(cmd, input=json.dumps([op, args]).encode(), capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-450:] or "SSH failed")
    return json.loads(result.stdout)


def serve():
    check(sys.argv[2] == local, "host mismatch")
    print(json.dumps(worker(*json.load(sys.stdin))))


tables = (
    "thread_turns",
    "thread_items",
    "thread_realtime_items",
    "thread_history_projection_state",
)


def export(s, i):
    r = get(i)
    check(
        r
        and r["source"] in ("cli", "vscode")
        and not r["archived"]
        and not r["attached_thread_parent_id"],
        "not an active standalone session",
    )
    check(
        not busy(i) and i not in handles() and not r["is_pinned"],
        "close or unpin session first",
    )
    count = s.read(i)
    p = path(r)
    b = data(p)
    check(b.endswith(b"\n"), "partial history")
    pages = {}
    if r["history_mode"] == "paginated":
        db = sqlite3.connect((home / "thread_history_1.sqlite").as_uri() + "?mode=ro", uri=True)
        try:
            db.execute("begin")
            for t in tables:
                cur = db.execute("select * from " + t + " where thread_id=?", (i,))
                pages[t] = [[x[0] for x in cur.description], cur.fetchall()]
        finally:
            db.close()
    check(state(i) == [0, digest(b), False], "source changed")
    return [
        r,
        base64.b64encode(zlib.compress(b, 2)).decode(),
        base64.b64encode(zlib.compress(json.dumps(pages).encode(), 2)).decode(),
        count,
        digest(b),
    ]


def cwd_for(src, dest):
    if not dest and (src.startswith("/") == win):
        raise ValueError("specify --cwd on destination")
    p = Path(dest or src)
    check(p.is_absolute() and p.is_dir(), "destination directory missing, specify --cwd")
    return str(p.resolve())


def header(line):
    meta = json.loads(line)
    check(meta["type"] == "session_meta", "invalid header")
    meta["payload"].pop("cwd", None)
    return meta


def remap(raw, newline, pages):
    first, body = raw.split(b"\n", 1)
    check(header(first) == header(newline), "metadata changed")
    delta = len(newline) - len(first)
    for t in ("thread_turns", "thread_history_projection_state"):
        if t not in pages:
            continue
        cols, rows = pages[t]
        for j, k in enumerate(cols):
            if k.endswith("byte_offset"):
                for row in rows:
                    if row[j] is not None and row[j] > 0:
                        check(row[j] > len(first), "unexpected history offset")
                        row[j] += delta
    return newline + b"\n" + body


def receive(s, packet, dest):
    r, encoded, projection, count, h = packet
    i = r["id"]
    old = get(i)
    b = zlib.decompress(base64.b64decode(encoded))
    pages = json.loads(zlib.decompress(base64.b64decode(projection)))
    check(
        digest(b) == h and r["source"] in ("cli", "vscode") and not r["archived"],
        "invalid packet",
    )
    head = json.loads(b.split(b"\n", 1)[0])
    check(head["type"] == "session_meta" and head["payload"]["id"] == i, "bad metadata")
    cwd = cwd_for(r["cwd"], dest)
    check(r["history_mode"] in ("legacy", "paginated"), "unknown format")
    if head["payload"].get("cwd") != cwd:
        head["payload"]["cwd"] = cwd
        b = remap(
            b,
            json.dumps(head, separators=(",", ":"), ensure_ascii=False).encode(),
            pages,
        )
    if old:
        check(not busy(i) and i not in handles(), "target in use")
        prev = data(path(old))
        first, body = prev.split(b"\n", 1)
        check(
            header(first) == header(b.split(b"\n", 1)[0])
            and prev.endswith(b"\n")
            and b.split(b"\n", 1)[1].startswith(body),
            "target has independent history",
        )
        if json.loads(first)["payload"].get("cwd") == cwd:
            b = remap(b, first, pages)
        same = prev == b
        check(same or old["archived"], "target still active")
        if old["archived"]:
            restore(s, i, digest(prev))
        if same:
            check(s.read(i) == count, "target history differs")
            return [count, get(i)["cwd"], digest(b)]
        old = get(i)
        target = path(old)
    else:
        name = Path(r["rollout_path"].replace("\\", "/")).name.removesuffix(".zst")
        m = re.fullmatch(r"rollout-(\d{4})-(\d\d)-(\d\d)T[\d-]+-" + re.escape(i) + r"\.jsonl", name)
        check(m, "unsupported file name")
        target = home / "sessions" / Path(*m.groups()) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        check(
            not target.exists() and not Path(str(target) + ".zst").exists(),
            "file already exists",
        )
    h = digest(b)
    tmp = target.with_name(".move-" + uuid.uuid4().hex)
    tmp.write_bytes(zstd.compress(b) if target.suffix == ".zst" else b)
    check((home / "thread_history_1.sqlite").is_file(), "missing history store")
    db = connect(True)
    changed = False
    try:
        db.execute("pragma foreign_keys=on")
        db.execute("attach database ? as hist", (str(home / "thread_history_1.sqlite"),))
        db.execute("begin immediate")
        fields = [x[1] for x in db.execute("pragma table_info(threads)")]
        check(set(fields) == set(r), "different Codex versions")
        r.update(
            cwd=cwd,
            rollout_path=str(target),
            thread_section_id=None,
            project_id=None,
            section_position=None,
            section_entered_at_ms=None,
            is_pinned=0,
        )
        if old:
            check(not busy(i) and data(target) == prev, "target changed")
            patch = [
                "updated_at",
                "updated_at_ms",
                "recency_at",
                "recency_at_ms",
                "tokens_used",
                "title",
                "preview",
                "history_mode",
                "cwd",
            ]
            db.execute(
                "update threads set " + ",".join(k + "=?" for k in patch) + " where id=?",
                [r[k] for k in patch] + [i],
            )
        else:
            db.execute(
                "insert into threads ("
                + ",".join(fields)
                + ") values ("
                + ",".join("?" for _ in fields)
                + ")",
                [r[k] for k in fields],
            )
        for t in tables:
            if old:
                db.execute("delete from hist." + t + " where thread_id=?", (i,))
            if r["history_mode"] == "paginated":
                cols, rows = pages[t]
                check(
                    cols == [a[1] for a in db.execute("pragma hist.table_info(" + t + ")")]
                    and all(v[cols.index("thread_id")] == i for v in rows),
                    "incompatible pages",
                )
                db.executemany(
                    "insert into hist." + t + " values (" + ",".join("?" for _ in cols) + ")",
                    rows,
                )
        if old:
            save = base / "copies" / (i + "-" + digest(prev) + ".before")
            save.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(target, save)
            check(data(target) == prev and not busy(i), "target changed")
            tmp.replace(target)
        else:
            os.link(tmp, target)
        changed = True
        db.commit()
    except Exception:
        db.rollback()
        if changed and data(target) == b:
            if old:
                shutil.copyfile(save, target)
            else:
                target.unlink()
        if old and not busy(i) and data(target) == prev:
            s.req("thread/archive", {"threadId": i})
        raise
    finally:
        db.close()
        tmp.unlink(missing_ok=True)
    check(
        state(i)[:2] == [0, h] and s.read(i) == count,
        "target verification failed, source retained",
    )
    return [count, cwd, h]


def main():
    import argparse
    import datetime

    parser = argparse.ArgumentParser(
        description="Codex session handoff. Close the session before moving it."
    )
    sub = parser.add_subparsers(dest="action", required=True)
    ls = sub.add_parser("list")
    ls.add_argument(
        "host",
        nargs="?",
        default=local,
    )
    ls.add_argument("search", nargs="?", default="")
    ls.add_argument("--limit", type=int, default=12)
    mv = sub.add_parser("move")
    mv.add_argument("source")
    mv.add_argument("target")
    mv.add_argument("id")
    mv.add_argument("--cwd")
    args = parser.parse_args()
    if args.action == "list":
        hosts = [args.host]
        for host in hosts:
            try:
                for i, t, title, cwd in call(host, "list", [args.search, args.limit]):
                    label = "".join(c for c in title if c.isprintable())[:46]
                    print(
                        host,
                        datetime.datetime.fromtimestamp(t).strftime("%m-%d %H:%M"),
                        i,
                        label,
                    )
            except (
                OSError,
                ValueError,
                RuntimeError,
                sqlite3.Error,
                subprocess.SubprocessError,
            ) as e:
                print(host, str(e), file=sys.stderr)
        return
    a, d, i = args.source, args.target, args.id
    check(
        a != d and valid_host(a) and valid_host(d),
        "invalid hosts; use Windows for Windows transfers",
    )
    check(re.fullmatch("[a-f0-9-]{8,36}", i), "need at least 8 characters of ID")
    if len(i) != 36:
        rows = [v[0] for v in call(a, "list", [i, 10000]) if v[0].startswith(i)]
        check(len(rows) == 1, "no unique ID match")
        i = rows[0]
    packet = call(a, "export", [i])
    count, cwd, target_hash = call(d, "import", [packet, args.cwd])
    check(
        call(d, "state", [i]) == [0, target_hash, False],
        "target changed, source retained",
    )
    check(
        call(a, "batch", {i: packet[-1]}).get(i) == "ok",
        "source retained, check both copies",
    )
    print("Moved", i, "to", d, "turns/items", count)
    print('codex resume -C "' + cwd + '" ' + i)


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        serve()
    else:
        try:
            main()
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as err:
            sys.exit("codex-move: " + str(err))
