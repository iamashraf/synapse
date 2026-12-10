# 7. Caller simulator and console tour

The console is the staff app at http://localhost:8900/. This section covers the caller simulator, what each role sees, live listening, workflows and privacy.

## Caller simulator

Open http://localhost:8900/simulator after signing in. It places a chat or voice call as a demo customer, so a staff member can test a line without the caller page. It accepts only C2001 to C2006 and C2101 to C2108 (`CONSOLE_SIM_CUSTOMERS`). The backend refuses anonymous requests with `401`. Admin, flow designer and superuser see it, because it places real test calls. The line list also shows studio lines (a flow put on a line under Phone numbers) that are live, with their number and a Test only tag, so you can call a line you just built.

## What each role sees

The roles are agent, supervisor, admin, flow designer and superuser. Each opens on its own home page (the agent on Desk, the supervisor on the Live wall, the flow designer on Workflows, the admin and superuser on Overview). A user with two roles sees both menus. The menu per role is in `synapse/console/web/src/api/nav-by-roles.json`.

## Live wall and listen-in

- The supervisor's Live wall shows each live call with masked text and an end reason.
- A supervisor can listen in. The monitor joins the call hidden, and the audit log records `monitor.start.listen` and `monitor.stop` with the actor.
- Digits that look like a PIN or card number are withheld in transcripts.
- A supervisor can take a call over. My calls then marks it "Taken over by a supervisor" for the agent.

## Workflows

Workflows (`/workflows`) lists everything the studio holds: tools, guardrails, policies, templates, specialists, flows and line bindings. A draft comes from a Builder chat Accept. Each object moves the same way, and one admin or flow designer may do every step:

1. Test the draft. The validators run, and a flow is walked over every edge.
2. Publish. This makes an immutable version.
3. Run the gate on that version. The checks are code: validator, flow walk, locks, and the effect on active specialists. Model evals show as "Not run".
4. Promote to test. This needs a passed gate.
5. Promote to live. This needs the version in test and a gate that is still current. For a specialist, the impact list must be opened first.

Roll back makes a new version from an older one, and that version goes through the gate again. Promote to live, roll back, retire and the kill switch ask for your password again (step-up, 5 minutes). A supervisor may read and disable only. The History table lists each step with who did it, when, and on which version. Section 8 shows how live versions reach callers.

## Privacy page

The Privacy page (admin and superuser) erases one customer. Call-state deletes their memory first, then their voiceprint and voice consent. Transcripts and Langfuse traces are not erased.

- The customer id is typed twice: once in the form, once in the confirm dialog. It is never shown again.
- It cannot be undone. A session may erase 3 times a minute.
- The audit row keeps only a two-digit tail of the id.
