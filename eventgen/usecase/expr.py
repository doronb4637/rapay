"""
Values and conditions, parsed once at load into a restricted tree.

**Never `eval()`.** An `expression` attribute is user configuration, and `eval`
would make every use case file arbitrary code execution in the simulator's process.
It is parsed here into `Comparison` / `And` / `Or` / `Not` nodes and nothing else,
so an unsupported operator or a stray token fails at load with a position, which is
also what the fail-loud policy asks for.

**A reference and a literal are told apart by scope prefix.** `local.changedFlag`
is a reference; `alert` is the literal string. That means a typo in the prefix --
`locl.changedFlag` -- would silently become a literal that compares equal to
nothing, for ever. So anything whose first segment is one of the known scopes MUST
resolve, and anything that merely *looks* like a scoped reference (`foo.bar`) is
rejected at load rather than quietly treated as text.

**Subscripts are supported because the real config needs them**:
`global.flagStatus[local.RequestedFlag]` appears verbatim in the sample
`getGeneralFlag.xml`. The index is itself a value, so a variable may index a dict.

Literals stay raw strings here. The binder coerces them once it knows the target
field -- `value="1"` is the integer 1 against a scalar and the member name "1"
against nothing at all -- so no coercion guesswork happens at run time.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterator, Protocol, Union

from ..core_gateway.fieldpath import OPERATORS
from ..errors import ConfigError

#: The three scopes a reference may name. `trigger` is the message that started
#: this run, readable from any step -- which is why a `<Process>` step is only
#: needed to ASSERT the trigger or hoist it into `global`, never merely to read it.
SCOPES = ("local", "global", "trigger")

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUMBER = re.compile(r"0[xX][0-9a-fA-F]+|\d+\.\d+|\d+")
_INTERPOLATION = re.compile(r"\$\{([^}]*)\}")
#: A bare chain of dotted identifiers -- `locl.changedFlag`. Almost always a
#: mistyped scope rather than a wanted literal, so it is refused; quote it to
#: force the literal reading.
_DOTTED_CHAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+"
                           r"(?:\[[^\]]*\])?$")


class Resolvable(Protocol):
    def resolve(self, scopes: Any) -> Any: ...


@dataclass(frozen=True, slots=True)
class Literal:
    """A constant. `value` is a raw string until the binder types it."""
    value: Any

    def resolve(self, scopes: Any) -> Any:
        return self.value

    def __str__(self) -> str:
        return repr(self.value)


@dataclass(frozen=True, slots=True)
class Reference:
    """`<scope>.<path>` with an optional `[index]`."""
    scope: str
    parts: tuple[str, ...]
    index: Union[Literal, "Reference", None] = None

    def resolve(self, scopes: Any) -> Any:
        value = scopes.lookup(self.scope, self.parts, str(self))
        if self.index is None:
            return value
        key = self.index.resolve(scopes)
        return scopes.subscript(value, key, str(self))

    def __str__(self) -> str:
        body = ".".join((self.scope, *self.parts))
        return f"{body}[{self.index}]" if self.index is not None else body


Value = Union[Literal, Reference]


""" Values """
def parse_value(text: str, source: str | None = None) -> Value:
    """One attribute value: a scoped reference, or a literal."""
    stripped = (text or "").strip()
    # An explicitly quoted value is literal text, whatever it looks like. This is
    # the escape hatch for the refusal below.
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in "\"'":
        return Literal(stripped[1:-1])
    if not _looks_scoped(stripped):
        if _DOTTED_CHAIN.match(stripped):
            head = stripped.split(".", 1)[0].split("[", 1)[0]
            raise ConfigError(
                f"{stripped!r} names scope {head!r}, which does not exist -- "
                f"scopes are {', '.join(SCOPES)}. Quote it "
                f"(value=\"'{stripped}'\") if you really meant the literal text.",
                source)
        return Literal(stripped)
    reference, rest = _parse_reference(stripped, source)
    if rest.strip():
        raise ConfigError(f"trailing {rest.strip()!r} after {reference}", source)
    return reference


def _looks_scoped(text: str) -> bool:
    head = text.split(".", 1)[0].split("[", 1)[0]
    return "." in text and head in SCOPES


def _parse_reference(text: str, source: str | None) -> tuple[Reference, str]:
    match = re.match(r"(" + "|".join(SCOPES) + r")((?:\.[A-Za-z_][A-Za-z0-9_]*)+)", text)
    if match is None:
        raise ConfigError(
            f"{text!r} starts like a scoped reference but is not one -- "
            f"write <scope>.<name>, scopes: {', '.join(SCOPES)}", source)
    scope, dotted = match.group(1), match.group(2)
    rest = text[match.end():]
    index: Value | None = None
    if rest.startswith("["):
        close = rest.find("]")
        if close < 0:
            raise ConfigError(f"unclosed '[' in {text!r}", source)
        inner = rest[1:close].strip()
        if not inner:
            raise ConfigError(f"empty subscript in {text!r}", source)
        index = parse_value(inner, source)
        rest = rest[close + 1:]
    return Reference(scope, tuple(dotted.lstrip(".").split(".")), index), rest


def interpolate(template: str, scopes: Any) -> str:
    """`${local.x}` inside free text, for `<Log text="...">`."""
    def swap(match: re.Match[str]) -> str:
        return str(parse_value(match.group(1)).resolve(scopes))
    return _INTERPOLATION.sub(swap, template or "")


def references_in(template: str, source: str | None = None) -> list[Reference]:
    """Every `${...}` reference in free text, so the loader can validate them."""
    found = []
    for match in _INTERPOLATION.finditer(template or ""):
        value = parse_value(match.group(1), source)
        if isinstance(value, Reference):
            found.append(value)
    return found


""" Conditions """
@dataclass(frozen=True, slots=True)
class Comparison:
    left: Value
    op: str
    right: Value

    def evaluate(self, scopes: Any) -> bool:
        return OPERATORS[self.op](self.left.resolve(scopes), self.right.resolve(scopes))

    def __str__(self) -> str:
        return f"{self.left} {self.op} {self.right}"


@dataclass(frozen=True, slots=True)
class Not:
    operand: Any

    def evaluate(self, scopes: Any) -> bool:
        return not self.operand.evaluate(scopes)

    def __str__(self) -> str:
        return f"not ({self.operand})"


@dataclass(frozen=True, slots=True)
class BoolOp:
    op: str                      # "and" | "or"
    operands: tuple[Any, ...]

    def evaluate(self, scopes: Any) -> bool:
        if self.op == "and":
            return all(operand.evaluate(scopes) for operand in self.operands)
        return any(operand.evaluate(scopes) for operand in self.operands)

    def __str__(self) -> str:
        return f" {self.op} ".join(f"({operand})" for operand in self.operands)


Expression = Union[Comparison, Not, BoolOp]


def parse_expression(text: str, source: str | None = None) -> Expression:
    """`local.x >= 1 and (global.y == "ON" or not local.z != 0)`.

    Recursive descent over a fixed token set. Anything outside it -- a function
    call, an attribute the tokenizer does not know, an unsupported operator -- is a
    load error naming the position, never something that limps on at run time.
    """
    tokens = list(_tokenize(text or "", source))
    if not tokens:
        raise ConfigError("empty expression", source)
    parser = _Parser(tokens, text, source)
    tree = parser.parse_or()
    parser.expect_end()
    return tree


""" Tokenizer """
def _tokenize(text: str, source: str | None) -> Iterator[tuple[str, Any, int]]:
    position = 0
    length = len(text)
    while position < length:
        char = text[position]
        if char.isspace():
            position += 1
            continue
        if char in "()":
            yield ("paren", char, position)
            position += 1
            continue
        # Two-character operators before one-character ones, or `>=` reads as `>`.
        two = text[position:position + 2]
        if two in OPERATORS:
            yield ("op", two, position)
            position += 2
            continue
        if char in "<>":
            yield ("op", char, position)
            position += 1
            continue
        # `=~`, `<>`, `&&`, a lone `=` -- operator-shaped but not one of ours. Say
        # which ones exist rather than reporting a stray character.
        if char in "=!~&|":
            raise ConfigError(
                f"{two!r} is not a comparison operator (at {position} in "
                f"{text!r}) -- known: {', '.join(sorted(OPERATORS))}", source)
        if char in "\"'":
            close = text.find(char, position + 1)
            if close < 0:
                raise ConfigError(f"unclosed string at {position} in {text!r}", source)
            yield ("literal", text[position + 1:close], position)
            position = close + 1
            continue
        number = _NUMBER.match(text, position)
        word = _IDENT.match(text, position)
        if word and (not number or word.start() < number.start()):
            value = word.group()
            if value in ("and", "or", "not"):
                yield ("keyword", value, position)
                position = word.end()
                continue
            # An identifier may be a dotted, possibly-subscripted reference.
            end = _reference_end(text, word.start())
            yield ("value", text[position:end], position)
            position = end
            continue
        if number:
            yield ("number", number.group(), position)
            position = number.end()
            continue
        raise ConfigError(f"unexpected {char!r} at {position} in {text!r}", source)


def _reference_end(text: str, start: int) -> int:
    position = _IDENT.match(text, start).end()
    while position < len(text):
        if text[position] == "." and _IDENT.match(text, position + 1):
            position = _IDENT.match(text, position + 1).end()
        elif text[position] == "[":
            depth, position = 1, position + 1
            while position < len(text) and depth:
                depth += (text[position] == "[") - (text[position] == "]")
                position += 1
        else:
            break
    return position


""" Parser """
class _Parser:
    def __init__(self, tokens: list, text: str, source: str | None) -> None:
        self.tokens = tokens
        self.text = text
        self.source = source
        self.at = 0

    def peek(self) -> tuple[str, Any, int] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self) -> tuple[str, Any, int]:
        token = self.peek()
        if token is None:
            raise ConfigError(f"expression ends early: {self.text!r}", self.source)
        self.at += 1
        return token

    def expect_end(self) -> None:
        token = self.peek()
        if token is not None:
            raise ConfigError(
                f"unexpected {token[1]!r} at {token[2]} in {self.text!r}", self.source)

    def parse_or(self) -> Expression:
        operands = [self.parse_and()]
        while (token := self.peek()) and token[:2] == ("keyword", "or"):
            self.take()
            operands.append(self.parse_and())
        return operands[0] if len(operands) == 1 else BoolOp("or", tuple(operands))

    def parse_and(self) -> Expression:
        operands = [self.parse_unary()]
        while (token := self.peek()) and token[:2] == ("keyword", "and"):
            self.take()
            operands.append(self.parse_unary())
        return operands[0] if len(operands) == 1 else BoolOp("and", tuple(operands))

    def parse_unary(self) -> Expression:
        token = self.peek()
        if token and token[:2] == ("keyword", "not"):
            self.take()
            return Not(self.parse_unary())
        if token and token[:2] == ("paren", "("):
            self.take()
            inner = self.parse_or()
            closing = self.take()
            if closing[:2] != ("paren", ")"):
                raise ConfigError(f"expected ')' in {self.text!r}", self.source)
            return inner
        return self.parse_comparison()

    def parse_comparison(self) -> Comparison:
        left = self.parse_operand()
        token = self.take()
        if token[0] != "op":
            raise ConfigError(
                f"expected a comparison operator after {left} in {self.text!r}, "
                f"got {token[1]!r} -- known: {', '.join(sorted(OPERATORS))}",
                self.source)
        return Comparison(left, token[1], self.parse_operand())

    def parse_operand(self) -> Value:
        kind, raw, position = self.take()
        if kind == "value":
            return parse_value(raw, self.source)
        if kind == "number":
            return Literal(float(raw) if "." in raw else int(raw, 0))
        if kind == "literal":
            return Literal(raw)
        raise ConfigError(
            f"expected a value at {position} in {self.text!r}, got {raw!r}", self.source)
