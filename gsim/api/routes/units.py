"""
Unit panel endpoints: the state, controls and manual use cases of a unit-folder
connection (`core_gateway/units.py`). Creating and reloading one lives with the
other connection routes (`POST /api/connections/unit`).

Live changes are not polled: every state write (from a panel or a use case's
`<Set>`) arrives on the WebSocket as `unit.state`, every finished run as `unit.run`.
`def`, not `async def`, like every route that reaches core.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, status

from gsim.api.models import UnitStateRequest
from gsim.core_gateway import get_runtime

router = APIRouter(prefix="/api/units", tags=["units"])


@router.get("/{connection_name}")
def unit_view(connection_name: str) -> dict[str, Any]:
    """`{unit_dir, panels: [{name, rows}], state, manual, use_cases_tab}` -- what the panel draws."""
    try:
        return get_runtime().unit_view(connection_name)
    except LookupError as exc:       # KeyError (no such connection) is a LookupError
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=_reason(exc)) from exc


@router.put("/{connection_name}/state/{variable}", status_code=status.HTTP_204_NO_CONTENT)
def set_unit_state(connection_name: str, variable: str, request: UnitStateRequest) -> None:
    """Set one global. The unit's next periodic send carries the new value."""
    try:
        get_runtime().set_unit_state(connection_name, variable, request.value)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=_reason(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{connection_name}/runs/{use_case}", status_code=status.HTTP_202_ACCEPTED)
def run_use_case(connection_name: str, use_case: str) -> dict[str, Any]:
    """Start a manual use case. Accepted, not finished: the report is a `unit.run` event."""
    try:
        started = get_runtime().run_use_case(connection_name, use_case)
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=_reason(exc)) from exc
    if not started:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"{use_case!r} was not started: it is already running, or the unit "
                   f"is at its limit of concurrent runs")
    return {"use_case": use_case}


def _reason(exc: LookupError) -> str:
    """A KeyError's str() is its repr, quotes included; the message is its argument."""
    return str(exc.args[0]) if exc.args else str(exc)
