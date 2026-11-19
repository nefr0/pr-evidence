---
name: pr-evidence
description: Mandatory before creating, editing, or publishing any pull request body, evidence, or architecture diagrams (gh pr create/edit). Defines required PR sections, evidence, and guard validation.
---

# PR evidence and format

- Flow (`pr-evidence create pr.md` creates or updates the PR and verifies the posted body by hash; do not hand-run `gh pr create/edit`):
  1. Chore = docs-only (`*.md`, `*.mdx`, `docs/`), tests-only (`test/`, `tests/`, `__tests__/`, `*.test.*`, `*.spec.*`), or under 100 changed lines (additions + deletions; binary changes count as non-chore size). A chore needs no evidence: write a `pr.md` with only the optional What, Why, How sections (see `config/pr-chore-example.md`) and run `pr-evidence create pr.md`. Writing `ab` or `## Evidence` opts into the full path.
  2. Non-chore: `cp config/pr-evidence-example.md pr.md`; fill `title`, `ab: ab.json`, What/Why/How bullets, `## Evidence` lines `- path: caption` (1-3; `.gif` = motion). Fill `ab.json` per `config/pr-evidence-ab-example.json`. Keep pr.md, ab.json outside repo or uncommitted.
  3. Edit `docs/architecture.json` for the change; before/after colors automatic. `pr-evidence render pr.md` prints `inspect <png>`; open it. Renders are cached; timeout 240 s (`PR_ARCHITECTURE_TIMEOUT`).
  4. `git push && pr-evidence create pr.md`. Rerun after edits updates same PR.
  5. Waiver (no architecture change): front matter `architecture: unchanged — <reason>`; reason required.
- Errors: `pr.md:<line> <section>: <msg>` exit 2; `pr.md:<line> architecture: docs/architecture.json identical to merge base <sha7>; edit it or set architecture: unchanged — <reason>` exit 2; `hash mismatch: <section>` exit 1.
- No hand `gh pr create/edit` for evidence PRs; `create` runs the guards in-process.
- Every non-chore PR needs visual evidence and before/after architecture diagrams, including drafts, backend, config, docs changes. Screenshots for static changes, animated GIFs for behavior over time. No provider exempt.
- Capture and inspect actual changed behavior; non-UI changes may show terminal validation. Layout shifts, flicker, scrolling, animation, transitions, loading, timing issues need animated GIF of trigger action and outcome. Record with Playwright (close the context to save), convert with `pr-evidence-gif`. See `config/pr-motion-evidence.md`. Never fabricate or reuse unrelated evidence.
- Motion evidence: real animated GIF, at least two frames, at most 10 MiB; keep under ~2 MB (guard fetch deadline is 3 s). A still image or video link is insufficient.
- Body: short unordered bullets only; explanations go in What, Why, How. Each Evidence caption states what its image proves.
- `ab.json`: `method` is `paired-before-after` or `randomized-ab`; `scenario`, `protocol`, `baseline`, `candidate`, `quality`, `limitations` are nonempty text; `results` lists `{metric, before, after}` (at least one; metric with units or assertion); `sources` lists run records (at least one). Baseline, candidate: different revisions or states with actual run records. Protocol: shared workload, conditions, procedure, samples per arm, cache state. Quality: shared acceptance checks and outcomes in both arms. Equal, worse, and categorical results are valid; never invent improvements. New features compare against prior absence or the old workflow. `randomized-ab` only for actual random allocation with sample counts and uncertainty; two executions are `paired-before-after`. Separate cold from warm runs. Inspect underlying records: guard checks structure, not measurement truth. No placeholders or missing observed results.
- Diagrams: JSON spec icon tiles (Lucide names, or `d2:<path>` for D2 AWS/Azure/GCP/dev logos), labelled boundaries and relationships, technology and responsibility text, optional numbered steps, legend. Keep node IDs, order, icons, styling consistent across before/after. Status colors: gray unchanged, green added, amber modified, red removed; status labels and legend visible, meaning not color-only. Show relevant architecture even when unchanged; never invent changes.
- Inspect diagrams: readable labels, unclipped edges, legend, clear change colors; fix `docs/architecture.json` and rerun `pr-evidence create pr.md`.
- Refresh evidence after relevant changes. Placeholders and test logs alone do not satisfy evidence. Never bypass the guard through APIs, scripts, or other tools.
