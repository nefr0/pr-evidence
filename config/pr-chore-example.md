# Chore PR

A chore is docs-only, tests-only, or a small diff (see `skills/pr-evidence/SKILL.md`). It needs no `ab.json`, no evidence, and no diagrams.

Write a `pr.md` with a front matter title and any of the optional sections below, then run `pr-evidence create pr.md`:

```markdown
---
title: <short PR title>
---
## What
- <resulting behavior>
## Why
- <concrete problem>
## How
- <approach>
```

- Only the sections present are posted. With no sections the body hashes the title only.
- Adding an `ab` front matter key or an `## Evidence` section opts into the full evidence path.
