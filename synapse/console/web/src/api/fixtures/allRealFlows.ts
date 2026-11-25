/**
 * Every committed flows/<name>/v*.yaml (22 versions), converted by a script in the same wire shape as lostCardLine.ts:
 * step fields on the node, one edge per `on` entry in file order, `line` from the step's `lines` map.
 * Used by the canvas geometry sweep (canvas/sweep.test.ts). Regenerate if a flow file changes.
 */
import type { FlowGraph } from '../types';

export const allRealFlows: Readonly<Record<string, FlowGraph>> = {
 "account_line@v001": {
  "schema": 1,
  "flow": "account_line",
  "description": "DRAFT demo-2 account case. Front door verifies, lost_card agent (the only one implementing the balance and transactions tools) answers; read-only, no dispute.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "account",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "check_balance",
     "list_transactions"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "account",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "account",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "account",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "account",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "account_line@v002": {
  "schema": 1,
  "flow": "account_line",
  "description": "DRAFT demo-2 account case. Front door verifies, lost_card agent (the only one implementing the balance and transactions tools) answers; read-only, no dispute. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "account",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "check_balance",
     "list_transactions"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "account",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "account",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "account",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "account",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "account",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "chat_to_call_line@v001": {
  "schema": 1,
  "flow": "chat_to_call_line",
  "description": "DRAFT demo-2 chat-to-call case. The channel switch is not a flow step (callstate voice-leg route sets room metadata); this is a minimal general_help flow.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "chat_to_call_line@v002": {
  "schema": 1,
  "flow": "chat_to_call_line",
  "description": "Chat-to-call case. The channel switch is not a flow step (call-state voice-leg route sets room metadata); a minimal general_help flow. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "dispute_line@v001": {
  "schema": 1,
  "flow": "dispute_line",
  "description": "Dispute a charge. No model tool opens disputes, so the front door hands the caller to a person (escalate step, live only with ESCALATION_HUMANS=1).",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "general_line@v001": {
  "schema": 1,
  "flow": "general_line",
  "description": "Branch hours and fees. Front door, then general_help answering from the knowledge base. No bank tools, no verification.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "general_line@v002": {
  "schema": 1,
  "flow": "general_line",
  "description": "Branch hours and fees. Front door, then general_help answering from the knowledge base. No bank tools, no verification. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "lost_card_line@v001": {
  "schema": 1,
  "flow": "lost_card_line",
  "description": "Front door, then the lost-card team.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card"
   }
  ]
 },
 "lost_card_line@v002": {
  "schema": 1,
  "flow": "lost_card_line",
  "description": "Front door, then the lost-card team. Freeze is an action step with its own lines. max_turns 500 is a new cap; there is none today.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "freeze",
    "type": "action",
    "action": "freeze_card",
    "timeout_s": 30
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "freeze"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze",
    "event": "ok",
    "to": "lost_card",
    "line": "FROZEN_LINE"
   },
   {
    "from": "freeze",
    "event": "refused",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze",
    "event": "error",
    "to": "lost_card",
    "line": "FREEZE_UNKNOWN"
   }
  ]
 },
 "lost_card_line@v003": {
  "schema": 1,
  "flow": "lost_card_line",
  "description": "Front door, then the lost-card team. Freeze is an action step with its own lines. max_turns 500 is a new cap; there is none today. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "freeze",
    "type": "action",
    "action": "freeze_card",
    "timeout_s": 30
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "freeze"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze",
    "event": "ok",
    "to": "lost_card",
    "line": "FROZEN_LINE"
   },
   {
    "from": "freeze",
    "event": "refused",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze",
    "event": "error",
    "to": "lost_card",
    "line": "FREEZE_UNKNOWN"
   }
  ]
 },
 "lost_card_line@v004": {
  "schema": 1,
  "flow": "lost_card_line",
  "description": "Front door, then the lost-card team. Freeze is an action step with its own lines. max_turns 500 is a new cap; there is none today. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "freeze",
    "type": "action",
    "action": "freeze_card",
    "timeout_s": 30
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "freeze"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze",
    "event": "ok",
    "to": "lost_card",
    "line": "FROZEN_LINE"
   },
   {
    "from": "freeze",
    "event": "refused",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze",
    "event": "error",
    "to": "lost_card",
    "line": "FREEZE_UNKNOWN"
   }
  ]
 },
 "lost_card_line@v005": {
  "schema": 1,
  "flow": "lost_card_line",
  "description": "Front door, then the lost-card team. Freeze, then an optional replacement order, each with a read-back confirm. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "order_replacement_card",
     "recall_memory"
    ],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "order_confirm",
    "type": "confirm",
    "action": "order_replacement_card",
    "timeout_s": 120
   },
   {
    "id": "freeze",
    "type": "action",
    "action": "freeze_card",
    "timeout_s": 30
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "confirm_order_replacement_card",
    "to": "order_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "freeze"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card",
    "line": "FREEZE_NOT_CONFIRMED"
   },
   {
    "from": "order_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "freeze",
    "event": "ok",
    "to": "lost_card",
    "line": "FROZEN_LINE"
   },
   {
    "from": "freeze",
    "event": "refused",
    "to": "lost_card",
    "line": "FREEZE_FAILED"
   },
   {
    "from": "freeze",
    "event": "error",
    "to": "lost_card",
    "line": "FREEZE_UNKNOWN"
   }
  ]
 },
 "main_line@v001": {
  "schema": 1,
  "flow": "main_line",
  "description": "Front door, then any specialist (lost card, products and loans, general help); each can hand back to the front door or across.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "products_loans",
    "type": "agent",
    "agent": "products_loans",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "general_help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "products_loans",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "products_loans",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "general_help",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "main_line@v002": {
  "schema": 1,
  "flow": "main_line",
  "description": "Front door, then any specialist (lost card, products and loans, general help); each can hand back to the front door or across.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory",
     "check_balance",
     "list_transactions",
     "open_dispute",
     "order_replacement_card"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "dispute_confirm",
    "type": "confirm",
    "action": "open_dispute",
    "timeout_s": 120
   },
   {
    "id": "order_confirm",
    "type": "confirm",
    "action": "order_replacement_card",
    "timeout_s": 120
   },
   {
    "id": "products_loans",
    "type": "agent",
    "agent": "products_loans",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "general_help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "confirm_open_dispute",
    "to": "dispute_confirm"
   },
   {
    "from": "lost_card",
    "event": "confirm_order_replacement_card",
    "to": "order_confirm"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "dispute_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "dispute_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "dispute_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "dispute_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "dispute_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "products_loans",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "products_loans",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "general_help",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "main_line@v003": {
  "schema": 1,
  "flow": "main_line",
  "description": "Front door, then any specialist (lost card, products and loans, general help); each can hand back to the front door or across.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory",
     "check_balance",
     "list_transactions",
     "order_replacement_card"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "order_confirm",
    "type": "confirm",
    "action": "order_replacement_card",
    "timeout_s": 120
   },
   {
    "id": "products_loans",
    "type": "agent",
    "agent": "products_loans",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "general_help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "confirm_order_replacement_card",
    "to": "order_confirm"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "products_loans",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "products_loans",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "general_help",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "main_line@v004": {
  "schema": 1,
  "flow": "main_line",
  "description": "Front door, then any specialist (lost card, products and loans, general help); each can hand back to the front door or across.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller",
     "forget_me"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory",
     "check_balance",
     "list_transactions",
     "order_replacement_card"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "order_confirm",
    "type": "confirm",
    "action": "order_replacement_card",
    "timeout_s": 120
   },
   {
    "id": "products_loans",
    "type": "agent",
    "agent": "products_loans",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "general_help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "confirm_order_replacement_card",
    "to": "order_confirm"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "products_loans",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "products_loans",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "general_help",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "main_line@v005": {
  "schema": 1,
  "flow": "main_line",
  "description": "Front door, then any specialist (lost card, products and loans, general help); each can hand back to the front door or across. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller",
     "forget_me"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "lost_card",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "request_freeze",
     "recall_memory",
     "check_balance",
     "list_transactions",
     "order_replacement_card"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "freeze_confirm",
    "type": "confirm",
    "action": "request_freeze",
    "timeout_s": 120
   },
   {
    "id": "order_confirm",
    "type": "confirm",
    "action": "order_replacement_card",
    "timeout_s": 120
   },
   {
    "id": "products_loans",
    "type": "agent",
    "agent": "products_loans",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "general_help",
    "type": "agent",
    "agent": "general_help",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "lost_card",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "lost_card",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "lost_card",
    "event": "confirm_request_freeze",
    "to": "freeze_confirm",
    "line": "READBACK"
   },
   {
    "from": "lost_card",
    "event": "confirm_order_replacement_card",
    "to": "order_confirm"
   },
   {
    "from": "lost_card",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "lost_card",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "freeze_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "freeze_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "yes",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "no",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "unclear",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "failed",
    "to": "lost_card"
   },
   {
    "from": "order_confirm",
    "event": "timeout",
    "to": "lost_card"
   },
   {
    "from": "products_loans",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "products_loans",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "products_loans",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "handoff_general_help",
    "to": "general_help",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "products_loans",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "general_help",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "general_help",
    "event": "handoff_lost_card",
    "to": "lost_card",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "general_help",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "general_help",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "person_line@v001": {
  "schema": 1,
  "flow": "person_line",
  "description": "Caller asks for a person. A handoff_human edge reaches the escalate step, live only with ESCALATION_HUMANS=1. No bank tools, no verification.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [],
    "max_turns": 500,
    "timeout_s": 1800
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "product_line@v001": {
  "schema": 1,
  "flow": "product_line",
  "description": "DRAFT demo-2 product case. No verification tool anywhere; products_loans answers from the knowledge base.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "products_loans",
    "type": "agent",
    "agent": "products_loans",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "products_loans",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "product_line@v002": {
  "schema": 1,
  "flow": "product_line",
  "description": "DRAFT demo-2 product case. No verification tool anywhere; products_loans answers from the knowledge base. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "products_loans",
    "type": "agent",
    "agent": "products_loans",
    "tools": [
     "search_knowledge"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_products_loans",
    "to": "products_loans",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "products_loans",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "products_loans",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "products_loans",
    "event": "max_turns",
    "to": "bye"
   }
  ]
 },
 "replace_card_line@v001": {
  "schema": 1,
  "flow": "replace_card_line",
  "description": "Replace a card. Front door verifies, lost_card orders the replacement; the order goes through a confirm step with a spoken read-back (strong_verified, ADR 0066). No freeze, no balance.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "replace",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "order_replacement_card"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "order_confirm",
    "type": "confirm",
    "action": "order_replacement_card",
    "timeout_s": 120
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "replace",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "replace",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "replace",
    "event": "confirm_order_replacement_card",
    "to": "order_confirm",
    "line": "READBACK"
   },
   {
    "from": "replace",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "replace",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "order_confirm",
    "event": "yes",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "no",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "unclear",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "failed",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "timeout",
    "to": "replace"
   }
  ]
 },
 "replace_card_line@v002": {
  "schema": 1,
  "flow": "replace_card_line",
  "description": "Replace a card. Front door verifies, lost_card orders the replacement; the order goes through a confirm step with a spoken read-back. No freeze. Callers can ask for a person.",
  "start": "front",
  "nodes": [
   {
    "id": "front",
    "type": "agent",
    "agent": "front_door",
    "entry_line": "GREETING",
    "tools": [
     "check_verification",
     "verify_caller"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "replace",
    "type": "agent",
    "agent": "lost_card",
    "tools": [
     "list_cards",
     "order_replacement_card"
    ],
    "max_turns": 200,
    "timeout_s": 1800
   },
   {
    "id": "order_confirm",
    "type": "confirm",
    "action": "order_replacement_card",
    "timeout_s": 120
   },
   {
    "id": "human",
    "type": "escalate",
    "queue": "general"
   },
   {
    "id": "bye",
    "type": "end"
   }
  ],
  "edges": [
   {
    "from": "front",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "front",
    "event": "handoff_lost_card",
    "to": "replace",
    "line": "TRANSFER_LINE"
   },
   {
    "from": "front",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "front",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "replace",
    "event": "handoff_human",
    "to": "human"
   },
   {
    "from": "replace",
    "event": "handoff_front_door",
    "to": "front",
    "line": "BACK_AT_MENU"
   },
   {
    "from": "replace",
    "event": "confirm_order_replacement_card",
    "to": "order_confirm",
    "line": "READBACK"
   },
   {
    "from": "replace",
    "event": "timeout",
    "to": "bye"
   },
   {
    "from": "replace",
    "event": "max_turns",
    "to": "bye"
   },
   {
    "from": "order_confirm",
    "event": "yes",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "no",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "unclear",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "failed",
    "to": "replace"
   },
   {
    "from": "order_confirm",
    "event": "timeout",
    "to": "replace"
   }
  ]
 }
};
