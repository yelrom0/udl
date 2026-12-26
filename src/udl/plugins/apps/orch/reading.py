"""Shared reading helpers for chats and mentions (66.2, 66.3): the item as udl's own reading
operations show it to a person, and udl's read-only operations as model tools."""

# System Imports
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

# Package Imports
from pydantic import BaseModel

# Local Imports
from udl.db.models import JsonObject
from udl.errors import PluginError, UDLError
from udl.people.grants import statements_for
from udl.people.permissions import evaluate_read
from udl.people.policy import evaluate
from udl.people.principals import OWNER, PrincipalKind, current_principal
from udl.people.principals import Principal as PeoplePrincipal
from udl.plugins.ai.base import ToolSpec
from udl.plugins.apps.orch import names
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch.models import OwnerKind

log = logging.getLogger(__name__)

MAX_TOOL_TEXT = 20_000
"""How much of a tool's answer is given back to the model."""


async def principal_for(service: Any, records: Any, who: str) -> PeoplePrincipal | None:
    """The principal of `who` (a person or an agent), as mentions and chats run them."""
    if not who:
        return None
    if names.is_person(who):
        handle = names.handle(who) or "owner"
        if handle == "owner":
            return OWNER
        from udl.plugins.apps.orch import name_rewrite

        workspace = getattr(service, "workspace", None)
        hub = getattr(service, "hub_db", None)
        if hub is None:
            return PeoplePrincipal(kind=PrincipalKind.USER, name=handle, workspace=workspace)
        user, role = await name_rewrite.member_of(hub, workspace or "default", handle)
        if user is None:
            return None
        return PeoplePrincipal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            hub_admin=user.hub_admin,
            role=role,
            workspace=workspace,
        )
    agent = await stored.AgentRecords(records).agent(who)
    if agent is None:
        return None
    owner = await principal_for(service, records, f"user:{agent.owner or 'owner'}")
    if owner is None:
        return None
    return PeoplePrincipal(
        kind=PrincipalKind.AGENT,
        name=agent.name,
        role=str(agent.role),
        on_behalf_of=owner,
        workspace=getattr(service, "workspace", None),
    )


def sign_in_resource(host: str, runner: str, name: str) -> str:
    """The permission resource of one sign-in (62.12)."""
    return f"sign_in:{host}/{runner}/{name}"


async def may_use_sign_in(
    service: Any, principal: PeoplePrincipal | None, host: str, runner: str, name: str
) -> bool:
    """Whether `principal` may use the sign-in `name` on `host`/`runner` now (62.12)."""
    if principal is None:
        return False
    from udl.people.grants import readable as readable_filter

    try:
        filter_ = await readable_filter(principal, "orch.read", service=service)
    except UDLError, PluginError:  # (a person gone is no longer allowed)
        return False
    resource = sign_in_resource(host, runner, name)
    if name != "Default":
        return filter_.allows(resource)
    # (`Default` is what every agent and guest has always used: a rule that denies it stops
    # them, but the lack of a named allow does not.)
    for statements in (filter_.statements, filter_.ceiling):
        if statements is None:
            continue
        decision = evaluate_read(statements, resource)
        if not decision.allowed and decision.by is not None and decision.by.effect == "deny":
            return False
    return True


async def sign_in_allowed(
    service: Any, records: Any, who: str, host: str, runner: str, name: str
) -> bool:
    """Whether `who` (a person or agent) may use the sign-in now (62.12)."""
    principal = await principal_for(service, records, who)
    return await may_use_sign_in(service, principal, host, runner, name)


async def readable(service: Any, principal: PeoplePrincipal | None, project: str) -> bool:
    """Whether `principal` may read `project` now."""
    if principal is None:
        return False
    try:
        statements = await statements_for(
            principal,
            getattr(service, "workspace", None),
            hub=getattr(service, "hub_db", None),
            db=getattr(service, "db", None),
            registry=getattr(service, "registry", None),
        )
    except Exception:  # noqa: BLE001 - (a person gone is no longer allowed)
        return False
    return evaluate(statements, "orch.read", f"project:{project}").allowed


def project_of(item: str) -> str:
    """The project an item string (`task:<project>:<key>`) belongs to (empty when none)."""
    parts = item.split(":", 2)
    return parts[1] if len(parts) == 3 else ""


def _fit(spec: str, notes_text: str, budget: int | None) -> tuple[str, str]:
    """`spec` and `notes_text` within `budget` characters: shorten the spec first, never cut a
    note in the middle before its turn, keeping the newest notes whole when the spec is gone."""
    if budget is None:
        return spec, notes_text
    if len(spec) + len(notes_text) <= budget:
        return spec, notes_text
    room = max(0, budget - len(notes_text))
    if len(spec) > room:
        spec = spec[:room] + "…" if room > 0 else ""
    if len(spec) + len(notes_text) <= budget:
        return spec, notes_text
    # (Still too long: keep the newest notes that fit, dropping the oldest ones whole.)
    lines = notes_text.splitlines()
    kept: list[str] = []
    for line in reversed(lines):
        if len("\n".join([*reversed(kept), line])) + len(spec) > budget:
            break
        kept.append(line)
    return spec, "\n".join(reversed(kept))


async def item_detail(
    service: Any, records: Any, who: str, item: str, *, budget: int | None = None
) -> str:
    """The item and its thread as udl reads it now for `who`, through its reading operations
    (best effort: an item the person may not read, or one that is gone, is empty)."""
    parts = item.split(":", 2)
    if len(parts) != 3:
        return ""
    kind_name, project, key = parts
    try:
        kind = OwnerKind(kind_name)
    except ValueError:
        return ""
    principal = await principal_for(service, records, who)
    if not await readable(service, principal, project) or principal is None:
        return ""
    token = current_principal.set(principal)
    try:
        head = ""
        status = ""
        spec = ""
        notes: list[Any] = []
        if kind is OwnerKind.TASK:
            info = await service.call("orch_get_task", {"project": project, "key": key})
            found = getattr(info, "task", None)
            if found is None:
                return ""
            feature = getattr(info, "feature", None)
            head = f"Task {found.key}: {found.title}"
            status = (
                f"State: {found.state}\n"
                f"Feature: {feature.title if feature is not None else found.feature}"
            )
            spec = found.spec
            notes = list(getattr(info, "notes", []))
        elif kind is OwnerKind.FEATURE:
            info = await service.call("orch_get_feature", {"project": project, "key": key})
            found = getattr(info, "feature", None)
            if found is None:
                return ""
            head = f"Feature {found.key}: {found.title}"
            status = f"Status: {found.status}"
            spec = found.spec
            notes = list(getattr(info, "notes", []))
        elif kind is OwnerKind.QUESTION:
            info = await service.call("orch_get_question", {"project": project, "key": key})
            found = getattr(info, "question", None)
            if found is None:
                return ""
            head = f"Question {found.key}: {found.title}"
            spec = found.text
            notes = list(getattr(info, "notes", []))
        elif kind is OwnerKind.ACTION:
            from udl.plugins.apps.orch import actions as acted

            found_action = await acted.ActionRecords(records).action(project, key)
            if found_action is None:
                return ""
            head = f"Action {found_action.key}: {found_action.title}"
            spec = found_action.text
            notes = list(await stored.NoteRecords(records).for_owner(kind, found_action.id))
        if not head:
            return ""
        notes_text = ""
        if notes:
            lines: list[str] = []
            for one in notes[-20:]:
                author = getattr(one, "author", "")
                note_kind = getattr(one, "note_kind", "")
                text = getattr(one, "text", "")
                lines.append(f"- {author} ({note_kind}): {text[:2000]}")
            notes_text = "Thread:\n" + "\n".join(lines)
        spec, notes_text = _fit(spec, notes_text, budget)
        sections = [head]
        if status:
            sections.append(status)
        if spec:
            sections.append(f"Spec:\n{spec}")
        if notes_text:
            sections.append(notes_text)
        return "\n\n".join(sections)
    except Exception:  # noqa: BLE001 - (context is best-effort; the tools still read it)
        return ""
    finally:
        current_principal.reset(token)


def reading_tools(
    service: Any,
    who: Callable[[], Awaitable[PeoplePrincipal | None]],
    *,
    refused: str = "The person who asked can no longer read this project",
) -> tuple[list[ToolSpec], Callable[[str, JsonObject], Awaitable[tuple[str, bool]]]]:
    """udl's read-only operations as tools for a model, run as the person whose chat or mention
    it is (the factory returns None when they may no longer read it)."""
    specs: list[ToolSpec] = []
    allowed: set[str] = set()
    for op in service.operations:
        hints = op.hints
        if not hints.read_only or hints.admin or hints.open_world or hints.local:
            continue
        if not op.name.startswith("orch_"):
            continue
        allowed.add(op.name)
        schema: JsonObject = {"type": "object", "properties": {}}
        try:
            raw = op.request.model_json_schema()
            schema = json.loads(json.dumps(raw))
        except Exception:  # noqa: BLE001 - (a schema udl cannot make is not offered)
            log.warning("The schema of %s could not be made for a reading chat", op.name)
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        specs.append(ToolSpec(name=op.name, description=op.summary or op.title, parameters=schema))

    async def call_tool(name: str, arguments: JsonObject) -> tuple[str, bool]:
        if name not in allowed:
            return f"{name} is not a reading operation this chat may call", True
        principal = await who()
        if principal is None:
            return refused, True
        token = current_principal.set(principal)
        try:
            result = await service.call(name, arguments)
        except Exception as error:  # noqa: BLE001 - (a tool error goes back to the model)
            return str(error) or type(error).__name__, True
        finally:
            current_principal.reset(token)
        if isinstance(result, BaseModel):
            text = result.model_dump_json(by_alias=True)
        else:
            text = json.dumps(result, default=str)
        if len(text) > MAX_TOOL_TEXT:
            text = text[:MAX_TOOL_TEXT] + "…"
        return text, False

    return specs, call_tool
