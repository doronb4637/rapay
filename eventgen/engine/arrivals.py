"""
One inbound message, and the claim that decides who handles it.

An `Arrival` is shared: the dispatcher hands the SAME object to every inbox
waiting on its route, and to the trigger index. Exactly one of them may act on
it, and `claim()` is what settles that.

Why a claim rather than either obvious alternative:

* **Broadcast without a claim** -- give every waiting run its own copy -- makes
  two concurrent runs of one use case both answer a single request. The
  simulated unit then replies twice, and the evidence is on the far side of the
  link where nobody debugging eventgen will look.
* **First-armed-wins (FIFO)** makes run A consume run B's correlated reply, so B
  hangs to its timeout. That reads as a peer bug, and it makes correlation depend
  on arm order -- which is precisely what a `match` attribute exists to take over.

Claim-on-match is correct under both: each run scans with its OWN correlation key
and only the one whose key fits takes the message.

`payload` is the `to_dict()` form every `match` / `assert` / `set` addresses, and
it is computed lazily -- an arrival on a route nobody is waiting for and nothing
triggers must not cost a decode-to-dict on the dispatcher thread. Two threads
racing to compute it is harmless: `to_dict()` is pure and they produce equal
results.
"""
from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, field
from typing import Any

#: One lock for every claim in the process. The critical section is two attribute
#: accesses, so contention is irrelevant, and a lock per arrival would allocate one
#: per message -- 1000/s on a busy link -- to protect the same two bytecodes.
#: A bare `if not claimed: claimed = True` is NOT atomic under the GIL: the read
#: and the write are separate bytecodes and a thread switch fits between them.
_CLAIM_LOCK = threading.Lock()

#: Process-wide arrival ordering. Stamped on the loop thread, so it records the
#: order messages were DISPATCHED even though callback bodies may then run
#: concurrently and finish out of order (`core/connections/base.py:549`).
_SEQ = itertools.count(1)


def next_seq() -> int:
    """`itertools.count` is atomic under the GIL -- no lock needed."""
    return next(_SEQ)


@dataclass(slots=True)
class Arrival:
    """One decoded inbound message, claimable exactly once."""
    seq: int
    peer: str
    op_code: int
    message: Any
    received_at: float
    name: str = ""
    _claimed_by: str | None = field(default=None, repr=False)
    _payload: dict[str, Any] | None = field(default=None, repr=False)

    """ The claim """
    @property
    def claimed(self) -> bool:
        return self._claimed_by is not None

    @property
    def claimed_by(self) -> str | None:
        return self._claimed_by

    def claim(self, owner: str) -> bool:
        """Take this message for `owner`. True if we got it, False if we lost."""
        with _CLAIM_LOCK:
            if self._claimed_by is not None:
                return False
            self._claimed_by = owner
            return True

    """ Field access """
    @property
    def payload(self) -> dict[str, Any]:
        """The `to_dict()` shape every field path addresses.

        Enums are member NAME strings here, structs and bitfields are nested
        dicts, arrays are lists -- see `core_gateway/fieldpath.py`.
        """
        if self._payload is None:
            self._payload = self.message.to_dict()
        return self._payload

    def __str__(self) -> str:
        return f"#{self.seq} {self.name or '?'} from {self.peer} (op=0x{self.op_code:04X})"
