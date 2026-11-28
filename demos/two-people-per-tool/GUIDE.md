# Two people per tool, by hand

Redo the demo yourself on the local demo stack. Each step says what to do and what you should see. You need two browser windows that do not share cookies, such as a normal and a private window.

## Before you start

- Stack up, see [demo.md](../demo.md) "Before you start". Console: http://127.0.0.1:8900/.
- Logins `demo-admin-1` and `demo-admin-2`. Passwords are in `secrets/demo-roster.md`.
- The tool you make stays for good: there is no delete. Pick a new name each time.

## Draft a tool as admin one

The Tools page has no draft form. Use the console API from the signed-in browser.

1. In window one, sign in as `demo-admin-1` and open http://127.0.0.1:8900/tools.
2. Open the browser's developer console and run (change `my_tool_1` and its title each time):

   ```js
   const { csrf } = await (await fetch('/api/me')).json();
   const h = { 'content-type': 'application/json', 'x-csrf-token': csrf };
   (await fetch('/api/tools', { method: 'POST', headers: h, body: JSON.stringify({ name: 'my_tool_1', title: 'My tool 1', connector: null }) })).status;
   ```

   Expect `201`.
3. Reload the page. Expect a row "My tool 1" in state **Draft**.

## The author cannot approve

4. Look at the row's **Approve** button. Expect it off, with "Someone else must approve a tool you created."
5. In the same developer console run:

   ```js
   const r = await fetch('/api/tools/my_tool_1/approve', { method: 'POST', headers: h }); [r.status, (await r.json()).error.code];
   ```

   Expect `[403, "separation_of_duties"]`. Reload: the row is still Draft.
6. Press **Details** on the row. Expect an **Audit trail** table (Time, Actor, Action, Outcome, Reason) with a row `tools.approve`, `refused`, `own_tool_move`. Each action also has an `attempt` row.

## A second admin approves

7. In window two, sign in as `demo-admin-2` and open http://127.0.0.1:8900/tools. Expect the same row in Draft, with **Approve** on.
8. Press **Approve**. Expect the dialog "Approve My tool 1?" with "My tool 1 will move from draft to approved. It can then go to canary. Callers still cannot use it. This is recorded in the audit log." Press **Approve My tool 1**.
9. Expect "My tool 1 is now approved. The change is recorded in the audit log." and the row's state **Approved**.
10. Press **Details**. Expect `tools.approve` `success` `ok` with an actor id different from the refused row's (in the take: 7, and 6 for the refused row).

## Reset

11. Nothing can be undone from the console: the tool stays approved. An approved tool is not callable. Use a new name next time.
