"""
One use case, as data. Frozen, and independent of XML.

The XML loader builds these and the binder resolves their message names against
IRS; nothing here parses or executes. Keeping the model buildable directly from
Python is deliberate -- it let the interpreter be finished and tested end to end
over real sockets before the XML layer existed, so a failure in a use case is never
ambiguous between "the engine is wrong" and "the loader mis-read the file".

Steps are elements in the XML (`<Send>`, `<Receive>`, ...) rather than
`<Step action="send">`, which is why each one is its own class here: the XSD gives
each element its own required attributes, so `<Send>` with no `message` is an editor
error rather than something that reaches the engine at all.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Union

from ..core_gateway.registry import Route
from .expr import Expression, Reference, Value

#: What a trigger-fired use case does when it is already running.
CONCURRENCY = ("single", "restart", "parallel")


@dataclass(frozen=True, slots=True)
class VariableDef:
    """A `<Variable>` in `<VariablesDefinition>` or `<GlobalRegistry>`."""
    name: str
    type: str                                  # int|float|bool|string|enum|struct|dict|list
    raw: str | None = None                     # absent => unset
    pairs: tuple[tuple[str, Any], ...] = ()    # dict
    items: tuple[Any, ...] = ()                # list
    enum: str | None = None                    # the ICD enum an `enum` global names
    struct: str | None = None                  # the ICD struct/message a `struct` global names
    #: GlobalRegistry.xml only: `(field path, min, max)`; path "" is the variable itself
    #: (`min=`/`max=`), any other a field of a struct variable (`<Limit field=...>`).
    limits: tuple[tuple[str, float | None, float | None], ...] = ()

    @property
    def is_unset(self) -> bool:
        return self.raw is None and not self.pairs and not self.items


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """One field element inside `<Payload>`, `<Receive>` or `<Process>`.

    The element NAME is the field name, nested for structs and bitfields, so `path`
    is the element chain. The attribute decides what happens to it:

      value=   assign (payload only)
      match=   correlate -- is this arrival mine? A miss means KEEP WAITING, and the
               arrival stays available to other runs.
      assert=  must equal -- a miss FAILS the run; the peer violated the spec.
      set=     bind into a variable.

    `match` and `set` combine on one element. Splitting `match` from `assert` is the
    point: collapsing them (as `<Field source=... value=.../>` did) makes a
    correlation miss indistinguishable from a protocol violation.
    """
    path: tuple[str, ...]
    value: Value | None = None
    match: Value | None = None
    expect: Value | None = None                # the `assert` attribute
    target: Reference | None = None            # the `set` attribute

    @property
    def name(self) -> str:
        return ".".join(self.path)


@dataclass(frozen=True, slots=True)
class Send:
    message: str
    fields: tuple[FieldSpec, ...] = ()
    op_code: int | None = None
    periodic_ms: int | None = None
    payload_file: str | None = None
    #: `<Payload value="global.x"/>`: a whole struct/message dict, under any fields.
    payload_value: Value | None = None
    id: str = ""
    route: Route | None = None

    @property
    def is_periodic(self) -> bool:
        return self.periodic_ms is not None


@dataclass(frozen=True, slots=True)
class Receive:
    message: str
    fields: tuple[FieldSpec, ...] = ()
    op_code: int | None = None
    timeout_ms: int = 3000
    shared: bool = False
    id: str = ""
    route: Route | None = None


@dataclass(frozen=True, slots=True)
class Process:
    """Assert or bind fields of the message that triggered this run.

    Only needed for those two things: `trigger.<field>` is readable from any step,
    so a `<Process>` whose only job was to hoist a value into a local is redundant.
    """
    fields: tuple[FieldSpec, ...] = ()
    id: str = ""


@dataclass(frozen=True, slots=True)
class If:
    expression: Expression
    then: tuple["Step", ...] = ()
    otherwise: tuple["Step", ...] = ()
    id: str = ""
    shown_as: str = ""


@dataclass(frozen=True, slots=True)
class Set:
    target: Reference
    value: Value
    id: str = ""


@dataclass(frozen=True, slots=True)
class Wait:
    duration_ms: int
    id: str = ""


@dataclass(frozen=True, slots=True)
class StopPeriodic:
    message: str
    op_code: int | None = None
    id: str = ""
    route: Route | None = None


@dataclass(frozen=True, slots=True)
class Log:
    text: str
    id: str = ""


@dataclass(frozen=True, slots=True)
class Terminate:
    status: str = "PASSED"
    id: str = ""


Step = Union[Send, Receive, Process, If, Set, Wait, StopPeriodic, Log, Terminate]


@dataclass(frozen=True, slots=True)
class Trigger:
    """What starts a use case. Exactly one of the three must be given.

    Declared in the use case rather than in a central routing table, so adding one
    is one file and a scenario cannot be left unreachable by a missing entry. Two
    use cases claiming one message is a LOAD ERROR naming both files -- the same
    collision safety a central table gave, enforced by code instead of by the
    convention that a file be named after its message.
    """
    message: str | None = None
    on_connect: bool = False
    manual: bool = False
    concurrency: str = "single"
    limit: int = 1
    peer: str | None = None          # defaults to the use case's own peer directory
    op_code: int | None = None
    route: Route | None = None

    @property
    def kind(self) -> str:
        if self.message:
            return "message"
        return "connect" if self.on_connect else "manual"

    def __str__(self) -> str:
        if self.message:
            return f"on message {self.message}"
        return "on connect" if self.on_connect else "manual"


@dataclass(frozen=True, slots=True)
class UseCase:
    """One XML file: a trigger, its local variables, and a sequence of steps."""
    name: str
    trigger: Trigger
    sequence: tuple[Step, ...]
    variables: tuple[VariableDef, ...] = ()
    source: str = ""
    peer: str = ""
    #: Every `(peer, opcode)` any `<Receive>` in this file may wait on, collected
    #: statically at load. The dispatcher arms an inbox for exactly these when a run
    #: starts, which is what lets it be armed before the run's thread exists.
    inbound_interest: tuple[tuple[str, int], ...] = field(default=())

    def __str__(self) -> str:
        return f"{self.name} [{self.source}]"
