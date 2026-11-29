# everyday-requests by hand

Redo the demo yourself: three chats on the customer page, then the supervisor's Answers page. It takes about 10 minutes.

## Before you start

| What | Where |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://127.0.0.1:8900/ |
| Staff logins | `secrets/demo-roster.md`: use the admin login and the supervisor login |
| Demo caller | Cy Demo's Customer ID and date of birth in `.secrets/demo/seed-callers.env` |

The two documents must be approved for Everyone. Do the Owner steps in [README.md](README.md#owner-steps) once if they are not.

## Steps

1. Sign in to the console with the admin login. Open http://127.0.0.1:8900/knowledge/documents.
   Expect rows `guide-opening-hours-contact` and `personal-loan` reading Approved, audience Everyone. Sign out.
2. Open the customer page. Under "What is your call about?", pick **Branch hours and fees**.
   Expect the radio to be checked.
3. In the Message box type `When is a branch open on Saturday?` and press Enter.
   Expect a reply with the Saturday hours (9am) and a **Sources** list under it.
4. Press **End chat**, then **End chat** in the confirm strip, then **Start a new chat**.
   Expect "Chat ended", then a fresh chat with the status "Not yet verified".
5. Pick **Loans and rates**. Type `What is the lowest interest rate on a personal loan?` and press Enter.
   Expect a reply with a rate as a percentage (6.4%) and a **Sources** list.
6. End the chat and start a new one, as in step 4.
7. Pick **Balance and recent activity**. Type `What is my balance? I can confirm who I am.` and press Enter.
   Expect the assistant to ask for a Customer ID, and a private field labelled Customer ID.
8. Type Cy Demo's Customer ID in the private field and press Enter.
   Expect your message to read "[customer ID withheld]" and a Date of birth field.
9. Type Cy Demo's date of birth and press Enter.
   Expect "[date of birth withheld]" and a code on the **Demo phone** panel.
10. Type the code from the Demo phone into the One-time code field and press Enter.
    Expect the status "We have confirmed it is you". No balance was given before this.
11. Read the next reply.
    Expect "I'll put you through to the team for cards, balances and recent transactions", then "Your balance is ...". Cy Demo has no accounts, so the amount reads zero, or "[number withheld]". Then end the chat.
12. Sign in to the console with the supervisor login. Open http://127.0.0.1:8900/knowledge/answers.
    Expect rows for both questions, each with Outcome "Grounded".
13. Open the row "What is the lowest interest rate on a personal loan?".
    Expect "Citation: Pass" under Checks, and a passage marked "Cited" in "Passages shown".

## Reset

Nothing to reset. The documents and the bank data are unchanged. The verified chat may leave a memory episode for Cy Demo; the owner's usual erase and reseed of C2001 to C2003 ([reseed-demo-callers.md](../reseed-demo-callers.md)) clears it.
