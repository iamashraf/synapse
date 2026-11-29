"""The ONE allow-list of customer routes. A test fails when a registered route is missing here or an entry is not registered.
kind: json (JSON in, JSON out), text (a text attachment out). `upstream` is call-state's path for the session's own call."""
PROXIED = (  # (method, customer path, upstream path, kind)
    ("POST", "/customer/chat/messages", "/calls/{id}/messages", "json"),
    ("POST", "/customer/chat/verify/start", "/calls/{id}/caller/chat/verify/start", "json"),  # B1
    ("POST", "/customer/chat/verify/code", "/calls/{id}/caller/chat/verify/code", "json"),   # B1
    ("POST", "/customer/chat/voice", "/calls/{id}/chat/voice", "json"),                       # a spoken answer to the gate's ask
    ("POST", "/customer/keypad", "/calls/{id}/verify", "json"),
    ("GET", "/customer/verification", "/calls/{id}/caller/verification", "json"),         # a voice call has no chat stream to carry the tier
    ("POST", "/customer/chat/switch", "/calls/{id}/chat-leg", "json"),                    # B5
    ("GET", "/customer/transcript", "/calls/{id}/transcript/export", "text"),             # B2 (also after End, on the kept token)
    ("POST", "/customer/voice/forget", "/calls/{id}/voice/forget", "json"),               # B3
    ("GET", "/customer/demo-phone", "/calls/{id}/caller/demo-phone", "json"),             # B4, also needs CUSTOMER_DEMO_PHONE=1 here
)
OWN = (  # handled in the gateway itself
    ("POST", "/customer/session"), ("GET", "/customer/events"), ("POST", "/customer/call/token"),
    ("POST", "/customer/end"), ("POST", "/customer/feedback"), ("GET", "/customer/lines"),
)
ROUTES = frozenset((m, p) for m, p, _, _ in PROXIED) | frozenset(OWN)
# the demo lines the page offers: key -> label. Each key is a call-state line (flows/entrypoints.json); add a line there, then here.
LINES = {"main": "Main line", "lost_card": "Lost or stolen card", "product": "Product questions", "person": "Talk to a person",
         "chat_to_call": "Chat, then call", "balance": "Balance and recent activity", "dispute": "Dispute a charge",
         "replace_card": "Replace a card", "loans": "Loans and rates", "general": "Branch hours and fees"}
