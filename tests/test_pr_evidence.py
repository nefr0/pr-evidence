"""Run `pr-evidence create` end to end against a fake gh; GitHub and browsers are never used."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FAKE_GH = ROOT / "tests/fixtures/fake_gh.py"
LOADER = importlib.machinery.SourceFileLoader("evidence_cli", str(ROOT / "bin/pr-evidence"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
CLI = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(CLI)

URL = "https://github.com/owner/repo/pull/7"
OLD_ARCH = {
    "title": "Arch",
    "items": [{"id": "a", "label": "Caller"}, {"id": "b", "label": "Old service"}],
    "edges": [{"from": "a", "to": "b", "label": "call"}],
}
NEW_ARCH = {
    "title": "Arch",
    "items": [{"id": "a", "label": "Caller"}, {"id": "c", "label": "New service"}],
    "edges": [{"from": "a", "to": "c", "label": "call"}],
}
# Synthetic parser fixtures only; these are not actual benchmark observations.
PR_MD = """---
title: Synthetic title
ab: ab.json
repo: owner/repo
head: feat/x
base: main
---
## What
- Synthetic fixture behavior.

## Why
- Synthetic fixture problem.

## How
- Synthetic fixture validation.

## Evidence
- shot.png: Synthetic image proves packaging only.
"""
AB_PROOF = {
    "method": "paired-before-after",
    "scenario": "Synthetic fixture validates a result.",
    "protocol": "Synthetic fixed input; one sample per arm; cold cache; fixture procedure.",
    "baseline": "Synthetic legacy fixture",
    "candidate": "Synthetic candidate fixture",
    "results": [{"metric": "Synthetic check outcome", "before": "missing", "after": "present"}],
    "quality": "Synthetic acceptance fixture passes in both arms.",
    "sources": ["Synthetic baseline and candidate fixture records in test_pr_evidence.py."],
    "limitations": "Synthetic data exercises packaging only; no performance inference.",
}


def hash_of(text, key):
    return re.search(rf"^  {key}: ([0-9a-f]{{16}})$", text, re.M).group(1)


REAL_GUARD = CLI.load_script("real_pr_evidence_guard", "bin/pr-evidence-guard")
CHORE_PR_MD = "## What\n- Synthetic chore change.\n\n## Why\n- Synthetic chore reason.\n"


class FakeGuard:
    REASON = "Blocked: fake guard reason."
    chore_from_git = staticmethod(REAL_GUARD.chore_from_git)

    def __init__(self, reason=None):
        self.reason = reason

    def check(self, cwd, command, repo_cwd=None):
        return self.reason

    def blocked(self, tool, command):
        return False


class CreateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.shot = self.folder / "shot.png"
        Image.new("RGB", (20, 20), "red").save(self.shot)
        self.path = self.folder / "pr.md"
        self.path.write_text(PR_MD)
        self.write_ab(AB_PROOF)
        self.init_repo()
        previous = os.getcwd()
        os.chdir(self.folder)
        self.addCleanup(os.chdir, previous)
        self.renders = 0
        self.state = self.folder / "gh-state"
        self.bin = self.folder / "bin"
        self.bin.mkdir()
        wrapper = self.bin / "gh"
        wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE_GH} "$@"\n')
        wrapper.chmod(0o755)

    def write_ab(self, data):
        (self.folder / "ab.json").write_text(json.dumps(data))

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=self.folder,
            check=True,
            capture_output=True,
        )

    def init_repo(self):
        """docs/architecture.json is committed on main, then changed on a branch; origin/main points at main."""
        spec = self.folder / "docs/architecture.json"
        spec.parent.mkdir()
        spec.write_text(json.dumps(OLD_ARCH))
        self.git("init", "-q", "-b", "main")
        self.git("add", "docs")
        self.git("commit", "-q", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "main")
        self.git("checkout", "-q", "-b", "feat/x")
        spec.write_text(json.dumps(NEW_ARCH))

    def render(self, pipeline, specs):
        self.renders += 1
        before, after = pipeline.output / "before.png", pipeline.output / "after.png"
        Image.new("RGB", (40, 30), "blue").save(before)
        Image.new("RGB", (40, 30), "green").save(after)
        return [before, after, before], [after]

    def run_cli(self, *argv, tamper=None, guard_reason=None):
        environment = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_STATE": str(self.state),
        }
        if tamper:
            environment["FAKE_GH_TAMPER"] = tamper
        out, err = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, environment))
            stack.enter_context(patch.object(CLI, "render_architecture", self.render))
            stack.enter_context(patch.object(CLI, "guard_module", lambda: FakeGuard(guard_reason)))
            stack.enter_context(patch.object(CLI, "task_guard_module", lambda: FakeGuard()))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            code = CLI.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def gh_calls(self):
        log = self.state / "calls.log"
        return (
            [" ".join(json.loads(line)["argv"]) for line in log.read_text().splitlines()]
            if log.exists()
            else []
        )

    def test_dry_run_prints_two_lines_writes_hashes_and_never_calls_gh(self):
        code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual((code, err), (0, ""))
        inspection = self.folder / "pr-evidence-out/inspection.png"
        self.assertEqual(out, f"inspect {inspection}\nhash 8 written\n")
        self.assertTrue(inspection.is_file())
        text = self.path.read_text()
        self.assertIn("hashes:\n", text)
        self.assertEqual(text.count("\n  "), 8)
        self.assertNotIn("pr: ", text)
        self.assertEqual(self.gh_calls(), [])

    def commit_arch_change(self):
        self.git("add", "docs")
        self.git("commit", "-q", "-m", "docs only")

    def test_chore_dry_run_writes_three_hashes_and_never_calls_gh(self):
        self.commit_arch_change()
        self.path.write_text(CHORE_PR_MD)
        code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual((code, out, err), (0, "hash 3 written\n", ""))
        text = self.path.read_text()
        self.assertEqual(text.count("\n  "), 3)
        self.assertEqual(self.renders, 0)
        self.assertFalse((self.folder / "pr-evidence-out/specs").exists())
        self.assertEqual((self.folder / "pr-evidence-out/body.md").read_text().count("## "), 2)
        self.assertEqual(self.gh_calls(), [])

    def test_chore_empty_pr_md_writes_title_hash_only(self):
        self.commit_arch_change()
        self.path.write_text("")
        code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual((code, out, err), (0, "hash 1 written\n", ""))
        self.assertEqual(self.gh_calls(), [])

    def test_chore_with_evidence_section_takes_the_full_path(self):
        self.commit_arch_change()
        self.path.write_text(
            CHORE_PR_MD + "\n## Evidence\n- shot.png: Synthetic image proves packaging only.\n"
        )
        code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("front matter: missing opening ---", err)

    def test_unchanged_architecture_fails_before_any_render(self):
        (self.folder / "docs/architecture.json").write_text(json.dumps(OLD_ARCH))
        code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual((code, out), (2, ""))
        self.assertRegex(
            err,
            r"^pr\.md:1 architecture: docs/architecture\.json identical to merge base [0-9a-f]{7}; "
            r"edit it or set architecture: unchanged \u2014 <reason>\n$",
        )
        self.assertEqual(self.renders, 0)

    def test_unchanged_architecture_with_waiver_still_renders(self):
        (self.folder / "docs/architecture.json").write_text(json.dumps(OLD_ARCH))
        self.path.write_text(
            PR_MD.replace(
                "base: main\n", "base: main\narchitecture: unchanged \u2014 config only\n"
            )
        )
        code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.renders, 1)

    def test_identical_rendered_diagrams_fail_without_waiver(self):
        def same(pipeline, specs):
            picture = pipeline.output / "same.png"
            Image.new("RGB", (40, 30), "blue").save(picture)
            return [picture, picture, picture], [picture]

        with patch.object(self, "render", same):
            code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual(code, 2)
        self.assertRegex(err, r"^pr\.md:1 architecture: before\.png identical to after\.png")

    def test_render_verb_prints_inspect_path_and_needs_no_ab_or_gh(self):
        (self.folder / "ab.json").unlink()
        self.path.write_text(
            PR_MD.replace("ab: ab.json\n", "").replace(
                "## Evidence\n- shot.png: Synthetic image proves packaging only.\n", ""
            )
        )
        code, out, err = self.run_cli("render", str(self.path))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, f"inspect {self.folder / 'pr-evidence-out/inspection.png'}\n")
        self.assertEqual(self.gh_calls(), [])

    def test_render_verb_applies_the_unchanged_check(self):
        (self.folder / "docs/architecture.json").write_text(json.dumps(OLD_ARCH))
        code, out, err = self.run_cli("render", str(self.path))
        self.assertEqual(code, 2)
        self.assertIn("identical to merge base", err)
        self.assertEqual(self.renders, 0)

    def test_create_prints_url_and_hash_line_and_records_pr(self):
        code, out, err = self.run_cli("create", str(self.path))
        self.assertEqual((code, out, err), (0, f"{URL}\nhash 8/8 ok\n", ""))
        text = self.path.read_text()
        self.assertIn("\npr: 7\n", text)
        self.assertIn("hashes:\n", text)
        self.assertTrue(
            any(
                call.startswith(
                    "pr create --repo owner/repo --title Synthetic title --base main --head feat/x"
                )
                for call in self.gh_calls()
            )
        )

    def test_rerun_after_editing_how_edits_the_same_pr(self):
        self.run_cli("create", str(self.path))
        before = self.path.read_text()
        self.path.write_text(
            before.replace(
                "- Synthetic fixture validation.", "- Synthetic fixture validation, edited."
            )
        )
        code, out, err = self.run_cli("create", str(self.path))
        self.assertEqual((code, out, err), (0, f"{URL}\nhash 8/8 ok\n", ""))
        edits = [call for call in self.gh_calls() if call.startswith("pr edit 7")]
        self.assertEqual(len(edits), 1)
        self.assertIn("--title Synthetic title", edits[0])
        self.assertEqual(len([call for call in self.gh_calls() if call.startswith("pr create")]), 1)
        self.assertNotEqual(hash_of(before, "how"), hash_of(self.path.read_text(), "how"))
        self.assertEqual(hash_of(before, "what"), hash_of(self.path.read_text(), "what"))

    def test_tampered_evidence_reports_only_that_section(self):
        code, out, err = self.run_cli("create", str(self.path), tamper="evidence")
        self.assertEqual((code, out, err), (1, "", "hash mismatch: screenshot_evidence\n"))
        self.assertIn("\npr: 7\n", self.path.read_text())

    def test_todo_in_what_exits_two_with_line_and_never_calls_gh(self):
        text = PR_MD.replace("- Synthetic fixture behavior.", "- TODO: describe the change")
        self.path.write_text(text)
        line = text.splitlines().index("- TODO: describe the change") + 1
        code, out, err = self.run_cli("create", str(self.path))
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith(f"pr.md:{line} What: "), err)
        self.assertEqual(self.gh_calls(), [])

    def test_every_problem_is_listed_at_once(self):
        text = PR_MD.replace("- Synthetic fixture behavior.", "- TODO: describe the change")
        self.path.write_text(text)
        self.write_ab(
            {**AB_PROOF, "candidate": "synthetic legacy fixture", "quality": "TODO fill in"}
        )
        code, out, err = self.run_cli("create", str(self.path))
        self.assertEqual(code, 2)
        lines = err.splitlines()
        self.assertEqual(
            [line.split(": ")[0] for line in lines],
            ["ab.json quality", "ab.json candidate", "pr.md:9 What"],
        )
        self.assertTrue(lines[0].endswith(": placeholder"), lines[2])
        self.assertEqual(self.gh_calls(), [])

    def test_missing_architecture_spec_is_reported_before_any_gh_call(self):
        (self.folder / "docs/architecture.json").unlink()
        code, out, err = self.run_cli("create", str(self.path), "--dry-run")
        self.assertEqual(
            (code, out, err), (2, "", "pr.md:1 architecture: docs/architecture.json not found\n")
        )

    def test_architecture_specs_carry_computed_statuses(self):
        self.run_cli("create", str(self.path), "--dry-run")
        after = json.loads((self.folder / "pr-evidence-out/specs/after.json").read_text())
        self.assertEqual(
            {item["id"]: item["status"] for item in after["items"]},
            {"a": "unchanged", "c": "added", "b": "removed"},
        )
        before = json.loads((self.folder / "pr-evidence-out/specs/before.json").read_text())
        self.assertEqual(before, OLD_ARCH)

    def test_motion_evidence_needs_an_animated_gif(self):
        Image.new("RGB", (20, 20), "red").save(self.folder / "still.gif")
        self.path.write_text(PR_MD.replace("shot.png", "still.gif"))
        code, out, err = self.run_cli("create", str(self.path))
        self.assertEqual(code, 2)
        self.assertRegex(err, r"^pr\.md:\d+ Evidence: motion needs an animated GIF")

    def test_guard_block_means_no_pr_mutation(self):
        code, out, err = self.run_cli(
            "create", str(self.path), guard_reason="Blocked: not allowed. More detail follows."
        )
        self.assertEqual((code, out, err), (1, "", "Blocked: not allowed.\n"))
        self.assertFalse(
            [call for call in self.gh_calls() if call.startswith(("pr create", "pr edit"))]
        )
        self.assertNotIn("pr:", self.path.read_text())

    def test_verbose_reports_stages_on_stderr_and_help_lists_create_and_render(self):
        code, out, err = self.run_cli("create", str(self.path), "--dry-run", "-v")
        self.assertEqual(code, 0)
        self.assertIn("stage media-0 created", err)
        self.assertEqual(out.count("\n"), 2)
        code, out, err = self.run_cli("create", str(self.path), "--dry-run", "-v")
        self.assertIn("stage media-0 reused", err)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer), self.assertRaises(SystemExit):
            CLI.main(["-h"])
        self.assertIn("{create,render}", buffer.getvalue())


class VerifyRetryTests(unittest.TestCase):
    """Pre-existing transient: a fresh attachment may be unresolved for a few seconds after posting."""

    class Post:
        def fetch_posted(self, repo, number, cwd):
            return {}

    def run_retry(self, outcomes):
        queue, sleeps = list(outcomes), []
        with patch.object(CLI, "verify", side_effect=lambda *args: queue.pop(0)) as verify:
            result = CLI.verify_with_retry(
                self.Post(), {"repo": "o/r", "number": 1}, {}, sleeps.append
            )
        return result, sleeps, verify.call_count

    def test_retries_unresolved_image_then_succeeds(self):
        unresolved = ["hash error: image 1 unresolved"]
        self.assertEqual(self.run_retry([unresolved, []]), ([], [5], 2))

    def test_gives_up_after_three_tries(self):
        unresolved = ["hash error: image 1 unresolved"]
        self.assertEqual(self.run_retry([unresolved] * 3), (unresolved, [5, 10], 3))

    def test_mismatch_is_not_retried(self):
        mismatch = ["hash mismatch: what"]
        self.assertEqual(self.run_retry([mismatch]), (mismatch, [], 1))


if __name__ == "__main__":
    unittest.main()
