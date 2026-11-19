"""Create or edit a PR with attachments and read the posted PR back.

Every external call goes through an injectable runner (subprocess.run signature), so tests need no GitHub.
"""

import json
import os
import re
import shlex
import subprocess
from typing import NamedTuple

GH_TIMEOUT = 300
PR_URL = re.compile(r"(https://\S*?/pull/(\d+))")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n")


class CommandError(ValueError):
    """A command failed; the message is `<program>: <last output line>`."""


class Target(NamedTuple):
    action: str  # "create" or "edit"
    repo: str
    number: int | None
    title: str
    base: str | None
    head: str | None
    draft: bool


def first_sentence(text):
    return SENTENCE_END.split((text or "").strip(), maxsplit=1)[0]


def failure(argv, result):
    lines = (result.stderr or result.stdout or "").strip().splitlines()
    detail = lines[-1].strip() if lines else f"exit {result.returncode}"
    return CommandError(f"{os.path.basename(str(argv[0]))}: {detail}")


def run_gh(argv, cwd, runner=subprocess.run):
    """Run one command with prompts disabled; the caller inspects returncode."""
    environment = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    return runner(
        [str(part) for part in argv],
        cwd=str(cwd) if cwd else None,
        env=environment,
        capture_output=True,
        text=True,
        timeout=GH_TIMEOUT,
    )


def run_checked(argv, cwd, runner=subprocess.run):
    """Run one command and return stdout; raise CommandError with the last output line on a non-zero exit."""
    result = run_gh(argv, cwd, runner)
    if result.returncode:
        raise failure(argv, result)
    return result.stdout or ""


def default_repo(cwd, runner):
    return run_checked(
        ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], cwd, runner
    ).strip()


def default_head(cwd, runner):
    return run_checked(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd, runner).strip()


def open_pr_for(repo, head, cwd, runner):
    """The open PR whose head branch is `head`, or None."""
    listing = run_checked(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            repo,
            "--head",
            head,
            "--state",
            "open",
            "--json",
            "number,url",
        ],
        cwd,
        runner,
    )
    found = json.loads(listing or "[]")
    return found[0] if found else None


def require_remote_branch(repo, head, cwd, runner):
    result = run_gh(["gh", "api", f"repos/{repo}/branches/{head}"], cwd, runner)
    if result.returncode:
        raise ValueError(f"Head branch {head} not found in {repo}: push branch {head} first.")


def resolve_target(spec, cwd, runner=subprocess.run):
    """Decide create or edit: the front matter `pr:`, else an open PR for the head branch, else create."""
    repo = spec.repo or default_repo(cwd, runner)
    if spec.pr_number:
        return Target("edit", repo, int(spec.pr_number), spec.title, None, spec.head, False)
    head = spec.head or default_head(cwd, runner)
    require_remote_branch(repo, head, cwd, runner)
    existing = open_pr_for(repo, head, cwd, runner)
    if existing:
        return Target("edit", repo, int(existing["number"]), spec.title, None, head, False)
    return Target("create", repo, None, spec.title, spec.base, head, bool(spec.draft))


def gh_argv(target, attach_refs):
    argv = ["gh", "pr", target.action]
    if target.action == "edit":
        argv.append(str(target.number))
    argv += ["--repo", target.repo, "--title", target.title]
    if target.action == "create":
        if target.base:
            argv += ["--base", target.base]
        argv += ["--head", target.head]
        if target.draft:
            argv.append("--draft")
    argv += ["--body-file", "body.md"]
    for ref in attach_refs:
        argv += ["--attach", ref]
    return argv


def guard_gate(pr_guard, task_guard, output, argv, repo_cwd=None):
    """Run the same guards the hooks run; any block or failure stops before gh is called."""
    command = shlex.join(argv)
    try:
        reason = pr_guard.check(str(output), command, repo_cwd=repo_cwd)
        if reason is None and task_guard.blocked("Bash", command):
            reason = task_guard.REASON
    except Exception as error:
        raise ValueError(f"Guard check failed, refusing to call gh: {error}") from error
    if reason is not None:
        raise ValueError(first_sentence(reason))


def view_pr(repo, number, fields, cwd, runner):
    return json.loads(
        run_checked(
            ["gh", "pr", "view", str(number), "--repo", repo, "--json", fields], cwd, runner
        )
    )


def pr_identity(stdout, target, cwd, runner):
    """(number, url) from the last /pull/N URL in stdout, else by lookup; None when not found."""
    found = PR_URL.findall(stdout or "")
    if found:
        return int(found[-1][1]), found[-1][0]
    if target.number:
        return target.number, view_pr(target.repo, target.number, "url", cwd, runner)["url"]
    existing = open_pr_for(target.repo, target.head, cwd, runner)
    return (int(existing["number"]), existing["url"]) if existing else None


def settle_identity(result, target, cwd, runner):
    """Identify the PR even when gh exited non-zero after partially creating it (failed attachment)."""
    identity = pr_identity(result.stdout, target, cwd, runner)
    if identity:
        return identity
    raise failure(["gh"], result)


def fetch_posted(repo, number, cwd=None, runner=subprocess.run):
    """The posted raw body and title plus the HTML GitHub renders from it."""
    posted = view_pr(repo, number, "body,title", cwd, runner)
    argv = [
        "gh",
        "api",
        f"repos/{repo}/pulls/{number}",
        "-H",
        "Accept: application/vnd.github.full+json",
    ]
    body_html = json.loads(run_checked(argv, cwd, runner)).get("body_html")
    if not body_html:
        raise ValueError(f"gh: no body_html for PR #{number}")
    return {
        "body": posted.get("body") or "",
        "title": posted.get("title") or "",
        "body_html": body_html,
    }


def post_pr(spec, output, attach_refs, guards, cwd, runner=subprocess.run):
    """Create or edit the PR from `output/body.md`. `guards` is (pr_guard, task_guard).

    `gh_error` is set when gh exited non-zero but the PR exists (a failed attachment), so verification can report it.
    """
    target = resolve_target(spec, cwd, runner)
    argv = gh_argv(target, attach_refs)
    guard_gate(guards[0], guards[1], output, argv, cwd)
    result = run_gh(argv, output, runner)
    number, url = settle_identity(result, target, cwd, runner)
    gh_error = str(failure(argv, result)) if result.returncode else None
    return {
        "repo": target.repo,
        "number": number,
        "url": url,
        "action": target.action,
        "gh_error": gh_error,
    }
