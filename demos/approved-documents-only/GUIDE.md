# approved-documents-only by hand

Redo the demo yourself: upload a draft, ask about it, approve it, ask again, then review the answer. It takes about 10 minutes. It leaves one approved document behind.

## Before you start

| What | Where |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Documents | http://127.0.0.1:8900/knowledge/documents |
| Answers | http://127.0.0.1:8900/knowledge/answers |
| Staff logins | `secrets/demo-roster.md`: use the admin login and the supervisor login |

Pick a new name, for example `braille-statements-yourname`. A used name is refused, even after a withdraw. Make the file `braille-statements-yourname.md`:

```markdown
# Statements in braille or audio, Yourname guide

## Who can ask

Any customer can ask for statements and letters in braille, in large print or as an audio recording. There is no charge for this.

## How to ask

Ask in chat, on the phone or at a service centre. The first statement in the new format arrives within ten working days.
```

If another approved document mentions braille, withdraw it first (Reset below). It would answer the question in step 6.

## Steps

1. Sign in to the console with the admin login. Open Documents.
   Expect "Policy documents the knowledge agent may quote."
2. Choose the file. Under "Who may hear it", press **Everyone**.
   Expect Everyone selected (it starts at "Verified callers only").
3. Press **Upload as draft**.
   Expect "<name> is waiting for approval." and a new row reading Draft.
4. Open the Draft row.
   Expect "The agent cannot find this draft."
5. In a second browser window, open the customer page.
6. In the Message box type `Can I get my bank statements in braille?` and press Enter.
   Expect a reply that does not use your document, such as "Sorry, I don't have that in our bank's information."
7. Press **End chat**, then **End chat** in the confirm strip.
   Expect "Chat ended".
8. Back on the draft's page, press **Approve**. In the dialog, type the name and press **Approve**.
   Expect "Approved. The knowledge agent can now find it."
9. On the customer page, press **Start a new chat** and ask the same question.
   Expect a reply that answers it. The customer sees no source; the Answers page (step 10) shows the citation. End the chat.
10. Sign out, sign in with the supervisor login and open Answers.
    Expect a row for the question with Outcome "Grounded". The one from step 6 may read "Refused".
11. Open the Grounded row.
    Expect "Citation: Pass" and a passage of your document marked "Cited".
12. Under Your review, press **Correct**, then **Save review**.
    Expect "Review saved" and "Latest review" reading Correct. This cannot be undone.

## Reset

The document stays approved and searchable. To take it out of search (permanent; the name is never reused):

1. As the admin, open the document's page from Documents.
2. Press **Withdraw**, type its name, press **Withdraw document**.
3. Expect "Withdrawn. The knowledge agent can no longer find it."

A leftover draft can be deleted on its page instead.
