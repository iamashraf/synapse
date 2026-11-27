# Product

<!-- impeccable:product-schema 1 -->

<!-- Checked on 2026-11-13 against the console code (track-console-ui, HEAD 4646f1c), the staff console spec, the design language, the crisp checklist and COORDINATOR-STATE.md. Items marked (ASSUMED) are still open for the owner; CHANGES.md lists the question for each. Capabilities re-checked on 2026-11-26 against branch feat/backlog-1. -->

## Platform

web

## Users
Three staff roles use one console with one sign-in: agent, supervisor and admin, plus a superuser above admins. One person can hold several roles. They land on their highest role's home, and the nav and routes come only from what `/api/me` returns. There is one sign-out.
- **Admin**: designs and publishes call flows, manages specialist agents (the AI specialists), tools, policies, phone numbers (lines) and users. Has no calls view and no calls permission (a permission boundary, not a UI choice).
- **Supervisor**: monitors and observes live calls and the team. Watches a call, sees the step it is on, reads the masked transcript. Sees flows and lines read-only.
- **Agent** (a person): takes handed-off calls, handles them, sets presence. Time-pressured, mid-conversation, on a headset. Has no live wall.
- **Caller**: calls or chats into the same path from a separate caller page. Not a console user.
Staff work in the console all day at a desk on a laptop or monitor. Screens are designed at 1440 by 900, checked at 1280 by 720, and must not scroll sideways at 1024. Often next to a second window. (ASSUMED: the second window)

## Product Purpose
Synapse is a voice contact-centre. An AI answers calls on a published flow, hands to a person when needed, and staff run all of it from this console. Success: an admin ships a flow safely, a supervisor sees a call's state at a glance, an agent handles a call without hunting, and nobody needs training to read a screen. The owner's bar is "crisp and clear", and the console must be well designed, not a primitive UI.

## Positioning
Speech runs locally (Whisper and Kokoro); no cloud speech. Flows are versioned, gated and bound to lines, so what a supervisor sees (line, flow and version, current step, verification tier) is the exact thing the admin published. A neighbouring product could not truthfully copy that end-to-end, inspectable flow-to-call chain. (Decided by the owner: the positioning claim is approved as written.)

## Operating Context
- Operate-mode surface: tasks, tables, a flow canvas, live updates over SSE.
- Live data must never move what the user is reading; a dropped stream shows stale data, dimmed to 60 percent, with its last-good time.
- Staff are authenticated with roles; routes a role lacks load no code and no data, and a typed URL to one shows "Not available".
- Text from callers, models and flows is untrusted data, shown as text only. Sensitive values are masked (last 4 only).
- Light and dark themes, comfortable and compact density. Density is kept for the session only.

## Capabilities and Constraints
- Built screens: sign-in, role-based shell, live wall, call detail (transcript plus flow with current step), flows list, flow viewer and editor, caller simulator, agent desk, my calls, team, queue and agents, alerts, customer locks, quality, overview, specialist agents, tools, policies, LLM cost, answers and documents, builder chat, phone numbers, users, privacy (erasure), audit log, settings. A states reference screen exists in fixture mode only. The routes are in `synapse/console/web/src/app/routes*.ts`.
- Built on calls and escalation:
  - The customer chat says when a person is coming, has joined and has left ([ADR 0091](docs/decisions/0091-customer-chat-person-state.md)).
  - A wrap-up saved after it ran out still records the disposition ([ADR 0090](docs/decisions/0090-late-wrap-up-save.md)).
  - The desk button says Hand back to AI. It returns the call to the AI and does not end it.
  - A supervisor can take over a live call and work it from the desk ([ADR 0098](docs/decisions/0098-supervisor-take-over.md)).
  - The team tiles show service level, speed of answer, handle time and returns, last hour and today ([ADR 0093](docs/decisions/0093-team-tile-windows.md)).
  - A voice caller gets a fresh room token on every join, so a rejoin works ([ADR 0096](docs/decisions/0096-caller-token-refresh.md)).
  - Live calls and new escalations are capped per customer peer, and new escalations also have one ceiling per hour across everyone. No escalation trigger is exempt ([ADR 0097](docs/decisions/0097-per-peer-call-and-escalation-caps.md)).
  - A live call page writes one `calls.watch` audit row per session and call, not one per poll ([ADR 0094](docs/decisions/0094-watch-audit-once-per-session.md)).
- Not built yet: password reset, alert acknowledge, audit export, card unfreeze, scheduled callbacks (wrap-up can only mark "Callback needed").
- Contract-first: the UI builds to one API contract; fixture mode covers every state.
- Stack: React 19, TypeScript strict, Vite, @xyflow/react for the canvas; visual values only in `styles/tokens.css`.
- Glossary is binding: Call, Line (shown in the UI as "Phone numbers"; the API and contract keep `line`), Flow, Version ("v3"), Step, Draft, Published, Bound, Tier, Agent (a person; the AI is "AI").
- Sign-in is password plus roles now. A second factor (TOTP) is planned next, not built. "Specialist agents" is the ruled name for the AI specialists.
- Decided by the owner: chat-to-voice escalation is yes, and a caller can chat with a person (a human agent) in the chat window.
- Decided by the owner: staff use one screen. Every console view is designed for a single window, with no second-monitor layouts. Admins have no messaging; the admin view is set-up and design only.
- Open (undecided, for the owner): chat text retention, owner review of the persona, users and caller-page mockups. (ASSUMED: see CHANGES.md)

## Brand Commitments
Name: Synapse. Plain words, sentence case, no jargon, no exclamation marks or em dashes, buttons are verbs, no internal ids on screen. The design must be changeable ("not fixated"): a theme is one token file. IBM Plex is the approved type family; the font files are not self-hosted yet, so the system stack shows today.

## Evidence on Hand
Design language spec, staff console spec, crisp checklist and review. Approved mockups (studio-flow, supervisor-wall, caller-simulator, gate-run, states, index) are under `~/notes/synapse/mockups/console/`. Mockups waiting for the owner's review: personas (same folder), caller-page and users-page (under `notes/sdd/tracks/console-screens/mockups/`). No real customers, testimonials, benchmarks or usage data exist; do not invent them.

## Product Principles
1. **Words over codes.** Show the label a person would say; ids only behind Copy.
2. **Status you can trust.** Every state is tint plus icon plus word, and stale data says it is stale.
3. **Role-shaped, not role-gated.** Each persona gets only the screens and controls it can use.
4. **Calm under load.** Live updates queue; they never move the thing being read.
5. **One way to do each thing.** Same component, word and icon for the same job on every screen.

## Accessibility & Inclusion
WCAG 2.2 AA contrast (4.5:1 text, 3:1 UI) in both themes, full keyboard operation including the flow canvas (one tab stop, arrow keys inside, and a step list as the outline view), visible 2 px focus ring, 24 px minimum targets, reduced motion respected, nothing colour-only. (From the crisp checklist and the design language.)
