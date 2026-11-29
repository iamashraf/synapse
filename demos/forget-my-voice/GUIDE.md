# Forget my voice: do it by hand

You prove who you are in chat, then delete your voice profile from the help page. You need one browser window.

## Before you start

- The customer is Ana Demo (C2001); her values are in `.secrets/demo/seed-callers.env`.
- Address: customer page http://help.localhost:8901/ ([demo.md, Addresses](../demo.md#addresses)).
- The owner has started call-state with `SYNAPSE_VOICE_ENROL=1` (see the README, Owner steps). Without it the "Your voice" section never appears.
- This deletes Ana Demo's voiceprint for good. The owner reseeds afterwards to enrol her again.

## Steps

1. Open the customer page. Expect the status "Not yet verified".
2. In Call us, pick the line "Balance and recent activity".
3. In Chat with us, type "What is my balance? I can confirm who I am." and press Enter. Expect a private Customer ID field under the chat.
4. Type the Customer ID and press Enter. Expect "[customer ID withheld]" in the chat and a Date of birth field.
5. Type the date of birth and press Enter. Expect "[date of birth withheld]" and a code on the Demo phone panel.
6. Type the code in the One-time code field and press Enter. Expect the status "We have confirmed it is you".
7. Below the chat, find the section "Your voice". Press "Forget my voice...".
8. Expect the dialog "Delete your voice?" with "This cannot be undone. You can choose to enrol your voice again on a later call." Press "Delete my voice". (Cancel or Escape closes it with nothing deleted.)
9. Expect "Your voice has been deleted. Next time we will ask the usual questions instead."
10. Press End chat, then End chat in the alert. Expect "Chat ended".

If step 7 shows "Voice recognition is off. We hold no voiceprint of you.", Ana Demo has no voiceprint: the owner reseeds first.

## Reset

The owner unsets `SYNAPSE_VOICE_ENROL`, recreates call-state, erases C2001 and reseeds ([reseed](../reseed-demo-callers.md)).
