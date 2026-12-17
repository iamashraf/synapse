# One call's path

This is the path of one voice call through the services. Over the default WebRTC stack and over QUIC mode only the browser to LiveKit leg differs ([ref-quic-mode.md](ref-quic-mode.md)).

![Voice call sequence: the browser starts a session at the gateway, call-state saves the call and dispatches the agent through LiveKit, the worker screens and masks speech before the model, checks tool actions with call-state, speaks checked sentences and stores a masked transcript](diagrams/callpath-voice.svg)

Code: [`synapse/callstate/app.py`](../synapse/callstate/app.py), [`synapse/workers/agent.py`](../synapse/workers/agent.py), [`synapse/workers/handoff.py`](../synapse/workers/handoff.py).
