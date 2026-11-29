# Demo player

A static page that plays the recorded demos with captions, chapters and each demo's GUIDE.md. Open `demos/index.html` in a browser: it needs no server, npm or build. Decision: [ADR 0153](../../docs/decisions/0153-static-demo-player.md).

## Watch

Open `demos/index.html` from a clone (double-click, or `open demos/index.html`). It is built to run from `file://`; it was checked in headless Chromium only, not yet in Firefox or Safari.

- The library groups demos by area. A demo with no video shows its guide.
- The player has native controls and its own: play, seek with chapter ticks, speed 0.75x to 2x, volume, full screen, captions, autoplay of the next demo.
- Deep link: `index.html#/demo/<slug>?t=83`. Add `&tab=guide` to open the guide.
- Volume, speed, captions and autoplay are kept in `localStorage` when the browser allows it.

| Key | Action |
|---|---|
| Space, k | Play or pause |
| j, l | Back or forward 10 s |
| Left, Right | Back or forward 5 s |
| Up, Down | Volume |
| f | Full screen |
| c | Captions on or off |
| m | Mute |

Safari and QuickTime may not play Opus audio in MP4, which the demos use. The page says so and links the guide.

## How the page is built

`npm run player:build` writes three committed files:

| File | What |
|---|---|
| `demos/index.html` | The page: classic scripts with relative paths, so `file://` works |
| `demos/player/assets/app.js`, `app.css` | React app as one IIFE bundle, stamped with a hash of the player source |
| `demos/player/assets/manifest.js` | All demo data as `window.DEMO_MANIFEST`, with a hash of its inputs |

`scripts/build-manifest.ts` reads `demos/demo.md` and each `demos/<slug>/` (not `player` or `xx-template`):

| Field | Source |
|---|---|
| Title | README `# ` heading, without a leading `<slug>:` |
| Promise | First sentence of the README's first plain paragraph |
| Area | The `### X.` feature section of `demo.md` that links the demo most often; ties go to the earlier section |
| Duration | `ffprobe` on the MP4, else the first `m:ss` in the README status line |
| Chapters | The first README table with `Time` and `Chapter` columns |
| Captions | `narration.json` lines. A `start` (seconds) on every line is used as is. Otherwise times are spread over the video by text length and marked estimated |
| Guide | `GUIDE.md`, rendered by a small Markdown renderer to React text: no raw HTML, links only to http(s) and other demos' guides |
| Video | `<slug>/<slug>-demo.mp4` by relative path, if the file exists. Videos are never copied |

## Keep it fresh

The page must be rebuilt when a demo's README, GUIDE, narration or video changes, or the player source changes. Two guards check the hashes:

- `python3 scripts/check_demo_assets.py` (and `tests/test_demo_assets_guard.py`)
- `npm run player:test` (`scripts/build-manifest.test.ts`)

## Develop

```sh
cd demos/player
npm ci
npm run player:dev      # http://127.0.0.1:5180/, videos served from ../<slug>/
npm run player:test     # Vitest: manifest builder, scan, caption sync, chapter seek, keyboard, review flow
npm run typecheck && npm run lint
npm run player:build    # rewrites demos/index.html and assets/; commit them
npm run player:smoke -- /tmp/shots   # Playwright from e2e/, opens demos/index.html over file://
```

The smoke test uses `e2e/`'s Playwright (`npm ci` in `e2e/`, or `PW_FROM=<package.json>`). It writes screenshots when given a folder. Colours come from the console's `tokens.css`; fonts are the system stack, because IBM Plex cannot load from `file://` in Chrome.

## Pre-publish scan

The build fails, naming file, line and rule but never the match, on:

- private keys, AWS, GitHub, `sk-` and Slack tokens, JWTs, `password=`-style assignments
- emails outside reserved domains (`example.com`, `.test`, `.local` and the like)
- URL hosts other than `localhost`, `127.0.0.1` and `*.localhost`: private addresses, dotless names, `.internal` and similar
- `/Users/` and `/home/` paths
- values from `secrets/demo-roster.md` (password and invite columns), `.secrets/demo/seed-callers.env` (PIN, birth date, card digits) and one-line files under `.secrets/`, read from this checkout and the main checkout if present

## Review and commit

A demo video is committed only after the owner watches it and approves it. Approvals are local: they live in `results/review/` (gitignored) and nothing in the repo checks them.

```mermaid
flowchart LR
  R[Recorder writes an MP4] --> S[stage.ts: results/review/slug/take-n.mp4]
  S --> V[Review page: watch, checklist]
  V -->|Approve| A[results/review/approved.json]
  V -->|Reject + note| J[results/review/slug/rejected.json]
  A --> C[demos_commit.sh: copy, rebuild page, commit]
  C -->|only with --push and a yes| P[origin]
```

1. Stage a take: `node demos/player/review/stage.ts <slug> <video.mp4>`. Mux to `$DEMO_OUT` instead of `demos/<slug>/`, then stage it. It writes `take-<n>.mp4` and `take-<n>.json` (size, sha256, duration, LUFS, spec commit, recorded time, captions).
2. Review: `cd demos/player && npm run demos:review`. Open the printed URL. Tick the checklist, then Approve, or write a note and Reject.
3. Commit: `scripts/demos_commit.sh <slug...>` or `--all-approved`. Add `--dry-run` to only print the plan.
4. Push, only when you mean it: `scripts/demos_commit.sh --push`. It shows the commits and asks y/N.

| Step | Changes | Never |
|---|---|---|
| Approve | `results/review/approved.json`: take, sha256, size, duration, note, checklist, time | Touches tracked files |
| Reject | `results/review/<slug>/rejected.json`; withdraws that take's approval | Touches tracked files |
| Commit | Copies the take to `demos/<slug>/<slug>-demo.mp4`, rebuilds `demos/index.html`, commits that MP4, the demo's README, GUIDE and narration, and the page | Commits other files. Runs if something else is staged, or if the take's sha256 differs from the approved one |
| Push | `git push origin <current branch>` after y/N | Runs without `--push` |

The review page's Commit approved and Push buttons run the same script. Each opens a dialog with the dry-run plan first.

The review server binds `127.0.0.1` on a random port. Every URL carries a per-run token. Writes need the same origin, the token header and a JSON body, and the Host header must match. The `file://` page never shows review controls.

Optional pre-commit hook, which blocks a staged demo MP4 that is not the approved take:

```sh
ln -sf "$PWD/scripts/hooks/pre-commit-demos.sh" "$(git rev-parse --git-path hooks)/pre-commit"
```

## Publishing

Publishing is manual. `npm run player:publish` builds, runs the scan, writes `dist/` and prints the steps. It pushes nothing and changes no GitHub setting.

- `dist/` holds `index.html`, `assets/` and the MP4s copied to `media/<slug>/`. It fails above 900 MB in total or 90 MB for one file.
- Everything in `dist/` becomes public: videos, captions, guides.
- GitHub Pages from a private repo needs a plan that allows it. Otherwise the repo must be public.

The printed steps, for the owner:

1. `git worktree add --orphan -b gh-pages ../synapse-gh-pages`
2. Copy `dist/` into it and add `.nojekyll`.
3. Commit there, read the file list, then `git push origin gh-pages`.
4. On GitHub: Settings, Pages, deploy from branch `gh-pages`, folder `/`.
