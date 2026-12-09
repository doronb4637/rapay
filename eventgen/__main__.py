"""
The command line: run | validate | show-routes | list-usecases.

`validate` is the highest-leverage of the four. It loads everything, resolves every
message name against IRS, every field name against the real message class and every
variable reference against its declaration -- and reports ALL of it at once, with no
socket opened. Run against the configuration this project started from, it reports
the drifted opcode map and the missing `status` field immediately.

`show-routes` prints the table `ROUTING_MAP.xml` used to hold. Deriving it rather
than maintaining it is what stops it going stale, naming a file that does not exist,
or leaving a use case unreachable -- three faults present in the original sample set.
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from pathlib import Path

from .core_gateway import ConnectionManager
from .errors import ConfigError, ConfigErrors, EventGenError
from .session import build_runtime, discover_units, load_unit, routing_table

logger = logging.getLogger("eventgen")


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)-18s %(message)s")

    try:
        return _COMMANDS[args.command](args)
    except ConfigErrors as faults:
        print(f"\n{faults}\n", file=sys.stderr)
        return 2
    except (ConfigError, EventGenError) as fault:
        print(f"\nerror: {fault}\n", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


""" Commands """
def _validate(args) -> int:
    root = Path(args.config)
    units = [args.unit] if args.unit else discover_units(root)
    if not units:
        print(f"no units found under {root}", file=sys.stderr)
        return 2
    # Every unit is validated even after one fails: the point of this command is to
    # show everything wrong in one pass, not to stop at the first bad directory.
    faults: list[ConfigError] = []
    for name in units:
        try:
            unit = load_unit(root, name)
        except ConfigErrors as collected:
            faults.extend(collected.errors)
            print(f"FAIL {name}: {len(collected.errors)} error(s)", file=sys.stderr)
            continue
        except ConfigError as single:
            faults.append(single)
            print(f"FAIL {name}: {single}", file=sys.stderr)
            continue
        controls = sum(len(group.controls) for group in unit.panel.groups)
        print(f"OK   {name}: {len(unit.use_cases)} use case(s) across "
              f"{len({use_case.peer for use_case in unit.use_cases})} peer(s), "
              f"panel: {controls} control(s) from {unit.panel.source}")
    if faults:
        raise ConfigErrors(faults)
    return 0


def _show_routes(args) -> int:
    unit = load_unit(Path(args.config), _one_unit(args))
    rows = routing_table(unit)
    if not rows:
        print("no use cases")
        return 0
    headers = ("PEER", "TRIGGER", "USE CASE")
    widths = [max(len(header), *(len(row[column]) for row in rows))
              for column, header in enumerate(headers)]
    print(f"{'PEER':<{widths[0]}}  {'TRIGGER':<{widths[1]}}  "
          f"{'USE CASE':<{widths[2]}}  FILE")
    for peer, trigger, name, source in rows:
        print(f"{peer:<{widths[0]}}  {trigger:<{widths[1]}}  "
              f"{name:<{widths[2]}}  {source}")
    return 0


def _list_use_cases(args) -> int:
    unit = load_unit(Path(args.config), _one_unit(args))
    for use_case in sorted(unit.use_cases, key=lambda u: (u.peer, u.name)):
        waits = ", ".join(f"0x{op:04X}" for _, op in use_case.inbound_interest)
        print(f"{use_case.peer}/{use_case.name}  [{use_case.trigger}]"
              + (f"  waits on {waits}" if waits else ""))
    return 0


def _run(args) -> int:
    unit = load_unit(Path(args.config), _one_unit(args))
    manager = ConnectionManager()
    runtime = build_runtime(unit, manager)

    try:
        try:
            runtime.start(retry=args.retry)
        except OSError as unreachable:
            # A refused connect is an ordinary operational fact, not a bug: report it
            # in one line rather than unwinding asyncio's stack at the user.
            print(f"\ncould not bring up {unit.name}: {unreachable}\n"
                  f"the peer may not be listening yet; --retry waits for it\n",
                  file=sys.stderr)
            return 2
        if args.standalone:
            _run_standalone(runtime, unit)
        else:
            _run_reactive(runtime)
    finally:
        runtime.stop()
        manager.shutdown_all(timeout=5)

    results = runtime.results
    print(f"\n{results.summary()}")
    for failure in results.failures:
        print(failure.timeline())
    if args.report:
        _write_reports(results, Path(args.report))
    return results.exit_code if args.standalone else 0


def _run_standalone(runtime, unit) -> None:
    """Sequencer mode: every manual use case, in order, to completion.

    Ordered by peer then file name, and the order is printed, because "all the files
    in the folder" is only reproducible if the sequence is stated.
    """
    # A sequencer that starts driving before the link is up would fail every send
    # on the way to its first real assertion.
    peers = list(runtime.link.peers)
    if peers and not runtime.link.connected_peers(peers, timeout=10):
        print(f"warning: not all peers connected ({', '.join(sorted(peers))}) -- "
              f"running anyway", file=sys.stderr)
    ordered = sorted((u for u in unit.use_cases if u.trigger.kind == "manual"),
                     key=lambda u: (u.peer, u.source))
    if not ordered:
        print("no manual use cases to run -- standalone mode runs those declaring "
              "<Trigger manual=\"true\"/>", file=sys.stderr)
        return
    for use_case in ordered:
        print(f"-> {use_case.peer}/{use_case.name}  ({use_case.source})")
        runtime.execute(use_case)


def _run_reactive(runtime) -> None:
    """Event-driven mode: serve until interrupted."""
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    print("running (ctrl-c to stop)")
    stop.wait()


def _write_reports(results, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".json":
        results.write_json(path)
    else:
        results.write_junit(path)
    print(f"report written to {path}")


""" Plumbing """
def _one_unit(args) -> str:
    if args.unit:
        return args.unit
    units = discover_units(Path(args.config))
    if len(units) == 1:
        return units[0]
    raise ConfigError(
        f"--unit is required: {len(units)} units under {args.config} "
        f"({', '.join(units) or 'none'})")


_COMMANDS = {
    "run": _run,
    "validate": _validate,
    "show-routes": _show_routes,
    "list-usecases": _list_use_cases,
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eventgen", description=__doc__.strip().splitlines()[0])
    parser.add_argument("command", choices=sorted(_COMMANDS))
    parser.add_argument("--config", default="config",
                        help="the config root (default: ./config)")
    parser.add_argument("--unit", help="the simulated unit; optional if there is one")
    parser.add_argument("--standalone", action="store_true",
                        help="run every manual use case in order, then exit non-zero "
                             "if any failed (the test-runner mode)")
    parser.add_argument("--report", help="write results to this .json or .xml file")
    parser.add_argument("--retry", action="store_true",
                        help="wait for the peer instead of failing if it is not "
                             "listening yet (core retries once a second, forever)")
    parser.add_argument("--log", default="info",
                        help="debug | info | warning | error")
    return parser


if __name__ == "__main__":
    sys.exit(main())
