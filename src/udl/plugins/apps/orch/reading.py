"""Shared reading helpers for chats and mentions (66.2, 66.3): the item as udl's own reading
operations show it to a person, and udl's read-only operations as model tools."""

# System Imports
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

# Local Imports
from udl.config import data_dir
from udl.db.models import JsonObject
from udl.errors import PluginError, UDLError
from udl.people.grants import statements_for
from udl.people.permissions import evaluate_read
from udl.people.policy import evaluate
from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal
from udl.plugins.ai.base import ChatMessage, ChatRole, ToolCall, ToolSpec
from udl.plugins.apps.orch import names, resources
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch.models import NoteKind, OwnerKind

if TYPE_CHECKING:
    from udl.core.contracts import PermissionService
    from udl.core.service import UDLService
    from udl.hosts.shell import HostShell
    from udl.plugins.apps.base import AppRecords

PeoplePrincipal = Principal

log = logging.getLogger(__name__)


class NoteLine(Protocol):
    """What `item_detail` needs from a note, whichever reading operation returned it."""

    author: str
    note_kind: NoteKind
    text: str


MAX_TOOL_ROUNDS = 24
"""How many model/tool rounds one answer may take before it is failed."""

MAX_TOOL_TEXT = 20_000
"""How much of a tool's answer is given back to the model."""

PROMPT_LIMIT = 30_000
"""How much of an item's text is given to the model as its prompt."""


@dataclass(frozen=True)
class ToolCallStarted:
    """A tool call the model asked for, about to run."""

    call: ToolCall


@dataclass(frozen=True)
class ToolCallFinished:
    """A tool call's answer, as the message to give back to the model."""

    call: ToolCall
    failed: bool
    message: ChatMessage


async def tool_call_messages(
    calls: Sequence[ToolCall],
    call_tool: Callable[[str, JsonObject], Awaitable[tuple[str, bool]]],
    cancelled: Callable[[], bool],
) -> AsyncIterator[ToolCallStarted | ToolCallFinished]:
    """Run the model's tool calls in order, stopping when `cancelled` says so, and give each
    one's answer as a tool message (bad arguments are an error message, not a crash)."""
    for call in calls:
        if cancelled():
            raise asyncio.CancelledError
        yield ToolCallStarted(call)
        if call.arguments_error is not None:
            failed = True
            content = json.dumps({"error": call.arguments_error})
        else:
            text, failed = await call_tool(call.name, call.arguments)
            content = text if not failed else json.dumps({"error": text})
        yield ToolCallFinished(
            call=call,
            failed=failed,
            message=ChatMessage(role=ChatRole.TOOL, content=content, tool_call_id=call.id),
        )


async def temporary_folder(
    service: UDLService | None, host: str, *, kind: str, prefix: str, what: str
) -> tuple[str, HostShell | None]:
    """An empty folder of udl's own on `host`, under udl's temporary folder (`kind` names its
    use, `prefix` its name): its path and, on another host, the shell to remove it with."""
    if not host or host == "local":
        folder = data_dir() / "tmp" / kind / uuid4().hex
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return str(folder), None
    if service is None:
        raise UDLError(f"Could not make a folder for the {what} on host {host!r}")
    shell = await service.hosts.shell(host)
    made = await shell.run(
        [
            "sh",
            "-lc",
            f'umask 077; mkdir -p "$HOME/.cache/udl/{kind}"; '
            f'mktemp -d "$HOME/.cache/udl/{kind}/{prefix}-XXXXXX"',
        ]
    )
    lines = [line.strip() for line in made.stdout.splitlines() if line.strip()]
    folder = lines[-1] if lines else ""
    if not folder.startswith("/"):
        raise UDLError(f"Could not make a folder for the {what} on host {host!r}")
    return folder, shell


async def remove_folder(folder: str, shell: HostShell | None) -> None:
    """Remove a temporary folder on its own host."""
    if shell is None:
        shutil.rmtree(folder, ignore_errors=True)
        return
    with contextlib.suppress(Exception):
        await shell.run(["rm", "-rf", "--", folder], check=False)


async def principal_for(
    service: UDLService, records: AppRecords, who: str
) -> PeoplePrincipal | None:
    """The principal of `who` (a person or an agent), as mentions and chats run them."""
    if not who:
        return None
    if names.is_person(who):
        handle = names.handle(who) or "owner"
        if handle == "owner":
            return OWNER
        from udl.plugins.apps.orch import name_rewrite

        workspace = service.workspace
        hub = service.hub_db
        if hub is None:
            return PeoplePrincipal(kind=PrincipalKind.USER, name=handle, workspace=workspace)
        user, role = await name_rewrite.member_of(hub, workspace or "default", handle)
        if user is None or not name_rewrite.may_act(user, role):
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
        workspace=service.workspace,
    )


def sign_in_resource(host: str, runner: str, name: str) -> str:
    """The permission resource of one sign-in (62.12)."""
    return resources.sign_in(host, runner, name)


async def may_use_sign_in(
    service: PermissionService | None,
    principal: PeoplePrincipal | None,
    host: str,
    runner: str,
    name: str,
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
    service: UDLService, records: AppRecords, who: str, host: str, runner: str, name: str
) -> bool:
    """Whether `who` (a person or agent) may use the sign-in now (62.12)."""
    principal = await principal_for(service, records, who)
    return await may_use_sign_in(service, principal, host, runner, name)


async def principal_may(
    service: UDLService, principal: PeoplePrincipal | None, permission: str, resource: str
) -> bool:
    """Whether `principal` holds `permission` on `resource` now."""
    if principal is None:
        return False
    try:
        statements = await statements_for(
            principal,
            service.workspace,
            hub=service.hub_db,
            db=service.db,
            registry=service.registry,
        )
    except Exception:  # noqa: BLE001 - (a person gone is no longer allowed)
        return False
    return evaluate(statements, permission, resource).allowed


async def principal_may_mention_harness(
    service: UDLService, principal: PeoplePrincipal | None
) -> bool:
    """Whether `principal` may mention a harness's model: what starting a chat with it needs
    (`orch.write` on the workspace, and `orch_list_runners` as that operation allows)."""
    if not await principal_may(service, principal, "orch.write", "workspace"):
        return False
    return await principal_may(service, principal, "orch.read", "workspace")


async def may_mention_harness(service: UDLService, records: AppRecords, who: str) -> bool:
    """Whether `who`, looked up fresh now, may mention a harness's model."""
    principal = await principal_for(service, records, who)
    return await principal_may_mention_harness(service, principal)


async def readable(service: UDLService, principal: PeoplePrincipal | None, project: str) -> bool:
    """Whether `principal` may read `project` now."""
    return await principal_may(service, principal, "orch.read", f"project:{project}")


async def may(
    service: UDLService,
    records: AppRecords,
    who: str,
    permission: str,
    resource: str,
) -> bool:
    """Whether `who` (looked up fresh now) holds `permission` on `resource`."""
    principal = await principal_for(service, records, who)
    return await principal_may(service, principal, permission, resource)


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


async def item_exists(records: AppRecords, item: str) -> bool:
    """Whether the item string (`task:<project>:<key>`) names something that is there."""
    parts = item.split(":", 2)
    if len(parts) != 3:
        return False
    kind_name, project, key = parts
    try:
        kind = OwnerKind(kind_name)
    except ValueError:
        return False
    if kind is OwnerKind.TASK:
        return await stored.TaskRecords(records).task(project, key) is not None
    if kind is OwnerKind.FEATURE:
        return await stored.FeatureRecords(records).feature(project, key) is not None
    if kind is OwnerKind.QUESTION:
        return await stored.QuestionRecords(records).question(project, key) is not None
    from udl.plugins.apps.orch import actions as acted

    return await acted.ActionRecords(records).action(project, key) is not None


async def item_detail(
    service: UDLService,
    records: AppRecords,
    who: str,
    item: str,
    *,
    budget: int | None = None,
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
        notes: list[NoteLine] = []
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
                lines.append(f"- {one.author} ({one.note_kind}): {one.text[:2000]}")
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
    service: UDLService,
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
        text = result.model_dump_json(by_alias=True)
        if len(text) > MAX_TOOL_TEXT:
            text = text[:MAX_TOOL_TEXT] + "…"
        return text, False

    return specs, call_tool
