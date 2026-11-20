# 5. Chat demo: the lost-card line

This is the main demo. A caller chats on the lost-card line, proves who they are, freezes the card and orders a replacement. It shows verification, tool gates and a handoff in one flow.

## Demo customers

| Id | Use |
|---|---|
| C2001 | Verified-card customer. Its card is already frozen from earlier tests, so the freeze step answers "already frozen" |
| C2003 | Verified-card customer for a fresh run |
| C2002 | Decoy. Its stored date of birth never matches, so verification must fail |

Each customer's date of birth and the demo phone code come from the seed (see [section 4](04-accounts-and-roles.md)).

## Steps

1. Open http://help.localhost:8901/ and choose "Lost or stolen card".
2. Say you lost your card. The agent asks for your customer ID. Type it.
3. Give your date of birth as ISO (`YYYY-MM-DD`) or as "D Month YYYY".
4. The page shows a demo one-time code from the demo outbox. Type it.
5. Ask to freeze the card. The agent reads back the card ending and waits for "yes".
6. Ask for a replacement. The agent reads the order back and waits for "yes".

The first reply after the handoff is "Sure, I'll put you through to the team for lost or stolen cards." No fallback apology follows it.

## Behaviour tests

- Wrong date of birth on C2002: the agent says it did not match and the caller stays unverified. Try once per customer. Repeated misses lock the customer out.
- Before verification, freeze and order calls are refused and the agent routes the caller back to verify.

## Main-line transfer

On the main line, ask for branch hours and "transfer me to general help". The agent hands over and answers with a cited source.

```mermaid
flowchart LR
  A[Lost-card line] --> B[ID] --> C[Date of birth] --> D[One-time code]
  D --> E[Freeze, read back] --> F[Replacement order, read back]
```

Verified: rows 5 to 11 through the customer API. Browser steps for row 6 and the products_loans handoff (row 12) are unverified.
