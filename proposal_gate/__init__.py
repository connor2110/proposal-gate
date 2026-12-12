"""proposal-gate: let an AI agent act on a real system only through
human-approved proposals.

The agent side gets a `Proposer` (validate and queue) and a `GuardedReader`
(allowlisted reads). The approval side gets an `Approver` (preview against live
state, confirm exactly that preview, reject). Only the approval side ever holds
an `Adapter` that can apply a request.
"""

from .adapter import Adapter, ApplyResult, StateReader, StateUnavailable
from .approval import Approver, Outcome, Preview, Refused
from .model import Change, Proposal, Request, diff_state
from .policy import Action, BodyRefused, Endpoint, NotAllowed, Policy
from .propose import Proposer
from .reader import GuardedReader
from .store import PendingCapReached, Store

__version__ = "0.1.0"

__all__ = [
    "Action", "Adapter", "ApplyResult", "Approver", "BodyRefused", "Change", "Endpoint", "GuardedReader",
    "NotAllowed", "Outcome", "PendingCapReached", "Policy", "Preview", "Proposal", "Proposer", "Refused",
    "Request", "StateReader", "StateUnavailable", "Store", "diff_state",
]
