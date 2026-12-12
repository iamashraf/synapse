# Demo player

A static page that plays the approved demo videos, `demos/<name>.mp4`. Open `demos/index.html` in a browser: it needs no server, npm or build. The repo holds only this player and the videos; everything used to make the videos lives outside the repo.

## Watch

Open `demos/index.html` from a clone (double-click, or `open demos/index.html`). It is built to run from `file://`; it was checked in headless Chromium only, not yet in Firefox or Safari.

- The library lists the videos by name. The captions are burned into each video.
- The player has native controls and its own: play, seek, speed 0.75x to 2x, volume, full screen, autoplay of the next demo.
- Deep link: `index.html#/demo/<name>?t=83`, where `<name>` is the file name without `.mp4`.
- Volume, speed and autoplay are kept in `localStorage` when the browser allows it.

| Key | Action |
|---|---|
| Space, k | Play or pause |
| j, l | Back or forward 10 s |
| Left, Right | Back or forward 5 s |
| Up, Down | Volume |
| f | Full screen |
| m | Mute |

Safari and QuickTime may not play Opus audio in MP4, which the demos use. The page says so.

## How the page is built

The only input is the videos: `demos/<name>.mp4`, lowercase words joined by dashes. `npm run player:build` writes three committed files:

| File | What |
|---|---|
| `demos/index.html` | The page: classic scripts with relative paths, so `file://` works |
| `demos/player/assets/app.js`, `app.css` | React app as one IIFE bundle, stamped with a hash of the player source |
| `demos/player/assets/manifest.js` | The video list as `window.DEMO_MANIFEST`, with a hash of the videos |

Per video, `scripts/build-manifest.ts` writes:

| Field | Source |
|---|---|
| `file` | The file name, a relative path next to `demos/index.html`. Videos are never copied |
| `title` | The file name: `build-a-flow-by-voice.mp4` reads "Build a flow by voice". Pick names without acronyms |
| `duration` | `ffprobe` on the MP4; left out when ffprobe is not installed |

The library lists the videos in file name order. Rebuild the manifest alone, with no npm, with `node demos/player/scripts/build-manifest.ts`.

## Keep it fresh

The page must be rebuilt when a video or the player source changes. Two guards check the hashes:

- `python3 scripts/check_demo_assets.py` (and `tests/test_demo_assets_guard.py`)
- `npm run player:test` (`scripts/build-manifest.test.ts`)

## Develop

```sh
cd demos/player
npm ci
npm run player:dev      # http://127.0.0.1:5180/, videos served from ../
npm run player:test     # Vitest: manifest builder, scan, keyboard, routes, review mode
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
- values from `.secrets/demo/demo-roster.md` (password and invite columns), `.secrets/demo/seed-callers.env` (PIN, birth date, card digits) and one-line files under `.secrets/`, read from this checkout and the main checkout if present

## Adding a video

A video is added only after the owner watches and approves it. The review page, the approvals and the publish script live with the demo sources, outside the repo. The publish script copies an approved take to `demos/<name>.mp4`, rebuilds the manifest, runs `scripts/check_demo_assets.py` and stages the three files. It never commits or pushes.

The page has a review mode for that tool: it renders only when the local review server sets `window.DEMO_REVIEW`. The `file://` page never shows review controls.

## Publishing

Publishing is manual. `npm run player:publish` builds, runs the scan, writes `dist/` and prints the steps. It pushes nothing and changes no GitHub setting.

- `dist/` holds `index.html`, `assets/` and the MP4s copied to `media/`. It fails above 900 MB in total or 90 MB for one file.
- Everything in `dist/` becomes public: the page and the videos.
- GitHub Pages from a private repo needs a plan that allows it. Otherwise the repo must be public.

The printed steps, for the owner:

1. `git worktree add --orphan -b gh-pages ../synapse-gh-pages`
2. Copy `dist/` into it and add `.nojekyll`.
3. Commit there, read the file list, then `git push origin gh-pages`.
4. On GitHub: Settings, Pages, deploy from branch `gh-pages`, folder `/`.
