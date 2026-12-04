# 5. Chat demo: the lost-card line

This is the main demo. A caller chats on the lost-card line, proves who they are, freezes the card and orders a replacement. It shows verification, tool gates and a handoff in one flow.

## Demo customers

| Id | Use |
|---|---|
| C2001 | Verified-card customer. Its card is already frozen from earlier tests, so the freeze step answers "already frozen" |
| C2003 | Verified-card customer for a fresh run |
| C2002 | Decoy. Its stored date of birth never matches, so verification must fail |
| C2004 to C2006 | Fresh callers, each for one run that needs an unused caller (see [reseed the demo callers](../../demos/reseed-demo-callers.md#fresh-callers-c2004-to-c2006)) |

Each customer's date of birth and the demo phone code come from the seed (see [section 4](04-accounts-and-roles.md)).

## Steps

1. Open http://help.localhost:8901/ and choose "Lost or stolen card".
2. Say you lost your card. The agent asks for your customer ID. Type it.
3. Give your date of birth as ISO (`YYYY-MM-DD`) or as "D Month YYYY".
4. The page shows a demo one-time code from the demo outbox. Type it.
5. Ask to freeze the card. The agent reads back the card ending and waits for "yes".
6. Ask for a replacement. The agent reads the order back and waits for "yes".

The first reply after the handoff is "Sure, I'll put you through to the team for cards, balances and recent transactions." No fallback apology follows it.

## Behaviour tests

- Wrong date of birth on C2002: the agent says it did not match and the caller stays unverified. Try once per customer. Five misses in 24 hours lock the customer until a supervisor lifts the lock.
- Wrong PIN on the keypad: the page says "That PIN did not match" and the pad stays open for another try. The words are the same for a wrong PIN, an unknown ID and a locked account, so the page never says which ID exists. Three misses on one call ask for a person.
- Chat limits: a chat ends after 10 minutes with no message, and after 30 minutes in all. The page then says the session expired.
- Person reply: when an agent takes the chat and types, the page shows the line as "A person".
- Before verification, freeze and order calls are refused and the agent routes the caller back to verify.

## Main-line transfer

On the main line, ask for branch hours and "transfer me to general help". The agent hands over and answers from the documents. The chat shows no citation; staff see it in the console.

```mermaid
flowchart LR
  A[Lost-card line] --> B[ID] --> C[Date of birth] --> D[One-time code]
  D --> E[Freeze, read back] --> F[Replacement order, read back]
```

Verified: rows 5 to 11 through the customer API. Browser steps for row 6 and the products_loans handoff (row 12) are unverified.
