"""
Resolving a loaded use case against the real ICD, and refusing it if it does not fit.

This is where the shipped sample config would have been caught. Every use case in it
reads or writes a field called `status` on `GeneralFlag`, whose IRS layout declares
`Flag` and `value` -- so every payload and extract in the set would have failed at
run time, one message at a time, with nothing to point at the cause. Here it is a
load error naming the file, the step and the fields that do exist.

Four classes of fault, all found before anything runs:

1. **Message names** -- resolved per peer AND per direction. `<Send>` resolves against
   our unit code, `<Receive>` and `<Trigger message=...>` against the peer's, so one
   opcode legitimately carrying a different message each way (`GeneralFlag` 0x01 vs
   `SetGeneralFlag` 0x02, both 0x0012) works, and naming the wrong direction fails.
2. **Field names** -- against `Message._fields_`, including the rule that nothing
   inside an array is addressable.
3. **Variable references** -- every `local.` against `<VariablesDefinition>`, every
   `global.` against `GlobalRegistry.xml`, every `trigger.` against the triggering
   message's own layout. A reference to something undeclared cannot reach run time.
4. **Literal typing and enum comparisons** -- a literal is coerced once, here, against
   the field it is used with. An enum arrives from `to_dict()` as a member NAME, so a
   numeric comparison against one silently never matches: both the value and the
   operator are checked.

Errors are collected, not raised on the first, so one `eventgen validate` shows
everything wrong with a file.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Iterable, Sequence

from ..core_gateway.link import Peer
from ..core_gateway.registry import Route
from ..core_gateway.schema import Target, message_targets, unreachable_because
from ..errors import ConfigError
from . import model
from .expr import BoolOp, Comparison, Literal, Not, Reference, references_in
from .loader import coerce_scalar

#: Operators that mean anything against an enum's member name.
_EQUALITY = ("==", "!=")


def _python_type(value: Any) -> str | None:
    """An already-materialised value's type, spelt the way `<Variable type=>` is."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "string"
    return None


class Binder:
    """Binds every use case of one peer, collecting every fault it finds."""

    def __init__(self, peer: Peer, globals_: Any,
                 choices: dict[str, tuple[str, ...]] | None = None) -> None:
        self.peer = peer
        #: `enum` global -> its ICD enum's member names, so `<Set>` can check a literal.
        self.global_choices = dict(choices or {})
        #: The materialised `GlobalRegistry.xml`. Values, not just names, because a
        #: global's Python type is what types a `<Set>` literal written into it.
        self.global_values: dict[str, Any] = (
            dict(globals_) if isinstance(globals_, dict)
            else {name: None for name in globals_})
        self.global_names = set(self.global_values)
        self.errors: list[ConfigError] = []

    """ Entry point """
    def bind(self, use_case: model.UseCase) -> model.UseCase:
        self._source = use_case.source
        self._local_defs = {variable.name: variable for variable in use_case.variables}
        self._locals = set(self._local_defs)
        trigger = self._bind_trigger(use_case.trigger)
        self._trigger_route = trigger.route

        sequence = tuple(self._bind_steps(use_case.sequence))
        interest = tuple(dict.fromkeys(self._interest(sequence)))
        return replace(use_case, trigger=trigger, sequence=sequence,
                       peer=self.peer.name, inbound_interest=interest)

    """ Trigger """
    def _bind_trigger(self, trigger: model.Trigger) -> model.Trigger:
        if trigger.kind != "message":
            return trigger
        route = self._resolve(trigger.message, trigger.op_code, inbound=True,
                              where="<Trigger>")
        return replace(trigger, route=route)

    """ Steps """
    def _bind_steps(self, steps: Sequence[model.Step]) -> Iterable[model.Step]:
        for step in steps:
            yield self._bind_step(step)

    def _bind_step(self, step: model.Step) -> model.Step:
        where = f"<{type(step).__name__} {step.id or ''}>".replace(" >", ">")

        if isinstance(step, model.Send):
            route = self._resolve(step.message, step.op_code, inbound=False, where=where)
            if step.payload_value is not None:
                self._check_value(step.payload_value, where)
            return replace(step, route=route,
                           fields=self._bind_fields(step.fields, route, where,
                                                    writing=True))
        if isinstance(step, model.Receive):
            route = self._resolve(step.message, step.op_code, inbound=True, where=where)
            return replace(step, route=route,
                           fields=self._bind_fields(step.fields, route, where,
                                                    writing=False))
        if isinstance(step, model.Process):
            if self._trigger_route is None:
                self._fail(f"{where} needs a triggering message, but this use case "
                           f"is not started by <Trigger message=.../>")
                return step
            return replace(step, fields=self._bind_fields(
                step.fields, self._trigger_route, where, writing=False))
        if isinstance(step, model.StopPeriodic):
            return replace(step, route=self._resolve(
                step.message, step.op_code, inbound=False, where=where))
        if isinstance(step, model.If):
            self._check_expression(step.expression, where)
            return replace(step, then=tuple(self._bind_steps(step.then)),
                           otherwise=tuple(self._bind_steps(step.otherwise)))
        if isinstance(step, model.Set):
            self._check_reference(step.target, where, writing=True)
            self._check_value(step.value, where)
            if isinstance(step.value, Literal):
                self._check_enum_literal(step.target, step.value.value, where)
                return replace(step, value=Literal(
                    self._type_for_variable(step.target, step.value.value, where)))
            return step
        if isinstance(step, model.Log):
            for reference in references_in(step.text, self._source):
                self._check_reference(reference, where)
            return step
        return step

    """ Fields """
    def _bind_fields(self, specs: Sequence[model.FieldSpec], route: Route | None,
                     where: str, writing: bool) -> tuple[model.FieldSpec, ...]:
        if route is None:
            # The message name did not resolve and that fault is already recorded.
            # Fields cannot be checked against a layout we could not find, so leave
            # them and carry on -- collecting the REST of the file's faults is the
            # whole point of this pass, and it used to die here instead.
            return tuple(specs)
        targets = message_targets(route.message_class)
        bound: list[model.FieldSpec] = []
        for spec in specs:
            target = self._target(spec, route, targets, where)
            if target is None:
                bound.append(spec)
                continue
            if writing and (spec.match or spec.expect or spec.target):
                self._fail(f"{where} {spec.name}: a <Payload> field only takes "
                           f"value=, not match=/assert=/set=")
            if not writing and spec.value is not None:
                self._fail(f"{where} {spec.name}: value= assigns, which a received "
                           f"message cannot -- use match=, assert= or set=")
            bound.append(self._type_literals(spec, target, where))
        return tuple(bound)

    def _target(self, spec: model.FieldSpec, route: Route,
                targets: dict[str, Target], where: str) -> Target | None:
        found = targets.get(spec.name)
        if found is not None:
            return found
        blocking = unreachable_because(route.message_class, spec.name)
        if blocking:
            self._fail(f"{where} {spec.name}: {blocking!r} is an array, and nothing "
                       f"inside an array can be addressed")
        else:
            self._fail(f"{where} {spec.name}: {route.name} has no such field -- "
                       f"it has {', '.join(sorted(targets)) or '(none)'}")
        return None

    def _type_literals(self, spec: model.FieldSpec, target: Target,
                       where: str) -> model.FieldSpec:
        """Coerce each literal once, against the field it is used with."""
        updates: dict[str, Any] = {}
        for attribute in ("value", "match", "expect"):
            literal = getattr(spec, attribute)
            if isinstance(literal, Literal):
                updates[attribute] = Literal(
                    self._coerce(literal.value, target, where, spec.name))
            elif isinstance(literal, Reference):
                self._check_reference(literal, where)
        if spec.target is not None:
            self._check_reference(spec.target, where, writing=True)
        return replace(spec, **updates) if updates else spec

    def _coerce(self, raw: Any, target: Target, where: str, field: str) -> Any:
        if not isinstance(raw, str):
            return raw
        text = raw.strip()
        if target.is_enum:
            names = target.enum_names()
            if text in names:
                return text
            # A number is accepted and converted to the member NAME, because that is
            # what `to_dict()` produces and therefore the only thing that compares.
            try:
                member = target.enum_class(int(text, 0))
                return member.name
            except (ValueError, TypeError):
                self._fail(f"{where} {field}: {text!r} is not a member of "
                           f"{target.enum_class.__name__} -- has {', '.join(names)}")
                return text
        if target.kind == "scalar":
            try:
                return float(text) if "." in text else int(text, 0)
            except ValueError:
                self._fail(f"{where} {field}: {text!r} is not a number")
        return text

    """ References and expressions """
    def _check_reference(self, reference: Reference, where: str,
                         writing: bool = False) -> None:
        if reference.index is not None:
            self._check_value(reference.index, where)
        name = reference.parts[0]
        if reference.scope == "local":
            if name not in self._locals:
                self._fail(f"{where} local.{name}: not in <VariablesDefinition> -- "
                           f"declared: {', '.join(sorted(self._locals)) or '(none)'}")
        elif reference.scope == "global":
            if name not in self.global_names:
                self._fail(f"{where} global.{name}: not in GlobalRegistry.xml -- "
                           f"declared: {', '.join(sorted(self.global_names)) or '(none)'}")
        elif reference.scope == "trigger":
            if writing:
                self._fail(f"{where} {reference}: the trigger message is read-only")
            elif self._trigger_route is None:
                self._fail(f"{where} {reference}: this use case has no triggering "
                           f"message")
            elif ".".join(reference.parts) not in message_targets(
                    self._trigger_route.message_class):
                self._fail(f"{where} {reference}: "
                           f"{self._trigger_route.name} has no such field")

    def _check_enum_literal(self, target: Reference, raw: Any, where: str) -> None:
        """`<Set target="global.mode" value="SCN"/>`: a typo in a member name would
        otherwise be stored, sent, and never compare equal to anything."""
        members = self.global_choices.get(target.parts[0])
        if target.scope == "global" and target.index is None and members is not None \
                and raw not in members:
            self._fail(f"{where} {target}: {raw!r} is not a member of its enum -- "
                       f"has {', '.join(members)}")

    def _type_for_variable(self, target: Reference, raw: Any, where: str) -> Any:
        """Type a `<Set>` literal by the declared type of what it is written into."""
        if not isinstance(raw, str):
            return raw
        declared = self._declared_type(target)
        if declared is None:
            return raw
        try:
            return coerce_scalar(raw, declared, self._source)
        except ConfigError as bad:
            self.errors.append(ConfigError(f"{where} {target}: {bad}", self._source))
            return raw

    def _declared_type(self, target: Reference) -> str | None:
        """The declared type of `local.x` / `global.y`, or of one entry of a dict."""
        name = target.parts[0]
        if target.scope == "local":
            defined = self._local_defs.get(name)
            if defined is None:
                return None
            if target.index is None:
                return None if defined.type in ("dict", "list") else defined.type
            # `local.d[k] = v`: take the type from an entry that is already there.
            return _python_type(next((value for _, value in defined.pairs), None))
        if target.scope == "global":
            value = self.global_values.get(name)
            if target.index is not None and isinstance(value, dict):
                return _python_type(next(iter(value.values()), None))
            return _python_type(value)
        return None

    def _check_value(self, value: Any, where: str) -> None:
        if isinstance(value, Reference):
            self._check_reference(value, where)

    def _check_expression(self, expression: Any, where: str) -> None:
        if isinstance(expression, Comparison):
            self._check_value(expression.left, where)
            self._check_value(expression.right, where)
            self._check_enum_ordering(expression, where)
            return
        if isinstance(expression, Not):
            self._check_expression(expression.operand, where)
            return
        if isinstance(expression, BoolOp):
            for operand in expression.operands:
                self._check_expression(operand, where)

    def _check_enum_ordering(self, comparison: Comparison, where: str) -> None:
        """`>=` against an enum compares a member NAME to a number, which is always
        False -- silently. Refuse it where it is written."""
        if comparison.op in _EQUALITY:
            return
        for side in (comparison.left, comparison.right):
            if isinstance(side, Reference) and side.scope == "trigger" \
                    and self._trigger_route is not None:
                target = message_targets(
                    self._trigger_route.message_class).get(".".join(side.parts))
                if target is not None and target.is_enum:
                    self._fail(
                        f"{where} {side}: {comparison.op} on an enum compares a "
                        f"member name to a number and is never true -- "
                        f"use {' or '.join(_EQUALITY)}")

    """ Route resolution """
    def _resolve(self, name: str, op_code: int | None, inbound: bool,
                 where: str) -> Route | None:
        index = self.peer.messages.receive if inbound else self.peer.messages.send
        try:
            return index.resolve(name, op_code, source=f"{self._source} {where}")
        except ConfigError as failure:
            self.errors.append(failure)
            return None

    def _fail(self, message: str) -> None:
        self.errors.append(ConfigError(message, self._source))

    """ Static inbound interest -- what the dispatcher arms before a run starts """
    def _interest(self, steps: Sequence[model.Step]) -> Iterable[tuple[str, int]]:
        for step in steps:
            if isinstance(step, model.Receive) and step.route is not None:
                yield (self.peer.name, step.route.op_code)
            elif isinstance(step, model.If):
                yield from self._interest(step.then)
                yield from self._interest(step.otherwise)
