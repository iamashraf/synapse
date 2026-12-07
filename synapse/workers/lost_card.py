"""The lost-card agent: bank tools are calls to the call-state service; memory recall goes to the memory service."""
from synapse.workers.base import SynapseAgent


class LostCard(SynapseAgent):
    label = "lost_card"
    GRANTED = ("list_cards", "request_freeze", "recall_memory", "order_replacement_card", "check_balance", "list_transactions",
               "open_dispute")
