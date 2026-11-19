"""Exercise the shared PR screenshot guard without contacting GitHub."""

import importlib.machinery
import importlib.util
import io
import json
import re
import shlex
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

GUARD_PATH = Path(__file__).resolve().parents[1] / "bin" / "pr-evidence-guard"
LOADER = importlib.machinery.SourceFileLoader("pr_evidence_guard", str(GUARD_PATH))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
guard = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(guard)
REAL_RUN = guard.subprocess.run

IMAGE_URL = "https://github.com/user-attachments/assets/abc123"
EVIDENCE = (
    "## Screenshot evidence\n"
    f"![Validation result]({IMAGE_URL})\n"
    "The terminal shows successful validation of the changed behavior.\n"
)
BEFORE_RENDER_URL = "https://github.com/user-attachments/assets/architecture-before.png"
AFTER_RENDER_URL = "https://github.com/user-attachments/assets/architecture-after.svg"
BEFORE_DIAGRAM = (
    'direction: right\nclient: "Client before"\napi: "API (legacy)"\nclient -> api: HTTPS requests'
)
AFTER_DIAGRAM = 'direction: right\nclient: "Client after"\napi: "API; validated | requests"\nclient -> api: Validated HTTPS requests'


def diagram_item(diagram):
    return (
        "- Architecture:\n\n  ```d2\n"
        + "\n".join("  " + line for line in diagram.splitlines())
        + "\n  ```\n"
    )


# Synthetic observations test structure only; they are not actual benchmark evidence.
COMPARISON = (
    "## A/B results\n"
    "- Method: paired before/after\n"
    "- Scenario: Synthetic fixture checks required validation.\n"
    "- Protocol: Synthetic fixed input; one sample per arm; cold cache; fixture procedure.\n"
    "- Baseline: Synthetic legacy validator fixture\n"
    "- Candidate: Synthetic candidate validator fixture\n"
    "- Result: Synthetic rejection assertion; Before: missing; After: present\n"
    "- Quality: Synthetic acceptance checks pass in both arms.\n"
    "- Source: Synthetic baseline and candidate fixture records in test_pr_evidence_guard.py.\n"
    "- Limitations: Synthetic parser fixture only; no performance inference.\n\n"
)

VALID_BODY = (
    "## What\n- Add shared PR validation.\n\n"
    "## Why\n- Reviewers need evidence for every provider.\n\n"
    "## How\n- Validate the body before creating or merging a PR.\n\n"
    + COMPARISON
    + "## Architecture before\n"
    f"- ![Architecture before]({BEFORE_RENDER_URL})\n\n"
    "## Architecture after\n"
    f"- ![Architecture after]({AFTER_RENDER_URL})\n\n"
    "## Screenshot evidence\n"
    "- Evidence type: static\n"
    "- The terminal shows successful validation of the changed behavior.\n"
    f"- ![Validation result]({IMAGE_URL})\n"
)


class EvidenceTests(unittest.TestCase):
    def test_accepts_embedded_https_image_with_caption(self):
        self.assertTrue(guard.has_evidence(EVIDENCE))

    def test_accepts_html_image(self):
        self.assertTrue(
            guard.has_evidence(
                EVIDENCE.replace(
                    f"![Validation result]({IMAGE_URL})",
                    f'<img src="{IMAGE_URL}" alt="Validation result">',
                )
            )
        )

    def test_rejects_missing_section_caption_or_real_image(self):
        bodies = [
            None,
            "",
            EVIDENCE.replace("## Screenshot evidence", "## Testing"),
            f"## Screenshot evidence\n![Validation result]({IMAGE_URL})\n",
            EVIDENCE.replace("![Validation result]", "[Validation result]"),
        ]
        for body in bodies:
            with self.subTest(body=body):
                self.assertFalse(guard.has_evidence(body))

    def test_rejects_local_insecure_and_placeholder_urls(self):
        urls = [
            "/tmp/screenshot.png",
            "file:///tmp/screenshot.png",
            "http://github.com/image.png",
            "https://localhost/image.png",
            "https://127.0.0.1/image.png",
            "https://example.com/image.png",
            "https://screenshots.invalid/image.png",
            "https://images.test/image.png",
            "https://github.com/placeholder.png",
            "https://github.com/",
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertFalse(guard.has_evidence(EVIDENCE.replace(IMAGE_URL, url)))

    def test_rejects_images_inside_comments_or_code_examples(self):
        image = f"![Validation result]({IMAGE_URL})"
        for wrapper in [f"<!-- {image} -->", f"```markdown\n{image}\n```", f"~~~\n{image}\n~~~"]:
            with self.subTest(wrapper=wrapper):
                self.assertFalse(guard.has_evidence(EVIDENCE.replace(image, wrapper)))


class BodyValidationTests(unittest.TestCase):
    def test_accepts_complete_bulleted_body_with_architecture_images_only(self):
        self.assertIsNone(guard.validate_body(VALID_BODY))

    def test_comparison_requires_each_metadata_bullet(self):
        for label in [
            "Method",
            "Scenario",
            "Protocol",
            "Baseline",
            "Candidate",
            "Result",
            "Quality",
            "Source",
            "Limitations",
        ]:
            missing = re.sub(r"^- " + label + r":.*\n", "", VALID_BODY, flags=re.M)
            with self.subTest(label=label):
                self.assertIsNotNone(guard.validate_body(missing))

    def test_comparison_rejects_duplicate_fixed_labels(self):
        for label in [
            "Method",
            "Scenario",
            "Protocol",
            "Baseline",
            "Candidate",
            "Quality",
            "Limitations",
        ]:
            bullet = re.search(r"^- " + label + r":.*\n", VALID_BODY, flags=re.M).group()
            with self.subTest(label=label):
                self.assertIsNotNone(guard.validate_body(VALID_BODY.replace(bullet, bullet * 2)))

    def test_comparison_rejects_placeholders_bad_method_and_partial_results(self):
        invalid = [
            "- Result: fixture; Before: pass",
            "- Result: fixture; Before: ; After: pass",
            "- Result: fixture; Before: pass; After: TBD",
            "- Result: TODO; Before: pass; After: pass",
        ]
        original = "- Result: Synthetic rejection assertion; Before: missing; After: present"
        for replacement in invalid:
            with self.subTest(replacement=replacement):
                self.assertIsNotNone(guard.validate_body(VALID_BODY.replace(original, replacement)))
        for value in ["TODO", "TBD", "N/A", "not measured", "replace-me", ""]:
            body = VALID_BODY.replace("Synthetic acceptance checks pass in both arms.", value)
            self.assertIsNotNone(guard.validate_body(body))
        self.assertIsNotNone(
            guard.validate_body(VALID_BODY.replace("Method: paired before/after", "Method: A/B"))
        )
        self.assertIsNotNone(
            guard.validate_body(
                VALID_BODY.replace(
                    "Synthetic candidate validator fixture", "Synthetic legacy validator fixture"
                )
            )
        )

    def test_comparison_accepts_equal_worse_categorical_and_randomized_method(self):
        original = "- Result: Synthetic rejection assertion; Before: missing; After: present"
        for result in [
            "- Result: Synthetic tokens; Before: 10 tokens; After: 12 tokens",
            "- Result: Synthetic check; Before: pass; After: pass",
            "- Result: Synthetic check; Before: absent; After: present",
        ]:
            with self.subTest(result=result):
                self.assertIsNone(guard.validate_body(VALID_BODY.replace(original, result)))
        self.assertIsNone(
            guard.validate_body(
                VALID_BODY.replace("Method: paired before/after", "Method: randomized A/B")
            )
        )

    def test_body_validation_does_not_require_the_d2_compiler(self):
        def run(args, **kwargs):
            if Path(args[0]).name == "d2":
                raise AssertionError(
                    "PR body validation must not compile local architecture source."
                )
            return REAL_RUN(args, **kwargs)

        with mock.patch.object(guard.subprocess, "run", side_effect=run):
            self.assertIsNone(guard.validate_body(VALID_BODY))

    def test_requires_exactly_one_known_evidence_type(self):
        evidence_type = "- Evidence type: static\n"
        replacements = [
            "",
            "- Evidence type: video\n",
            evidence_type * 2,
            evidence_type + "- Evidence type: motion\n",
        ]
        for replacement in replacements:
            with self.subTest(replacement=replacement):
                body = VALID_BODY.replace(evidence_type, replacement)
                self.assertIsNotNone(guard.validate_body(body))

    def test_temporal_behavior_requires_motion_evidence(self):
        behaviors = [
            "Fix layout shifts.",
            "Fix layout jumps.",
            "Prevent flicker.",
            "Fix scrolling.",
            "Preserve scroll anchoring.",
            "Fix animation.",
            "Fix transition timing.",
            "Fix a race in loading indicators.",
        ]
        for behavior in behaviors:
            with self.subTest(behavior=behavior):
                body = VALID_BODY.replace("Add shared PR validation.", behavior)
                self.assertIsNotNone(guard.validate_body(body))

    def test_checks_temporal_behavior_in_why_and_how(self):
        for explanation in [
            "Reviewers need evidence for every provider.",
            "Validate the body before creating or merging a PR.",
        ]:
            with self.subTest(explanation=explanation):
                body = VALID_BODY.replace(explanation, "Prevent layout shifts.")
                self.assertIsNotNone(guard.validate_body(body))

    def test_motion_evidence_validates_embedded_image_urls(self):
        body = VALID_BODY.replace("Evidence type: static", "Evidence type: motion")
        body = body.replace("Add shared PR validation.", "Prevent layout shifts.")
        with mock.patch.object(guard, "validate_motion", return_value=None) as validate_motion:
            self.assertIsNone(guard.validate_body(body))
        validate_motion.assert_called_once_with([IMAGE_URL])

    def test_motion_evidence_rejects_a_static_image(self):
        body = VALID_BODY.replace("Evidence type: static", "Evidence type: motion")
        body = body.replace(IMAGE_URL, "https://github.com/user-attachments/assets/result.png")
        with mock.patch.object(
            guard, "validate_motion", return_value="Motion evidence requires an animated GIF."
        ):
            self.assertIsNotNone(guard.validate_body(body))

    def test_static_evidence_does_not_fetch_images(self):
        with mock.patch.object(guard, "validate_motion") as validate_motion:
            self.assertIsNone(guard.validate_body(VALID_BODY))
        validate_motion.assert_not_called()

    def test_requires_each_named_section(self):
        for section in [
            "What",
            "Why",
            "How",
            "A/B results",
            "Architecture before",
            "Architecture after",
            "Screenshot evidence",
        ]:
            body = re.sub(
                r"^## " + re.escape(section) + r"\n.*?(?=^## |\Z)",
                "",
                VALID_BODY,
                flags=re.M | re.S,
            )
            with self.subTest(section=section):
                self.assertIsNotNone(guard.validate_body(body))

    def test_rejection_names_missing_sections_and_the_body_generator(self):
        body = re.sub(
            r"^## (?:Why|A/B results|Architecture after)\n.*?(?=^## |\Z)",
            "",
            VALID_BODY,
            flags=re.M | re.S,
        )
        bare = "missing sections: ## Why, ## How, ## A/B results, ## Architecture before, ## Architecture after, ## Screenshot evidence"
        for candidate, missing in [
            (body, "missing sections: ## Why, ## A/B results, ## Architecture after"),
            ("## What\n- x\n", bare),
        ]:
            with self.subTest(body=candidate):
                reason = guard.validate_body(candidate)
                self.assertIn(missing, reason)
                self.assertIn(
                    "cp config/pr-evidence-example.md pr.md", reason
                )
                self.assertIn("pr-evidence create pr.md", reason)
        self.assertNotIn(
            "missing sections",
            guard.validate_body(VALID_BODY.replace("- Evidence type: static\n", "")) or "",
        )

    def test_required_explanation_sections_cannot_contain_only_empty_bullets(self):
        for explanation in [
            "Add shared PR validation.",
            "Reviewers need evidence for every provider.",
            "Validate the body before creating or merging a PR.",
        ]:
            with self.subTest(explanation=explanation):
                self.assertIsNotNone(
                    guard.validate_body(VALID_BODY.replace("- " + explanation, "-"))
                )

    def test_screenshot_must_render_as_an_image_instead_of_inline_code(self):
        image = f"![Validation result]({IMAGE_URL})"
        self.assertIsNotNone(guard.validate_body(VALID_BODY.replace(image, f"`{image}`")))

    def test_rejects_standalone_prose_inside_and_outside_sections(self):
        bodies = [
            VALID_BODY.replace("- Add shared PR validation.", "Add shared PR validation."),
            "This PR adds shared validation.\n\n" + VALID_BODY,
            VALID_BODY + "\nThis is an unbulleted closing paragraph.\n",
        ]
        for body in bodies:
            with self.subTest(body=body):
                self.assertIsNotNone(guard.validate_body(body))

    def test_rejects_pasted_architecture_source_even_with_rendered_images(self):
        for section, diagram in [
            ("Architecture before", BEFORE_DIAGRAM),
            ("Architecture after", AFTER_DIAGRAM),
        ]:
            for language in ["d2", "mermaid", ""]:
                with self.subTest(section=section, language=language):
                    source = diagram_item(diagram).replace("```d2", "```" + language)
                    body = VALID_BODY.replace(
                        "## " + section + "\n", "## " + section + "\n" + source
                    )
                    self.assertIsNotNone(guard.validate_body(body))

    def test_rejects_standalone_architecture_source(self):
        source = "```d2\n" + BEFORE_DIAGRAM + "\n```\n"
        body = VALID_BODY.replace("## Architecture before\n", "## Architecture before\n" + source)
        self.assertIsNotNone(guard.validate_body(body))

    def test_requires_a_render_image_in_each_architecture_section(self):
        for label, url in [
            ("Architecture before", BEFORE_RENDER_URL),
            ("Architecture after", AFTER_RENDER_URL),
        ]:
            with self.subTest(label=label):
                image = f"- ![{label}]({url})\n"
                self.assertIsNotNone(guard.validate_body(VALID_BODY.replace(image, "")))

    def test_rejects_local_insecure_or_nonembedded_architecture_renders(self):
        for replacement in [
            "/tmp/architecture.png",
            "http://github.com/architecture.png",
            "https://example.com/architecture.png",
        ]:
            with self.subTest(replacement=replacement):
                self.assertIsNotNone(
                    guard.validate_body(VALID_BODY.replace(BEFORE_RENDER_URL, replacement))
                )
        image = f"![Architecture before]({BEFORE_RENDER_URL})"
        self.assertIsNotNone(guard.validate_body(VALID_BODY.replace(image, f"`{image}`")))
        self.assertIsNotNone(
            guard.validate_body(
                VALID_BODY.replace(image, f"[Architecture before]({BEFORE_RENDER_URL})")
            )
        )

    def test_accepts_html_architecture_render(self):
        image = f"![Architecture after]({AFTER_RENDER_URL})"
        html = f'<img src="{AFTER_RENDER_URL}" alt="Architecture after">'
        self.assertIsNone(guard.validate_body(VALID_BODY.replace(image, html)))

    def test_accepts_linked_architecture_images_and_descriptive_alt_text(self):
        for label, url in [
            ("Architecture before", BEFORE_RENDER_URL),
            ("Architecture after", AFTER_RENDER_URL),
        ]:
            with self.subTest(label=label):
                image = f"![{label}]({url})"
                linked_image = f"[![{label}: blue nodes remain unchanged]({url})]({url})"
                self.assertIsNone(guard.validate_body(VALID_BODY.replace(image, linked_image)))

    def test_accepts_multiple_rendered_architecture_images_without_prose(self):
        image = f"![Architecture before]({BEFORE_RENDER_URL})"
        for replacement in [
            image + f" ![Architecture detail]({AFTER_RENDER_URL})",
            image + f' <img src="{AFTER_RENDER_URL}" alt="Changed nodes use orange">',
        ]:
            with self.subTest(replacement=replacement):
                self.assertIsNone(guard.validate_body(VALID_BODY.replace(image, replacement)))

    def test_rejects_explanatory_bullets_in_architecture_sections(self):
        for section in ["Architecture before", "Architecture after"]:
            for explanation in [
                "Blue nodes remain unchanged.",
                "Download the source.",
                "Compare the diagrams in the HTML preview.",
            ]:
                with self.subTest(section=section, explanation=explanation):
                    body = VALID_BODY.replace(f"## {section}\n", f"## {section}\n- {explanation}\n")
                    self.assertIsNotNone(guard.validate_body(body))

    def test_rejects_captions_mixed_with_architecture_images(self):
        for label, url in [
            ("Architecture before", BEFORE_RENDER_URL),
            ("Architecture after", AFTER_RENDER_URL),
        ]:
            image = f"![{label}]({url})"
            for replacement in [
                "Before: " + image,
                image + " Orange nodes were added.",
                image + "\n  Blue nodes remain unchanged.",
            ]:
                with self.subTest(label=label, replacement=replacement):
                    self.assertIsNotNone(
                        guard.validate_body(VALID_BODY.replace(image, replacement))
                    )

    def test_rejects_plain_links_in_architecture_sections(self):
        for label, url in [
            ("Architecture before", BEFORE_RENDER_URL),
            ("Architecture after", AFTER_RENDER_URL),
        ]:
            image = f"![{label}]({url})"
            for replacement in [
                f"[{label}]({url})",
                image + f" [Download SVG]({url})",
                image + f"\n- [HTML comparison]({url})",
            ]:
                with self.subTest(label=label, replacement=replacement):
                    self.assertIsNotNone(
                        guard.validate_body(VALID_BODY.replace(image, replacement))
                    )

    def test_missing_validator_dependency_fails_closed(self):
        with mock.patch.object(
            guard.subprocess, "run", side_effect=FileNotFoundError("node is unavailable")
        ):
            self.assertIsNotNone(guard.validate_body(VALID_BODY))

    def test_pasted_architecture_source_prevents_motion_validation(self):
        body = VALID_BODY.replace("Evidence type: static", "Evidence type: motion")
        body = body.replace(
            "## Architecture after\n", "## Architecture after\n" + diagram_item(AFTER_DIAGRAM)
        )
        with mock.patch.object(guard, "validate_motion") as validate_motion:
            self.assertIsNotNone(guard.validate_body(body))
        validate_motion.assert_not_called()


class MotionEvidenceTests(unittest.TestCase):
    @staticmethod
    def image_bytes(format, animated=False):
        output = io.BytesIO()
        first_frame = Image.new("RGB", (2, 2), "red")
        if animated:
            first_frame.save(
                output,
                format=format,
                save_all=True,
                append_images=[Image.new("RGB", (2, 2), "blue")],
                duration=100,
                loop=0,
            )
        else:
            first_frame.save(output, format=format)
        return output.getvalue()

    def test_accepts_real_animated_gif_at_extensionless_url(self):
        with mock.patch.object(
            guard, "fetch_gif", return_value=self.image_bytes("GIF", animated=True)
        ) as fetch:
            self.assertIsNone(guard.validate_motion([IMAGE_URL]))
        fetch.assert_called_once_with(IMAGE_URL)

    def test_rejects_single_frame_gif_and_png_even_with_gif_extension(self):
        for format in ["GIF", "PNG"]:
            with (
                self.subTest(format=format),
                mock.patch.object(guard, "fetch_gif", return_value=self.image_bytes(format)),
            ):
                self.assertIsNotNone(
                    guard.validate_motion(["https://github.com/user-attachments/assets/clip.gif"])
                )

    def test_rejects_invalid_image_bytes_and_failed_download(self):
        with mock.patch.object(guard, "fetch_gif", return_value=b"not an image"):
            self.assertIsNotNone(guard.validate_motion([IMAGE_URL]))
        with mock.patch.object(guard, "fetch_gif", side_effect=OSError("Download failed")):
            self.assertIsNotNone(guard.validate_motion([IMAGE_URL]))


UUID = "0b9a2c4e-1111-4222-8333-444455556666"
PRIVATE_URL = f"https://github.com/user-attachments/assets/{UUID}"
SIGNED_URL = f"https://private-user-images.githubusercontent.com/1/2-{UUID}.gif?jwt=secret&x=1"


def signed_html(src=SIGNED_URL):
    return (
        f'<p><animated-image><img src="{src.replace("&", "&amp;")}" alt="x"></animated-image></p>'
    )


class PrivateAttachmentTests(unittest.TestCase):
    def fake_run(self, body_html):
        def run(args, **kwargs):
            if args[0] != "gh":
                return REAL_RUN(args, **kwargs)
            if args[1] == "api":
                self.assertEqual(args[2], "repos/owner/repo/pulls/42")
                self.assertIn("Accept: application/vnd.github.full+json", args)
                return types.SimpleNamespace(
                    returncode=0, stdout=json.dumps({"body_html": body_html})
                )
            return types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"number": 42, "url": "https://github.com/owner/repo/pull/42"}),
            )

        return run

    def fetch(self, calls):
        def fetch_gif(url):
            calls.append(url)
            if url == SIGNED_URL:
                return MotionEvidenceTests.image_bytes("GIF", animated=True)
            raise OSError("HTTP Error 404")

        return fetch_gif

    def test_signed_url_supplies_gif_after_anonymous_404(self):
        calls = []
        with (
            mock.patch.object(guard, "fetch_gif", side_effect=self.fetch(calls)),
            mock.patch.object(guard.subprocess, "run", side_effect=self.fake_run(signed_html())),
        ):
            load = guard.merge_loader([], [], "/tmp", ["42"])
            self.assertIsNone(guard.validate_motion([PRIVATE_URL], load))
        self.assertEqual(calls, [PRIVATE_URL, SIGNED_URL])

    def test_body_html_is_fetched_once_per_merge_check(self):
        with (
            mock.patch.object(guard, "fetch_gif", side_effect=self.fetch([])),
            mock.patch.object(
                guard.subprocess, "run", side_effect=self.fake_run(signed_html())
            ) as run,
        ):
            load = guard.merge_loader([], [], "/tmp", ["42"])
            load(PRIVATE_URL)
            load(PRIVATE_URL)
        self.assertEqual(len([call for call in run.call_args_list if call.args[0][1] == "api"]), 1)

    def test_missing_uuid_in_body_html_still_blocks(self):
        other = signed_html(SIGNED_URL.replace(UUID, "ffffffff-1111-4222-8333-444455556666"))
        with (
            mock.patch.object(guard, "fetch_gif", side_effect=self.fetch([])),
            mock.patch.object(guard.subprocess, "run", side_effect=self.fake_run(other)),
        ):
            load = guard.merge_loader([], [], "/tmp", ["42"])
            self.assertIn("motion evidence needs", guard.validate_motion([PRIVATE_URL], load))

    def test_non_private_host_in_body_html_is_not_fetched(self):
        calls = []
        evil = signed_html(f"https://evil.example.com/{UUID}.gif")
        with (
            mock.patch.object(guard, "fetch_gif", side_effect=self.fetch(calls)),
            mock.patch.object(guard.subprocess, "run", side_effect=self.fake_run(evil)),
        ):
            load = guard.merge_loader([], [], "/tmp", ["42"])
            self.assertIsNotNone(guard.validate_motion([PRIVATE_URL], load))
        self.assertEqual(calls, [PRIVATE_URL])

    def test_non_attachment_url_behaves_as_before(self):
        with (
            mock.patch.object(guard, "fetch_gif", side_effect=OSError("404")),
            mock.patch.object(guard.subprocess, "run") as run,
        ):
            load = guard.merge_loader([], [], "/tmp", ["42"])
            self.assertIsNotNone(guard.validate_motion(["https://example.org/a.gif"], load))
        run.assert_not_called()

    def test_signed_fetch_rejects_other_hosts(self):
        with self.assertRaises(ValueError):
            guard.fetch_signed_gif("https://evil.example.com/x.gif")

    def test_merge_allows_private_motion_pr(self):
        body = VALID_BODY.replace("Evidence type: static", "Evidence type: motion").replace(
            IMAGE_URL, PRIVATE_URL
        )
        files = types.SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {"files": [{"path": "src/app.py", "additions": 100, "deletions": 0}]}
            ),
        )
        body_result = types.SimpleNamespace(returncode=0, stdout=json.dumps({"body": body}))
        fallback = self.fake_run(signed_html())

        def run(args, **kwargs):
            if args[0] == "gh" and args[-1] == "files":
                return files
            if args[0] == "gh" and args[-1] == "body":
                return body_result
            return fallback(args, **kwargs)

        with (
            mock.patch.object(guard, "fetch_gif", side_effect=self.fetch([])),
            mock.patch.object(guard.subprocess, "run", side_effect=run),
        ):
            self.assertIsNone(guard.check("/tmp", "gh --repo owner/repo pr merge 42 --squash"))


class CommandTests(unittest.TestCase):
    def test_create_requires_evidence_for_drafts_and_fill(self):
        for args in ["", "--draft", "--fill", "--body 'Tests passed'", "--body-file -"]:
            with self.subTest(args=args):
                self.assertIsNotNone(guard.check("/tmp", f"gh pr create {args}"))

    def test_chore_diff_measured_in_repo_cwd_when_output_is_outside(self):
        def git(cwd, *argv):
            subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            origin, repo, output = (
                root / "origin.git",
                root / "repo",
                root / "docs" / "pr-evidence-out",
            )
            repo.mkdir()
            output.mkdir(parents=True)
            git(root, "init", "--bare", "-b", "main", str(origin))
            git(repo, "init", "-b", "main")
            git(repo, "config", "user.email", "t@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / "app.py").write_text("one = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-m", "base")
            git(repo, "remote", "add", "origin", str(origin))
            git(repo, "push", "origin", "main")
            (repo / "app.py").write_text("one = 1\ntwo = 2\n")
            git(repo, "commit", "-am", "small change")
            (output / "body.md").write_text("Tiny chore, no visuals.\n")
            command = "gh pr create --base main --title t --body-file body.md"
            self.assertIsNotNone(guard.check(str(output), command))
            self.assertIsNone(guard.check(str(output), command, repo_cwd=str(repo)))

    def test_quoted_body_preserves_shell_separators(self):
        body = VALID_BODY + "- Validated foo(); bar | baz && quux.\n"
        self.assertIsNone(guard.check("/tmp", "gh pr create --body " + shlex.quote(body)))

    def test_relative_body_file_resolves_after_cd(self):
        with tempfile.TemporaryDirectory() as directory:
            child = Path(directory) / "review files"
            child.mkdir()
            (child / "pr.md").write_text(VALID_BODY)
            command = "cd 'review files' && gh pr create --body-file pr.md"
            self.assertIsNone(guard.check(directory, command))
            self.assertIsNotNone(guard.check(directory, "gh pr create --body-file pr.md"))

    def test_wrappers_absolute_gh_and_nested_shell_keep_enforcement(self):
        for prefix in [
            "rtk proxy gh",
            "/usr/local/bin/gh",
            "env GH_PROMPT_DISABLED=1 gh",
            "command gh",
            "env -i gh",
            "sudo -n gh",
            "timeout 30 gh",
        ]:
            with self.subTest(prefix=prefix):
                self.assertIsNotNone(guard.check("/tmp", prefix + " pr create --body missing"))
                self.assertIsNone(
                    guard.check("/tmp", prefix + " pr create --body " + shlex.quote(VALID_BODY))
                )
        self.assertIsNotNone(guard.check("/tmp", "bash -lc 'gh pr create --body missing'"))

    def test_edit_checks_only_body_updates(self):
        self.assertIsNotNone(guard.check("/tmp", "gh pr edit 42 --body missing"))
        self.assertIsNone(guard.check("/tmp", "gh pr edit 42 --title 'Update the title'"))

    def test_read_only_commands_are_unaffected(self):
        for command in [
            "gh pr list",
            "gh pr view 42 --json body",
            "gh pr diff 42",
            "gh api repos/owner/repo/pulls/42",
            "gh api -X GET repos/owner/repo/pulls/42",
            "gh api graphql -f 'query=query { viewer { login } }'",
            "gh api repos/owner/repo/issues/42/comments -f body=Thanks",
            "git status",
            "printf '%s' 'gh pr create'",
        ]:
            with self.subTest(command=command):
                self.assertIsNone(guard.check("/tmp", command))

    def test_api_pr_mutations_are_rejected(self):
        commands = [
            "gh api repos/owner/repo/pulls -f title=Title -f body=missing",
            "gh api -X PATCH repos/owner/repo/pulls/42 -f body=missing",
            "gh api -X PATCH repos/owner/repo/issues/42 -f body=missing",
            "gh api --method PUT repos/owner/repo/pulls/42/merge",
            "gh api graphql -f 'query=mutation { mergePullRequest(input: {}) { clientMutationId } }'",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNotNone(guard.check("/tmp", command))

    def test_merge_fetches_selected_pr_in_selected_repository(self):
        results = {
            "files": types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {"files": [{"path": "src/app.py", "additions": 100, "deletions": 0}]}
                ),
            ),
            "body": types.SimpleNamespace(returncode=0, stdout=json.dumps({"body": VALID_BODY})),
        }
        with mock.patch.object(
            guard.subprocess,
            "run",
            side_effect=lambda args, **kwargs: (
                results[args[-1]] if args[0] == "gh" else REAL_RUN(args, **kwargs)
            ),
        ) as run:
            self.assertIsNone(guard.check("/tmp", "gh --repo owner/repo pr merge 42 --squash"))
        lookups = [call for call in run.call_args_list if call.args[0][0] == "gh"]
        self.assertEqual(
            [call.args[0] for call in lookups],
            [
                ["gh", "--repo", "owner/repo", "pr", "view", "42", "--json", "files"],
                ["gh", "--repo", "owner/repo", "pr", "view", "42", "--json", "body"],
            ],
        )
        lookup = lookups[1]
        self.assertEqual(lookup.kwargs["cwd"], "/tmp")
        self.assertEqual(lookup.kwargs["env"]["GH_PROMPT_DISABLED"], "1")

    def test_merge_supports_repository_flag_after_subcommand(self):
        results = {
            "files": types.SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {"files": [{"path": "src/app.py", "additions": 100, "deletions": 0}]}
                ),
            ),
            "body": types.SimpleNamespace(returncode=0, stdout=json.dumps({"body": VALID_BODY})),
        }
        with mock.patch.object(
            guard.subprocess,
            "run",
            side_effect=lambda args, **kwargs: (
                results[args[-1]] if args[0] == "gh" else REAL_RUN(args, **kwargs)
            ),
        ) as run:
            self.assertIsNone(guard.check("/tmp", "gh pr merge --repo owner/repo 42 --squash"))
        self.assertEqual(
            [call.args[0] for call in run.call_args_list if call.args[0][0] == "gh"],
            [
                ["gh", "--repo", "owner/repo", "pr", "view", "42", "--json", "files"],
                ["gh", "--repo", "owner/repo", "pr", "view", "42", "--json", "body"],
            ],
        )

    def test_merge_rejects_missing_evidence_or_failed_lookup(self):
        results = [
            types.SimpleNamespace(returncode=0, stdout=json.dumps({"body": "Tests passed"})),
            types.SimpleNamespace(returncode=1, stdout=""),
            types.SimpleNamespace(returncode=0, stdout="invalid JSON"),
        ]
        for result in results:
            with (
                self.subTest(result=result),
                mock.patch.object(guard.subprocess, "run", return_value=result),
            ):
                self.assertIsNotNone(guard.check("/tmp", "gh pr merge 42"))


class LocalAttachTests(unittest.TestCase):
    """Relative image refs are valid only for gh --attach; the hook requires a matching --attach per ref."""

    NAMES = ("before.png", "after.png", "shot.png")

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        for name in self.NAMES:
            Image.new("RGB", (4, 4), "white").save(Path(self.directory) / name)
        self.body = (
            VALID_BODY.replace(BEFORE_RENDER_URL, "./before.png")
            .replace(AFTER_RENDER_URL, "./after.png")
            .replace(IMAGE_URL, "./shot.png")
        )
        (Path(self.directory) / "body.md").write_text(self.body)

    def attach(self, *names):
        return " ".join(f"--attach ./{name}" for name in names)

    def test_validate_body_accepts_existing_local_refs(self):
        self.assertIsNone(guard.validate_body(self.body, self.directory))

    def test_validate_body_rejects_missing_local_file(self):
        (Path(self.directory) / "shot.png").unlink()
        self.assertIn("does not exist", guard.validate_body(self.body, self.directory))

    def test_validate_body_rejects_escape_from_body_directory(self):
        escaped = self.body.replace("./shot.png", "../shot.png")
        self.assertIn(
            "inside the body file directory", guard.validate_body(escaped, self.directory)
        )

    def test_validate_body_without_base_dir_still_rejects_local_refs(self):
        self.assertIsNotNone(guard.validate_body(self.body))

    def test_local_motion_gif_is_checked_on_local_bytes(self):
        frames = [Image.new("RGB", (4, 4), color) for color in ("red", "blue")]
        frames[0].save(
            Path(self.directory) / "shot.png", format="GIF", save_all=True, append_images=frames[1:]
        )
        gif = self.body.replace("shot.png", "shot.gif").replace(
            "Evidence type: static", "Evidence type: motion"
        )
        (Path(self.directory) / "shot.png").rename(Path(self.directory) / "shot.gif")
        self.assertIsNone(guard.validate_body(gif, self.directory))
        Image.new("RGB", (4, 4)).save(Path(self.directory) / "shot.gif", format="PNG")
        self.assertIn("animated GIF", guard.validate_body(gif, self.directory))

    def test_hook_allows_when_every_local_ref_is_attached(self):
        command = f"gh pr create --body-file body.md {self.attach(*self.NAMES)}"
        self.assertIsNone(guard.check(self.directory, command))

    def test_hook_accepts_equals_form_and_alt_suffix(self):
        command = "gh pr create --body-file body.md --attach=./before.png#Before --attach ./after.png#After --attach ./shot.png"
        self.assertIsNone(guard.check(self.directory, command))

    def test_hook_blocks_when_one_local_ref_is_not_attached(self):
        command = f"gh pr create --body-file body.md {self.attach('before.png', 'after.png')}"
        self.assertIn("no matching --attach", guard.check(self.directory, command))

    def test_hook_blocks_local_refs_without_any_attach(self):
        self.assertIsNotNone(guard.check(self.directory, "gh pr create --body-file body.md"))

    def test_hook_matches_attach_by_absolute_path_from_other_cwd(self):
        attached = " ".join(f"--attach {Path(self.directory) / name}" for name in self.NAMES)
        self.assertIsNone(
            guard.check("/tmp", f"gh pr create --body-file {self.directory}/body.md {attached}")
        )

    def test_hook_allows_help(self):
        for command in (
            "gh pr create --help",
            "gh pr edit -h",
            "gh pr create --body-file missing.md --help",
        ):
            with self.subTest(command=command):
                self.assertIsNone(guard.check("/tmp", command))


class HookTests(unittest.TestCase):
    def test_hook_emits_provider_compatible_json_denial(self):
        payload = {"cwd": "/tmp", "tool_input": {"command": "gh pr create --body missing"}}
        output = io.StringIO()
        with (
            mock.patch.object(guard.sys, "argv", [str(GUARD_PATH), "hook"]),
            mock.patch.object(guard.sys, "stdin", io.StringIO(json.dumps(payload))),
            mock.patch.object(guard.sys, "stdout", output),
        ):
            self.assertEqual(guard.main(), 0)
        denial = json.loads(output.getvalue())["hookSpecificOutput"]
        self.assertEqual(denial["hookEventName"], "PreToolUse")
        self.assertEqual(denial["permissionDecision"], "deny")
        self.assertIn("screenshot evidence", denial["permissionDecisionReason"].lower())


if __name__ == "__main__":
    unittest.main()
