"""Test PR target resolution, guards and recovery with an injected runner; GitHub is never contacted."""

import importlib.util
import json
import shlex
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pr_post", ROOT / "tools/pr-evidence/pr_post.py")
post = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(post)

URL = "https://github.com/owner/repo/pull/7"
REFS = ["./architecture_before.png", "./evidence_0.png"]


def done(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class FakeRunner:
    """Routes commands by prefix; records (argv, cwd). `routes` maps a prefix string to a result or callable."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, argv, cwd=None, **unused):
        self.calls.append((list(argv), cwd))
        line = " ".join(argv)
        for prefix, result in self.routes.items():
            if line.startswith(prefix):
                return result(argv) if callable(result) else result
        raise AssertionError(f"unexpected command: {line}")

    def commands(self):
        return [" ".join(argv) for argv, unused in self.calls]


class FakeGuard:
    def __init__(self, reason=None, error=None, log=None):
        self.reason, self.error, self.log = reason, error, log if log is not None else []
        self.REASON = reason

    def check(self, cwd, command, repo_cwd=None):
        self.log.append(("check", cwd, command))
        if self.error:
            raise self.error
        return self.reason

    def blocked(self, tool, arg):
        self.log.append(("blocked", tool, arg))
        if self.error:
            raise self.error
        return bool(self.reason)


def spec(**values):
    base = dict(
        pr_number=None, title="Title", base=None, head="feat/x", draft=False, repo="owner/repo"
    )
    return types.SimpleNamespace(**{**base, **values})


def create_routes(open_prs="[]", create=None):
    return {
        "gh api repos/owner/repo/branches/feat/x": done("{}"),
        "gh pr list": done(open_prs),
        "gh pr create": create or done(URL + "\n"),
        "gh pr view 7 --repo owner/repo --json url": done(json.dumps({"url": URL})),
        "gh pr view 7 --repo owner/repo --json body,title": done(
            json.dumps({"body": "posted", "title": "Real title"})
        ),
        "gh pr edit": done(URL + "\n"),
        "gh api repos/owner/repo/pulls/7": done('{"body_html":"<p>x</p>"}'),
    }


class PostTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.output = Path(self.temporary.name)

    def run_post(self, runner, options=None, pr_guard=None, task_guard=None):
        guards = (pr_guard or FakeGuard(), task_guard or FakeGuard())
        return post.post_pr(options or spec(), self.output, REFS, guards, "/invocation", runner)

    def test_guards_get_exact_command_and_output_cwd_before_any_gh_write(self):
        runner = FakeRunner(create_routes())
        log = []

        def pr_check(cwd, command, repo_cwd=None):
            self.assertFalse(
                [call for call in runner.commands() if call.startswith("gh pr create")]
            )
            log.append((cwd, command, repo_cwd))

        pr_guard, task_guard = FakeGuard(log=log), FakeGuard(log=log)
        pr_guard.check = pr_check
        self.run_post(runner, pr_guard=pr_guard, task_guard=task_guard)
        argv = post.gh_argv(
            post.Target("create", "owner/repo", None, "Title", None, "feat/x", False), REFS
        )
        self.assertEqual(log[0], (str(self.output), shlex.join(argv), "/invocation"))
        self.assertEqual(log[1], ("blocked", "Bash", shlex.join(argv)))
        create = next(call for call in runner.calls if call[0][:3] == ["gh", "pr", "create"])
        self.assertEqual(create[0], argv)
        self.assertEqual(create[1], str(self.output))

    def test_block_from_either_guard_means_no_gh_write(self):
        for name in ("pr", "task"):
            runner = FakeRunner(create_routes())
            blocking = FakeGuard(reason="Blocked: nope. Longer text.")
            guards = {"pr": (blocking, FakeGuard()), "task": (FakeGuard(), blocking)}[name]
            with self.subTest(guard=name), self.assertRaisesRegex(ValueError, "^Blocked: nope\\.$"):
                post.post_pr(spec(), self.output, REFS, guards, "/invocation", runner)
            self.assertFalse(
                [
                    call
                    for call in runner.commands()
                    if call.startswith(("gh pr create", "gh pr edit"))
                ]
            )

    def test_guard_exception_fails_closed(self):
        runner = FakeRunner(create_routes())
        with self.assertRaisesRegex(ValueError, "Guard check failed"):
            self.run_post(runner, pr_guard=FakeGuard(error=RuntimeError("boom")))
        self.assertFalse([call for call in runner.commands() if call.startswith("gh pr create")])

    def test_open_pr_for_head_turns_create_into_edit_with_title(self):
        runner = FakeRunner(create_routes(open_prs=f'[{{"number":7,"url":"{URL}"}}]'))
        result = self.run_post(runner)
        self.assertEqual(result["action"], "edit")
        self.assertTrue(
            any(
                call.startswith(
                    "gh pr edit 7 --repo owner/repo --title Title --body-file body.md --attach ./architecture_before.png"
                )
                for call in runner.commands()
            )
        )
        self.assertFalse([call for call in runner.commands() if call.startswith("gh pr create")])

    def test_front_matter_pr_edits_without_branch_lookup(self):
        runner = FakeRunner(create_routes())
        result = self.run_post(runner, spec(pr_number=7, head=None))
        self.assertEqual(result["action"], "edit")
        self.assertFalse(
            [call for call in runner.commands() if "branches" in call or "pr list" in call]
        )

    def test_missing_remote_branch_says_push_first(self):
        routes = create_routes()
        routes["gh api repos/owner/repo/branches/feat/x"] = done("", 1, "Not Found")
        with self.assertRaisesRegex(ValueError, "push branch feat/x first"):
            self.run_post(FakeRunner(routes))

    def test_create_passes_base_head_and_draft(self):
        runner = FakeRunner(create_routes())
        result = self.run_post(runner, spec(base="main", draft=True))
        self.assertEqual(
            (result["number"], result["url"], result["action"], result["gh_error"]),
            (7, URL, "create", None),
        )
        self.assertTrue(
            any(
                call.startswith(
                    "gh pr create --repo owner/repo --title Title --base main --head feat/x --draft --body-file body.md"
                )
                for call in runner.commands()
            )
        )

    def test_partial_upload_recovers_pr_from_head_lookup_and_reports_gh_error(self):
        calls = {"list": 0}

        def listing(argv):
            calls["list"] += 1
            return done("[]" if calls["list"] == 1 else f'[{{"number":7,"url":"{URL}"}}]')

        routes = create_routes(create=done("", 1, "step\nupload failed for ./evidence_0.png"))
        routes["gh pr list"] = listing
        result = self.run_post(FakeRunner(routes))
        self.assertEqual(result["number"], 7)
        self.assertEqual(result["gh_error"], "gh: upload failed for ./evidence_0.png")

    def test_failed_create_without_any_pr_raises_last_stderr_line(self):
        routes = create_routes(create=done("", 1, "first\nnetwork down"))
        with self.assertRaisesRegex(post.CommandError, "^gh: network down$"):
            self.run_post(FakeRunner(routes))


class IdentityAndFetchTests(unittest.TestCase):
    def test_identity_uses_last_pull_url_in_stdout(self):
        stdout = "Creating pull request\nhttps://github.com/owner/repo/pull/3\nhttps://github.com/owner/repo/pull/12\n"
        target = post.Target("create", "owner/repo", None, "T", None, "h", False)
        self.assertEqual(
            post.pr_identity(stdout, target, None, FakeRunner({})),
            (12, "https://github.com/owner/repo/pull/12"),
        )

    def test_identity_falls_back_to_pr_view(self):
        runner = FakeRunner(
            {"gh pr view 5": done(json.dumps({"url": "https://github.com/owner/repo/pull/5"}))}
        )
        target = post.Target("edit", "owner/repo", 5, "T", None, None, False)
        self.assertEqual(
            post.pr_identity("", target, None, runner), (5, "https://github.com/owner/repo/pull/5")
        )

    def test_fetch_posted_returns_body_title_and_rendered_html(self):
        posted = post.fetch_posted("owner/repo", 7, None, FakeRunner(create_routes()))
        self.assertEqual(posted, {"body": "posted", "title": "Real title", "body_html": "<p>x</p>"})

    def test_fetch_posted_fails_without_rendered_html(self):
        routes = create_routes()
        routes["gh api repos/owner/repo/pulls/7"] = done("{}")
        with self.assertRaisesRegex(ValueError, "no body_html"):
            post.fetch_posted("owner/repo", 7, None, FakeRunner(routes))

    def test_first_sentence_cuts_at_period_or_newline(self):
        self.assertEqual(post.first_sentence("Blocked: a b. Next one."), "Blocked: a b.")
        self.assertEqual(post.first_sentence("one line\nsecond"), "one line")


if __name__ == "__main__":
    unittest.main()
