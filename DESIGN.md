---
name: Synapse console
description: A calm, dense, tint-and-icon status UI for a voice contact-centre operator console.
colors:
  bg-app: "#F2F4F1"
  bg-surface: "#FFFFFF"
  bg-sunken: "#E9ECE8"
  bg-hover: "#EEF1ED"
  bg-selected: "#E4ECFA"
  line: "#DDE1DB"
  line-strong: "#7B847E"
  text: "#151A19"
  text-2: "#444D4A"
  text-3: "#596360"
  text-inverse: "#FFFFFF"
  accent: "#1F5BC4"
  accent-strong: "#184AA2"
  accent-bg: "#E4ECFA"
  on-accent: "#FFFFFF"
  focus: "#1550B8"
  verified: "#1B6B3A"
  verified-bg: "#E1F2E6"
  verified-bd: "#7DBE92"
  unverified: "#4B5563"
  unverified-bg: "#E9ECF0"
  unverified-bd: "#8E98A6"
  ai: "#5B3BB5"
  ai-bg: "#EDE8FA"
  ai-bd: "#A794E0"
  human: "#0A6B66"
  human-bg: "#DDF1EF"
  human-bd: "#6DBAB5"
  warning: "#8A5200"
  warning-bg: "#FAEED6"
  warning-bd: "#D9A24A"
  danger: "#B3261E"
  danger-bg: "#FAE6E4"
  danger-bd: "#E08A84"
  locked: "#8E1F55"
  locked-bg: "#F7E4ED"
  locked-bd: "#D98BB0"
  live: "#B83A0B"
  live-bg: "#FAE8DF"
  live-bd: "#E39A78"
  scrim: "rgba(21,26,25,.45)"
typography:
  h1:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "26px"
    fontWeight: 600
    lineHeight: "32px"
    letterSpacing: "-0.01em"
  h2:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "20px"
    fontWeight: 600
    lineHeight: "28px"
  h3:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: "24px"
  transcript:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: "22px"
  body:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
  secondary:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: "18px"
  label:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: "16px"
  mono:
    fontFamily: "IBM Plex Mono, ui-monospace, SF Mono, Menlo, Consolas, monospace"
    fontSize: "0.93em"
    fontWeight: 400
rounded:
  r-1: "4px"
  r-2: "6px"
  r-pill: "999px"
spacing:
  s-1: "4px"
  s-2: "8px"
  s-3: "12px"
  s-4: "16px"
  s-5: "24px"
  s-6: "32px"
  s-7: "48px"
components:
  button-default:
    backgroundColor: "{colors.bg-surface}"
    textColor: "{colors.text}"
    rounded: "{rounded.r-1}"
    height: "32px"
    padding: "0 12px"
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    rounded: "{rounded.r-1}"
    height: "32px"
    padding: "0 12px"
  button-primary-hover:
    backgroundColor: "{colors.accent-strong}"
  button-danger:
    backgroundColor: "{colors.bg-surface}"
    textColor: "{colors.danger}"
    rounded: "{rounded.r-1}"
    height: "32px"
  pill-verified:
    backgroundColor: "{colors.verified-bg}"
    textColor: "{colors.verified}"
    rounded: "{rounded.r-pill}"
    height: "20px"
  pill-ai:
    backgroundColor: "{colors.ai-bg}"
    textColor: "{colors.ai}"
    rounded: "{rounded.r-pill}"
    height: "20px"
  panel:
    backgroundColor: "{colors.bg-surface}"
    rounded: "{rounded.r-2}"
    padding: "16px"
  nav-item:
    backgroundColor: "transparent"
    textColor: "{colors.text}"
    rounded: "{rounded.r-1}"
    height: "32px"
    padding: "0 8px"
  nav-item-current:
    backgroundColor: "{colors.bg-selected}"
---

# Design System: Synapse console

Source: `synapse/console/web/src/styles/tokens.css`, `base.css`, `ui/*.css`, `app/AppShell.css` and the feature CSS, checked against the design language (DL, 2026-11-13). Token names above are the real custom property names without the `--`. Colour display names (Signal Blue and so on) are informal labels for this document only; the code uses the token names.

## Overview

**Creative North Star: "The Switchboard Ledger"**

The DL calls the character a switchboard ledger: a quiet, well-lit ledger for people who watch live work, closer to a trading blotter than a marketing dashboard. Neutral green-grey ground, white panels with hairlines, and colour reserved for meaning: who is on the call (AI violet, person teal), how far the caller is verified (green, grey), and what needs attention (orange live, amber warning, red danger, plum guard lock).

Density is Operate-mode: 14 px body, 36 px rows, 32 px controls, 16 px panel padding; compact drops to 28 px rows and controls and 12 px padding. The live wall uses 32 px rows (see Table). Expression lives in precise details (the 3 px state spine, a 2 px focus ring, tabular numbers), not in decoration. A theme is one token file, so the look can change without touching components.

**Key Characteristics:**
- Flat by default; borders, not shadows, separate surfaces.
- Every status is tint plus icon plus word, never colour alone.
- Plain words, sentence case; ids are Mono and secondary.
- Light and dark from the same token names; dark follows the system unless the user picks a theme.

## Colors

A restrained neutral base with a semantic palette that carries all meaning. Each semantic colour has three tokens: `--x` (text and icon), `--x-bg` (tint) and `--x-bd` (outline, decorative only).

### Primary
- **Signal Blue** (`--accent` #1F5BC4): fills the one primary button per screen. Also links, the 3 px current-nav marker, the tab and segmented underline, the entry step spine and the path edges on the canvas. Hover goes to `--accent-strong` (#184AA2). Text on it is `--on-accent`. Its tint `--accent-bg` (#E4ECFA) marks the current canvas step and the new-row flash; `--bg-selected` has the same light value and marks selected rows, nodes and nav items.

### Semantic (text and icon on tint, outline)
- **Verified Green** (#1B6B3A on #E1F2E6, outline #7DBE92): verified tier, success, verify steps.
- **Unverified Slate** (#4B5563 on #E9ECF0, outline #8E98A6): not-verified tier, neutral states.
- **AI Violet** (#5B3BB5 on #EDE8FA, outline #A794E0): the AI on a call or step, and its spine.
- **Person Teal** (#0A6B66 on #DDF1EF, outline #6DBAB5): a person (agent), escalate steps, and its spine.
- **Warning Amber** (#8A5200 on #FAEED6, outline #D9A24A): fixture banner, sensitive actions, stale.
- **Danger Red** (#B3261E on #FAE6E4, outline #E08A84): failures, destructive actions.
- **Guard Plum** (#8E1F55 on #F7E4ED, outline #D98BB0): guard lock, guard steps, and its spine.
- **Live Ember** (#B83A0B on #FAE8DF, outline #E39A78): a live call; also tool steps on the canvas.

### Neutral
- **Ledger Grey-Green** (`--bg-app` #F2F4F1) app ground; **Paper** (`--bg-surface` #FFFFFF) panels; **Sunken** (`--bg-sunken` #E9ECE8) table heads and wells; **Hover** (`--bg-hover` #EEF1ED).
- **Hairline** (`--line` #DDE1DB) panel borders; **Strong hairline** (`--line-strong` #7B847E) control borders (3:1).
- **Ink** (`--text` #151A19), **Ink 2** (`--text-2` #444D4A), **Ink 3** (`--text-3` #596360) for text; `--text-inverse` (#FFFFFF) on dark fills.
- **Scrim** (`rgba(21,26,25,.45)`) behind dialogs and the nav drawer.

### Dark theme
Same token names. Applied under `prefers-color-scheme: dark` unless `data-theme="light"`, and always with `data-theme="dark"`. The block is written twice in `tokens.css` with the same values.

| Token | Dark | Token | Dark |
|---|---|---|---|
| bg-app | #101312 | accent | #7FA8FF |
| bg-surface | #181C1B | accent-strong | #A5C1FF |
| bg-sunken | #0C0F0E | accent-bg, bg-selected | #172547 |
| bg-hover | #202524 | on-accent | #0B1530 |
| line | #2C3231 | focus | #8DB4FF |
| line-strong | #7C8783 | text-inverse | #101312 |
| text / text-2 / text-3 | #E9EDEB / #B4BDBA / #98A29F | scrim | rgba(0,0,0,.6) |

| Meaning | fg | bg | bd |
|---|---|---|---|
| verified | #6FD08F | #12301D | #2F7A4A |
| unverified | #A7B0BC | #242A31 | #5B6673 |
| ai | #B9A2FF | #271F4D | #6B54B8 |
| human | #5ED3CB | #0E302D | #2A7D77 |
| warning | #F0B84F | #36280A | #8A6317 |
| danger | #FF8F86 | #3C1613 | #8F3A34 |
| locked | #F08BB6 | #3B1427 | #8F3A62 |
| live | #FF9A6B | #3A1C0F | #944B2A |

### Named Rules
**The Meaning-Only Colour Rule.** Hue is spent on state, never decoration; the accent fills one button per screen.
**The Pair-Or-Fail Rule.** Colour always travels with an icon and a word.

## Typography

**Sans:** IBM Plex Sans. **Mono:** IBM Plex Mono for ids, versions and masked values (0.93 em). Plex is approved but its files are not added yet (`fonts.css` has no `@font-face`), so today the system stack shows.

**Character:** Neutral, legible, engineered. Tabular numerals on `body` so live timers do not jitter.

### Hierarchy
- **H1** (600, 26/32, -0.01em): page title, one per screen.
- **H2** (600, 20/28): section titles.
- **H3** (600, 16/24): panel and dialog titles. Panel header titles render at 14/20.
- **Transcript** (400, 15/22): caller and AI lines; the column stops at 72 characters.
- **Body** (400, 14/20): default UI text. Buttons are 500.
- **Secondary** (400, 13/18): tables, banners, field labels and hints, toasts. Table heads are 600 at this size.
- **Label** (500, 12/16): pills, counts, captions, tooltips. Nothing under 12 px.
- Other size tokens: `--fs-key` 18 and `--fs-stat` 22/28 (not used by any component yet).

The 11 px `--fs-2xs` token still exists and is used by `kbd`, avatar initials, the canvas "NOW" tag and canvas edge labels. It breaks the floor and is to be removed (crisp review B10): those uses move to `--fs-xs`, and the tag reads "Now" in sentence case.

### Named Rules
**The Twelve-Pixel Floor Rule.** No text under 12 px, anywhere, including canvas labels.

## Layout

A 48 px top bar over a 200 px left nav; main fills the rest and is the only vertical scroll. Main has 16 px top padding and 24 px side padding, 48 px at 1900 px and wider. Below 1024 px the nav becomes an off-canvas drawer opened from the top bar. Below 768 px the top bar wraps onto more rows. Panels sit on one grid with a 12 px gap (8 compact), never nested. Same page header everywhere: h1, one purpose line, actions on the right. Prose and forms stop at 640 px. Tables scroll inside their panel at every width, with a sticky first column. Call detail switches to its narrow layout at 1100 px; the flow editor stacks its side panel at 900 px. Spacing is a 4 px scale, 4 / 8 / 12 / 16 / 24 / 32 / 48.

## Elevation & Depth

Flat, tonal layering. Surfaces are separated by a 1 px hairline and a ground/paper step. One shadow exists and only for overlays.

### Shadow Vocabulary
- **Pop** (light `0 8px 24px rgba(21,26,25,.16), 0 1px 3px rgba(21,26,25,.12)`; dark `0 8px 24px rgba(0,0,0,.55), 0 0 0 1px rgba(255,255,255,.06)`): dialogs, toasts and menus only.

### Named Rules
**The Flat-Until-Floating Rule.** A thing gets a shadow only if it floats above the page.

## Motion

One easing, `cubic-bezier(.2,0,0,1)`. Durations: `--dur-1` 120 ms for hover and press, `--dur-2` 200 ms for open and close, `--dur-3` 320 ms for panels and drawers. Only `--dur-1` is used in code today (buttons, tooltip). Loops: spinner 800 ms, skeleton shimmer 1.4 s, pulse 1.6 s, and a 2.4 s new-row fade from `--accent-bg`. Under `prefers-reduced-motion` every animation and transition stops and the end state stays visible; the new row shows a static tint for 2.4 s.

## Shapes

Small, engineered corners: 4 px controls, 6 px panels and dialogs, full pill for status, round person avatars and 6 px square AI avatars. 1 px borders; 2 px for focus and selection. A 3 px inset spine marks who owns a row (AI, person or guard lock), and a 3 px bar marks the banner edge and the current nav item. The flow canvas uses a 20 px dotted ground, node cards with a 3 px left spine in the step type colour, and labelled orthogonal (smooth step) edges.

## Components

### Buttons
- **Shape:** 4 px radius, 32 px high (28 compact), 12 px padding, 14 px medium text, 1 px strong-hairline border, 24 px minimum width.
- **Primary:** Signal Blue fill, `--on-accent` text; one per screen and per dialog.
- **Default / Quiet:** white or transparent; hover tints to Hover grey, press to Sunken.
- **Small, row actions and icon:** small and row actions (Use this, Dismiss, Fix line, Copy detail ids) are 32 px high at 13 px, a comfortable target; icon is square at the control height. `--target-min` is 32 px for the same reason.
- **Danger:** red outline and text, solid red only inside a confirm. Sensitive (amber tint with a 3 px spine) for audited actions.
- **Disabled:** dashed border, transparent, Ink 3, with a visible reason beside it.
- **Loading:** a 12 px spinner appended, `aria-busy`, second click ignored.

### Pills
Status pill: 20 px high, full radius, tint background, coloured text and outline, icon plus word. A solid variant fills with the colour for call bars. Count chip: 18 px, sunken grey.

### Panels
White, 1 px hairline, 6 px radius; header 40 px min (36 compact) with its title at 14 px; 16 px (12 compact) body padding; optional footer with a top hairline.

### Tables
36 px rows (28 compact; 32 on the live wall, because a row is a target), 13 px text, 24 px sunken sticky header, hover tint, one tab stop with arrow-key rows, selected row in selection tint, optional 3 px spine, optional sticky first column, ellipsis truncation with the full text in the cell title. Stale tables dim to 60 percent.

### Navigation
Left nav sections, in order: My work, Monitor, Set up, People. Each person sees only the entries `/api/me` sends. Fixture mode adds an Account section (Settings) and a Tools section (Panel states). Items are 32 px; the current item has the selected tint and a 3 px blue marker. Top bar holds the brand, breadcrumb (section / page), density toggle, theme, notifications, sign out and avatar. Crumb, nav and h1 should share one route name.

### Flow canvas (signature)
Node cards (white, 1 px strong border, 3 px left spine in the step type colour, type icon, bold step text up to two lines, one summary line) joined by labelled edges. The live "Now" step has the accent tint, a 3 px accent ring and a "Now" tag; a selected node has the selection tint and a 1 px focus outline. Read-only in the viewer and call detail; editable in the editor with an "Add step" menu, a settings and step list side panel, undo and redo.

### Banners, dialogs, toasts
Banner for alerts (tint, 3 px left bar, icon and word, never a dialog for info). Dialog 480 px, Cancel left and action right, destructive never default-focused; the danger variant has a red top bar. Toast: dark (`--text` fill), 340 px, bottom right.

### Other shared pieces
Segmented control (pressed option has the selection tint and an accent underline), tabs (accent underline), tooltip (dark, shows on hover and focus after 120 ms), field (label above, hint or error below), skeleton rows, empty state (72 by 48 outline drawing), avatar with presence dot, and the dark call bar.

## Do's and Don'ts

### Do:
- **Do** use one accent primary button per screen.
- **Do** show status as tint plus icon plus word.
- **Do** show labels (line label, step text, "AI") and keep ids Mono, secondary, behind Copy.
- **Do** use tokens only; no raw hex or px outside `tokens.css`.
- **Do** dim stale data to 60 percent and show the last-good time.
- **Do** keep a 2 px focus ring with 2 px offset on every control.

### Don't:
- **Don't** nest panels or add shadows to resting surfaces.
- **Don't** use colour alone, or hover-only information.
- **Don't** show snake_case, zero-padded versions ("v002"), UTC times or raw API enums.
- **Don't** show "candidate" or "active" for a version: say "Draft" and "Published".
- **Don't** call the AI an agent or a bot; an agent is a person.
- **Don't** put fixture or developer tools in product chrome without a marked tray.
- **Don't** use text under 12 px.
- **Don't** use em dashes, exclamation marks, "OK" or "Are you sure?".
