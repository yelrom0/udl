"""
----------------
- generated.py -
----------------

What the shell generates its pages from: `GET /ui/generated.json`, everything a page needs —
each plugin's operations (with the view it opens in, what it does to the world, its route and its
request's and response's schemas), its settings form, how its accounts connect and the event
types it publishes — and udl's own operations, under the pseudo-plugin `udl`, so a page can be
generated for anything Phase 19 or 20 has not hand-built yet.

Interface-only: it is not an operation, so it is on neither the CLI nor MCP, and the parity
test's API routes (the OpenAPI schema's) do not list it.
"""

# System Imports
import logging
import threading
from collections.abc import Iterable, Mapping
from typing import Final, Literal, Protocol, cast

# Package Imports
from pydantic import BaseModel, ConfigDict, Field, JsonValue

# Local Imports
from udl.core.operations import (
    Operation,
    OperationHints,
    OperationRegistry,
    UISpec,
    resolved_view,
    route,
)
from udl.core.schemas import model_schema
from udl.db.changes import drawn_kinds_for
from udl.errors import PluginError
from udl.plugins.registry import INTEGRATIONS, PluginInfo, PluginRegistry
from udl.plugins.settings import is_file_only, is_secret, settings_model_of
from udl.plugins.ui.base import UIBundle, guidance_problems
from udl.plugins.ui.discovery import bundle_of

log = logging.getLogger(__name__)

UDL: Final = "udl"
"""The pseudo-plugin udl's own operations are listed under."""
_DRAWING: Final = threading.Lock()
"""Held while the JSON is put together, so that loads at the same moment draw a schema once."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)


class GeneratedOperation(_Frozen):
    """One operation, as the shell draws it: where it opens, what it does, and its forms."""

    name: str
    """Its name (the API's operationId, the MCP tool's)."""
    title: str
    """A few words."""
    summary: str
    """What it does, in a line."""
    description: str
    """Its docstring (for people, and for AI agents)."""
    hints: OperationHints
    """Whether it reads, destroys, is idempotent, reaches out or is an admin's."""
    ui: UISpec
    """How it is shown, with `view` resolved (auto's answer, not `auto`)."""
    method: str | None = None
    """Its route's method (None for udl's own: their routes are hand-written)."""
    path: str | None = None
    """Its route's path (None for udl's own)."""
    request_schema: JsonValue
    """Its request's JSON Schema, `$defs` inlined: the form is drawn from it."""
    response_schema: JsonValue
    """Its response's JSON Schema, `$defs` inlined: the table is drawn from it."""

    @classmethod
    def of(cls, op: Operation) -> GeneratedOperation:
        """`op`, with its route (where it has one of its own) and both schemas."""
        method, path = _route(op)
        return cls(
            name=op.name,
            title=op.title,
            summary=op.summary,
            description=op.description,
            hints=op.hints,
            ui=(op.ui or UISpec()).model_copy(update={"view": resolved_view(op)}),
            method=method,
            path=path,
            request_schema=model_schema(op.request),
            response_schema=model_schema(op.response),
        )


class GeneratedForm(_Frozen):
    """A plugin's settings, as a form: the schema, and which fields are not the user's to set."""

    json_schema: JsonValue
    """Its settings model's JSON Schema, `$defs` inlined."""
    read_only: list[str] = Field(default_factory=list[str])
    """The fields only the config file sets (they widen what udl reaches)."""
    secret: list[str] = Field(default_factory=list[str])
    """The fields that are secrets (the secret store keeps them)."""

    @classmethod
    def of(cls, model: type[BaseModel]) -> GeneratedForm:
        """The form for the settings `model`."""
        fields = model.model_fields
        return cls(
            json_schema=model_schema(model),
            read_only=[name for name, info in fields.items() if is_file_only(info)],
            secret=[name for name, info in fields.items() if is_secret(info)],
        )


class GeneratedAccounts(_Frozen):
    """How an integration's accounts connect, and what they may be connected for."""

    connect: list[str] = Field(default_factory=list[str])
    """How they connect, the usual first (oauth, tokens, none)."""
    access_levels: list[str] = Field(default_factory=list[str])
    """What an account may be connected for (read, send...), the default first."""
    options_schema: JsonValue
    """The account options' JSON Schema, `$defs` inlined."""
    tokens_schema: JsonValue = Field(default_factory=dict)
    """The tokens an account is connected with, as a JSON Schema (empty: it takes none, and the
    page takes their names and values as text). Its fields' hints are how the form shows them
    (29.9): before, only the integration's own docs said which tokens there were."""


class GeneratedPlugin(_Frozen):
    """One plugin's page: its operations, and what else it has to show."""

    name: str
    """Its name (or `udl` for udl's own operations)."""
    kind: str | None = None
    """Its kind (its entry point group), None for `udl`."""
    title: str
    """What it is called."""
    summary: str = ""
    """What it is, in a line."""
    has_ui_plugin: bool = False
    """Whether it brings a UI plugin of its own (which the shell loads instead)."""
    operations: list[GeneratedOperation] = Field(default_factory=list[GeneratedOperation])
    """Its operations, in the order they are offered."""
    settings: GeneratedForm | None = None
    """Its settings form, when it has settings."""
    accounts: GeneratedAccounts | None = None
    """How its accounts connect (integrations only)."""
    event_types: list[str] = Field(default_factory=list[str])
    """The event types it publishes."""
    problems: list[str] = Field(default_factory=list[str])
    """What its UI plugin's guidance names that it has not (24.7): said, never fatal."""
    area: str | None = None
    """The permission area whose rule lets a person see this page (`None`: everybody may open
    it). A plugin's own is its name; the hub's pages name the area they belong to."""
    needs: Literal["read", "admin"] = "read"
    """Whether a person needs the area's `<area>.read` permission (the default) or its
    `<area>.admin` permission to see this page."""
    section: Literal["main", "settings"] = "main"
    """Where the page sits in the drawer: the main menu (the default) or the Settings list
    (45.7). The four hub pages are settings pages."""
    kinds: list[str] = Field(default_factory=list[str])
    """The record kinds a generated page for this plugin follows live (45.30)."""


class GeneratedUI(_Frozen):
    """Everything the shell generates pages from: udl's own operations, then each plugin's."""

    plugins: list[GeneratedPlugin] = Field(default_factory=list[GeneratedPlugin])
    """`udl` first, then by name."""


def generated(
    ops: OperationRegistry,
    plugins: PluginRegistry,
    hub_ops: Mapping[str, Operation] | None = None,
) -> GeneratedUI:
    """The generated UI's JSON: udl's own operations under `udl`, then each plugin's, with its
    settings form, its accounts and its event types; on a hub, the four hub pages.

    The first one after a start draws every schema, which takes about a second: call it in a
    thread, not on the event loop. The others wait for it, and then find the schemas drawn."""
    with _DRAWING:
        found = [_of_udl(ops, plugins)]
        for info, cls in plugins.entries():
            found.append(_of_plugin(info, cls, ops, plugins))
        if hub_ops is not None:
            found.extend(_hub_pages(hub_ops))
    return GeneratedUI(plugins=found)


def _of_udl(ops: OperationRegistry, plugins: PluginRegistry) -> GeneratedPlugin:
    """udl's own operations, under the pseudo-plugin `udl`."""
    return GeneratedPlugin(
        name=UDL,
        title="udl",
        summary="udl's own operations: the ones no plugin adds.",
        operations=[GeneratedOperation.of(op) for op in ops.in_namespace(None)],
        kinds=drawn_kinds_for("udl", plugins),
    )


_HUB_PAGES: Final[
    tuple[
        tuple[
            str,
            str,
            str,
            str | None,
            Literal["read", "admin"],
            tuple[tuple[str, tuple[str, ...]], ...],
        ],
        ...,
    ]
] = (
    (
        "hub-members",
        "Members",
        "The people in this hub and their workspaces.",
        "people",
        "read",
        (("Members", ("list_users", "set_membership", "remove_member", "reset_sign_in")),),
    ),
    (
        "hub-invitations",
        "Invitations",
        "Invite people to a workspace and see or revoke invitations.",
        "people",
        "admin",
        (("Invitations", ("invite_user", "list_invites", "revoke_invite")),),
    ),
    (
        "hub-tokens",
        "Tokens",
        "Your personal tokens, sessions and OAuth grants.",
        None,
        "read",
        (
            (
                "Tokens",
                ("list_tokens", "create_token", "revoke_token"),
            ),
            (
                "Sessions",
                ("list_my_sessions", "revoke_session"),
            ),
            (
                "OAuth grants",
                ("list_oauth_grants", "revoke_oauth_grant"),
            ),
        ),
    ),
    (
        "hub-admin",
        "Hub",
        "Administer the hub's people, workspaces and OAuth programs.",
        "hub",
        "admin",
        (
            (
                "People",
                ("get_user", "disable_user", "enable_user", "set_hub_admin"),
            ),
            ("Workspaces", ("list_workspaces", "rename_workspace")),
            ("Sign-in locks", ("list_sign_in_locks", "reset_sign_in_lock")),
            (
                "OAuth programs",
                ("list_oauth_clients", "set_oauth_client", "delete_oauth_client"),
            ),
        ),
    ),
)
"""The four pages a hub adds to the shell (32.10): their name, title, summary, area, needs and
their operation groups with the operations in order."""


_HUB_KINDS: Final[dict[str, list[str]]] = {
    "hub-members": [
        "membership",
        "invite",
        "user",
        "person_session",
        "group",
        "group_member",
        "custom_role",
        "role_binding",
        "access_rule",
        "workspace",
        "person_preference",
    ],
    "hub-invitations": ["invite", "membership", "user", "workspace"],
    "hub-tokens": ["access_token", "person_session", "oauth_grant", "user"],
    "hub-admin": [
        "user",
        "oauth_client",
        "person_session",
        "person_preference",
        "membership",
        "access_token",
        "workspace",
    ],
}


def page_for_operation(name: str) -> str | None:
    """The generated hub page that holds operation `name`, or None."""
    for page, _title, _summary, _area, _needs, groups in _HUB_PAGES:
        for _group, names in groups:
            if name in names:
                return page
    return None


def _hub_pages(hub_ops: Mapping[str, Operation]) -> list[GeneratedPlugin]:
    """The four hub pages: members, invitations, tokens and hub administration."""
    pages: list[GeneratedPlugin] = []
    for name, title, summary, area, needs, groups in _HUB_PAGES:
        operations: list[GeneratedOperation] = []
        for group, names in groups:
            for order, op_name in enumerate(names):
                made = GeneratedOperation.of(hub_ops[op_name])
                ui = made.ui.model_copy(update={"group": group, "order": order})
                operations.append(made.model_copy(update={"ui": ui}))
        pages.append(
            GeneratedPlugin(
                name=name,
                title=title,
                summary=summary,
                operations=operations,
                area=area,
                needs=needs,
                section="settings",
                kinds=_HUB_KINDS.get(name, []),
            )
        )
    return pages


def _of_plugin(
    info: PluginInfo, cls: type[object], ops: OperationRegistry, plugins: PluginRegistry
) -> GeneratedPlugin:
    """`info`'s plugin, with what it adds and what it has to show."""
    model = settings_model_of(cls)
    integration = info.kind == INTEGRATIONS.group
    found = ops.in_namespace(info.name)
    return GeneratedPlugin(
        name=info.name,
        kind=info.kind,
        title=str(getattr(cls, "title", info.name)),
        summary=str(getattr(cls, "summary", "")),
        has_ui_plugin=_ui_bundle(cls) is not None,
        operations=[GeneratedOperation.of(op) for op in found],
        settings=None if model is None else GeneratedForm.of(model),
        accounts=_accounts_of(cls) if integration else None,
        event_types=_event_types(cls),
        problems=_guidance_problems(cls, [op.name for op in found]),
        area=info.name,
        kinds=drawn_kinds_for(info.name, plugins),
    )


def _ui_bundle(cls: type[object]) -> UIBundle | None:
    """The UI bundle `cls` brings, read the way discovery reads it (its `ui`, or the folder
    `ui_folder` names once `make web` has built it). A bundle that is there but broken is a
    problem `GET /ui/plugins.json` says: here it is no UI plugin, not a failed request."""
    try:
        return bundle_of(cls)
    except PluginError:
        return None


def _guidance_problems(cls: type[object], operations: list[str]) -> list[str]:
    """What the UI plugin `cls` brings says about operations it does not have (24.7)."""
    bundle = _ui_bundle(cls)
    manifest = None if bundle is None else bundle.manifest
    if manifest is None:
        return []
    return guidance_problems(manifest, operations)


def _accounts_of(cls: type[object]) -> GeneratedAccounts:
    """How an integration's accounts connect, and the tokens they take."""
    account_model = getattr(cls, "account_model", None)
    token_model = getattr(cls, "token_model", None)
    return GeneratedAccounts(
        connect=[str(method.value) for method in getattr(cls, "connect", ())],
        access_levels=[str(level) for level in getattr(cls, "access_levels", ())],
        options_schema=_schema_of(account_model),
        tokens_schema=_schema_of(token_model),
    )


def _schema_of(model: object) -> JsonValue:
    """`model`'s JSON Schema, `$defs` inlined (an empty schema when there is no such model)."""
    if isinstance(model, type) and issubclass(model, BaseModel):
        return model_schema(model)
    return {}


class _Named(Protocol):
    """Something with a name (an event type's)."""

    @property
    def name(self) -> str: ...


def _event_types(cls: type[object]) -> list[str]:
    """The names of the event types a plugin publishes (none for most)."""
    publish = getattr(cls, "event_types", None)
    if not callable(publish):
        return []
    return [kind.name for kind in cast(Iterable[_Named], publish())]


def _route(op: Operation) -> tuple[str | None, str | None]:
    """An operation's route: its method and path. A plugin's is `route(op)`'s; udl's own is
    hand-written in udl.interfaces.api.routes, so it has none here (the shell calls udl's own
    operations by name, through the typed client)."""
    if op.namespace is None:
        return None, None
    spec = route(op)
    return spec.method, spec.path
