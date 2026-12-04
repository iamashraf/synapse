# Withdraw and replace: do it by hand

These steps repeat the demo by hand with two small Markdown files and two browser windows. They leave two withdrawn documents for good.

## Before you start

- The demo stack is up with the demo customer page.
- Make two Markdown files with no digits: `safe-deposit-amber-first.md` and `safe-deposit-amber-second.md`. Each starts with a `# ` title and says "Safe deposit boxes are kept at the Harbour branch." (first) or "... at the Riverside branch." (second).
- Sign in as the admin (`secrets/demo-roster.md`).

## Steps

1. Open http://127.0.0.1:8900/knowledge/documents. Upload `safe-deposit-amber-first.md` for Everyone, open it, press Approve, type the name, press Approve. Expect "Approved. The knowledge agent can now find it."
2. Upload `safe-deposit-amber-second.md` for Everyone. Expect "... is waiting for approval."
3. Open the second draft and press Approve. In Replaces choose `safe-deposit-amber-first`. Expect "... is withdrawn for good: the agent stops finding it."
4. Type the second name and press "Approve and withdraw the old one". Expect "Approved. safe-deposit-amber-first is withdrawn and the knowledge agent now finds this edition."
5. Open `safe-deposit-amber-first`. Expect "The agent cannot find this document. It was withdrawn." and a Replaced by fact.
6. In the customer window open http://help.localhost:8901/, pick Branch hours and fees and ask "Which branch has safe deposit boxes?". Expect Riverside, not Harbour.
7. Back in the console open `safe-deposit-amber-second`, press Withdraw, read "This cannot be undone here", type the name and press Withdraw document. Expect "Withdrawn. The knowledge agent can no longer find it."
8. Ask the same question in a new chat. Expect "Sorry, I don't have that in our bank's information".

## Reset

None possible: withdrawn names are never reused. The next run uses a new word in the names.
