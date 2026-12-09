"""
Every way eventgen refuses to run, and the two scopes it refuses in.

The spec's "zero silent errors" covers two genuinely different things, and
collapsing them is how a flaky peer takes down a simulator:

* `ConfigError` -- the configuration is wrong. Process-fatal: the engine refuses
  to start at all, and `ConfigErrors` carries EVERY such fault so one run of
  `eventgen validate` shows all of them rather than the first.
* `RunError` -- a use case failed at run time (timeout, assert mismatch, a
  payload IRS refuses). Fails THAT run, loudly and with a step timeline. In
  reactive mode the engine keeps serving every other link.
"""
from __future__ import annotations


class EventGenError(Exception):
    """Base for everything this package raises deliberately."""


""" Configuration -- process-fatal, collected and reported together """
class ConfigError(EventGenError):
    """One fault in the configuration. Carries where it was found."""

    def __init__(self, message: str, source: str | None = None) -> None:
        self.source = source
        super().__init__(f"{source}: {message}" if source else message)


class MessageNotFound(ConfigError):
    """A use case names a message no structures module registers for this link."""


class AmbiguousMessage(ConfigError):
    """A message name resolves to more than one opcode on this link.

    Not a subclass of MessageNotFound, for the same reason `IRSAmbiguousError`
    is not a subclass of `IRSNotFoundError` (`core/IRS/irs_parser.py:19-24`):
    an ambiguous route reported as absent is the silent bug all over again.
    """


class ConfigErrors(ConfigError):
    """Every `ConfigError` found in one load, reported at once."""

    def __init__(self, errors: list[ConfigError]) -> None:
        self.errors = list(errors)
        body = "\n".join(f"  [{n}] {e}" for n, e in enumerate(self.errors, 1))
        super().__init__(f"{len(self.errors)} configuration error(s):\n{body}")


""" Run time -- fails one use case run, never the process """
class RunError(EventGenError):
    """A use case run failed."""


class ReceiveTimeout(RunError):
    """A <Receive> did not get a matching message within its timeout."""


class AssertionFailed(RunError):
    """An `assert` attribute did not hold -- the peer violated the spec."""
