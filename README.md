# pr-evidence

pr-evidence is a toolkit that makes pull requests carry proof. It renders before and after architecture diagrams from small JSON specs, builds a structured PR body with screenshots, animated GIFs and A/B results, and blocks `gh pr create` and `gh pr edit` calls from agents when the body lacks that evidence.

## What is in the box

- `bin/pr-architecture` turns a JSON spec into HTML with a CSS flexbox layout. Edges are routed orthogonally with libavoid-js, icons come from Lucide or the D2 icon library, and Playwright captures the page as a PNG. Added, modified and removed items get green, amber and red status colors in the after view, with a legend so the meaning is not color-only.
- `bin/pr-evidence` builds a PR from one `pr.md` file. It derives the before and after diagrams from `docs/architecture.json` at the merge base and at HEAD, assembles the body, posts it with `gh`, and verifies the posted body by hash.
- `bin/pr-evidence-guard` validates PR bodies. It runs as a Claude Code `PreToolUse` hook and denies PR commands whose body lacks the required sections, evidence images, diagrams or A/B results.
- `bin/pr-evidence-gif` converts a Playwright video recording into an animated GIF, for behavior over time such as animations, layout shifts and loading states.
- `config/` holds the spec reference, the PR body template, an example `pr.md`, an example A/B record (`pr-evidence-ab-example.json`) and the motion evidence guide.
- `skills/pr-evidence/SKILL.md` is an agent skill that describes the whole workflow and the exact PR format.

## Example

The two images below are rendered from `config/pr-architecture/before.json` and `config/pr-architecture/after.json`.

Before:

![Example architecture before](docs/example-before.png)

After:

![Example architecture after](docs/example-after.png)

## Install

You need Python 3, Node.js and a Chromium that Playwright can drive. `gh` is needed only for posting PRs, and `ffmpeg` only for `pr-evidence-gif`.

```sh
pip install pillow
npm ci --prefix tools/pr-architecture
npm ci --prefix tools/pr-validation
tools/pr-architecture/node_modules/.bin/playwright-core install chromium
```

The first command installs Pillow, which the evidence tools use for image checks. The two `npm ci` commands install the diagram renderer and the Markdown validator used by the guard. The last command downloads a Chromium build if you do not already have one in the Playwright cache.

## Quick start

Render the bundled example. The output directory must not exist yet.

```sh
bin/pr-architecture config/pr-architecture/before.json config/pr-architecture/after.json --out /tmp/architecture-review
```

The output directory then holds `before.png`, `after.png` (2x resolution), one `.html` file per view, the copied specs, and an `index.html` that shows both side by side. Renders are cached, and the default timeout is 240 seconds (`PR_ARCHITECTURE_TIMEOUT`).

## Spec format

A spec is a JSON object with a `title`, optional `subtitle`, `note` and `direction`, a list of `items` (nodes and nested groups) and a list of `edges`. The full field reference, color names, icon sources, status rules and layout tips are in [config/pr-architecture/README.md](config/pr-architecture/README.md). The before spec must be a neutral snapshot, and only the after spec may use the `added`, `modified` and `removed` statuses.

## Writing a PR

The full flow is described in [skills/pr-evidence/SKILL.md](skills/pr-evidence/SKILL.md). In short:

1. Copy `config/pr-evidence-example.md` to `pr.md` and fill in the title, What, Why and How bullets and the `## Evidence` lines.
2. Copy `config/pr-evidence-ab-example.json` to `ab.json` and fill in the measured before and after results.
3. Keep your architecture in `docs/architecture.json` in the repository and edit it as part of the change. Run `bin/pr-evidence render pr.md` to render and inspect the diagrams.
4. Run `bin/pr-evidence create pr.md` to create or update the PR and verify the posted body. Docs-only, tests-only and very small changes count as chores and need only the optional What, Why and How sections (see `config/pr-chore-example.md`).

For motion evidence, record the interaction with Playwright and convert it with `bin/pr-evidence-gif recording.webm evidence.gif`.

## Guard as a Claude Code hook

Add the guard as a `PreToolUse` hook for the Bash tool in `.claude/settings.json`, using the absolute path to your checkout:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          { "type": "command", "command": "/path/to/pr-evidence/bin/pr-evidence-guard hook" }
        ]
      }
    ]
  }
}
```

The hook reads the tool call as JSON on stdin and prints a `deny` decision with an explanation when a `gh pr create` or `gh pr edit` call would publish a body without the required evidence. It is a workflow guard, not a sandbox. You can also run it by hand with `bin/pr-evidence-guard validate-body body.md` or `bin/pr-evidence-guard check <cwd> "<command>"`.

## Tests

```sh
npm ci --prefix tools/pr-architecture
npm ci --prefix tools/pr-validation
python3 -m unittest discover -s tests -p 'test_*.py'
node --test tools/pr-architecture/preview.test.mjs
```

The tests render real diagrams in headless Chromium, so a full run takes several minutes.

## License

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

Licensed under [MITNC-1.0](LICENSE) (MIT + NO CLAUDE License).
