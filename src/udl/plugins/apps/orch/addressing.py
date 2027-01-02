"""
-----------------
- addressing.py -
-----------------

Who a question or a to-do is for, and who sees it (45.55).

Both are addressed the same way: to `humans` (whoever may answer, or write), one person
(`user:<handle>`), one agent (by its name), a workspace role (`role:<name>`) or a group
(`group:<name>`). Whoever it is for sees it, and so do whoever asked or made it and the
workspace's owner and admins; for everybody else it is not there. `Addressing` is the one place
that decides so, for every list, page, count and check.
"""

# System Imports
import difflib
from collections.abc import Iterable, Sequence
from datetime import datetime
from glob import escape
from typing import Final

# Local Imports
from udl.core.contracts import PermissionService
from udl.db.models import JsonObject, utcnow
from udl.db.records import RecordQuery
from udl.errors import DoesNotExist, NotAllowed
from udl.people import resources as patterns
from udl.people.grants import needs_permission_check, readable_for, statements_for
from udl.people.policy import WORKSPACE, Statement, evaluate
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import (
    CustomRole,
    Group,
    GroupMember,
    Membership,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import names
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch import resources as res

__all__ = [
    "AGENT",
    "GROUP",
    "HUMANS",
    "ROLE",
    "Addressing",
    "normalize",
    "rule_for",
    "sees_items_of",
]

HUMANS: Final = "humans"
"""Everybody who may answer (a question) or write (a to-do)."""
AGENT: Final = "agent:"
ROLE: Final = "role:"
GROUP: Final = "group:"

_ANSWERS: Final = "decide.answer"
_WRITES: Final = "orch.write"
_OVERSEES: Final = "orch.admin"
"""The permission of the workspace's owner and admins: they see what is for others too."""


def normalize(address: str | None) -> str:
    """`address` as it is stored: nobody in particular is `humans`, an agent is its bare name,
    and a person is `user:<handle>`. Raises NotAllowed for one that names nobody."""
    found = names.normalize((address or "").strip())
    if not found or found == HUMANS:
        return HUMANS
    for prefix in (names.PREFIX, AGENT, ROLE, GROUP):
        if found.startswith(prefix) and not found[len(prefix) :].strip():
            raise NotAllowed(
                f"{found!r} names nobody",
                hint=f"Write who it is for behind it: {prefix}<name>.",
            )
    return found.removeprefix(AGENT)


class Addressing:
    """Who the questions and to-dos of one workspace are for, as one caller sees them.

    `learn` reads what the addresses at hand need, once for them all, before anything is asked:
    the reads depend on the kinds of address, never on how many items, people or projects."""

    def __init__(
        self,
        service: PermissionService,
        caller: Principal | None,
        *,
        statements: Sequence[Statement],
        checked: bool,
        now: datetime,
    ) -> None:
        self._records = AppRecords(service.db)
        self._hub = service.hub_db
        self._people = AppRecords(service.hub_db if service.hub_db is not None else service.db)
        self._service = service
        self._workspace = service.workspace or "default"
        self._statements = statements
        self._checked = checked
        self._now = now
        self._who = _whose(caller)
        self._as_other = self._who is not caller
        self._names = _names_of(self._who)
        self._reports: frozenset[str] = frozenset()
        self._groups: frozenset[str] | None = None
        self._roles: list[tuple[str, str]] = []
        self._roles_read = False
        self._known: set[str] = set()
        self._here: set[str] = set()

    async def setup(self) -> None:
        """Read who the caller is: the person a chat or an automation acts for, and the agents
        a manager has under it."""
        who = self._who
        if who is None:
            return
        if self._checked and self._as_other:
            self._statements = await statements_for(
                who,
                self._service.workspace,
                hub=self._hub,
                db=self._service.db,
                registry=self._service.registry,
            )
        if who.is_agent:
            under = await self._records.list(stored.Agent, RecordQuery(where={"manager": who.name}))
            self._reports = frozenset(one.name for one in under)

    @property
    def _is_agent(self) -> bool:
        return self._who is not None and self._who.is_agent

    def allows(self, project: str, permission: str) -> bool:
        """Whether the caller holds `permission` on `project` (or the whole workspace)."""
        if not self._checked:
            return True
        on = res.project(escape(project))
        return any(
            evaluate(self._statements, permission, resource).allowed for resource in (WORKSPACE, on)
        )

    @property
    def oversees(self) -> bool:
        """Whether they look after the workspace: its owner and admins see what is for others."""
        if self._is_agent:
            return False
        return not self._checked or evaluate(self._statements, _OVERSEES, WORKSPACE).allowed

    async def learn(self, addresses: Iterable[str | None]) -> None:
        """Read what these addresses need: whether whoever they name is still here, and which
        groups and roles the caller has."""
        new = {_read(one) for one in addresses} - {HUMANS} - self._known
        if not new:
            return
        self._known |= new
        handles = {found for one in new if (found := names.handle(one)) is not None}
        groups = {one.removeprefix(GROUP) for one in new if one.startswith(GROUP)}
        roles = {one.removeprefix(ROLE) for one in new if one.startswith(ROLE)}
        agents = {
            one for one in new if not one.startswith((ROLE, GROUP)) and not names.is_person(one)
        }
        if handles:
            self._here |= {names.make(one) for one in await self._people_here(handles)}
        if agents:
            found = await self._records.list(
                stored.Agent, RecordQuery(among={"name": frozenset(agents)})
            )
            self._here |= {one.name for one in found}
        if groups:
            await self._read_groups()
            found_groups = await self._people.list(
                Group,
                RecordQuery(
                    where={"workspace": self._workspace}, among={"name": frozenset(groups)}
                ),
            )
            self._here |= {f"{GROUP}{one.name}" for one in found_groups}
        if roles:
            await self._read_roles()
            built_in = {one.value for one in Role}
            self._here |= {f"{ROLE}{one}" for one in roles & built_in}
            if roles - built_in:
                found_roles = await self._people.list(
                    CustomRole,
                    RecordQuery(
                        where={"workspace": self._workspace},
                        among={"name": frozenset(roles - built_in)},
                    ),
                )
                self._here |= {f"{ROLE}{one.name}" for one in found_roles}

    async def _people_here(self, handles: set[str]) -> set[str]:
        """Those of `handles` who can act in this workspace (everybody, without a hub)."""
        if self._hub is None:
            return handles
        found = {"owner"} & handles
        asked = handles - found
        if not asked:
            return found
        users = await self._people.list(User, RecordQuery(among={"handle": frozenset(asked)}))
        members = {
            one.user
            for one in await self._people.list(
                Membership,
                RecordQuery(where={"workspace": self._workspace}, among={"user": frozenset(asked)}),
            )
        }
        return found | {
            one.handle
            for one in users
            if one.status is UserStatus.ACTIVE and (one.handle in members or one.hub_admin)
        }

    @property
    def _subject(self) -> str | None:
        """The caller as a group's member or a role's holder is written."""
        who = self._who
        if who is None or who.kind is PrincipalKind.OWNER:
            return names.make("owner")
        if who.is_agent:
            return f"{AGENT}{who.name}"
        return names.make(_handle(who)) if who.is_user else None

    async def _read_groups(self) -> frozenset[str]:
        if self._groups is None:
            subject = self._subject
            found = (
                []
                if subject is None
                else await self._people.list(
                    GroupMember,
                    RecordQuery(where={"workspace": self._workspace, "member": subject}),
                )
            )
            self._groups = frozenset(one.group for one in found)
        return self._groups

    async def _read_roles(self) -> None:
        """The roles the caller has: their own in the workspace, and the custom ones given to
        them or to a group of theirs, each with what it is limited to."""
        if self._roles_read:
            return
        self._roles_read = True
        who, subject = self._who, self._subject
        if subject is None:
            return
        if who is None or who.kind is PrincipalKind.OWNER:
            self._roles.append((Role.OWNER.value, WORKSPACE))
        elif who.is_user:
            self._roles.extend(
                (one.role.value, WORKSPACE)
                for one in await self._people.list(
                    Membership,
                    RecordQuery(where={"user": _handle(who), "workspace": self._workspace}),
                )
            )
        subjects = {subject, *(f"{GROUP}{one}" for one in await self._read_groups())}
        self._roles.extend(
            (one.role, one.resource)
            for one in await self._people.list(
                RoleBinding,
                RecordQuery(
                    where={"workspace": self._workspace}, among={"subject": frozenset(subjects)}
                ),
            )
            if one.expires_at is None or one.expires_at > self._now
        )

    def returned(self, address: str | None) -> bool:
        """Whether whoever it was for is not here any more, so that it is everybody's again."""
        found = _read(address)
        return found != HUMANS and found not in self._here and found not in self._names

    def waits_on_an_agent(self, address: str | None) -> bool:
        """Whether only one agent can pick it up, so that it is no person's to see to."""
        found = _read(address)
        return (
            found != HUMANS
            and not names.is_person(found)
            and not found.startswith((ROLE, GROUP))
            and not self.returned(found)
        )

    def _is_theirs(self, address: str | None, project: str, permission: str) -> bool:
        found = _read(address)
        if found == HUMANS or self.returned(found):
            return not self._is_agent and self.allows(project, permission)
        if found.startswith(GROUP):
            return found.removeprefix(GROUP) in (self._groups or ())
        if found.startswith(ROLE):
            on = res.project(project)
            return any(
                role == found.removeprefix(ROLE) and patterns.matches(resource, on)
                for role, resource in self._roles
            )
        return found in self._names

    def _sees(self, mine: bool, by: str) -> bool:
        return mine or self.oversees or by in self._names or by in self._reports

    def question_is_theirs(self, one: stored.Question) -> bool:
        """Whether the question is asked of the caller."""
        return self._is_theirs(one.to, one.project, _ANSWERS)

    def sees_question(self, one: stored.Question) -> bool:
        """Whether the question is there for the caller at all."""
        return self._sees(self.question_is_theirs(one), names.normalize(one.asked_by))

    def action_is_theirs(self, project: str, assignee: str | None) -> bool:
        """Whether a to-do of `project` for `assignee` is the caller's."""
        return self._is_theirs(assignee, project, _WRITES)

    def sees_action(self, one: stored.HumanAction) -> bool:
        """Whether the to-do is there for the caller at all."""
        return self._sees(
            self.action_is_theirs(one.project, one.assignee), names.normalize(one.made_by)
        )

    async def require(self, address: str | None) -> str:
        """`address` as it is stored, when it names somebody who is here. Raises NotAllowed for a
        person who is not a member, and DoesNotExist for any other, with the nearest names."""
        found = normalize(address)
        await self.learn([found])
        if found == HUMANS or found in self._here:
            return found
        if names.is_person(found):
            raise NotAllowed(
                f"{found!r} is not an active member of this workspace",
                hint=f"Name an active member, or {names.make('owner')}.",
            )
        near = difflib.get_close_matches(found, await self._like(found), n=3)
        raise DoesNotExist(
            f"There is no {_kind_of(found)} called {found.partition(':')[2] or found!r} here",
            hint=(
                f"Did you mean {' or '.join(near)}?"
                if near
                else "Name a person (user:<handle>), an agent, a role (role:<name>), a group "
                "(group:<name>), or `humans`."
            ),
        )

    async def _like(self, address: str) -> list[str]:
        """The addresses of the same kind that do exist."""
        where = RecordQuery(where={"workspace": self._workspace})
        if address.startswith(GROUP):
            return [f"{GROUP}{one.name}" for one in await self._people.list(Group, where)]
        if address.startswith(ROLE):
            own = [one.name for one in await self._people.list(CustomRole, where)]
            return [f"{ROLE}{one}" for one in (*(role.value for role in Role), *own)]
        return [one.name for one in await self._records.list(stored.Agent, RecordQuery())]


async def rule_for(
    service: PermissionService, *, now: datetime, statements: Sequence[Statement] | None = None
) -> Addressing:
    """Who questions and to-dos are for, as the current caller sees them: `statements` are the
    caller's, when they are read already."""
    who = current_principal.get()
    checked = service.hub_db is not None and needs_permission_check(who)
    if statements is None:
        statements = (await readable_for(service, "orch.read")).statements
    found = Addressing(service, who, statements=statements, checked=checked, now=now)
    await found.setup()
    return found


async def sees_items_of(service: PermissionService, events: Sequence[JsonObject]) -> Sequence[bool]:
    """Which of `events`, each with the `project` and the key of a `question` or an `action`, are
    about one the caller sees. One that is gone is for who sees them all."""
    records = AppRecords(service.db)
    asked = {(str(one.get("project")), str(one["question"])) for one in events if "question" in one}
    to_do = {(str(one.get("project")), str(one["action"])) for one in events if "action" in one}

    def those(items: set[tuple[str, str]]) -> RecordQuery:
        return RecordQuery(
            among={
                "project": frozenset(project for project, _ in items),
                "key": frozenset(key for _, key in items),
            }
        )

    questions = await records.list(stored.Question, those(asked)) if asked else []
    actions = await records.list(stored.HumanAction, those(to_do)) if to_do else []
    rule = await rule_for(service, now=utcnow())
    await rule.learn([*(one.to for one in questions), *(one.assignee for one in actions)])
    seen = {("question", one.project, one.key) for one in questions if rule.sees_question(one)}
    seen |= {("action", one.project, one.key) for one in actions if rule.sees_action(one)}
    return [
        rule.oversees
        or any(
            (kind, str(one.get("project")), str(one.get(kind))) in seen
            for kind in ("question", "action")
        )
        for one in events
    ]


def _read(address: str | None) -> str:
    """A stored address, as `normalize` has it; one that names nobody is everybody's."""
    try:
        return normalize(address)
    except NotAllowed:
        return HUMANS


def _kind_of(address: str) -> str:
    if address.startswith(GROUP):
        return "group"
    return "role" if address.startswith(ROLE) else "agent"


def _whose(caller: Principal | None) -> Principal | None:
    """Whose questions and to-dos a caller reads: an agent's are its own; a chat, an automation
    and a mention's read-only key read as the person they act for."""
    who = caller
    while who is not None and who.on_behalf_of is not None:
        if who.is_agent and who.read_only_project is None:
            return who
        who = who.on_behalf_of
    return who


def _handle(who: Principal) -> str:
    return names.handle(who.name) or who.name


def _names_of(who: Principal | None) -> frozenset[str]:
    """What a question's `to` or a to-do's assignee says when it means `who`."""
    if who is None or who.kind is PrincipalKind.OWNER:
        return frozenset({names.make("owner")})
    if who.is_agent:
        return frozenset({who.name})
    return frozenset({names.make(_handle(who))}) if who.is_user else frozenset()
