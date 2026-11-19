#!/usr/bin/env python3
"""Fake gh for tests: repo, branch, PR create/edit/list/view and the rendered-body API, with no network.

State lives in $FAKE_GH_STATE: calls.log (one JSON line per call), pr.json (the PR) and assets/<uuid> (attachment bytes).
Attachments are served as file:// URLs inside body_html, so a plain urllib fetch reads them.
FAKE_GH_TAMPER=evidence flips one byte of every stored copy whose source file name starts with `evidence_`.
Other knobs: FAKE_GH_REPO (default owner/repo), FAKE_GH_NUMBER (default 7).
"""

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

STATE = Path(os.environ["FAKE_GH_STATE"])
ASSETS = STATE / "assets"
REPO = os.environ.get("FAKE_GH_REPO", "owner/repo")
NUMBER = int(os.environ.get("FAKE_GH_NUMBER", "7"))
ASSET_URL = "https://github.com/user-attachments/assets/"
ARGS = sys.argv[1:]


def option(name, default=None):
    return (
        ARGS[ARGS.index(name) + 1] if name in ARGS and ARGS.index(name) + 1 < len(ARGS) else default
    )


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def query_value(value, query):
    """Dotted-path fallback for jq when it is not installed."""
    for part in query.strip(".").split("."):
        value = value[part] if part else value
    return value


def emit(value):
    query = option("-q") or option("--jq")
    if not query:
        print(json.dumps(value))
    elif shutil.which("jq"):
        print(
            subprocess.run(
                ["jq", "-r", query], input=json.dumps(value), capture_output=True, text=True
            ).stdout.rstrip("\n")
        )
    else:
        print(query_value(value, query))


def load_pr():
    path = STATE / "pr.json"
    return json.loads(path.read_text()) if path.exists() else None


def tamper(copy):
    data = bytearray(copy.read_bytes())
    data[len(data) // 2] ^= 0xFF
    copy.write_bytes(bytes(data))


def attach(body):
    """Store each --attach file under a fresh uuid and rewrite its ./ ref in the body, as GitHub does."""
    attachments = {}
    for index, value in enumerate(ARGS):
        if value != "--attach":
            continue
        ref = ARGS[index + 1].split("#")[0]
        source = Path(ref).resolve()
        asset = str(uuid.uuid4())
        ASSETS.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, ASSETS / asset)
        if os.environ.get("FAKE_GH_TAMPER") == "evidence" and source.name.startswith("evidence_"):
            tamper(ASSETS / asset)
        attachments[asset] = source.name
        body = body.replace(f"]({ref})", f"]({ASSET_URL}{asset})")
    return body, attachments


def save(record):
    (STATE / "pr.json").write_text(json.dumps(record))
    print(record["url"])


def create_pr():
    body, attachments = attach(Path(option("--body-file")).read_text())
    save(
        {
            "number": NUMBER,
            "url": f"https://github.com/{REPO}/pull/{NUMBER}",
            "title": option("--title"),
            "base": option("--base"),
            "head": option("--head"),
            "draft": "--draft" in ARGS,
            "body": body,
            "attachments": attachments,
        }
    )


def edit_pr():
    record = load_pr()
    if not record or str(record["number"]) != ARGS[2]:
        fail(f"no pull requests found for {ARGS[2]}")
    body, attachments = attach(Path(option("--body-file")).read_text())
    record.update(title=option("--title", record["title"]), body=body, attachments=attachments)
    save(record)


def view_pr():
    record = load_pr()
    if not record or str(record["number"]) != ARGS[2]:
        fail("no pull requests found")
    fields = (option("--json") or "number,url,title,body").split(",")
    emit({key: record.get(key) for key in fields})


def rendered_html(record):
    images = "".join(
        f'<img src="file://{ASSETS / asset}" alt="{name}">'
        for asset, name in record["attachments"].items()
    )
    return f"<p>rendered</p>{images}"


def api():
    record = load_pr()
    if "/pulls/" in ARGS[1] and record:
        emit(
            {
                "title": record["title"],
                "number": record["number"],
                "body_html": rendered_html(record),
            }
        )
    elif "/branches/" in ARGS[1]:
        emit({"name": ARGS[1].rsplit("/", 1)[-1]})
    else:
        fail(f"fake gh: unsupported api {ARGS[1]}")


def main():
    log = {"argv": ARGS, "cwd": os.getcwd()}
    with (STATE / "calls.log").open("a") as handle:
        handle.write(json.dumps(log) + "\n")
    command = " ".join(ARGS[:2])
    if command == "repo view":
        emit({"nameWithOwner": REPO})
    elif command == "pr list":
        record = load_pr()
        emit([{"number": record["number"], "url": record["url"]}] if record else [])
    elif command in ("pr create", "pr edit", "pr view"):
        {"pr create": create_pr, "pr edit": edit_pr, "pr view": view_pr}[command]()
    elif ARGS[:1] == ["api"]:
        api()
    else:
        fail(f"fake gh: unsupported {ARGS}")


STATE.mkdir(parents=True, exist_ok=True)
main()
