## What
- Use animated GIF evidence when a static screenshot cannot demonstrate the behavior: layout shifts, flicker, scrolling, scroll anchoring, animation, transitions, loading states, timing issues.

## Why
- A screenshot cannot show when elements move, flicker, overlap temporarily, or settle after interaction.
- Show the triggering action and complete outcome; include failing and fixed behavior when reproducible.

## How
- Record the real app with Playwright `browser.newContext({ recordVideo: { dir: "videos/" } })` at the target viewport.
- Match `recordVideo.size` to the viewport when detail matters; await `context.close()` before accessing the saved video.
- Convert with `pr-evidence-gif recording.webm evidence.gif`.
- Keep source timing and frames. Use `--start`, `--duration`, or `--width` only when the relevant behavior remains visible.
- Inspect playback or a local frame sequence before submitting. Do not claim a fix from the final frame alone.
- Publish the real GIF at a reviewer-accessible HTTPS URL, at most 10 MiB, at least two frames.
- Under `## Screenshot evidence`, use `- Evidence type: motion`, embed the GIF, describe the action and expected outcome.
- A PNG renamed to `.gif`, a single-frame GIF, an inaccessible URL, or a video link alone does not satisfy motion evidence.
- Validate the full PR body with `pr-evidence-guard validate-body pr-body.md`.
- Keep bulleted What, Why, How sections, before/after HTML architecture diagrams, and other PR requirements.
