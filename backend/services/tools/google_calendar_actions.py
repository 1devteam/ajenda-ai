"""Google Calendar read-only actions via governed external_read_provider credentials."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field

from backend.services.network_egress import (
    STRUCTURED_API_READ_RESPONSE_LIMIT,
    get_default_network_egress_authority,
)
from backend.services.tools.action_registry import ActionDefinition, ActionRegistry
from backend.services.tools.provider_read_actions import PROVIDER_EXTERNAL_READ_PROVIDER
from backend.services.tools.schemas import (
    ActionResult,
    ActionRuntimeContext,
    EvidenceItem,
    RuntimeCredentialMaterial,
    SideEffectClass,
    ToolInvocation,
)

GOOGLE_CALENDAR_EVENTS_READ_ACTION = "google_calendar.events_read"
GOOGLE_CALENDAR_API_HOST = "www.googleapis.com"


class GoogleCalendarEventsReadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calendar_id: str = Field(default="primary", min_length=1, max_length=160)
    start: str | None = Field(default=None, max_length=80)
    end: str | None = Field(default=None, max_length=80)
    limit: int = Field(default=10, ge=1, le=50)
    require_complete: bool = False


def _credential_secret(material: RuntimeCredentialMaterial | dict[str, Any] | None) -> str | None:
    if material is None:
        return None
    if isinstance(material, dict):
        secret = material.get("secret_value")
        return str(secret) if isinstance(secret, str) and secret else None
    return material.secret_value


def _get_runtime_credential(
    ctx: ActionRuntimeContext,
    *,
    action: str,
    aliases: tuple[str, ...] = (),
) -> RuntimeCredentialMaterial | dict[str, Any] | None:
    for key in (action, *aliases):
        if key in ctx.runtime_credentials:
            return ctx.runtime_credentials[key]
    return None


def _trusted_hosts(material: RuntimeCredentialMaterial | dict[str, Any] | None) -> tuple[str, ...]:
    if material is None:
        return (GOOGLE_CALENDAR_API_HOST,)
    if isinstance(material, dict):
        raw_hosts = material.get("trusted_destination_hosts")
        if raw_hosts:
            return tuple(str(host) for host in raw_hosts)
        return (GOOGLE_CALENDAR_API_HOST,)
    if material.trusted_destination_hosts:
        return material.trusted_destination_hosts
    return (GOOGLE_CALENDAR_API_HOST,)


def _events_url(*, calendar_id: str, limit: int, start: str | None, end: str | None) -> str:
    encoded_calendar = quote(calendar_id.strip(), safe="")
    params: dict[str, str] = {
        "maxResults": str(limit),
        "singleEvents": "true",
        "orderBy": "startTime",
    }
    if start and start.strip():
        params["timeMin"] = start.strip()
    if end and end.strip():
        params["timeMax"] = end.strip()
    query = urlencode(params)
    return f"https://{GOOGLE_CALENDAR_API_HOST}/calendar/v3/calendars/{encoded_calendar}/events?{query}"


def _simulated_events() -> list[dict[str, Any]]:
    return [
        {
            "id": "sim-gcal-1",
            "summary": "Simulated calendar event",
            "start": {"dateTime": "2026-06-27T10:00:00Z"},
            "end": {"dateTime": "2026-06-27T11:00:00Z"},
        }
    ]


def _utc_timestamp(value: object) -> datetime:
    """A provider window/instant must be explicitly offset-aware."""
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("Calendar instant missing date and time")
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("Calendar instant missing UTC offset")
    return instant.astimezone(UTC)


def _event_endpoint(value: dict[str, Any], zone: ZoneInfo) -> datetime:
    if not isinstance(value, dict) or ("dateTime" in value) == ("date" in value):
        raise ValueError("Calendar endpoint must have exactly one date or dateTime")
    if "dateTime" in value:
        return _utc_timestamp(value["dateTime"])
    day = date.fromisoformat(value["date"])
    if day.isoformat() != value["date"]:
        raise ValueError("Invalid calendar all-day date")
    # All-day end is exclusive, in the source calendar's time zone.
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)


def calendar_conflict_observation(
    observation: dict[str, Any],
) -> tuple[list[tuple[str, datetime, datetime, str, str]], list[dict[str, str]]]:
    """Validate the scoped collection and project busy half-open intervals."""
    if (
        not isinstance(observation, dict)
        or observation.get("source") != "google_calendar_api"
        or observation.get("real") is not True
        or observation.get("complete") is not True
        or not isinstance(observation.get("calendar_id"), str)
        or not isinstance(observation.get("events"), list)
        or type(observation.get("limit")) is not int
        or not 1 <= observation["limit"] <= 50
        or len(observation["events"]) > observation["limit"]
    ):
        raise ValueError("Calendar conflict review requires complete credentialed event evidence")
    start, end = _utc_timestamp(observation.get("start")), _utc_timestamp(observation.get("end"))
    if start >= end:
        raise ValueError("Calendar window must be increasing")
    try:
        zone = ZoneInfo(observation.get("time_zone", ""))
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise ValueError("Calendar time zone missing or invalid") from exc
    seen: set[str] = set()
    busy: list[tuple[str, datetime, datetime, str, str]] = []
    excluded: list[dict[str, str]] = []
    for event in observation["events"]:
        if (
            not isinstance(event, dict)
            or not isinstance(event.get("id"), str)
            or not event["id"].strip()
            or event["id"] in seen
        ):
            raise ValueError("Missing or duplicate calendar event identity")
        eid = event["id"]
        seen.add(eid)
        status = event.get("status", "confirmed")
        transparency = event.get("transparency", "opaque")
        attendees = event.get("attendees", [])
        if (
            status not in {"confirmed", "tentative", "cancelled"}
            or transparency not in {"opaque", "transparent"}
            or not isinstance(attendees, list)
        ):
            raise ValueError("Invalid calendar event status")
        declined = any(
            isinstance(a, dict) and a.get("self") is True and a.get("responseStatus") == "declined" for a in attendees
        )
        reason = (
            "cancelled"
            if status == "cancelled"
            else "transparent"
            if transparency == "transparent"
            else "declined"
            if declined
            else None
        )
        if reason:
            excluded.append({"event_id": eid, "reason": reason})
            continue
        raw_start, raw_end = event.get("start"), event.get("end")
        if (
            not isinstance(raw_start, dict)
            or not isinstance(raw_end, dict)
            or ("date" in raw_start) != ("date" in raw_end)
        ):
            raise ValueError("Calendar event endpoint types do not match")
        a, b = _event_endpoint(raw_start, zone), _event_endpoint(raw_end, zone)
        if a >= b:
            raise ValueError("Calendar event interval must increase")
        if b <= start or a >= end:
            raise ValueError("Calendar event outside pinned review scope")
        busy.append(
            (
                eid,
                max(a, start),
                min(b, end),
                status,
                str(event["summary"]) if isinstance(event.get("summary"), str) else "",
            )
        )
    return sorted(busy, key=lambda row: row[0]), sorted(excluded, key=lambda row: row["event_id"])


def google_calendar_events_read(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = GoogleCalendarEventsReadInput.model_validate(invocation.input)
    credential = _get_runtime_credential(
        context,
        action=invocation.action,
        aliases=(GOOGLE_CALENDAR_EVENTS_READ_ACTION, "provider.external_read", PROVIDER_EXTERNAL_READ_PROVIDER),
    )
    secret = _credential_secret(credential)
    events: list[dict[str, Any]]
    real = False
    status_code: int | None = None

    from backend.services.tools.external_sim_policy import require_external_secret

    require_external_secret(
        secret=secret if isinstance(secret, str) else None, action=GOOGLE_CALENDAR_EVENTS_READ_ACTION
    )
    if payload.require_complete and (not secret or _utc_timestamp(payload.start) >= _utc_timestamp(payload.end)):
        raise ValueError("Complete calendar review requires credentials and an increasing pinned window")
    time_zone = None
    complete = False
    if secret:
        url = _events_url(
            calendar_id=payload.calendar_id,
            limit=payload.limit,
            start=payload.start,
            end=payload.end,
        )
        headers = {"Authorization": f"Bearer {secret}"}
        try:
            _destination, response = get_default_network_egress_authority().request(
                method="GET",
                url=url,
                headers=headers,
                json_body=None,
                allowed_hosts=list(_trusted_hosts(credential)),
                action_name=GOOGLE_CALENDAR_EVENTS_READ_ACTION,
                timeout_seconds=15.0,
                response_text_limit=STRUCTURED_API_READ_RESPONSE_LIMIT,
            )
            status_code = response.status_code
            if not 200 <= response.status_code < 300:
                raise ValueError(f"Google Calendar API returned HTTP {response.status_code}")
            if response.body_truncated:
                raise ValueError("Google Calendar API response truncated before JSON parse")
            parsed = json.loads(response.body_text or "{}")
            if not isinstance(parsed, dict):
                raise ValueError("Google Calendar API returned non-object events payload")
            raw_items = parsed.get("items")
            if not isinstance(raw_items, list):
                raise ValueError("Google Calendar API response missing items list")
            if payload.require_complete and (
                parsed.get("nextPageToken")
                or len(raw_items) > payload.limit
                or any(not isinstance(item, dict) for item in raw_items)
            ):
                raise ValueError("Calendar event collection incomplete or malformed; narrower window required")
            events = [item for item in raw_items if isinstance(item, dict)]
            time_zone = parsed.get("timeZone")
            complete = payload.require_complete and not parsed.get("nextPageToken")
            real = True
        except Exception as exc:
            raise ValueError(f"Google Calendar events read failed on credentialed path: {exc}") from exc
    else:
        # Only reachable when AJENDA_ALLOW_SIMULATED_EXTERNAL=1
        events = _simulated_events()

    output = {
        "calendar_id": payload.calendar_id,
        "events": events,
        "count": len(events),
        "real": real,
        "source": "google_calendar_api" if real else "simulated",
    }
    collection = {
        "calendar_id": payload.calendar_id,
        "start": payload.start,
        "end": payload.end,
        "limit": payload.limit,
        "events": events,
        "time_zone": time_zone,
        "real": real,
        "source": output["source"],
        "complete": complete,
    }
    if payload.require_complete:
        calendar_conflict_observation(collection)
    output["calendar_events"] = collection
    if status_code is not None:
        output["real_response"] = {"status_code": status_code}

    summary = (
        f"Read {len(events)} Google Calendar event(s) via API"
        if real
        else f"Read {len(events)} simulated calendar event(s); no credential"
    )
    evidence = EvidenceItem(
        evidence_type="action_result",
        evidence_source=f"tool.invoke.{GOOGLE_CALENDAR_EVENTS_READ_ACTION}",
        action_name=GOOGLE_CALENDAR_EVENTS_READ_ACTION,
        tool_provider=PROVIDER_EXTERNAL_READ_PROVIDER,
        tenant_id=context.tenant_id,
        task_id=str(context.task_id),
        mission_id=str(context.mission_id) if context.mission_id else None,
        summary=summary,
        structured_payload=output,
        records_inspected=[str(item.get("id", "")) for item in events if item.get("id")],
        side_effect_class=SideEffectClass.EXTERNAL_READ,
    )
    return ActionResult(
        action=GOOGLE_CALENDAR_EVENTS_READ_ACTION,
        provider=PROVIDER_EXTERNAL_READ_PROVIDER,
        side_effect_class=SideEffectClass.EXTERNAL_READ,
        output=output,
        evidence=[evidence],
        summary=summary,
    )


def register_google_calendar_actions(registry: ActionRegistry) -> None:
    registry.register(
        ActionDefinition(
            name=GOOGLE_CALENDAR_EVENTS_READ_ACTION,
            handler=google_calendar_events_read,
            provider=PROVIDER_EXTERNAL_READ_PROVIDER,
            input_model=GoogleCalendarEventsReadInput,
            side_effect_class=SideEffectClass.EXTERNAL_READ,
        )
    )
