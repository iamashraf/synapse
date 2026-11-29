# 7. Caller simulator and console tour

The console is the staff app at http://localhost:8900/. This section covers the caller simulator and what each role sees after sign-in.

## Caller simulator

Open http://localhost:8900/simulator after signing in. It places a chat or voice call as a demo customer, so a staff member can test a line without the caller page. It accepts only C2001 to C2006 (`CONSOLE_SIM_CUSTOMERS`). The backend refuses anonymous requests with `401`.

## What each role sees

| Role | Opens on | Pages |
|---|---|---|
| agent | Desk | Desk, My calls |
| supervisor | Live wall | Desk, My calls, Live wall, Audit log, LLM cost, Team, Queue and agents, Alerts, Quality, Answers, Flows, Lines, Users |
| admin | Overview | Overview, Specialist agents, Flows, Lines, Policies, Tools, Settings, Documents, Caller simulator, Builder chat, Users |
| superuser | Overview | Audit log, Overview, Specialist agents, Flows, Lines, Settings, Caller simulator, Privacy, Users |

A user with two roles sees both sets. The Caller simulator places real test calls, so only roles that may draft flows (admin, superuser) see it. The source of truth is `synapse/console/web/src/api/nav-by-roles.json`.

## My calls

My calls lists the calls and chats you handled, newest first, 20 a page. Agents and supervisors each see only their own, including a call a supervisor took over from them (marked "Taken over by a supervisor"), and an accepted call whose connection ran out ("Not connected"). It shows the call id's last 4 characters, the line, the length and how it ended. It shows no customer, transcript or summary text. The first view in a session writes one audit row (`agent.calls_read`).

## Live wall and listen-in

- The supervisor's Live wall shows each live call with masked text and an end reason.
- A supervisor can listen in. The monitor joins the call hidden, and the audit log records `monitor.start.listen` and `monitor.stop` with the actor.
- Digits that look like a PIN or card number are withheld in transcripts.

## Actions on a call

The call detail has an Account actions panel. It lists the card acts that ran on the call, each with a time and an outcome (Done or Refused). Examples are "Card frozen" and "Replacement ordered".

- Only a supervisor sees it. An agent, admin or superuser gets a 403.
- It shows what call-state recorded when each act ran. It does not read the bank, so a reseed that unfreezes the card does not change the panel.
- It shows no card id, customer id or refusal reason. Each view writes one audit row (`calls.watch`, reason `ok`).
- It does not prove anything. It is not a check of the audit chain.

## Tools

An admin moves a custom tool one step at a time: draft, approved, canary, active. The same admin may do every step (ADR 0154). The canary is the control, and every step writes an audit row. The superuser has no tools permission.

## Workflows

Workflows (`/workflows`) lists everything the studio holds: tools, guardrails, policies, templates, specialists, flows and line bindings. A draft comes from a Builder chat Accept. Each object moves the same way, and one admin may do every step (ADR 0154):

1. Test the draft. The validators run, and a flow is walked over every edge.
2. Publish. This makes an immutable version.
3. Run the gate on that version. The checks are code: validator, flow walk, locks, and the effect on active specialists. Model evals show as "Not run".
4. Promote to test. This needs a passed gate.
5. Promote to live. This needs the version in test and a gate that is still current. For a specialist, the impact list must be opened first.

Roll back makes a new version from an older one, and that version goes through the gate again. Promote to live, roll back, retire and the kill switch ask for your password again (step-up, 5 minutes). A supervisor may read and disable only. The History table lists each step with who did it, when, and on which version.

"Live" is studio state today. Calls do not use studio versions yet.

## Privacy page

The superuser's Privacy page erases one customer. Call-state deletes their memory first, then their voiceprint and voice consent. Transcripts and Langfuse traces are not erased.

- The customer id is typed twice: once in the form, once in the confirm dialog. It is never shown again.
- It cannot be undone. A session may erase 3 times a minute.
- The audit row keeps only a two-digit tail of the id.

Verified: row 16. Rows 17 to 19 are unverified in a browser.
