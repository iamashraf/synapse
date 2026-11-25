# Synapse console, web app

The staff console for agents, supervisors and admins: React 19, TypeScript and Vite, built to static files that the gateway serves. This folder is the foundation: shell, router, API client, auth, live updates, design tokens, shared components and one reference feature. Feature screens are built on top of it.

## Run it

Fixture mode serves the whole API from typed fake data, so no backend is needed.

```
npm ci --ignore-scripts
VITE_FIXTURES=1 npm run dev          # prints the local URL
```

- Open `/states` for the reference screen. A "Fixture user" switch in the top bar changes between agent, supervisor and admin. `?as=supervisor` picks the first user.
- "Drop live stream" simulates an outage and shows the Disconnected banner.
- Without `VITE_FIXTURES=1` the app calls the real `/api/*` and contains no fixture code.

| Script | What it does |
|---|---|
| `npm run dev` | Dev server, bound to loopback only |
| `npm run build` | Static build to `dist/` (not committed) |
| `npm run typecheck` | `tsc --noEmit`, strict |
| `npm run lint` | ESLint, zero warnings allowed |
| `npm test` | Vitest, jsdom, Testing Library |
| `npm run test:shell360` | No sideways page scroll at 360 px (Playwright; needs `npm ci` in `e2e/` and a fixture dev server: `VITE_FIXTURES=1 npx vite --port 5174`, then `BASE=http://127.0.0.1:5174`) |

## Structure

```
src/
  app/        shell, route table, providers, theme, call bar and notification slots
  api/        client.ts (one request()), endpoints.ts, schemas.ts, types.ts, fixtures/
  live/       LiveProvider (SSE), typed events, Disconnected banner
  auth/       session, can(), <Can>, fixture-only role switcher
  ui/         shared components, icons, the router runtime
  features/   one folder per feature (states/ is the reference)
  admin/      admin features, a separate chunk later
  styles/     tokens.css, base.css
  test/       test setup and helpers
```

Layers are checked by `src/architecture.test.ts`:

| Layer | May import |
|---|---|
| `ui` | `ui` only |
| `api` | `api` only |
| `auth` | `auth`, `api`, `ui` |
| `live` | `live`, `api`, `ui`, `auth` |
| `features/x`, `admin/x` | `ui`, `api`, `live`, `auth`, itself |
| `app` | everything |

## Checklist for a feature author

1. Work only in `features/<name>/` (and your line in `app/routes.ts`). Never import another feature.
2. Import from `@/ui`, `@/api`, `@/live`, `@/auth`, not from files inside them.
3. Server data comes from `useQuery(apiQuery(endpoints.x))` in your `queries.ts`. Never call `fetch`.
4. Show all five states from `features/states/`: loading, empty, error, disconnected, forbidden.
5. Wrap each panel in `PanelErrorBoundary`.
6. Use `can()` or `<Can>` for every control a role may not have. Hide it if the role never allows it. Disable it with `disabledReason` if the state does not.
7. Caller, model and document text goes through `UntrustedText`. No `dangerouslySetInnerHTML`, no `innerHTML`.
8. No colour, font name or px font size in your code. Use tokens (`var(--text-2)`). Prefix your CSS classes with the feature name.
9. Every visible control is keyboard reachable and has an accessible name.
10. Nothing in `localStorage`, `sessionStorage` or cookies. The only two exceptions are the theme and `auth/recentUsernames.ts`, which holds usernames only.
11. Write tests next to the code. Run `npm run typecheck && npm run lint && npm test`.

## How to

**Add a token.** Add it to `src/styles/tokens.css`. A colour needs a value in the light block and in both dark blocks (`tokens.test.ts` checks this). Use it as `var(--name)`.

**Add a component.** Create `ui/Name.tsx`, `ui/Name.css` and `ui/Name.test.tsx`. Use a discriminated union for variants. Export it from `ui/index.ts`. Do not import anything outside `ui/`.

**Add a route.** Replace the `NotBuilt` component on your line in `app/routes.ts`: `component: lazy(() => import('@/features/desk/DeskScreen'))`. Set its `permission`. Read params with `useParams('/desk/call/:cid')`. Link with `<Link to={href('/desk/call/:cid', { cid })} />`.

**Add an endpoint.**
1. Add a parser to `api/schemas.ts` and its type to `api/types.ts`.
2. Add an entry to `endpoints` in `api/endpoints.ts`. Its method and path must be in `routeCatalogue`.
3. Query it with `apiQuery(endpoints.x, { params })`. Write with `request(endpoints.x, { body })` in a `useMutation`. A write is never retried.

**Add a fixture.** Add typed data to `api/fixtures/data.ts` and a route to `api/fixtures/transport.ts`. Pass `scenario: 'empty' | 'error' | 'forbidden' | 'slow' | 'hang'` in the request options to show a state. Fixtures must be fake: no real names, numbers or secrets.

**Handle a live event.** Add the event type and parser in `live/events.ts`, and its cache update in `live/cache.ts`. Screens read queries only. Offers and banners are not cached: subscribe with `useLiveEvents`.

## Flow editor

`/flows/:name` opens a flow in the editor. The bar switches between three views: Editor (canvas, step panel), Changes (what a version changed, marked on the canvas) and Versions (history, publish, roll back). Ctrl+K searches steps and outcomes.

Step positions are kept in this browser, per user, flow and version, under `synapse.flow-layout.v1:<user>:<flow>@<version>`. They hold step ids and coordinates only. The server writes a layout only with a new version, so this is the stand-in until it can store one on its own (owner decision 2026-11-23).

Screenshots against the fixtures, with layout checks and the mockup frame beside each:

```
VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174
BASE=http://127.0.0.1:5174 node pw/flow-editor-shots.mjs editor readonly conflict
```

## Tests that need git

`src/api/fixtures/allRealFlows.test.ts` asks `git ls-files flows` which flow versions are tracked, and fails when `allRealFlows.ts` was not regenerated (`.venv/bin/python synapse/console/web/scripts/gen_real_flows.py` from the repo root). CI must run from a git checkout, not an export: without `.git` this test fails on purpose and is never skipped.

## Fonts

IBM Plex Sans and Mono (400, 500, 600) are self-hosted in `fonts/IBM-Plex/` and declared in `fonts/plex.css`, which the console and the customer page both import. The files are IBM's unmodified release files: never subset, re-encode or rename them ("Plex" is a Reserved Font Name under the OFL). `THIRD_PARTY_NOTICES.md` lists their versions and sha256, and `fonts/plex.test.ts` checks it. Both builds copy `LICENSE.txt` next to the fonts in `assets/`.

## Security

- `csp.ts` holds the policy. The build injects it as a meta tag. The gateway sends the same policy as a header (`cspHeader`; the header also carries `frame-ancestors`).
- No inline script or style, no `data:` URIs, no source maps. Tests check `index.html` and the rules above.
- The session is an HttpOnly cookie. The CSRF token stays in memory. `localStorage` holds only `synapse.theme.<user id>` and `synapse.recent-usernames` (up to 5 usernames, never a password or token).
- The dev server injects inline scripts, so it has no CSP. It runs on loopback against fixtures only.

## Supply chain

Versions are exact. The lockfile was resolved with `npm install --ignore-scripts --before=<date>`, so no package is newer than two weeks at that date. Install with `npm ci --ignore-scripts` and run `npm audit --audit-level=high`.
