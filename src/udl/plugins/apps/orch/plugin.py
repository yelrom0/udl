"""
----------------
- plugin.py -
----------------

Orch: udl's orchestrator (Phase 26), an app plugin (udl.apps) whose data is the work udl
tracks — projects and their repos, features and their tasks, links and notes.

Its records are in orch.records (a Project, a Repo, a Feature, a Task, a Note); its shapes are in
orch.models. Its queue operations are here (27.3), its issue_token (27.2) and the rest of its
operations come in 26.6: importing this module registers them, as importing any other app's
module does.
"""

# System Imports
import asyncio
import contextlib
import hashlib
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fnmatch import fnmatch
from glob import escape as escape_glob
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol
from urllib.parse import quote, urlsplit, urlunsplit
from uuid import UUID, uuid4
from weakref import WeakKeyDictionary

# Package Imports
from pydantic import BaseModel, SecretStr, ValidationError

# Local Imports
from udl.audit.redact import mask_secrets
from udl.automations.events import EventType
from udl.clock import Clock
from udl.core.contracts import PermissionService
from udl.core.models import Deleted
from udl.core.operations import Caller as Interface
from udl.core.operations import (
    CLISpec,
    MissingResource,
    Operation,
    OperationHints,
    Touches,
    UISpec,
    current_caller,
    project_resource,
)
from udl.db.changes import ChangeKind
from udl.db.manager import DBManager
from udl.db.models import JsonObject, utcnow
from udl.db.records import Name, Record, RecordQuery
from udl.errors import (
    ConfigError,
    DoesNotExist,
    MissingSecretError,
    NotAllowed,
    PluginError,
    PluginFailed,
    SecretStoreError,
    ToolUnavailable,
    UDLError,
)
from udl.hosts import LOCAL, Host
from udl.people import principals
from udl.people.grants import ResourceFilter, readable_for
from udl.people.permissions import project_statements
from udl.people.policy import ANYWHERE, WORKSPACE, Statement, evaluate
from udl.plugins.ai.base import AIProviderConnection, ProviderHealth
from udl.plugins.apps.base import (
    AppContext,
    AppEvent,
    AppEvents,
    AppPlugin,
    AppRecords,
)
from udl.plugins.apps.orch import actions as acted
from udl.plugins.apps.orch import agents as agents_shape
from udl.plugins.apps.orch import (
    appgit,
    guard_plan,
    mentions,
    name_rewrite,
    names,
    reading,
    transitions,
)
from udl.plugins.apps.orch import gate_jobs as gates_jobs
from udl.plugins.apps.orch import health as healths
from udl.plugins.apps.orch import managers as bosses
from udl.plugins.apps.orch import merge as merged
from udl.plugins.apps.orch import model_activity as models_seen
from udl.plugins.apps.orch import questions as asked
from udl.plugins.apps.orch import queue as queues
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch import resources as res
from udl.plugins.apps.orch import suggest as suggested
from udl.plugins.apps.orch import workspace as space
from udl.plugins.apps.orch.addressing import HUMANS, Addressing, rule_for
from udl.plugins.apps.orch.agents import (
    Agent,
    AgentInfo,
    AgentRole,
    Agents,
    AgentStatus,
    ClearOutageRequest,
    DeleteAgentRequest,
    GetAgentRequest,
    GetSessionRequest,
    ListAgentsRequest,
    ManagerPowers,
    OpenTask,
    PauseAgentRequest,
    ResumeAgentRequest,
    SendRequest,
    Sent,
    SessionEventShape,
    SessionInfo,
    SessionState,
    SetAgentRequest,
    StopSessionRequest,
)
from udl.plugins.apps.orch.agents import (
    AgentSession as AgentSessionShape,
)
from udl.plugins.apps.orch.chat import (
    AskPermissionRequest,
    ChatAbout,
    ChatInfo,
    ChatList,
    Chats,
    DeleteChatRequest,
    GetChatRequest,
    ListChatsRequest,
    PermissionAnswer,
    PermissionRequest,
    SendChatRequest,
    SetChatAboutRequest,
    StartChatRequest,
    StopChatRequest,
)
from udl.plugins.apps.orch.chat_models import ChatModelList, ChatModels, ListChatModelsRequest
from udl.plugins.apps.orch.checkout import CHECKOUT_BEHIND
from udl.plugins.apps.orch.checkout import follow as follow_checkouts
from udl.plugins.apps.orch.dispatcher import Dispatcher, Outcome, Turns
from udl.plugins.apps.orch.events import (
    ACTION_DROPPED,
    ACTION_FINISHED,
    ACTION_NEEDED,
    ACTION_REOPENED,
    AGENT_CHANGED,
    AGENT_IDLE,
    GATE_ENDED,
    GATE_STARTED,
    HOST_HEALTHY,
    HOST_UNHEALTHY,
    MENTION_CHANGED,
    MODEL_SWITCHED,
    NOTE_ADDED,
    QUESTION_ANSWERED,
    QUESTION_ASKED,
    QUESTION_CLOSED,
    QUESTION_REOPENED,
    REPORT_WRITTEN,
    TASK_BLOCKED,
    TASK_CHANGED,
    AgentChanged,
    NoteAdded,
    ReportWritten,
)
from udl.plugins.apps.orch.fallback import is_free
from udl.plugins.apps.orch.guard_defaults import guards_for
from udl.plugins.apps.orch.guard_runs import GuardState, StepNotRun
from udl.plugins.apps.orch.importer import (
    PLAN_KEY,
    ParsedPlan,
    ParsedTask,
    merge,
    read_plan_file,
)
from udl.plugins.apps.orch.links import (
    LINK_CHANGED,
    LinkChanged,
    LinkRecords,
    canonical,
    event_url,
    pull_ref,
    pull_state_of,
)
from udl.plugins.apps.orch.managers import in_subtree, managers_of
from udl.plugins.apps.orch.merge import TASK_MERGED, TaskMerged, after_close, after_merge, order
from udl.plugins.apps.orch.models import (
    BLOCKED,
    CANCELLED,
    DONE,
    IN_PROGRESS,
    MERGED,
    MOVED,
    OPEN,
    PROJECT_CHANGED,
    QUEUED,
    READY,
    SPEC_MAX,
    UNNAMED_CHAT,
    Action,
    Actions,
    ActionState,
    ActionWhen,
    AddLinkRequest,
    AddNoteRequest,
    AgentLine,
    AgentReportInfo,
    AnswerRequest,
    AnswersSeen,
    AQuestion,
    AskRequest,
    AssignTaskRequest,
    BlockRequest,
    ChatPermissionState,
    CheckGuardImageRequest,
    CloseQuestionRequest,
    CloseThreadRequest,
    DayProgress,
    DeleteProjectRequest,
    DeleteRepoRequest,
    DeleteReportRequest,
    DropActionRequest,
    EscalateRequest,
    Estimate,
    EstimateRequest,
    Feature,
    FeatureInfo,
    Features,
    FindLinksRequest,
    FinishActionRequest,
    Found,
    FoundTasks,
    FoundTests,
    FoundTestsRequest,
    FoundTestSummary,
    GateInfo,
    GatePurpose,
    Gates,
    GatesRequest,
    GateState,
    GetFeatureRequest,
    GetGateRequest,
    GetProjectRequest,
    GetQuestionRequest,
    GetTaskRequest,
    Guard,
    GuardImageCheck,
    GuardLast,
    Guards,
    HostHealth,
    HostHealthList,
    HostHealthRequest,
    HostLine,
    ImportPlanRequest,
    ImportReport,
    Inbox,
    InboxRequest,
    LastPush,
    Link,
    Links,
    ListActionsRequest,
    ListFeaturesRequest,
    ListGuardsRequest,
    ListMentionableRequest,
    ListProjectsRequest,
    ListQuestionsRequest,
    ListTasksRequest,
    MarkAnswersSeenRequest,
    Mention,
    Mentionable,
    MentionableList,
    MentionAnswer,
    MentionRunInfo,
    MentionState,
    Merged,
    MergeList,
    MergeListRequest,
    MergePolicy,
    MergeRequest,
    MergeRow,
    MergerState,
    Message,
    ModelActivity,
    ModelActivityRequest,
    ModelActivityRow,
    ModelInUse,
    ModelOutageShape,
    ModelsInUse,
    ModelsInUseRequest,
    MoveTaskRequest,
    MyTaskNote,
    MyTaskRequest,
    MyTaskResponse,
    NoteInfo,
    NoteKind,
    OwnerKind,
    Principal,
    Progress,
    ProgressDayRequest,
    ProgressRequest,
    Project,
    ProjectChanged,
    ProjectInfo,
    Projects,
    Promoted,
    PromoteRequest,
    PromotionList,
    PromotionRequest,
    PrStatusRequest,
    PullReader,
    PullThread,
    PushGuard,
    PushRequest,
    PushResult,
    Question,
    Questions,
    QuestionState,
    QueueEntry,
    QueueRequest,
    Readiness,
    ReadinessRequest,
    ReadyRequest,
    Reference,
    ReferenceKind,
    References,
    ReferencesRequest,
    RemoveGuardRequest,
    RemoveLinkRequest,
    ReorderQueueRequest,
    ReplyRequest,
    Repo,
    ReportRequest,
    Reports,
    ReportsRequest,
    RetryMentionRequest,
    Reviewed,
    ReviewRequest,
    RunChecksRequest,
    RunTestRequest,
    SearchRequest,
    SetActionRequest,
    SetAutoMergeRequest,
    SetFeatureRequest,
    SetGuardRequest,
    SetProjectRequest,
    SetRepoRequest,
    SetTaskRequest,
    Size,
    SplitTaskRequest,
    StopGateRequest,
    StopMentionRequest,
    StopTestRequest,
    Suggestions,
    SuggestRequest,
    Task,
    TaskInfo,
    TaskQueue,
    Tasks,
    Totals,
    UnassignTaskRequest,
    UndoActionRequest,
    UndoAnswerRequest,
    Waiting,
    WaitingLine,
    WaitingRequest,
    agent_line,
    as_shape,
    default_repo_guards,
)
from udl.plugins.apps.orch.readiness import TASK_READY, Pull, TaskReady, Thread
from udl.plugins.apps.orch.readiness import readiness as assess
from udl.plugins.apps.orch.records import (
    UsageAlert,
    UsageAlertRecords,
    scan_links,
)
from udl.plugins.apps.orch.references import (
    BranchAnswer,
    CommitAnswer,
    GitHubAddress,
    IssueAnswer,
    PathsAnswer,
    PullAnswer,
    canonical_udl,
    github_address,
    parse_branch,
    parse_commit,
    parse_file,
    parse_key,
    parse_number,
    plain_summary,
)
from udl.plugins.apps.orch.reporting import Reporting
from udl.plugins.apps.orch.sessions import (
    AGENT_LIMITED,
    CHAT_ANSWERED,
    CHAT_ENDED,
    CHAT_EVENT,
    CHAT_FAILED,
    CHAT_PERMISSION,
    CHAT_STARTED,
    SESSION_ENDED,
    SESSION_EVENT,
    SESSION_FAILED,
    SESSION_STARTED,
    USAGE_LOW,
    USAGE_OUT,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.apps.orch.task_repos import put_right_task_repos, task_repo
from udl.plugins.apps.orch.tokens import (
    IssueTokenRequest,
    IssueTokenResponse,
    secret_ref,
)
from udl.plugins.apps.orch.tokens import (
    issue_token as issue,
)
from udl.plugins.apps.orch.usage import (
    LOW_RATIO,
    AgentUsage,
    UsageList,
    UsageRequest,
    provider_of,
    usage_of_all,
)
from udl.plugins.registry import AI
from udl.plugins.runners.manage import (
    Harnesses,
    InstallRunnerRequest,
    ListRunnersRequest,
    LoginAttempt,
    LoginReplyRequest,
    LoginStatus,
    LoginStatusRequest,
    LogoutRunnerRequest,
    RunnerInstalled,
    RunnerSetup,
    RunnerSignedOut,
    RunnerStatusList,
    SetupRunnerRequest,
    StartLoginRequest,
)
from udl.plugins.secrets.base import SecretField, SecretStore, load_secrets

if TYPE_CHECKING:
    from udl.core.service import UDLService
    from udl.people.principals import Principal as Caller

__all__ = ["EventEmission", "Orch", "OrchContext", "Stopping", "Subscription"]

log = logging.getLogger(__name__)
_DROP_TASKS: set[asyncio.Task[None]] = set()


def _drop_done(task: asyncio.Task[None]) -> None:
    _DROP_TASKS.discard(task)


_PROJECTS: Final = ("orch", "projects")
"""The CLI group the projects' commands are under (`udl orch projects`)."""
_REPOS: Final = ("orch", "repos")
"""The CLI group the repos' commands are under (`udl orch repos`)."""
_GUARDS: Final = ("orch", "guards")
"""The CLI group the guards' commands are under (`udl orch guards`)."""
_FEATURES: Final = ("orch", "features")
"""The CLI group the features' commands are under (`udl orch features`)."""
_TASKS: Final = ("orch", "tasks")
"""The CLI group the tasks' commands are under (`udl orch tasks`)."""
_LINKS: Final = ("orch", "links")
"""The CLI group the links' commands are under (`udl orch links`)."""
_HOSTS: Final = ("orch", "hosts")
"""The hosts' own command (`udl orch hosts`): how each one is, and what is wrong with it
(27.13)."""

_INBOX: Final = ("orch", "inbox")
"""The inbox's own command (`udl orch inbox`): the one thing a person reads first (28.4)."""


_UDL: Final = Principal(kind="system", role="ready")
"""(Who udl is when it moves a task itself: the system, in the role `ready` — not a person, who may
move a task anywhere, so an `open` or `blocked` task would be marked ready with its reason
cleared. The table allows `ready` from `in_progress` only.)"""


def _behind(who: principals.Principal | None) -> principals.Principal | None:
    """The person behind a system caller (an automation), or `who` itself."""
    while (
        who is not None
        and who.kind is principals.PrincipalKind.SYSTEM
        and who.on_behalf_of is not None
    ):
        who = who.on_behalf_of
    return who


def _by(who: principals.Principal | None) -> Principal:
    """Who a move or a note is by: the person at the keyboard when no interface set a caller
    (the CLI, a test), the agent when one is calling, and a person for the server's owner.

    A person may move a task anywhere (the table is for the agents, orch.transitions); an agent
    is held to its own tasks and to the roles its state allows. A reviewer is the one agent the
    table lets review anyone's work, so its role is kept (`transitions` knows it by name)."""
    person = _behind(who)
    if person is not None and person.is_agent:
        if person.role == "reviewer":
            return _REVIEWER
        return Principal(kind="agent", name=person.name)
    return Principal(kind="human", name=names.make(_name_of(who)))


def _by_name(who: principals.Principal | None) -> str:
    """Who a merge is by: an agent keeps its own name, and a person goes through `_by` (the
    owner is `user:owner`), as udl itself is `udl`."""
    if who is None:
        return "udl"
    person = _behind(who)
    if person is not None and person.is_agent:
        return person.name
    return _by(who).name


def _may_merge(
    project: stored.Project, task: stored.Task, who: principals.Principal | None
) -> bool:
    """Whether the merge of `task`'s pull by `who` would be an auto merge (28.7: by the project's
    merger). Raises NotAllowed when it isn't theirs to merge at all: a person's it is, and an
    agent's where the project says so, or as its merger."""
    if who is None or not who.is_agent:
        return False
    if project.auto_merge and project.merger is not None and who.name == project.merger:
        return True
    if not project.auto_merge and project.merge == MergePolicy.AGENT and task.assignee == who.name:
        return False
    raise NotAllowed(
        f"{task.key!r} is not {who.name}'s to merge",
        hint=(
            "A person merges a ready pull, unless the project's merge is `agent` and the "
            "caller is the task's own assignee, or it is the project's merger and auto "
            "merge is on."
        ),
    )


def _listed(keys: Sequence[str]) -> str:
    """The keys as a person reads a list: one, `a and b`, or `a, b and c`."""
    if len(keys) == 1:
        return keys[0]
    return f"{', '.join(keys[:-1])} and {keys[-1]}"


_MERGED: Final = "github.pr.merged"
"""The event the GitHub watcher publishes for a pull that merged (25.5)."""

_CLOSED: Final = "github.pr.closed"
"""The event it publishes for one closed without merging."""


def _merged_by(text: str) -> str | None:
    """Who a done row was merged by, read from the note `after_merge` writes (`merge.py`), or None
    when the note is not one. A name may hold a dot, so the note's own tail is what comes off,
    not the first full stop: "Merged by a.b." is `a.b`. The tail is `, and done: …`, so a comma
    ends the name (a person's name does not hold one)."""
    if not text.startswith("Merged by "):
        return None
    rest = text[len("Merged by ") :]
    auto = " (auto merge)" in rest
    who = rest.replace(" (auto merge)", "").split(",")[0].rstrip(".")
    return f"{who} (auto merge)" if auto else who


_UNSTARTED: Final = ("open", "blocked")
"""The states a task is split in: its spec is not yet being written (nor written)."""

_REVIEWER: Final = Principal(kind="agent", name="reviewer", role="review")
"""The reviewer: what a promotion's `done` is (only a reviewer or a person reviews)."""


class Subscription(Protocol):
    """What orch's service reads of a subscription: the next event, as it is stored."""

    def __anext__(self) -> Awaitable[AppEvent]:
        """The next event (StopAsyncIteration when the subscription has ended)."""
        ...


class PullHappened(Protocol):
    """What orch's service calls when a pull it follows merged or closed (28.3): what a merge
    sets off is more than a link's refresh, so it is done with the whole service."""

    def __call__(self, event: AppEvent, url: str) -> Awaitable[None]:
        """`event` (a `github.pr.merged` or `github.pr.closed`) about the pull at `url`."""
        ...


class EventEmission(Protocol):
    """What orch's service needs of an app's events: publish one of its own."""

    async def emit(
        self,
        event_type: str,
        data: BaseModel | JsonObject,
        *,
        dedupe_key: str,
        occurred_at: datetime | None = None,
    ) -> bool:
        """Publish `event_type` with `data`."""
        ...


class Stopping(Protocol):
    """What stops orch's service: udl's `asyncio.Event` (and a test's flag, which is read the
    same way)."""

    def is_set(self) -> bool:
        """Whether it has been set."""
        ...

    async def wait(self) -> object:
        """Wait until it is set (what it gives is its own business)."""
        ...


class OrchContext(Protocol):
    """What orch's service reads of its AppContext: its records, its events, the service to call
    `github_get_pull` on, and what stops it.

    It is a Protocol so the service can be run in a test with a fake of each, without a whole
    AppContext (which needs a service, a secret store, a clock and settings)."""

    records: AppRecords
    events: AppEvents
    stop: Stopping

    @property
    def service(self) -> PullReader:
        """The service to call `github_get_pull` on."""
        ...


_LIST_MAX_AGE: Final = 60
"""How old a pull may be in a list, in seconds (45.56): what the watcher or udl itself changed is
read again at once, and what a merge is decided on is always asked of GitHub."""

_KEYS_AT_ONCE: Final = 1_000
"""How many tasks are asked for by name in one query; more than that, and all are read."""

_REF_CACHE_SECONDS: Final = 300.0
"""How long a GitHub answer for a reference is kept (45.22)."""

_REF_CACHE_MAX: Final = 256
"""How many GitHub answers for references are kept at most."""

_REF_GITHUB_TIMEOUT: Final = 1.5
"""How long one GitHub answer may take while resolving references."""

_REF_GITHUB_DEADLINE: Final = 2.5
"""How long all GitHub answers of one references call may take together."""

_REF_GITHUB_BUDGET: Final = 16
"""How many GitHub requests one references call may spend (a pull costs 8, others 1)."""

_LINK_REFERENCE_KINDS: Final[dict[str, ReferenceKind]] = {
    "pull": "pull",
    "issue": "issue",
    "commit": "commit",
    "branch": "branch",
    "file": "file",
}
"""The stored link kinds a reference can point at."""


def _link_key(kind: ReferenceKind, url: str) -> str:
    """The key a stored GitHub link names: a number, a sha, a branch or a path."""
    if kind in ("pull", "issue", "commit"):
        return url.rsplit("/", 1)[-1]
    if kind == "branch":
        return url.split("/tree/", 1)[-1]
    if kind == "file":
        return url.split("/blob/", 1)[-1]
    return url


@dataclass
class _ProjectReferences:
    """Everything of one project that references may resolve against, read once."""

    features: dict[str, stored.Feature]
    tasks: dict[str, stored.Task]
    questions: dict[str, stored.Question]
    actions: dict[str, stored.HumanAction]
    links: list[stored.Link]
    rule: Addressing
    """Which of the questions and to-dos are there for the caller (45.55)."""


@dataclass
class _WantedReferences:
    """What the texts of one project name, read in one query each."""

    tasks: set[str] = field(default_factory=set[str])
    features: set[str] = field(default_factory=set[str])
    questions: set[str] = field(default_factory=set[str])
    actions: set[str] = field(default_factory=set[str])
    links: set[str] = field(default_factory=set[str])


@dataclass
class _ReferenceState:
    """What one references call keeps while it resolves the refs it was asked for."""

    project: str
    repo: stored.Repo | None
    read: ResourceFilter
    service: UDLService | None
    workspace: str
    wanted: dict[str, _WantedReferences]
    projects: dict[str, _ProjectReferences]
    links: dict[str, list[stored.Link]]
    resources: dict[tuple[str, str], str]
    accounts: dict[tuple[str, str], str | None]
    github_budget: int
    github_deadline: float
    agents_all: dict[str, stored.Agent] | None
    agent_refs: dict[str, Reference]
    deferred: set[str] = field(default_factory=set[str])


class _Key(BaseModel):
    """A connection's options as udl reads its key (the rest of them is the provider's)."""

    api_key: SecretField | None = None
    """The key, or where udl's secret store has it."""


_URL = re.compile(r"https?://[^\s\"'<>]+")


def _secret_values(options: object) -> list[str]:
    """Every secret value an options model holds, for masking in an error text (27.17)."""
    values: list[str] = []
    if isinstance(options, SecretStr):
        value = options.get_secret_value()
        if value:
            values.append(value)
    elif isinstance(options, BaseModel):
        for name in type(options).model_fields:
            values.extend(_secret_values(getattr(options, name, None)))
    return values


def _redact_url(url: str) -> str:
    """`url` with its userinfo, query values and fragment masked (27.17)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    netloc = parts.netloc
    if "@" in netloc:
        netloc = f"<secret>@{netloc.rsplit('@', 1)[1]}"
    query = "&".join(
        f"{pair.split('=', 1)[0]}=<secret>" if "=" in pair else "<secret>"
        for pair in parts.query.split("&")
        if pair
    )
    fragment = "<secret>" if parts.fragment else ""
    return urlunsplit((parts.scheme, netloc, parts.path, query, fragment))


def _redact_provider_text(text: str, secrets: Sequence[str] = ()) -> str:
    """A provider's error text with its secrets, known token shapes and URL tokens masked
    (27.17)."""
    return _URL.sub(
        lambda match: _redact_url(match.group(0)),
        mask_secrets(text, secrets),
    )


_AGENTS: tuple[str, ...] = ("orch", "agents")
"""The CLI words the agents' operations live under: `udl orch agents [list|show|set|…]`."""

_QUEUE: tuple[str, ...] = ("orch", "queue")
"""The CLI words the queue's operations live under: `udl orch queue [add|set|rm|show|mine]`."""

_CHATS: tuple[str, ...] = ("orch", "chats")
"""The CLI words a person's chats live under: `udl orch chats [start|send|show|stop|rm|allow]`."""

_RUNNERS: tuple[str, ...] = ("orch", "runners")
"""The CLI words a harness's operations live under: `udl orch runners [install]`."""

_AGENT_WORK_OPS: frozenset[str] = frozenset(
    {
        "my_task",
        "get_task",
        "get_feature",
        "list_tasks",
        "add_note",
        "add_link",
        "ask",
        "block",
        "reply",
        "list_questions",
        "list_actions",
        "get_question",
        "push",
        "run_checks",
        "run_test",
        "pr_status",
        "gates",
        "get_gate",
        "stop_gate",
        "list_tests",
        "stop_test",
        "ready",
        "merge",
        "close_thread",
        "reports",
    }
)
_AGENT_SUPERVISE_OPS: frozenset[str] = _AGENT_WORK_OPS | frozenset(
    {"escalate", "close_question", "report", "delete_report"}
)
_AGENT_POWER_OPS: dict[str, frozenset[str]] = {
    "orch.assigns": frozenset({"assign", "reorder_queue", "suggest"}),
    "orch.answers": frozenset({"answer", "undo_answer"}),
    "orch.review": frozenset({"review_task"}),
    "orch.plan": frozenset({"set_task", "split_task"}),
    "orch.agents": frozenset({"set_agent", "pause_agent", "resume_agent", "delete_agent"}),
}


def _narrow_for(op: Operation) -> str | None:
    """The agent role permission an operation also allows (57.4), matching the old role table."""
    if op.name in _AGENT_WORK_OPS:
        return "orch.work"
    if op.name in _AGENT_SUPERVISE_OPS:
        return "orch.supervise"
    for permission, power_names in _AGENT_POWER_OPS.items():
        if op.name in power_names:
            return permission
    if not op.hints.admin:
        return "orch.review_all"
    return None


__all__ = ["Orch"]


UI_FOLDER: Final[Path] = (Path(__file__).parent / "ui").resolve()
"""Its own UI (29.2), where `make web` builds it: the folder is the bundle (`manifest.json` and
its files). It is named here and loaded by discovery, so a checkout that has not built the web
tree has no bundle (the generated page alone) and a half-written one is a problem on
`GET /ui/plugins.json` rather than an import that takes the CLI, the API and the MCP down."""


_TAG_TERM: Final = "tag:"
"""What a search's query names a tag with: `tag:bug` (29.15)."""


def _asked(query: str) -> tuple[list[str], list[str]]:
    """What a search asks for: the tags it names (`tag:<name>`, lowercased) and the words that
    must be in a task's key or title. A bare `tag:` names no tag, so it is a word."""
    tags: list[str] = []
    words: list[str] = []
    for term in query.split():
        if term.casefold().startswith(_TAG_TERM) and len(term) > len(_TAG_TERM):
            tags.append(term[len(_TAG_TERM) :].casefold())
        else:
            words.append(term.casefold())
    return tags, words


def _says(task: stored.Task, words: list[str]) -> bool:
    """Whether every word is in the task's key or title, case-insensitively."""
    haystack = f"{task.key} {task.title}".casefold()
    return all(word in haystack for word in words)


@dataclass(frozen=True)
class _Known:
    """What judging a pull needs of its project, read once however many pulls are judged
    (45.56: read for each pull again, it grew with the pulls times the tasks)."""

    project: stored.Project
    """The project itself (its review bot, its merger)."""
    states: Mapping[str, str]
    """Every task's state, by key."""
    accounts: Mapping[str, str]
    """The connected account of each GitHub repository the project has, by owner/repo in lower
    case."""
    slugs: Mapping[str, str]
    """The slug of the GitHub app behind each of the project's repos, by the repo's name here."""
    managers: Mapping[str, str]
    """The manager whose OK a pull needs, by the agent whose pull it is."""


@dataclass(frozen=True)
class _Visibility:
    """What the current caller may read in orch: `full` when `orch.read` is held on the workspace,
    else the caller's statements and the names of the projects they may read."""

    full: bool
    statements: tuple[Statement, ...]
    projects: frozenset[str]
    read_filter: ResourceFilter | None = None

    def reads(self, project: str) -> bool:
        """Whether the caller may read `project` (`orch.read`)."""
        return self.full or project in self.projects

    def reads_task(self, task: stored.Task) -> bool:
        """Whether the caller may read `task` itself (not only its project)."""
        return (
            self.full
            or self.read_filter is None
            or self.read_filter.allows(_task_resource_of(task))
        )


async def _visibility_for(
    service: PermissionService, projects: Sequence[stored.Project] | None = None
) -> _Visibility:
    """The current caller's orch visibility: full workspace read, or the projects they may read.
    One read for every orch list and inbox, so they all see the same projects and agents."""
    from udl.people.grants import needs_permission_check, statements_for

    who = principals.current_principal.get()
    if who is None or not needs_permission_check(who):
        return _Visibility(True, (), frozenset())
    statements = await statements_for(
        who,
        service.workspace,
        hub=service.hub_db,
        db=service.db,
        registry=service.registry,
    )
    from udl.people.permissions import evaluate_read

    if evaluate_read(statements, WORKSPACE).allowed:
        return _Visibility(True, statements, frozenset())
    if projects is None:
        projects = await stored.ProjectRecords(AppRecords(service.db)).projects()
    read_filter = ResourceFilter(statements, "orch.read")
    visible = frozenset(one.name for one in projects if read_filter.may_see(res.project(one.name)))
    return _Visibility(False, statements, visible, read_filter)


def _session_task_shown(
    session: stored.AgentSession,
    by_task: dict[tuple[str, str], stored.Task],
    visibility: _Visibility,
) -> tuple[str, str] | None:
    """The project and title of the task a session names, as this caller may see it. A session
    with a project is checked on that project; one without a project finds its task by key only
    when the key is in one project the caller may read, and only a full reader sees a key that
    is ambiguous or in no task at all (then the key is the title, never a guessed one)."""
    if session.project:
        if not visibility.reads(session.project):
            return None
        task = by_task.get((session.project, session.task))
        if task is not None and not visibility.reads_task(task):
            return None
        return session.project, task.title if task is not None else session.task
    matches = [task for (_, key), task in by_task.items() if key == session.task]
    if len(matches) == 1:
        task = matches[0]
        if not visibility.reads(task.project):
            return None
        return task.project, task.title
    if not visibility.full:
        return None
    return "", session.task


def _visibility_from(read: ResourceFilter, projects: Sequence[stored.Project]) -> _Visibility:
    """The visibility the already-built `read` filter gives over `projects`: one rights read
    for a list, not one per helper."""
    from udl.people.grants import needs_permission_check
    from udl.people.permissions import evaluate_read

    who = principals.current_principal.get()
    if who is None or not needs_permission_check(who):
        return _Visibility(True, (), frozenset())
    statements = tuple(read.statements)
    ceiling = read.ceiling
    full = evaluate_read(statements, WORKSPACE).allowed and (
        ceiling is None or evaluate_read(ceiling, WORKSPACE).allowed
    )
    if full:
        return _Visibility(True, statements, frozenset())
    visible = frozenset(one.name for one in projects if read.may_see(res.project(one.name)))
    return _Visibility(False, statements, visible, read)


async def _visible_projects_for(
    service: PermissionService, projects: Sequence[stored.Project]
) -> list[stored.Project]:
    """The projects `projects` the caller may read (`orch.read`): a guest sees only their
    projects, everybody else sees them all."""
    visibility = await _visibility_for(service, projects)
    return [one for one in projects if visibility.reads(one.name)]


async def _question_is_theirs(service: PermissionService, request: BaseModel) -> bool:
    """Whether the question a request names is asked of the caller."""
    name = await _resolve_project(service, getattr(request, "project", None))
    key = getattr(request, "key", "")
    if not name or not key:
        return False
    found = await AppRecords(service.db).list(
        stored.Question, RecordQuery(where={"project": name, "key": key}, limit=1)
    )
    if not found:
        return False
    rule = await rule_for(service, now=utcnow())
    await rule.learn([found[0].to])
    return rule.question_is_theirs(found[0])


async def _action_is_theirs(service: PermissionService, request: BaseModel) -> bool:
    """Whether the to-do a request names is the caller's."""
    name = await _resolve_project(service, getattr(request, "project", None))
    key = getattr(request, "key", "")
    if not name or not key:
        return False
    found = await AppRecords(service.db).list(
        stored.HumanAction, RecordQuery(where={"project": name, "key": key}, limit=1)
    )
    if not found:
        return False
    rule = await rule_for(service, now=utcnow())
    await rule.learn([found[0].assignee])
    return rule.action_is_theirs(found[0].project, found[0].assignee)


def _redact_agent_list(
    items: Sequence[AgentInfo],
    *,
    visible: set[str],
    statements: Sequence[Statement],
    session_projects: dict[str, str],
    read_filter: ResourceFilter | None = None,
) -> list[AgentInfo]:
    """The agents list for a caller without `orch.read` on the workspace: only their projects'
    queues and reports, sessions only where they hold `sessions.read`, and an agent without its
    brief, runner options or host."""
    names = {one.agent.name for one in items}
    kept: list[AgentInfo] = []
    for one in items:
        session = one.session
        project = session_projects.get(one.agent.name, "")
        sessions_filter = (
            read_filter
            if read_filter is not None and read_filter.permission == "sessions.read"
            else ResourceFilter(statements, "sessions.read")
        )
        if session is not None and not (project and sessions_filter.may_see(res.project(project))):
            session = None
        projects = (
            [
                name
                for name in one.agent.projects
                if (read_filter or ResourceFilter(statements, "orch.read")).may_see(
                    res.project(name)
                )
            ]
            if one.agent.projects
            else sorted(visible)
        )
        agent = one.agent.model_copy(
            update={
                "brief": "",
                "runner_options": {},
                "host": "local",
                "projects": projects,
            }
        )
        kept.append(
            one.model_copy(
                update={
                    "agent": agent,
                    "session": session,
                    "queue": [
                        entry
                        for entry in one.queue
                        if entry.project
                        and (read_filter or ResourceFilter(statements, "orch.read")).may_see(
                            res.project(entry.project)
                        )
                    ],
                    "open": [
                        task
                        for task in one.open
                        if task.project
                        and evaluate(
                            statements,
                            "orch.read",
                            res.project(escape_glob(task.project)),
                        ).allowed
                    ],
                    "reports": [name for name in one.reports if name in names],
                }
            )
        )
    return kept


async def _resolve_project(service: PermissionService, project: object) -> str | None:
    """The project named by a request, or the caller's only visible project; None when there is
    no single one."""
    if isinstance(project, str) and project:
        return project
    projects = await _visible_projects_for(
        service, await AppRecords(service.db).list(stored.Project, RecordQuery())
    )
    return projects[0].name if len(projects) == 1 else None


async def _project_exists(service: PermissionService, name: str) -> bool:
    found = await AppRecords(service.db).list(
        stored.Project, RecordQuery(where={"name": name}, limit=1)
    )
    return bool(found)


async def _project_resource(service: PermissionService, request: BaseModel) -> str:
    """A request with a `project` field: that project; left empty, the caller's only project;
    else the workspace."""
    name = await _resolve_project(service, getattr(request, "project", None))
    return res.project(name) if name else WORKSPACE


async def _project_resource_exists(service: PermissionService, request: BaseModel) -> bool:
    """Whether the project a `_project_resource` request names is there."""
    name = await _resolve_project(service, getattr(request, "project", None))
    return not name or await _project_exists(service, name)


async def _named_project_resource(service: PermissionService, request: BaseModel) -> str:
    """A project named by the request (`get_project`, `delete_project`)."""
    name = getattr(request, "name", None)
    return res.project(name) if isinstance(name, str) and name else WORKSPACE


async def _named_project_exists(service: PermissionService, request: BaseModel) -> bool:
    """Whether the project a `_named_project_resource` request names is there."""
    name = getattr(request, "name", None)
    return not (isinstance(name, str) and name) or await _project_exists(service, name)


async def _request_project_exists(service: PermissionService, request: BaseModel) -> bool:
    """Whether a request's own `project` field names a project that is there."""
    name = getattr(request, "project", None)
    return not (isinstance(name, str) and name) or await _project_exists(service, name)


async def _set_project_resource(service: PermissionService, request: BaseModel) -> str:
    """A project being set: the project when it exists, the workspace when it is new."""
    name = getattr(request, "name", None)
    if not isinstance(name, str) or not name:
        return WORKSPACE
    found = await AppRecords(service.db).list(
        stored.Project, RecordQuery(where={"name": name}, limit=1)
    )
    return res.project(name) if found else WORKSPACE


async def _task_lookup(service: PermissionService, project: str, key: str) -> stored.Task | None:
    found = await AppRecords(service.db).list(
        stored.Task, RecordQuery(where={"project": project, "key": key}, limit=1)
    )
    return found[0] if found else None


def _task_resource_of(task: stored.Task) -> str:
    return res.task(task.project, task.feature, task.key)


def _feature_resource_of(project: str, key: str) -> str:
    return res.feature(project, key)


def _task_resource_or_project(
    project: str, key: str | None, resources: dict[tuple[str, str], str]
) -> str:
    if key and (project, key) in resources:
        return resources[(project, key)]
    return res.project(project)


def _readable_task(
    read: ResourceFilter,
    project: str,
    key: str | None,
    resources: dict[tuple[str, str], str],
) -> bool:
    """Whether a line about task `key` in `project` may be read: one rule for the inbox, the
    waiting bell, actions and the merge list, so they cannot drift apart."""
    return read.allows(_task_resource_or_project(project, key, resources))


def _link_resource(link: stored.Link, resources: dict[tuple[str, str], str]) -> str:
    """What a link hangs on: its task's, feature's or else its project's resource."""
    if link.owner_kind == OwnerKind.TASK:
        return _task_resource_or_project(link.project, link.owner, resources)
    if link.owner_kind == OwnerKind.FEATURE:
        return _feature_resource_of(link.project, link.owner)
    return res.project(link.project)


async def _task_resource_for(service: PermissionService, project: object, key: object) -> str:
    """A task's resource (`feature:<project>/<feature>/<task>`), or the project when the task is
    missing (the operation then answers DoesNotExist), or the workspace when no project is known."""
    name = await _resolve_project(service, project)
    if not name:
        return WORKSPACE
    if isinstance(key, str) and key:
        task = await _task_lookup(service, name, key)
        if task is not None:
            return _task_resource_of(task)
    return MissingResource(res.project(name))


async def _key_task_resource(service: PermissionService, request: BaseModel) -> str:
    """A task named by the request's `key` field."""
    return await _task_resource_for(
        service, getattr(request, "project", None), getattr(request, "key", None)
    )


async def _field_task_resource(service: PermissionService, request: BaseModel) -> str:
    """A task named by the request's `task` field."""
    return await _task_resource_for(
        service, getattr(request, "project", None), getattr(request, "task", None)
    )


async def _feature_resource_for(service: PermissionService, project: object, key: object) -> str:
    name = await _resolve_project(service, project)
    if not name:
        return WORKSPACE
    if isinstance(key, str) and key:
        return res.feature(name, key)
    return res.project(name)


async def _feature_exists_for(service: PermissionService, project: object, key: object) -> bool:
    """Whether the feature a `project` and `key` name is there."""
    name = await _resolve_project(service, project)
    if not name or not isinstance(key, str) or not key:
        return True
    found = await AppRecords(service.db).list(
        stored.Feature, RecordQuery(where={"project": name, "key": key}, limit=1)
    )
    return bool(found)


async def _feature_exists(service: PermissionService, request: BaseModel) -> bool:
    """Whether the feature a request's `project` and `key` name is there."""
    return await _feature_exists_for(
        service, getattr(request, "project", None), getattr(request, "key", None)
    )


async def _feature_resource(service: PermissionService, request: BaseModel) -> str:
    """A feature named by the request's `key` field."""
    return await _feature_resource_for(
        service, getattr(request, "project", None), getattr(request, "key", None)
    )


async def _set_task_resource(service: PermissionService, request: BaseModel) -> Touches:
    """A task being set: its old resource and, when it moves, its new feature's (all must be
    allowed); a new task's feature or project when it has no feature yet."""
    name = await _resolve_project(service, getattr(request, "project", None))
    if not name:
        return Touches(on=(WORKSPACE,))
    key = getattr(request, "key", None)
    feature = getattr(request, "feature", None)
    existing = await _task_lookup(service, name, key) if isinstance(key, str) and key else None
    resources: list[str] = []
    if existing is not None:
        resources.append(_task_resource_of(existing))
    if isinstance(feature, str) and feature:
        if existing is not None:
            if existing.feature != feature:
                resources.append(res.feature(name, feature))
        elif isinstance(key, str) and key:
            resources.append(res.task(name, feature, key))
        else:
            resources.append(res.feature(name, feature))
    if not resources:
        resources.append(res.project(name))
    return Touches(on=tuple(resources))


async def _question_resource_for(service: PermissionService, project: object, key: object) -> str:
    """A question's resource: the task it was asked in, else its project. One that is not there
    for the caller (45.55) is missing, as if it did not exist."""
    name = await _resolve_project(service, project)
    if not name:
        return WORKSPACE
    if isinstance(key, str) and key:
        found = await AppRecords(service.db).list(
            stored.Question, RecordQuery(where={"project": name, "key": key}, limit=1)
        )
        if not found:
            return MissingResource(res.project(name))
        rule = await rule_for(service, now=utcnow())
        await rule.learn([found[0].to])
        if not rule.sees_question(found[0]):
            return MissingResource(res.project(name))
        if found[0].task:
            return await _task_resource_for(service, name, found[0].task)
    return res.project(name)


async def _question_resource(service: PermissionService, request: BaseModel) -> str:
    return await _question_resource_for(
        service, getattr(request, "project", None), getattr(request, "key", None)
    )


async def _ask_resource(service: PermissionService, request: BaseModel) -> str:
    task = getattr(request, "task", None)
    if isinstance(task, str) and task:
        return await _task_resource_for(service, getattr(request, "project", None), task)
    return await _project_resource(service, request)


async def _action_resource_for(service: PermissionService, project: object, key: object) -> str:
    """A human action's resource: the task it is about (or waits for), else its project. One
    that is not there for the caller (45.55) is missing, as if it did not exist."""
    name = await _resolve_project(service, project)
    if not name:
        return WORKSPACE
    if isinstance(key, str) and key:
        found = await AppRecords(service.db).list(
            stored.HumanAction, RecordQuery(where={"project": name, "key": key}, limit=1)
        )
        if not found:
            return MissingResource(res.project(name))
        action = found[0]
        rule = await rule_for(service, now=utcnow())
        await rule.learn([action.assignee])
        if not rule.sees_action(action):
            return MissingResource(res.project(name))
        task = action.task or action.after
        if task:
            return await _task_resource_for(service, name, task)
    return res.project(name)


async def _action_by_key_resource(service: PermissionService, request: BaseModel) -> str:
    return await _action_resource_for(
        service, getattr(request, "project", None), getattr(request, "key", None)
    )


async def _set_action_resource(service: PermissionService, request: BaseModel) -> str:
    """A human action being added: its task's when it names one, else its project's."""
    task = getattr(request, "task", None) or getattr(request, "after", None)
    if isinstance(task, str) and task:
        return await _task_resource_for(service, getattr(request, "project", None), task)
    return await _project_resource(service, request)


async def _owner_resource(service: PermissionService, request: BaseModel) -> str:
    """What a note or link hangs on: the task, feature, question or action named by `owner`."""
    project = await _resolve_project(service, getattr(request, "project", None))
    owner = getattr(request, "owner", None)
    kind = getattr(request, "owner_kind", None)
    value = str(kind) if kind is not None else ""
    if not project:
        return WORKSPACE
    if not isinstance(owner, str) or not owner:
        return res.project(project)
    if value == OwnerKind.FEATURE.value:
        return res.feature(project, owner)
    if value == OwnerKind.TASK.value:
        return await _task_resource_for(service, project, owner)
    if value == OwnerKind.QUESTION.value:
        return await _question_resource_for(service, project, owner)
    if value == OwnerKind.ACTION.value:
        return await _action_resource_for(service, project, owner)
    return res.project(project)


async def _promote_resource(service: PermissionService, request: BaseModel) -> Touches:
    """Every task a promotion names; the project when it names none."""
    project = getattr(request, "project", None)
    resources: list[str] = []
    keys: list[str] = getattr(request, "tasks", [])
    for key in keys:
        if key:
            resource = await _task_resource_for(service, project, key)
            if resource not in resources:
                resources.append(resource)
    if not resources:
        return Touches(on=(await _project_resource(service, request),))
    return Touches(on=tuple(resources))


async def _reorder_queue_resource(service: PermissionService, request: BaseModel) -> Touches:
    """Every task an agent's queue names (on), and the agent (beside)."""
    project = getattr(request, "project", None)
    resources: list[str] = []
    keys: list[str] = getattr(request, "keys", [])
    for key in keys:
        if key:
            resource = await _task_resource_for(service, project, key)
            if resource not in resources:
                resources.append(resource)
    if not resources:
        resources.append(await _project_resource(service, request))
    beside: list[str] = []
    agent = getattr(request, "agent", None)
    if isinstance(agent, str) and agent and not agent.startswith("user:"):
        beside.append(res.agent(agent))
    return Touches(on=tuple(resources), beside=tuple(beside))


def _agent_name_resource(request: BaseModel, field: str = "name") -> str:
    name = getattr(request, field, None)
    if isinstance(name, str) and name and not name.startswith("user:"):
        return res.agent(name)
    return WORKSPACE


async def _agent_resource(service: PermissionService, request: BaseModel) -> str:
    return _agent_name_resource(request, "agent")


async def _named_agent_resource(service: PermissionService, request: BaseModel) -> str:
    return _agent_name_resource(request, "name")


async def _agent_name_exists(service: PermissionService, request: BaseModel) -> bool:
    """Whether the agent a request's `name` field names is there."""
    name = getattr(request, "name", None)
    if not isinstance(name, str) or not name or name.startswith("user:"):
        return True
    found = await AppRecords(service.db).list(
        stored.Agent, RecordQuery(where={"name": name}, limit=1)
    )
    return bool(found)


async def _agent_field_exists(service: PermissionService, request: BaseModel) -> bool:
    """Whether the agent a request's `agent` field names is there."""
    name = getattr(request, "agent", None)
    if not isinstance(name, str) or not name or name.startswith("user:"):
        return True
    found = await AppRecords(service.db).list(
        stored.Agent, RecordQuery(where={"name": name}, limit=1)
    )
    return bool(found)


async def _host_field_resource(service: PermissionService, request: BaseModel) -> str:
    host = getattr(request, "host", None)
    if isinstance(host, str) and host:
        return res.host(host)
    return WORKSPACE


async def _gates_resource(service: PermissionService, request: BaseModel) -> Touches | str:
    resources: list[str] = []
    host = getattr(request, "host", None)
    if isinstance(host, str) and host:
        resources.append(res.host(host))
    task = getattr(request, "task", None)
    project = getattr(request, "project", None)
    if isinstance(task, str) and task:
        resources.append(await _task_resource_for(service, project, task))
    elif isinstance(project, str) and project:
        resources.append(res.project(project))
    if not resources:
        return ANYWHERE
    return Touches(on=tuple(resources))


async def _set_agent_rule(service: PermissionService, request: BaseModel) -> Touches:
    return _set_agent_resource(request)


async def _project_and_agent_resource(service: PermissionService, request: BaseModel) -> Touches:
    on = (await _project_resource(service, request),)
    beside: list[str] = []
    agent = getattr(request, "agent", None)
    if isinstance(agent, str) and agent and not agent.startswith("user:"):
        beside.append(res.agent(agent))
    return Touches(on=on, beside=tuple(beside))


async def _project_and_account_resource(service: PermissionService, request: BaseModel) -> Touches:
    on = (await _project_resource(service, request),)
    beside: list[str] = []
    account = getattr(request, "account", None)
    if isinstance(account, str) and account:
        beside.append(f"account:{account}")
    return Touches(on=on, beside=tuple(beside))


async def _task_and_agent_resource(service: PermissionService, request: BaseModel) -> Touches:
    on = (await _key_task_resource(service, request),)
    beside: list[str] = []
    agent = getattr(request, "agent", None)
    if isinstance(agent, str) and agent and not agent.startswith("user:"):
        beside.append(res.agent(agent))
    return Touches(on=on, beside=tuple(beside))


def _set_agent_resource(request: BaseModel) -> Touches:
    on = (_agent_name_resource(request, "name"),)
    beside: list[str] = []
    host = getattr(request, "host", None)
    if isinstance(host, str) and host:
        beside.append(res.host(host))
    return Touches(on=on, beside=tuple(beside))


async def _login_host_resource(service: PermissionService, request: BaseModel) -> str:
    """A sign-in attempt's host, looked up from the attempt id (workspace when unknown)."""
    id_ = getattr(request, "id", None)
    apps = service.apps
    if apps is not None and isinstance(id_, str) and id_:
        app = await apps.get("orch")
        if isinstance(app, Orch):
            host = app.harnesses.attempt_host(id_)
            if host:
                return res.host(host)
    return WORKSPACE


async def _session_resource(service: PermissionService, request: BaseModel) -> Touches:
    """A session's project (on) and its agent (beside); the workspace when it has no project
    (or is missing)."""
    session_id = getattr(request, "session", None)
    if isinstance(session_id, UUID):
        session = await AppRecords(service.db).get(stored.AgentSession, session_id)
        if session is not None:
            on = (res.project(session.project),) if session.project else (WORKSPACE,)
            beside = (res.agent(session.agent),) if session.agent else ()
            return Touches(on=on, beside=beside)
    return Touches(on=(WORKSPACE,))


async def _list_tasks_resource(service: PermissionService, request: BaseModel) -> str:
    """A task list filtered by project or feature: the feature when one is named, else project."""
    feature = getattr(request, "feature", None)
    if isinstance(feature, str) and feature:
        return await _feature_resource_for(service, getattr(request, "project", None), feature)
    return await _project_resource(service, request)


async def _list_tasks_exists(service: PermissionService, request: BaseModel) -> bool:
    """Whether the feature or project a task list names is there."""
    feature = getattr(request, "feature", None)
    if isinstance(feature, str) and feature:
        return await _feature_exists_for(service, getattr(request, "project", None), feature)
    return await _project_resource_exists(service, request)


async def _list_questions_resource(service: PermissionService, request: BaseModel) -> str:
    task = getattr(request, "task", None)
    if isinstance(task, str) and task:
        return await _task_resource_for(service, getattr(request, "project", None), task)
    return await _project_resource(service, request)


async def _gate_resource(service: PermissionService, request: BaseModel) -> str:
    """A gate job's own project, or the workspace when it has none (or is missing)."""
    job_id = getattr(request, "job", None)
    if isinstance(job_id, UUID):
        job = await AppRecords(service.db).get(stored.GateJob, job_id)
        if job is not None and job.project:
            return res.project(job.project)
    return WORKSPACE


async def _report_resource(service: PermissionService, request: BaseModel) -> str:
    """A report's own project; anywhere when it is missing (the operation then answers
    DoesNotExist)."""
    report_id = getattr(request, "id", None)
    if isinstance(report_id, UUID):
        found = await AppRecords(service.db).get(stored.AgentReport, report_id)
        if found is not None and found.project:
            return res.project(found.project)
    return ANYWHERE


async def _found_test_resource(service: PermissionService, request: BaseModel) -> str:
    """A found test's own project, or the workspace when it has none (or is missing)."""
    test_id = getattr(request, "test", None)
    if isinstance(test_id, UUID):
        found = await AppRecords(service.db).get(stored.FoundTest, test_id)
        if found is not None and found.project:
            return res.project(found.project)
    return WORKSPACE


async def _mention_run_resource(service: PermissionService, request: BaseModel) -> str:
    """A mention run's own project, or the workspace when it has none (or is missing)."""
    run_id = getattr(request, "run", None)
    if isinstance(run_id, UUID):
        run = await AppRecords(service.db).get(stored.MentionRun, run_id)
        if run is not None and run.project:
            return res.project(run.project)
    return WORKSPACE


async def _filtered_project_resource(service: PermissionService, request: BaseModel) -> str:
    """A list filtered in the query: a named project, or anywhere (its answer is filtered)."""
    project = getattr(request, "project", None)
    if isinstance(project, str) and project:
        return res.project(project)
    return ANYWHERE


async def _anywhere_resource(service: PermissionService, request: BaseModel) -> str:
    """A list of everything the caller may see: the permission may be held on any project."""
    return ANYWHERE


async def _workspace_resource(service: PermissionService, request: BaseModel) -> str:
    """Everything that is not a project's: tokens, runners, hosts, agents, usage, chats."""
    return WORKSPACE


type ResourceRule = Callable[
    [PermissionService, BaseModel], Awaitable[str | tuple[str, ...] | Touches]
]

_PROJECT_OPERATIONS: Final = (
    "reorder_queue",
    "push",
    "run_checks",
    "run_test",
    "pr_status",
    "gates",
    "get_queue",
    "my_task",
    "suggest",
    "list_actions",
    "block",
    "reply",
    "escalate",
    "review_task",
    "readiness",
    "ready",
    "merge_list",
    "merge",
    "close_thread",
    "promotion",
    "set_auto_merge",
    "delete_repo",
    "list_guards",
    "check_guard_image",
    "set_guard",
    "remove_guard",
    "list_features",
    "progress",
    "list_mentionable",
    "progress_day",
    "import_plan",
)
"""Operations with a project field: that project, else orch's only project, else workspace."""

_WORKSPACE_OPERATIONS: Final = (
    "list_chat_models",
    "chat_start",
    "chat_send",
    "chat_about",
    "chat_list",
    "chat_get",
    "chat_stop",
    "chat_delete",
    "chat_ask_permission",
    "chat_permission",
)
"""Chats stay the workspace's: a person's chat with their own harness is not an agent's."""

ORCH_RESOURCES: Final[dict[str, ResourceRule]] = {
    **dict.fromkeys(_PROJECT_OPERATIONS, _project_resource),
    # Projects named by the request.
    "get_project": _named_project_resource,
    "delete_project": _named_project_resource,
    "set_project": _set_project_resource,
    "set_repo": _project_and_account_resource,
    "list_guards": _project_resource,
    "check_guard_image": _project_resource,
    "set_guard": _project_resource,
    "remove_guard": _project_resource,
    # Tasks and features named by the request.
    "get_task": _key_task_resource,
    "move_task": _key_task_resource,
    "split_task": _key_task_resource,
    "merge": _key_task_resource,
    "close_thread": _key_task_resource,
    "pr_status": _key_task_resource,
    "push": _key_task_resource,
    "readiness": _key_task_resource,
    "ready": _key_task_resource,
    "run_checks": _key_task_resource,
    "run_test": _key_task_resource,
    "gates": _gates_resource,
    "review_task": _key_task_resource,
    "unassign": _key_task_resource,
    "assign": _task_and_agent_resource,
    "set_task": _set_task_resource,
    "block": _field_task_resource,
    "estimate": _field_task_resource,
    "get_feature": _feature_resource,
    "set_feature": _feature_resource,
    "promote": _promote_resource,
    "reorder_queue": _reorder_queue_resource,
    "add_link": _owner_resource,
    "remove_link": _owner_resource,
    "add_note": _owner_resource,
    "mark_answers_seen": _owner_resource,
    # Questions and human actions take their task's resource, else their project's.
    "answer": _question_resource,
    "undo_answer": _question_resource,
    "close_question": _question_resource,
    "get_question": _question_resource,
    "reply": _question_resource,
    "escalate": _question_resource,
    "ask": _ask_resource,
    "set_action": _set_action_resource,
    "finish_action": _action_by_key_resource,
    "undo_action": _action_by_key_resource,
    "drop_action": _action_by_key_resource,
    # Agents.
    "issue_token": _agent_resource,
    "usage": _agent_resource,
    "send": _agent_resource,
    **dict.fromkeys(
        ("get_agent", "clear_outage", "delete_agent", "pause_agent", "resume_agent"),
        _named_agent_resource,
    ),
    "set_agent": _set_agent_rule,
    "get_queue": _project_and_agent_resource,
    "my_task": _project_and_agent_resource,
    "suggest": _project_and_agent_resource,
    # Hosts and harnesses.
    **dict.fromkeys(
        (
            "list_runners",
            "runner_install",
            "runner_setup",
            "runner_login",
            "runner_logout",
            "host_health",
        ),
        _host_field_resource,
    ),
    "runner_login_reply": _login_host_resource,
    "runner_login_status": _login_host_resource,
    # Sessions: the agent's and the project's.
    "get_session": _session_resource,
    "stop_session": _session_resource,
    # A gate job's own project.
    "get_gate": _gate_resource,
    "stop_gate": _gate_resource,
    "list_tests": _filtered_project_resource,
    "stop_test": _found_test_resource,
    # A mention run's own project.
    "stop_mention": _mention_run_resource,
    "retry_mention": _mention_run_resource,
    # Lists filtered in the query: a named project, else anywhere; the answer holds only what
    # is readable (57.3).
    "list_tasks": _list_tasks_resource,
    "list_questions": _list_questions_resource,
    "report": _project_resource,
    "reports": _filtered_project_resource,
    "delete_report": _report_resource,
    "list_features": _filtered_project_resource,
    "list_actions": _filtered_project_resource,
    "merge_list": _filtered_project_resource,
    "inbox": _filtered_project_resource,
    "waiting": _anywhere_resource,
    "search": _filtered_project_resource,
    "list_agents": _filtered_project_resource,
    "model_activity": _filtered_project_resource,
    "models_in_use": _anywhere_resource,
    "list_projects": _anywhere_resource,
    "find_links": _anywhere_resource,
    "references": _filtered_project_resource,
    **dict.fromkeys(_WORKSPACE_OPERATIONS, _workspace_resource),
}


def _runner_keeps_only_udl_tools(service: UDLService, runner: str) -> bool:
    """Whether the runner can switch off all its own tools (66.2): a mention may only use it if
    it can."""
    from udl.plugins.registry import RUNNERS

    try:
        found: object = service.registry.get(RUNNERS, runner)
    except PluginError:
        from udl.plugins.runners.claude_code import ClaudeCode
        from udl.plugins.runners.codex import Codex
        from udl.plugins.runners.command import CommandRunner
        from udl.plugins.runners.opencode import OpenCode

        known = {
            "claude-code": ClaudeCode,
            "codex": Codex,
            "command": CommandRunner,
            "opencode": OpenCode,
        }
        found = known.get(runner)
    return bool(getattr(found, "supports_only_udl_tools", False))


def _orch_resource(name: str) -> ResourceRule:
    """The resource rule for the operation called `name`; every orch operation has one."""
    try:
        return ORCH_RESOURCES[name]
    except KeyError:
        raise PluginError(
            f"The orch operation {name} has no resource rule",
            hint="Add it to ORCH_RESOURCES so the permission check knows what it touches.",
        ) from None


type ResourceExists = Callable[[PermissionService, BaseModel], Awaitable[bool]]


def _orch_exists(name: str) -> ResourceExists | None:
    """How to ask whether the resource `name` names is there, only when the permission check
    refuses (None when the resolver looked it up already)."""
    rule = ORCH_RESOURCES[name]
    if rule is _project_resource:
        return _project_resource_exists
    if rule is _named_project_resource:
        return _named_project_exists
    if rule is _feature_resource:
        return _feature_exists
    if rule is _list_tasks_resource:
        return _list_tasks_exists
    if rule is _agent_resource:
        return _agent_field_exists
    if rule is _named_agent_resource:
        return _agent_name_exists
    if rule is _filtered_project_resource:
        return _request_project_exists
    if rule in (
        _project_and_agent_resource,
        _project_and_account_resource,
        _promote_resource,
        _reorder_queue_resource,
    ):
        return _project_resource_exists
    return None


def _replace_request_guards(
    guards: dict[str, Guard | Literal["off"]], checks: dict[str, list[str]]
) -> None:
    """Replace request guards with `checks`, keeping settings of those of the same name."""
    for name in checks:
        existing = guards.get(name)
        if isinstance(existing, Guard) and existing.on == "push":
            raise NotAllowed(
                f"{name!r} is a push guard, not a check",
                hint="Choose another name for the check; a push guard runs before every push.",
            )
    kept = {
        name: guard
        for name, guard in guards.items()
        if isinstance(guard, Guard) and guard.on == "request"
    }
    for name in kept:
        del guards[name]
    for name, command in checks.items():
        existing = kept.get(name)
        if existing is not None:
            guards[name] = existing.model_copy(update={"command": command})
        else:
            guards[name] = Guard(command=command, title=name, on="request")


def _guard_values(guards: Mapping[str, Guard]) -> dict[str, Guard | Literal["off"]]:
    """A project's guards as the answer's guard values (all of them are Guard)."""
    values: dict[str, Guard | Literal["off"]] = {}
    for name, guard in guards.items():
        values[name] = guard
    return values


_GUARD_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    WeakKeyDictionary()
)
"""One lock per project for changing its repos and guards (per event loop, as queue.py does), so
two people changing different guards at once lose neither."""


def _project_guard_lock(project: str) -> asyncio.Lock:
    """The lock for changing `project`'s repos and guards on this event loop."""
    held = _GUARD_LOCKS.setdefault(asyncio.get_running_loop(), {})
    found = held.get(project)
    if found is None:
        found = held[project] = asyncio.Lock()
    return found


def _smallest_limit(*limits: int | None) -> int | None:
    """The smallest of `limits` that is a real limit: None and 0 mean "none", the highest."""
    real = [value for value in limits if value not in (None, 0)]
    return min(real) if real else None


def _parents_of(every: Sequence[stored.Agent]) -> dict[str, str | None]:
    """Each agent's manager, by name: one parents map per call, to walk up a tree."""
    return {one.name: one.manager for one in every}


def _has_above(parents: Mapping[str, str | None], above: str, name: str) -> bool:
    """Whether `name` is `above` or reports to it, walking up `manager` (a cycle stops)."""
    seen: set[str] = set()
    here: str | None = name
    while here is not None and here not in seen:
        if here == above:
            return True
        seen.add(here)
        here = parents.get(here)
    return False


class Orch(AppPlugin[OrchSettings]):
    """udl's orchestrator: the projects and repos it tracks, and the agents that work them.

    It brings its records (a Project, a Repo) and its shapes (orch.models); its queue operations
    are here (27.3), the rest are 26.6's, and its service the dispatcher of Phase 27."""

    name = "orch"
    title = "Orchestrator"
    summary = "The work udl tracks: projects, repos, features, tasks, links and notes."
    settings_model = OrchSettings
    # (Its own UI (29.2), built beside this module by `make web`; until it is built, the
    # generated page alone.)
    ui_folder = UI_FOLDER

    @classmethod
    async def person_statements(cls, *, records: AppRecords, user: str) -> tuple[Statement, ...]:
        """The project roles `user` has in this workspace, and the decisions each project's
        `decisions` gives that role (32.7)."""
        members = await records.list(stored.ProjectMember, RecordQuery(where={"user": user}))
        if not members:
            return ()
        projects = {
            project.name: project for project in await records.list(stored.Project, RecordQuery())
        }
        statements: list[Statement] = []
        decisions = {
            stored.DecisionKind.ANSWER: "decide.answer",
            stored.DecisionKind.ASSIGN: "decide.assign",
            stored.DecisionKind.MERGE: "decide.merge",
            stored.DecisionKind.DONE: "decide.done",
            stored.DecisionKind.ACCEPT_PROPOSAL: "decide.accept_proposal",
        }
        for member in members:
            project = projects.get(member.project)
            if project is None:
                continue
            for statement in project_statements(member.role.value, project.name):
                permissions = tuple(
                    permission
                    for permission in statement.permissions
                    if not permission.startswith("decide.")
                )
                if permissions:
                    statements.append(
                        Statement(
                            effect=statement.effect,
                            permissions=permissions,
                            resources=statement.resources,
                        )
                    )
            resource = res.project(project.name)
            for kind, permission in decisions.items():
                if member.role in project.decisions.get(kind, []):
                    statements.append(
                        Statement(effect="allow", permissions=(permission,), resources=(resource,))
                    )
        return tuple(statements)

    @classmethod
    async def person_removed(cls, *, records: AppRecords, user: str) -> None:
        """Delete `user`'s project roles in this workspace (32.7)."""
        for member in await records.list(stored.ProjectMember, RecordQuery(where={"user": user})):
            await records.delete(stored.ProjectMember, member.id)

    @classmethod
    def record_kinds(cls) -> Sequence[type[Record]]:
        """The kinds of record orch defines: a project, a repo, a feature, a task, a note and the
        counter their keys come from (26.2-26.5), a link (26.4), an agent, its session and the
        events of it (27.1), the tokens its agents call udl with (27.2), something only a person
        can do (28.2), a question with its thread (28.1), and a manager's review of a report's
        pull (27.8), and a person's chat with their own harness, what it asked to do and the
        token it was given (27.11)."""
        return (
            stored.Project,
            stored.ProjectMember,
            stored.Repo,
            stored.Feature,
            stored.Task,
            stored.Note,
            stored.Counter,
            stored.Link,
            stored.Agent,
            stored.AgentSession,
            stored.SessionEvent,
            stored.AgentToken,
            stored.Chat,
            stored.ChatPermission,
            stored.ChatToken,
            stored.HumanAction,
            stored.Question,
            stored.Message,
            stored.Review,
            stored.HostIssue,
            stored.NameRewrite,
            stored.ModelOutage,
            stored.GateJob,
            stored.MentionRun,
            stored.MentionToken,
        )

    async def issue_token(
        self, request: IssueTokenRequest, *, service: UDLService
    ) -> IssueTokenResponse:
        """Issue a new token for the agent called `agent` (rotating the one it had, which stops
        working at once). The token is given here, once, and kept in udl's secret store, so the
        dispatcher can hand it to the agent's runner.

        Raises NotAllowed on a standalone udl with no `api.api_key`: without one every request is
        the owner's, so a token would limit nothing."""
        found = await self._require_agent(request.agent)
        await self._may_control_agent(found)
        return IssueTokenResponse(agent=found.name, token=await issue(service, found.name))

    @classmethod
    def change_kinds(cls) -> Sequence[ChangeKind]:
        """The orch record kinds its pages draw, for the live change stream (45.30)."""
        from udl.plugins.apps.orch.changes import change_kinds

        return change_kinds()

    @classmethod
    def event_types(cls) -> Sequence[EventType[Any]]:
        """The events orch publishes (28.5): its links' changes (26.4), its tasks' — a move, a
        ready pull, a block, a merge — its questions' (28.1), its people's actions (28.2), its
        agents' limits and idle queues, and its sessions' (27.7)."""
        return (
            LINK_CHANGED,
            PROJECT_CHANGED,
            TASK_CHANGED,
            TASK_READY,
            TASK_BLOCKED,
            TASK_MERGED,
            CHECKOUT_BEHIND,
            QUESTION_ASKED,
            QUESTION_ANSWERED,
            QUESTION_CLOSED,
            QUESTION_REOPENED,
            REPORT_WRITTEN,
            ACTION_NEEDED,
            ACTION_FINISHED,
            ACTION_DROPPED,
            ACTION_REOPENED,
            AGENT_LIMITED,
            USAGE_LOW,
            USAGE_OUT,
            AGENT_IDLE,
            AGENT_CHANGED,
            MODEL_SWITCHED,
            HOST_UNHEALTHY,
            HOST_HEALTHY,
            GATE_STARTED,
            GATE_ENDED,
            SESSION_STARTED,
            SESSION_EVENT,
            SESSION_ENDED,
            SESSION_FAILED,
            CHAT_STARTED,
            CHAT_EVENT,
            CHAT_ANSWERED,
            CHAT_FAILED,
            CHAT_ENDED,
            CHAT_PERMISSION,
            NOTE_ADDED,
            MENTION_CHANGED,
        )

    def __init__(
        self, settings: OrchSettings, *, clock: Clock, records: AppRecords | None = None
    ) -> None:
        super().__init__(settings, clock=clock, records=records)
        self._harnesses: Harnesses | None = None
        self._chats: Chats | None = None
        self._chat_models: ChatModels | None = None
        self._monitor: healths.Health | None = None
        """The hosts' health (27.13), made on first use: the dispatcher's checks and a push's
        freshness are the same monitor."""
        self._monitor_for: UDLService | None = None
        """The service the monitor reads (a service is one per udl, but a test makes more)."""
        self._gates: gates_jobs.GateJobs | None = None
        """The gate jobs worker (63.1), while this app is served."""
        self._mentions: mentions.Mentions | None = None
        """The mention answer worker (66.2), while this app is served."""
        self._reference_cache: OrderedDict[tuple[str, str, str], tuple[float, BaseModel | None]] = (
            OrderedDict()
        )
        """GitHub's answers for references (45.22), kept a few minutes and a bounded number."""
        self._provider_problems: dict[str, str] = {}
        """The last problem logged for each provider connection (27.17): the same problem is
        logged once, and again only after the provider was fine or the problem changed."""
        self._making_lock = asyncio.Lock()
        """One lock for making agents in this plugin instance: two agents made at the same
        moment still obey `agents_per_maker`. (One udl process serves a workspace, so one lock
        here covers it.)"""

    @property
    def harnesses(self) -> Harnesses:
        """The harnesses of every host (25.11): what its runner operations act on. One manager
        per app, so a relayed sign-in outlives the call that started it."""
        if self._harnesses is None:
            service = self.service
            if service is None:
                raise PluginError("The orch app is not running on a service")
            self._harnesses = Harnesses(service)
        return self._harnesses

    @classmethod
    def operations(cls) -> list[Operation]:
        """The operations it adds: the queue's (27.3), what to do next (27.4), the agent token's
        (27.2) and the harnesses' (25.11), each one of its methods (the rest are 26.6's)."""
        ops = [
            cls.operation(
                "issue_token",
                title="Issue an agent's token",
                hints=OperationHints(admin=True),
            ),
            cls.operation(
                "assign",
                title="Assign a task",
                hints=OperationHints(idempotent=True, permission="decide.assign"),
                cli=CLISpec(path=(*_QUEUE, "add"), arguments=("key",)),
            ),
            cls.operation(
                "reorder_queue",
                title="Reorder a queue",
                hints=OperationHints(idempotent=True, permission="decide.assign"),
                cli=CLISpec(path=(*_QUEUE, "set"), arguments=("agent",)),
            ),
            cls.operation(
                "unassign",
                title="Unassign a task",
                hints=OperationHints(permission="decide.assign"),
                cli=CLISpec(path=(*_QUEUE, "rm"), arguments=("key",)),
            ),
            cls.operation(
                "push",
                title="Push a task's work",
                hints=OperationHints(open_world=True, local=True),
            ),
            cls.operation(
                "pr_status",
                title="Whether a task's pull is ready",
                hints=OperationHints(read_only=True, open_world=True),
            ),
            cls.operation(
                "get_queue",
                title="An agent's queue",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_QUEUE, "show"), arguments=("agent",)),
            ),
            cls.operation(
                "my_task",
                title="What an agent is on",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_QUEUE, "mine"), arguments=("agent",)),
            ),
            cls.operation(
                "suggest",
                title="What to do next",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=("orch", "suggest")),
            ),
            cls.operation("set_action", title="Add a human action"),
            cls.operation(
                "list_actions",
                title="What is to be done",
                hints=OperationHints(read_only=True, filters_itself=True),
            ),
            cls.operation(
                "finish_action",
                title="Finish a human action",
                hints=OperationHints(theirs=_action_is_theirs),
            ),
            cls.operation(
                "undo_action",
                title="Open a finished human action again",
                hints=OperationHints(theirs=_action_is_theirs),
            ),
            cls.operation(
                "drop_action",
                title="Drop a human action",
                hints=OperationHints(idempotent=True),
            ),
            cls.operation("ask", title="Ask a question"),
            cls.operation("block", title="Block a task on a person"),
            cls.operation(
                "answer",
                title="Answer a question",
                hints=OperationHints(permission="decide.answer", theirs=_question_is_theirs),
            ),
            cls.operation(
                "undo_answer",
                title="Take an answer back",
                hints=OperationHints(permission="decide.answer", theirs=_question_is_theirs),
            ),
            cls.operation(
                "reply",
                title="Reply on a question",
                hints=OperationHints(theirs=_question_is_theirs),
            ),
            cls.operation("escalate", title="Pass a question up"),
            cls.operation("close_question", title="Close a question unanswered"),
            cls.operation(
                "list_questions",
                title="The questions waiting",
                hints=OperationHints(read_only=True, filters_itself=True),
            ),
            cls.operation(
                "get_question",
                title="A question with its thread",
                hints=OperationHints(read_only=True),
            ),
            cls.operation("review_task", title="A manager's verdict on a report's pull"),
            cls.operation(
                "readiness",
                title="Whether a pull may be merged",
                hints=OperationHints(read_only=True, open_world=True),
            ),
            cls.operation(
                "ready",
                title="Mark a task's pull ready",
                hints=OperationHints(open_world=True),
            ),
            cls.operation(
                "run_checks",
                title="Run a repo check",
                hints=OperationHints(open_world=True, local=True, permission="orch.write"),
                cli=CLISpec(path=(*_GUARDS, "run"), arguments=("key", "check")),
            ),
            cls.operation(
                "run_test",
                title="Run a repo test",
                hints=OperationHints(open_world=True, local=True, permission="orch.write"),
                cli=CLISpec(path=("orch", "test"), arguments=("key", "test")),
            ),
            cls.operation(
                "gates",
                title="Gate jobs",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=("orch", "gates", "list")),
            ),
            cls.operation(
                "get_gate",
                title="One gate job",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=("orch", "gates", "show"), arguments=("job",)),
            ),
            cls.operation(
                "stop_gate",
                title="Stop a gate job",
                hints=OperationHints(destructive=True, permission="orch.write"),
                cli=CLISpec(path=("orch", "gates", "stop"), arguments=("job",)),
            ),
            cls.operation(
                "list_tests",
                title="Found tests",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=("orch", "tests", "list")),
            ),
            cls.operation(
                "stop_test",
                title="Stop a found test",
                hints=OperationHints(destructive=True, permission="orch.write"),
                cli=CLISpec(path=("orch", "tests", "stop"), arguments=("test",)),
            ),
            cls.operation(
                "merge_list",
                title="What is ready to merge",
                hints=OperationHints(read_only=True, open_world=True, filters_itself=True),
            ),
            cls.operation(
                "merge",
                title="Merge a task's pull",
                # (28.7: not admin, because the project's merger may be a reviewer, and the role
                # table cannot know which agent that is: the operation itself decides who may
                # merge — a person, the assignee where `merge = agent`, or the project's merger.)
                hints=OperationHints(destructive=True, open_world=True, permission="decide.merge"),
            ),
            cls.operation(
                "close_thread",
                title="Close a review thread of a task's pull",
                # (Whoever may merge the pull may say that what was asked of it is done, 45.61:
                # the operation decides who that is, as it does for `merge`.)
                hints=OperationHints(open_world=True, permission="decide.merge"),
            ),
            cls.operation(
                "promotion",
                title="What a promotion would carry",
                hints=OperationHints(read_only=True),
            ),
            cls.operation(
                "promote",
                title="Mark a promotion's tasks done",
                hints=OperationHints(permission="decide.done"),
            ),
            cls.operation(
                "list_runners",
                title="List the harnesses",
                hints=OperationHints(read_only=True, open_world=True, local=True),
                cli=CLISpec(path=_RUNNERS, options={"host": "--host"}),
                ui=UISpec(group="Machines", order=0),
            ),
            cls.operation(
                "runner_install",
                title="Install or update a harness",
                hints=OperationHints(admin=True, open_world=True, local=True),
                cli=CLISpec(
                    path=(*_RUNNERS, "install"),
                    arguments=("host", "runner"),
                    options={"version": "--version"},
                ),
                ui=UISpec(group="Machines", order=1),
            ),
            cls.operation(
                "runner_setup",
                title="Set a harness up",
                hints=OperationHints(admin=True, idempotent=True, local=True),
                cli=CLISpec(path=(*_RUNNERS, "setup"), arguments=("host", "runner")),
                ui=UISpec(group="Machines", order=2),
            ),
            cls.operation(
                "runner_login",
                title="Sign a harness in",
                hints=OperationHints(admin=True, open_world=True, mcp=False, local=True),
                cli=CLISpec(
                    path=(*_RUNNERS, "login"),
                    arguments=("host", "runner"),
                    options={"provider": "--provider"},
                ),
                ui=UISpec(group="Machines", order=3),
            ),
            cls.operation(
                "runner_login_reply",
                title="Answer a sign-in",
                hints=OperationHints(admin=True, open_world=True, mcp=False, local=True),
                cli=CLISpec(path=(*_RUNNERS, "login-reply"), arguments=("id", "text")),
                ui=UISpec(group="Machines", order=4),
            ),
            cls.operation(
                "runner_login_status",
                title="Check a sign-in",
                hints=OperationHints(admin=True, open_world=True, mcp=False, local=True),
                cli=CLISpec(path=(*_RUNNERS, "login-status"), arguments=("id",)),
                ui=UISpec(group="Machines", order=5),
            ),
            cls.operation(
                "runner_logout",
                title="Sign a harness out",
                hints=OperationHints(admin=True, destructive=True, local=True),
                cli=CLISpec(path=(*_RUNNERS, "logout"), arguments=("host", "runner", "confirm")),
                ui=UISpec(group="Machines", order=6),
            ),
            cls.operation(
                "host_health",
                title="How the hosts are",
                hints=OperationHints(read_only=True, local=True),
                cli=CLISpec(path=(*_HOSTS, "health"), options={"host": "--host"}),
            ),
            cls.operation(
                "inbox",
                title="What waits on a person",
                hints=OperationHints(read_only=True, open_world=True, filters_itself=True),
                # (How the CLI draws it, and its `--watch`, are the CLI's own: udl.interfaces.cli)
                cli=CLISpec(path=_INBOX, options={"who": "--who"}),
            ),
            cls.operation(
                "waiting",
                title="What waits on the person in this workspace",
                hints=OperationHints(read_only=True, open_world=True),
            ),
            cls.operation(
                "list_projects",
                title="List the projects",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=_PROJECTS),
                ui=UISpec(group="Projects", order=0),
            ),
            cls.operation(
                "get_project",
                title="A project and its repos",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_PROJECTS, "show"), arguments=("name",)),
                ui=UISpec(group="Projects", order=1),
            ),
            cls.operation(
                "set_project",
                title="Create or edit a project",
                hints=OperationHints(admin=True),
                cli=CLISpec(path=(*_PROJECTS, "set")),
                ui=UISpec(group="Projects", order=2),
            ),
            cls.operation(
                "set_auto_merge",
                title="Turn auto merge on or off, with its merger",
                hints=OperationHints(admin=True, mcp=False),
                cli=CLISpec(path=(*_PROJECTS, "auto-merge"), arguments=("project",)),
                # (Its switch has no hand-built page: the generated page's Projects group has it.)
                ui=UISpec(group="Projects", order=3),
            ),
            cls.operation(
                "delete_project",
                title="Delete a project",
                hints=OperationHints(destructive=True, idempotent=True, admin=True),
                cli=CLISpec(path=(*_PROJECTS, "rm"), arguments=("name",)),
                ui=UISpec(group="Projects", order=4),
            ),
            cls.operation(
                "set_repo",
                title="Create or edit a repo",
                hints=OperationHints(admin=True),
                cli=CLISpec(path=(*_REPOS, "set")),
                ui=UISpec(group="Repos", order=0),
            ),
            cls.operation(
                "delete_repo",
                title="Delete a repo",
                hints=OperationHints(destructive=True, idempotent=True, admin=True),
                cli=CLISpec(path=(*_REPOS, "rm"), arguments=("name",)),
                ui=UISpec(group="Repos", order=1),
            ),
            cls.operation(
                "list_guards",
                title="A project's or a repo's guards",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_GUARDS, "list")),
                ui=UISpec(group="Repos", order=2),
            ),
            cls.operation(
                "check_guard_image",
                title="Ask whether a newer image is out for a guard",
                hints=OperationHints(admin=True),
                cli=CLISpec(path=(*_GUARDS, "check-image")),
            ),
            cls.operation(
                "set_guard",
                title="Set one guard",
                hints=OperationHints(admin=True),
                cli=CLISpec(path=(*_GUARDS, "set")),
                ui=UISpec(group="Repos", order=3),
            ),
            cls.operation(
                "remove_guard",
                title="Remove one guard",
                hints=OperationHints(destructive=True, idempotent=True, admin=True),
                cli=CLISpec(path=(*_GUARDS, "remove")),
                ui=UISpec(group="Repos", order=4),
            ),
            cls.operation(
                "list_features",
                title="List a project's features",
                hints=OperationHints(read_only=True, filters_itself=True),
                cli=CLISpec(path=_FEATURES),
            ),
            cls.operation(
                "get_feature",
                title="A feature, its tasks, links and notes",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_FEATURES, "show"), arguments=("key",)),
            ),
            cls.operation(
                "set_feature",
                title="Create or edit a feature",
                hints=OperationHints(idempotent=True),
                cli=CLISpec(path=(*_FEATURES, "set")),
            ),
            cls.operation(
                "progress",
                title="A project's progress: its burn-up, pace and forecast",
                hints=OperationHints(read_only=True, filters_itself=True),
                cli=CLISpec(path=("orch", "progress"), arguments=("project",)),
            ),
            cls.operation(
                "progress_day",
                title="The tasks merged on one day of a project",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=("orch", "progress-day"), arguments=("project", "day")),
            ),
            cls.operation(
                "estimate",
                title="A task's size, its estimate and the time worked on it",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=("orch", "estimate"), arguments=("project", "task")),
            ),
            cls.operation(
                "list_tasks",
                title="List a project's tasks",
                hints=OperationHints(read_only=True, filters_itself=True),
                cli=CLISpec(path=_TASKS),
            ),
            cls.operation(
                "search",
                title="Find tasks by a word of their key or title, or by a tag",
                hints=OperationHints(read_only=True, filters_itself=True),
                cli=CLISpec(path=("orch", "search"), arguments=("query",)),
            ),
            cls.operation(
                "get_task",
                title="A task, its links, notes and questions",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_TASKS, "show"), arguments=("key",)),
            ),
            cls.operation(
                "set_task",
                title="Create or edit a task",
                hints=OperationHints(idempotent=True),
                cli=CLISpec(path=(*_TASKS, "set"), arguments=("key",)),
            ),
            cls.operation(
                "move_task",
                title="Move a task",
                # (It is orch.write like any write; 32.7 also asks decide.done/decide.merge
                # when a move is into those states.)
                hints=OperationHints(permission="orch.write"),
                cli=CLISpec(path=(*_TASKS, "move"), arguments=("key", "to")),
            ),
            cls.operation(
                "split_task",
                title="Split a task into several",
                cli=CLISpec(path=(*_TASKS, "split"), arguments=("key",)),
            ),
            cls.operation(
                "add_link",
                title="Link something to a task or a feature",
                cli=CLISpec(path=(*_LINKS, "add")),
            ),
            cls.operation(
                "remove_link",
                title="Unlink something",
                cli=CLISpec(path=(*_LINKS, "rm")),
            ),
            cls.operation(
                "find_links",
                title="What hangs on a URL",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_LINKS, "find")),
            ),
            cls.operation(
                "references",
                title="What the references in a text point at",
                hints=OperationHints(read_only=True, open_world=True, filters_itself=True),
                cli=CLISpec(path=("orch", "references")),
            ),
            cls.operation(
                "add_note",
                title="Write a note on a task or a feature",
                cli=CLISpec(
                    path=("orch", "note"),
                    arguments=("owner", "text"),
                    options={"reply_to": "--reply-to", "mentions": "--mention"},
                ),
            ),
            cls.operation(
                "mark_answers_seen",
                title="Mark your mention answers on an item seen",
                hints=OperationHints(idempotent=True, permission="orch.read"),
            ),
            cls.operation(
                "list_mentionable",
                title="Models you can ask with @",
                hints=OperationHints(read_only=True, open_world=True),
                cli=CLISpec(path=("orch", "mentionable")),
            ),
            cls.operation(
                "stop_mention",
                title="Stop a mention's answer",
                hints=OperationHints(idempotent=True, resource=project_resource),
            ),
            cls.operation(
                "retry_mention",
                title="Try a failed or stopped mention again",
                hints=OperationHints(idempotent=True, resource=project_resource),
            ),
            cls.operation(
                "report",
                title="Write a supervisor's report",
                cli=CLISpec(path=("orch", "report")),
            ),
            cls.operation(
                "reports",
                title="List supervisor reports",
                hints=OperationHints(read_only=True, filters_itself=True),
                cli=CLISpec(path=("orch", "reports")),
            ),
            cls.operation(
                "delete_report",
                title="Delete a supervisor report",
                hints=OperationHints(destructive=True, idempotent=True, resource=project_resource),
                cli=CLISpec(path=("orch", "reports", "rm"), arguments=("id",)),
            ),
            cls.operation(
                "import_plan",
                title="Read plan files into udl",
                hints=OperationHints(admin=True, idempotent=True, local=True),
                cli=CLISpec(path=("orch", "import"), arguments=("files",)),
                ui=UISpec(group="Import", order=0),
            ),
            cls.operation(
                "list_agents",
                title="List the agents",
                hints=OperationHints(read_only=True, filters_itself=True),
                cli=CLISpec(path=_AGENTS, options={"project": "--project"}),
            ),
            cls.operation(
                "models_in_use",
                title="The models in use",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=("orch", "models")),
            ),
            cls.operation(
                "model_activity",
                title="One model's activity",
                hints=OperationHints(read_only=True, filters_itself=True),
                cli=CLISpec(
                    path=("orch", "models", "show"),
                    arguments=("model",),
                    options={
                        "provider": "--provider",
                        "project": "--project",
                        "kind": "--kind",
                        "since": "--since",
                        "limit": "--limit",
                        "offset": "--offset",
                    },
                ),
            ),
            cls.operation(
                "usage",
                title="What each agent has left",
                # (Not read-only: a crossing publishes an event and may raise a To action (27.15).)
                hints=OperationHints(idempotent=True),
                cli=CLISpec(path=(*_AGENTS, "usage"), options={"agent": "--agent"}),
            ),
            cls.operation(
                "get_agent",
                title="An agent, its queue and its session",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=(*_AGENTS, "show"), arguments=("name",)),
            ),
            cls.operation(
                "set_agent",
                title="Create or edit an agent",
                hints=OperationHints(permission="orch.agents", idempotent=True),
                cli=CLISpec(
                    path=(*_AGENTS, "set"),
                    options={"fallbacks": "--fallback", "max_open_tasks": "--max-open-tasks"},
                ),
            ),
            cls.operation(
                "clear_outage",
                title="Try a model again after an outage",
                hints=OperationHints(idempotent=True, mcp=False),
                cli=CLISpec(
                    path=(*_AGENTS, "clear-outage"),
                    arguments=("name",),
                    options={"model": "--model"},
                ),
            ),
            cls.operation(
                "delete_agent",
                title="Delete an agent",
                hints=OperationHints(permission="orch.agents", destructive=True, idempotent=True),
                cli=CLISpec(path=(*_AGENTS, "rm"), arguments=("name",)),
            ),
            cls.operation(
                "pause_agent",
                title="Pause an agent",
                hints=OperationHints(permission="orch.agents", idempotent=True),
                cli=CLISpec(path=(*_AGENTS, "pause"), arguments=("name",)),
            ),
            cls.operation(
                "resume_agent",
                title="Resume an agent",
                hints=OperationHints(permission="orch.agents", idempotent=True),
                cli=CLISpec(path=(*_AGENTS, "resume"), arguments=("name",)),
            ),
            cls.operation(
                "get_session",
                title="A session and its transcript",
                hints=OperationHints(
                    admin=True, read_only=True, permission="sessions.read", sensitive=True
                ),
                cli=CLISpec(path=(*_AGENTS, "session"), arguments=("session",)),
            ),
            cls.operation(
                "stop_session",
                title="Stop a session",
                hints=OperationHints(admin=True, destructive=True),
                cli=CLISpec(path=(*_AGENTS, "stop"), arguments=("session",)),
            ),
            cls.operation(
                "send",
                title="Send a message into an agent's session",
                hints=OperationHints(open_world=True),
                cli=CLISpec(path=(*_AGENTS, "send"), arguments=("agent", "text")),
            ),
            # -- a person's chat with their own harness (27.11) ---------------------------------
            cls.operation(
                "list_chat_models",
                title="What a chat can be started with",
                hints=OperationHints(read_only=True, open_world=True, local=True, mcp=False),
                cli=CLISpec(path=(*_CHATS, "models"), options={"again": "--again"}),
            ),
            cls.operation(
                "chat_start",
                title="Start a chat with your own harness",
                hints=OperationHints(open_world=True, local=True),
                cli=CLISpec(
                    path=(*_CHATS, "start"),
                    options={
                        "runner": "--runner",
                        "directory": "--in",
                        "model": "--model",
                        "host": "--host",
                        "title": "--title",
                    },
                ),
            ),
            cls.operation(
                "chat_send",
                title="Say something to a chat",
                hints=OperationHints(open_world=True, local=True),
                cli=CLISpec(path=(*_CHATS, "send"), arguments=("chat", "text")),
            ),
            cls.operation(
                "chat_about",
                title="Attach a chat to an item",
                hints=OperationHints(open_world=True, local=True),
                cli=CLISpec(
                    path=(*_CHATS, "about"),
                    arguments=("chat",),
                    options={"item": "--item", "quote": "--quote"},
                ),
            ),
            cls.operation(
                "chat_list",
                title="Your chats",
                hints=OperationHints(read_only=True),
                cli=CLISpec(path=_CHATS, options={"all": "--all"}),
            ),
            cls.operation(
                "chat_get",
                title="A chat, and what it said",
                hints=OperationHints(read_only=True),
                cli=CLISpec(
                    path=(*_CHATS, "show"), arguments=("chat",), options={"limit": "--limit"}
                ),
            ),
            cls.operation(
                "chat_stop",
                title="End a chat",
                hints=OperationHints(destructive=True),
                cli=CLISpec(path=(*_CHATS, "stop"), arguments=("chat",)),
            ),
            cls.operation(
                "chat_delete",
                title="Forget a chat",
                hints=OperationHints(destructive=True, idempotent=True),
                cli=CLISpec(path=(*_CHATS, "rm"), arguments=("chat",)),
            ),
            cls.operation(
                "chat_ask_permission",
                title="Ask whether the harness may use a tool",
                hints=OperationHints(open_world=True),
            ),
            cls.operation(
                "chat_permission",
                title="Answer what a chat's harness asked",
                hints=OperationHints(local=True, permission="decide.answer"),
                cli=CLISpec(path=(*_CHATS, "allow"), arguments=("chat", "request")),
            ),
        ]
        return [
            replace(
                op,
                hints=op.hints.model_copy(
                    update={
                        "resource_async": _orch_resource(op.name),
                        "resource_exists": _orch_exists(op.name),
                        "narrow": _narrow_for(op),
                    }
                ),
            )
            for op in ops
        ]

    # -- a person's chat with their own harness (27.11) -----------------------------------------

    @property
    def chats(self) -> Chats:
        """People's chats (27.11): the turns their harnesses run, and what they ask before they
        act. One per app, so a chat's turn outlives the call that started it."""
        if self._chats is None:
            service = self.service
            if service is None:
                raise PluginError("The orch app is not running on a service")
            self._chats = Chats(
                service=service,
                records=self.records,
                events=AppEvents(service.bus, "orch", self.event_types()),
                harnesses=self.harnesses,
                clock=self.clock,
                permission_minutes=self.settings.chat_permission_minutes,
                memory=self.settings.session_memory,
                idle=timedelta(hours=self.settings.chat_idle),
                hub_url=self.settings.hub_url,
            )
        return self._chats

    async def chat_start(self, request: StartChatRequest) -> ChatInfo:
        """Start a chat with your own harness (27.11): your runner, your folder, your model, and
        `manual` permissions so it asks udl before it acts. Only udl's owner starts chats."""
        who = self._chatter()
        return await self.chats.start(request, owner=names.make(_name_of(who)))

    @staticmethod
    def _chatter() -> Caller | None:
        """Who is calling, when they may start a chat. Raises NotAllowed for anybody else."""
        who = _caller()
        if who is not None and not (who.is_owner or who.is_hub_admin):
            raise NotAllowed(
                "Only udl's owner starts a chat",
                hint="A chat is a person's own harness; its token reaches that one chat.",
            )
        return who

    async def list_chat_models(self, request: ListChatModelsRequest) -> ChatModelList:
        """What a chat can be started with (45.66): Claude Code and Codex with your subscription,
        on each of your machines, then the models of each AI service, then other programs. A
        machine or a service that does not answer is named with its reason. What they said is
        kept for a short while."""
        self._chatter()
        if self._chat_models is None:
            service = self.service
            if service is None:
                raise PluginError("The orch app is not running on a service")
            self._chat_models = ChatModels(
                service=service,
                harnesses=self.harnesses,
                clock=self.clock,
                hub_url=lambda: self.settings.hub_url,
            )
        return await self._chat_models.all(request)

    async def chat_send(self, request: SendChatRequest) -> ChatInfo:
        """Say something to a chat: one turn of its harness, streamed into the chat's events."""
        chat = await self._chat(request.chat)
        return await self.chats.send(chat, request.text, draft=request.draft)

    async def chat_about(self, request: SetChatAboutRequest) -> ChatInfo:
        """Attach a chat to an item (a task, feature or question), or detach it with an empty
        item. What it is about is then given to every turn."""
        chat = await self._chat(request.chat)
        about = (
            ChatAbout(item=request.item, note=request.note, quote=request.quote)
            if request.item
            else None
        )
        return await self.chats.attach(chat, about)

    async def chat_list(self, request: ListChatsRequest) -> ChatList:
        """Your chats (only udl's owner asks for every chat: a chat's token sees its own)."""
        who = _caller()
        if request.all and who is not None and not (who.is_owner or who.is_hub_admin):
            raise NotAllowed(
                "Only udl's owner lists every chat",
                hint="A chat's token reads that one chat.",
            )
        owner = (
            None
            if request.all and (who is None or who.is_owner or who.is_hub_admin)
            else names.make(_name_of(who))
        )
        found = (
            await self.records.list(stored.Chat, RecordQuery())
            if owner is None
            else await stored.ChatRecords(self.records).of(owner)
        )
        items = [
            await self.chats.info(chat, limit=0)
            for chat in sorted(found, key=lambda one: one.updated_at, reverse=True)
        ]
        return ChatList(items=items)

    async def chat_get(self, request: GetChatRequest) -> ChatInfo:
        """One chat, with the newest page of its transcript and what its harness is waiting
        on."""
        return await self.chats.info(await self._chat(request.chat), limit=request.limit)

    async def chat_stop(self, request: StopChatRequest) -> ChatInfo:
        """End a chat: its harness's session ends, and a turn it was in is ended with it."""
        return await self.chats.stop(await self._chat(request.chat))

    async def chat_delete(self, request: DeleteChatRequest) -> ChatInfo:
        """Forget a chat, with its transcript, what its harness asked and the token it was
        given."""
        chat = await self._chat(request.chat)
        info = await self.chats.info(chat, limit=0)
        await self.chats.delete(chat)
        return info

    async def chat_ask_permission(self, request: AskPermissionRequest) -> PermissionAnswer:
        """What a chat's harness asks udl before it acts (27.11's `--permission-prompt-tool`):
        the person answers, and the harness is told — allowed, or denied with why.

        It is the one chat operation a chat's own token may call, and the chat is its own: a
        token never says which chat it is asking for."""
        who = _caller()
        if who is None or not who.is_chat or who.chat is None:
            raise NotAllowed(
                "only a chat's harness asks this, with the chat's own token",
                hint="The person answers a chat's permission prompt; udl's owner does not ask.",
            )
        chat = await self._chat(who.chat)  # (its own chat, never one the request names)
        if await self.chats.allowed(chat, request.tool_name, request.input):
            return PermissionAnswer(behavior="allow", updatedInput=request.input)
        return await self.chats.ask(chat, request)

    async def chat_permission(self, request: PermissionRequest) -> ChatInfo:
        """The person's answer to what a chat's harness asked: allow it once, allow the same
        request for the rest of the chat, or deny it and say why."""
        return await self.chats.answer(await self._chat(request.chat), request)

    async def _chat(self, chat: UUID) -> stored.Chat:
        """The chat called `chat`, if the caller may touch it: the person it belongs to, that
        chat's own token, udl's owner or a hub admin. Everybody else gets the same answer as for
        a chat that is not there."""
        return await chat_for(self.records, chat, _caller())

    # -- the agents and their sessions (27.9) ---------------------------------------------------

    async def list_agents(self, request: ListAgentsRequest) -> Agents:
        """Every agent, by name, with what it is doing, its queue and its session (the agents
        that work `project`, or the caller's projects; a guest sees only theirs)."""
        service = self._permission_service()
        read = await self._read_filter()
        if request.project is not None:
            project = await stored.ProjectRecords(self.records).project(request.project)
            if project is None:
                raise DoesNotExist(
                    f"There is no project called {request.project!r}",
                    hint="List the projects you may read.",
                )
            if not read.may_see(res.project(request.project)):
                raise DoesNotExist(
                    f"There is no project called {request.project!r}",
                    hint="List the projects you may read.",
                    hidden=True,
                )
        visibility = await _visibility_for(service)
        full = visibility.full
        statements = visibility.statements
        visible = set(visibility.projects)
        every = await stored.AgentRecords(self.records).agents()
        by_name = {one.name: one for one in every}
        parents = _parents_of(every)
        found = list(every)
        if request.project is not None:
            found = [one for one in found if not one.projects or request.project in one.projects]
        elif not full:
            found = [one for one in found if not one.projects or bool(visible & set(one.projects))]
        # (No usage line here: a list is polled, and the line costs a transcript read. `orch_usage`
        # is the operation for the whole list, and `orch_get_agent` fills the one agent's line.)
        session_projects: dict[str, str] = {}
        hidden_names: set[str] = set()
        if not full:
            sessions = stored.SessionRecords(self.records)
            for one in found:
                current = await sessions.current_or_waiting(one.name)
                if current is None:
                    continue
                session_projects[one.name] = current.project
                if current.task and visibility.reads(current.project):
                    task = await stored.TaskRecords(self.records).task(
                        current.project, current.task
                    )
                    if task is not None and not visibility.reads_task(task):
                        hidden_names.add(one.name)
            found = [one for one in found if one.name not in hidden_names]
        items = [
            await self._agent_info(one, every=every, by_name=by_name, parents=parents)
            for one in sorted(found, key=lambda one: one.name)
        ]
        free = await self._caller_is_free_maker()
        agent_maker_name, maker_handle = await self._maker_who()
        for at, item in enumerate(items):
            usable = free or await self._may_use_example(
                by_name[item.agent.name], agent_maker_name, maker_handle, parents=parents
            )
            control = self._can_control(by_name[item.agent.name], by_name, parents)
            items[at] = item.model_copy(update={"can_like": usable, "can_control": control})
        if not full:
            items = _redact_agent_list(
                items,
                visible=visible,
                statements=statements,
                session_projects=session_projects,
                read_filter=read,
            )
        waiting = await stored.GateJobRecords(self.records).jobs(state=GateState.WAITING)
        held_hosts = {one.host for one in await stored.HostIssueRecords(self.records).open()}
        by_host: dict[str, int] = {}
        for one in waiting:
            if not full and one.project not in visible:
                continue
            by_host[one.host] = by_host.get(one.host, 0) + 1
        busy = [
            f"{host} has {count} gate jobs waiting"
            for host, count in sorted(by_host.items())
            if count > 2 and host not in held_hosts
        ]
        note = (
            f"{'; '.join(busy)}: raise gates_per_host to let a host run more than one at a time."
            if busy
            else ""
        )
        can_make = (await self._read_filter("orch.agents")).allows(WORKSPACE)
        can_admin = await self._caller_is_free_maker()
        return Agents(items=items, note=note, can_make=can_make, can_admin=can_admin)

    async def models_in_use(self, request: ModelsInUseRequest) -> ModelsInUse:
        """The models in use: every model with an activity row or an agent on it, how many open
        tasks run on it now, and when it was last used."""
        service = self._permission_service()
        visibility = await _visibility_for(service)
        newest = 50
        sessions = await self.records.list(stored.AgentSession, RecordQuery(limit=newest))
        chats = await self.records.list(stored.Chat, RecordQuery(limit=newest))
        active = await self.records.list(
            stored.AgentSession,
            RecordQuery(among={"state": frozenset(stored.UNENDED_SESSION_STATES)}),
        )
        tasks = await self.records.list(stored.Task, RecordQuery(where={"state": IN_PROGRESS}))
        agents = await stored.AgentRecords(self.records).agents()
        who = _caller()
        keys = {one.task for one in sessions if one.task}
        named = (
            await self.records.list(stored.Task, RecordQuery(among={"key": frozenset(keys)}))
            if keys
            else []
        )
        by_task = {(one.project, one.key): one for one in named}

        running: dict[models_seen.ModelRef, int] = {}
        last_used: dict[models_seen.ModelRef, datetime] = {}
        window_refs: set[models_seen.ModelRef] = set()

        def touch(ref: models_seen.ModelRef, when: datetime | None = None) -> None:
            running.setdefault(ref, 0)
            last = last_used.get(ref)
            if when is not None and (last is None or when > last):
                last_used[ref] = when

        for session in sessions:
            if _session_task_shown(session, by_task, visibility) is None:
                continue
            for value in (session.model, session.switched_from):
                if value:
                    ref = models_seen.model_ref(value)
                    window_refs.add(ref)
                    touch(ref, session.updated_at)
        for chat in chats:
            if not _chat_visible(chat, who) or not chat.model:
                continue
            ref = models_seen.chat_ref(chat.model, chat.provider)
            window_refs.add(ref)
            touch(ref, chat.updated_at)

        by_agent: dict[str, list[stored.AgentSession]] = {}
        for session in active:
            by_agent.setdefault(session.agent, []).append(session)
        sessions_of = stored.SessionRecords(self.records)
        missing: set[str] = set()
        for agent in sorted(agents, key=lambda one: one.name):
            if (
                not visibility.full
                and agent.projects
                and not (visibility.projects & set(agent.projects))
            ):
                continue
            own = sorted(by_agent.get(agent.name, []), key=lambda one: one.created_at, reverse=True)
            current = sessions_of.current_or_waiting_in(own)
            model = current.model if current is not None and current.model else agent.model
            if agent.model:
                ref_agent = models_seen.model_ref(agent.model)
                touch(ref_agent)
                if ref_agent not in window_refs:
                    missing.add(agent.model)
            if model:
                ref_model = models_seen.model_ref(model)
                touch(ref_model)
                if current is not None:
                    touch(ref_model, current.updated_at)
            if not model:
                continue
            ref = models_seen.model_ref(model)
            assigned = [
                one
                for one in tasks
                if one.assignee == agent.name
                and one.state == IN_PROGRESS
                and (not one.project or visibility.reads(one.project))
                and visibility.reads_task(one)
            ]
            if assigned:
                running[ref] = running.get(ref, 0) + len(assigned)

        known_keys = set(keys)
        for value in sorted(missing):
            ref = models_seen.model_ref(value)
            found_sessions: list[stored.AgentSession] = []
            for field_name in ("model", "switched_from"):
                found_sessions.extend(
                    await self.records.list(
                        stored.AgentSession, RecordQuery(where={field_name: value}, limit=50)
                    )
                )
            new_keys = {one.task for one in found_sessions if one.task} - known_keys
            if new_keys:
                named_more = await self.records.list(
                    stored.Task, RecordQuery(among={"key": frozenset(new_keys)})
                )
                known_keys.update(new_keys)
                for task in named_more:
                    by_task[(task.project, task.key)] = task
            for session in found_sessions:
                if _session_task_shown(session, by_task, visibility) is not None:
                    touch(ref, session.updated_at)
            chat_queries = [RecordQuery(where={"model": value}, limit=50)]
            if (ref.name, ref.provider) != (value, ""):
                chat_queries.append(
                    RecordQuery(where={"model": ref.name, "provider": ref.provider}, limit=50)
                )
            for query in chat_queries:
                for chat in await self.records.list(stored.Chat, query):
                    if (
                        _chat_visible(chat, who)
                        and chat.model
                        and models_seen.chat_ref(chat.model, chat.provider) == ref
                    ):
                        touch(ref, chat.updated_at)

        rows = [
            ModelInUse(
                provider=ref.provider,
                name=ref.name,
                running=running.get(ref, 0),
                last_used=last_used.get(ref),
            )
            for ref in sorted(running, key=lambda one: (one.provider, one.name))
        ]
        return ModelsInUse(models=rows)

    async def model_activity(self, request: ModelActivityRequest) -> ModelActivity:
        """One model's activity: the open tasks of agents whose current model it is (`now`), and
        the recent tasks, chats and comment answers that used it, newest first. Never a
        transcript, a prompt or an answer: only each row's title and its link."""
        service = self._permission_service()
        if request.project is not None:
            await self._project_for_read(request.project, await self._read_filter())
        visibility = await _visibility_for(service)
        ref = models_seen.model_ref(request.model, request.provider)
        model_key = f"{ref.provider}/{ref.name}" if ref.provider else ref.name
        agents = await stored.AgentRecords(self.records).agents()
        tasks_in_progress = await self.records.list(
            stored.Task, RecordQuery(where={"state": IN_PROGRESS})
        )
        active = await self.records.list(
            stored.AgentSession,
            RecordQuery(among={"state": frozenset(stored.UNENDED_SESSION_STATES)}),
        )
        who = _caller()
        in_progress_by_key = {(one.project, one.key): one for one in tasks_in_progress}

        def visible_task(task: stored.Task) -> bool:
            if request.project is not None and task.project != request.project:
                return False
            if task.project and not visibility.reads(task.project):
                return False
            return visibility.reads_task(task)

        by_agent: dict[str, list[stored.AgentSession]] = {}
        for session in active:
            by_agent.setdefault(session.agent, []).append(session)
        sessions_of = stored.SessionRecords(self.records)
        now_rows: list[ModelActivityRow] = []
        now_keys: set[tuple[str, str]] = set()
        if request.kind in (None, "task"):
            for agent in sorted(agents, key=lambda one: one.name):
                if (
                    not visibility.full
                    and agent.projects
                    and not (visibility.projects & set(agent.projects))
                ):
                    continue
                own = sorted(
                    by_agent.get(agent.name, []), key=lambda one: one.created_at, reverse=True
                )
                current = sessions_of.current_or_waiting_in(own)
                model = current.model if current is not None and current.model else agent.model
                if not model or models_seen.model_ref(model) != ref:
                    continue
                assigned = [
                    one
                    for one in tasks_in_progress
                    if one.assignee == agent.name and one.state == IN_PROGRESS and visible_task(one)
                ]
                assigned_keys = frozenset(one.key for one in assigned)
                found_sessions = (
                    await self.records.list(
                        stored.AgentSession,
                        RecordQuery(
                            where={"agent": agent.name},
                            among={"task": assigned_keys},
                        ),
                    )
                    if assigned_keys
                    else []
                )
                open_sessions: dict[tuple[str, str], stored.AgentSession] = {}
                match_sessions: dict[tuple[str, str], stored.AgentSession] = {}
                for task in assigned:
                    matching_sessions = [
                        one
                        for one in found_sessions
                        if one.task == task.key and one.project in (task.project, "")
                    ]
                    opened = next(
                        (
                            one
                            for one in matching_sessions
                            if one.state in stored.UNENDED_SESSION_STATES
                        ),
                        None,
                    )
                    if opened is not None:
                        open_sessions[(task.project, task.key)] = opened
                    matched = next(
                        (one for one in matching_sessions if one.state is not SessionState.ENDED),
                        None,
                    )
                    if matched is None and matching_sessions:
                        matched = matching_sessions[0]
                    if matched is not None:
                        match_sessions[(task.project, task.key)] = matched
                for open_task in await self._open_tasks(
                    agent, assigned, sessions_by_task=open_sessions
                ):
                    task = in_progress_by_key.get((open_task.project, open_task.key))
                    if task is None or not visible_task(task):
                        continue
                    now_keys.add((open_task.project, open_task.key))
                    match = match_sessions.get((open_task.project, open_task.key))
                    now_rows.append(
                        ModelActivityRow(
                            kind="task",
                            title=task.title,
                            project=open_task.project,
                            key=open_task.key,
                            agent=agent.name,
                            state=open_task.state,
                            start=open_task.since,
                            turns=match.turns if match is not None else 0,
                            tokens=(match.tokens_in + match.tokens_out if match is not None else 0),
                            cost=match.cost if match is not None else None,
                        )
                    )

        needed = request.offset + request.limit
        page_size = max(needed, 50)
        item_cache: dict[tuple[OwnerKind, str, str], tuple[str, bool] | None] = {}
        rule = await self._rule()

        def project_ok(project: str) -> bool:
            if visibility.full:
                return True
            if visibility.read_filter is not None:
                return visibility.read_filter.allows(res.project(project))
            return visibility.reads(project)

        async def task_resource_ok(project: str, key: str) -> bool:
            task = await stored.TaskRecords(self.records).task(project, key)
            if task is None:
                return project_ok(project)
            if visibility.full:
                return True
            if visibility.read_filter is not None:
                return visibility.read_filter.allows(_task_resource_of(task))
            return visibility.reads(project)

        async def shown_item(run: stored.MentionRun) -> tuple[str, bool] | None:
            cache_key = (run.owner_kind, run.project, run.owner_key)
            if cache_key not in item_cache:
                found: tuple[str, bool] | None = None
                if run.owner_kind is OwnerKind.TASK:
                    task = await stored.TaskRecords(self.records).task(run.project, run.owner_key)
                    if task is not None:
                        found = (task.title, visibility.reads_task(task))
                elif run.owner_kind is OwnerKind.FEATURE:
                    feature = await stored.FeatureRecords(self.records).feature(
                        run.project, run.owner_key
                    )
                    if feature is not None:
                        allowed = visibility.full or (
                            visibility.read_filter.may_see(
                                _feature_resource_of(run.project, run.owner_key)
                            )
                            if visibility.read_filter is not None
                            else visibility.reads(run.project)
                        )
                        found = (feature.title, allowed)
                elif run.owner_kind is OwnerKind.QUESTION:
                    question = await stored.QuestionRecords(self.records).question(
                        run.project, run.owner_key
                    )
                    if question is not None:
                        allowed = (
                            await task_resource_ok(run.project, question.task)
                            if question.task
                            else project_ok(run.project)
                        )
                        await rule.learn([question.to])
                        found = (question.title, allowed and rule.sees_question(question))
                elif run.owner_kind is OwnerKind.ACTION:
                    action = await acted.ActionRecords(self.records).action(
                        run.project, run.owner_key
                    )
                    if action is not None:
                        key = action.task or action.after
                        allowed = (
                            await task_resource_ok(run.project, key)
                            if key
                            else project_ok(run.project)
                        )
                        await rule.learn([action.assignee])
                        found = (action.title, allowed and rule.sees_action(action))
                item_cache[cache_key] = found
            return item_cache[cache_key]

        by_task: dict[tuple[str, str], stored.Task] = {}
        known_keys: set[str] = set()
        candidates: list[tuple[datetime, ModelActivityRow]] = []
        source_exhausted = {
            "model": request.kind not in (None, "task"),
            "switched": request.kind not in (None, "task"),
            "chats": request.kind not in (None, "chat") or request.project is not None,
            "provider_chats": (
                request.kind not in (None, "chat")
                or request.project is not None
                or ref.provider == ""
            ),
            "mentions": request.kind not in (None, "comment"),
        }
        offsets = dict.fromkeys(source_exhausted, 0)
        visible_counts = dict.fromkeys(source_exhausted, 0)

        def add_row(created_at: datetime, row: ModelActivityRow) -> bool:
            if request.since is not None:
                when = row.end or row.start
                if when is None or when < request.since:
                    return False
            candidates.append((created_at, row))
            return True

        async def read_sessions(
            name: str, field: str, value_of: Callable[[stored.AgentSession], str]
        ) -> None:
            page = await self.records.list(
                stored.AgentSession,
                RecordQuery(
                    where={field: model_key},
                    limit=page_size,
                    offset=offsets[name],
                ),
            )
            if len(page) < page_size:
                source_exhausted[name] = True
            offsets[name] += len(page)
            new_keys = {one.task for one in page if one.task} - known_keys
            if new_keys:
                named = await self.records.list(
                    stored.Task, RecordQuery(among={"key": frozenset(new_keys)})
                )
                known_keys.update(new_keys)
                for task in named:
                    by_task[(task.project, task.key)] = task
            for session in page:
                shown = _session_task_shown(session, by_task, visibility)
                if shown is None:
                    continue
                shown_project, shown_title = shown
                if request.project is not None and shown_project != request.project:
                    continue
                if (shown_project, session.task) in now_keys:
                    continue
                value = value_of(session)
                if not value or models_seen.model_ref(value) != ref:
                    continue
                ended = session.state in (
                    SessionState.ENDED,
                    SessionState.FAILED,
                    SessionState.LIMITED,
                )
                end = (
                    (session.switched_at or session.updated_at)
                    if name == "switched"
                    else (session.updated_at if ended else None)
                )
                row = ModelActivityRow(
                    kind="task",
                    title=shown_title,
                    project=shown_project,
                    key=session.task,
                    agent=session.agent,
                    state=session.state.value,
                    start=session.created_at,
                    end=end,
                    turns=session.turns,
                    tokens=session.tokens_in + session.tokens_out,
                    cost=session.cost,
                )
                if add_row(session.created_at, row):
                    visible_counts[name] += 1

        def chat_row(chat: stored.Chat) -> ModelActivityRow | None:
            if (
                not _chat_visible(chat, who)
                or not chat.model
                or models_seen.chat_ref(chat.model, chat.provider) != ref
            ):
                return None
            ended = chat.state in (SessionState.ENDED, SessionState.FAILED)
            return ModelActivityRow(
                kind="chat",
                title=chat.title,
                project="",
                key=str(chat.id),
                agent=chat.owner,
                state=chat.state.value,
                start=chat.created_at,
                end=chat.updated_at if ended else None,
                turns=chat.turns,
                tokens=chat.tokens_in + chat.tokens_out,
                cost=chat.cost,
            )

        async def mention_row(run: stored.MentionRun) -> ModelActivityRow | None:
            if (
                not run.model.model
                or models_seen.model_ref(run.model.model, run.model.provider or None) != ref
                or not visibility.reads(run.project)
                or (request.project is not None and run.project != request.project)
            ):
                return None
            shown = await shown_item(run)
            if shown is None or not shown[1]:
                return None
            title, _ = shown
            return ModelActivityRow(
                kind="comment",
                title=title,
                project=run.project,
                key=run.owner_key,
                agent=run.asked_by,
                state=run.state.value,
                start=run.started_at,
                end=run.ended_at,
                turns=1,
                tokens=(run.tokens_in or 0) + (run.tokens_out or 0),
                cost=run.cost_usd,
            )

        while True:
            progressed = False
            if not source_exhausted["model"] and visible_counts["model"] < needed:
                progressed = True
                await read_sessions("model", "model", lambda one: one.model)
            if not source_exhausted["switched"] and visible_counts["switched"] < needed:
                progressed = True
                await read_sessions("switched", "switched_from", lambda one: one.switched_from)
            if not source_exhausted["chats"] and visible_counts["chats"] < needed:
                progressed = True
                page = await self.records.list(
                    stored.Chat,
                    RecordQuery(
                        where={"model": model_key},
                        limit=page_size,
                        offset=offsets["chats"],
                    ),
                )
                if len(page) < page_size:
                    source_exhausted["chats"] = True
                offsets["chats"] += len(page)
                for chat in page:
                    row = chat_row(chat)
                    if row is not None and add_row(chat.created_at, row):
                        visible_counts["chats"] += 1
            if not source_exhausted["provider_chats"] and visible_counts["provider_chats"] < needed:
                progressed = True
                page = await self.records.list(
                    stored.Chat,
                    RecordQuery(
                        where={"model": ref.name, "provider": ref.provider},
                        limit=page_size,
                        offset=offsets["provider_chats"],
                    ),
                )
                if len(page) < page_size:
                    source_exhausted["provider_chats"] = True
                offsets["provider_chats"] += len(page)
                for chat in page:
                    row = chat_row(chat)
                    if row is not None and add_row(chat.created_at, row):
                        visible_counts["provider_chats"] += 1
            if not source_exhausted["mentions"] and visible_counts["mentions"] < needed:
                progressed = True
                mention_where = {"model_key": model_key}
                if request.project is not None:
                    mention_where["project"] = request.project
                mention_query = RecordQuery(
                    where=mention_where,
                    limit=page_size,
                    offset=offsets["mentions"],
                )
                page = await self.records.list(stored.MentionRun, mention_query)
                if len(page) < page_size:
                    source_exhausted["mentions"] = True
                offsets["mentions"] += len(page)
                for run in page:
                    row = await mention_row(run)
                    if row is not None and add_row(run.created_at, row):
                        visible_counts["mentions"] += 1
            if not progressed:
                break

        if request.kind is not None:
            candidates = [(at, row) for at, row in candidates if row.kind == request.kind]
        candidates.sort(key=lambda pair: (pair[0], pair[1].kind, pair[1].key), reverse=True)
        rows = [row for _, row in candidates]
        page_rows = rows[request.offset : request.offset + request.limit]
        all_chats = who is None or who.is_owner or who.is_hub_admin
        if (
            not now_keys
            and visibility.full
            and request.project is None
            and request.since is None
            and request.kind in ("task", "chat")
            and (request.kind == "task" or all_chats)
        ):
            total = 0
            if request.kind in (None, "task"):
                total += await self.records.count(
                    stored.AgentSession, RecordQuery(where={"model": model_key})
                )
                total += await self.records.count(
                    stored.AgentSession, RecordQuery(where={"switched_from": model_key})
                )
            if request.kind in (None, "chat"):
                total += await self.records.count(
                    stored.Chat, RecordQuery(where={"model": model_key})
                )
                if ref.provider != "":
                    total += await self.records.count(
                        stored.Chat,
                        RecordQuery(where={"model": ref.name, "provider": ref.provider}),
                    )
        else:
            if all(source_exhausted.values()):
                total = len(rows)
            else:
                total = (
                    request.offset + len(page_rows) + (1 if len(page_rows) == request.limit else 0)
                )
        now_rows.sort(
            key=lambda row: (row.start or datetime.min.replace(tzinfo=UTC), row.key), reverse=True
        )
        return ModelActivity(
            now=now_rows,
            recent=page_rows,
            total=total,
            offset=request.offset,
            limit=request.limit,
        )

    async def get_agent(self, request: GetAgentRequest) -> AgentInfo:
        """One agent, with its queue, its current session and the agents that report to it.

        Its usage line is the one `orch_usage` gives (27.14): the same per-provider health and
        the same account-wide `left`, so the two never disagree."""
        found = await self._require_agent(request.name)
        visibility = await _visibility_for(self._permission_service())
        if not visibility.full:
            current = await stored.SessionRecords(self.records).current(found.name)
            if current is not None and current.task and visibility.reads(current.project):
                worked = await stored.TaskRecords(self.records).task(current.project, current.task)
                if worked is not None and not visibility.reads_task(worked):
                    raise DoesNotExist(
                        f"There is nothing called {request.name!r} here",
                        hint="It may not exist, or you may not see it.",
                        hidden=True,
                    )
        service = self.service
        lines: dict[str, str] = {}
        if service is not None:
            shapes = [
                as_shape(Agent, one) for one in await stored.AgentRecords(self.records).agents()
            ]
            health_for, connection_for, problem_for = await self._provider_healths(service, shapes)
            rows = await usage_of_all(
                self.records,
                shapes,
                health_for=health_for,
                connection_for=connection_for,
                problem_for=problem_for,
                allowance_for={one.name: allowance_of(self.settings, one.model) for one in shapes},
                clock=self.clock,
            )
            lines = {
                one.agent: ("" if one.line == "nothing to measure" else one.line) for one in rows
            }
        return await self._agent_info(found, line=lines.get(found.name, ""))

    async def usage(self, request: UsageRequest, *, service: UDLService) -> UsageList:
        """What each agent has left (27.14): a paid key's money, or a free model's requests
        today with its reset. Never the key itself."""
        agents = await stored.AgentRecords(self.records).agents()
        if request.agent is not None:
            agents = [one for one in agents if one.name == request.agent]
        if not agents:
            return UsageList()
        shapes = [as_shape(Agent, one) for one in sorted(agents, key=lambda one: one.name)]
        health_for, connection_for, problem_for = await self._provider_healths(service, shapes)
        rows = await usage_of_all(
            self.records,
            shapes,
            health_for=health_for,
            connection_for=connection_for,
            problem_for=problem_for,
            allowance_for={one.name: allowance_of(self.settings, one.model) for one in shapes},
            clock=self.clock,
        )
        await self._usage_alerts(rows)
        totals: dict[str, Decimal] = {}
        for shape, row in zip(shapes, rows, strict=True):
            name = connection_for.get(provider_of(shape.model), "")
            spent = row.paid.spent_today if row.paid is not None else None
            if name and spent is not None and name not in totals:
                totals[name] = spent  # (the key's figure, once per connection, not per agent)
        return UsageList(items=rows, totals=totals)

    async def _usage_alerts(self, rows: list[AgentUsage]) -> None:
        """Publish a crossing (27.15): `orch.usage.low`/`orch.usage.out` once, when an agent's
        state changes into `low` or `out`, and a To action for a low paid key (once per key per
        cap). A return to `ok` is recorded without an event. `unknown` (27.17) is not knowing,
        not `out`: it publishes nothing, raises no action, and is not saved over the last known
        state."""
        service = self.service
        if service is None:
            return
        alerts = UsageAlertRecords(self.records)
        events = AppEvents(service.bus, self.name, self.event_types())
        for row in rows:
            if row.state == "unknown":
                continue
            last = await alerts.get(row.agent)
            if last is not None and last.usage_state == row.state:
                continue
            await alerts.save(
                UsageAlert(agent=row.agent, usage_state=row.state, at=self.clock.now())
            )
            # (The dedupe key names the crossing, not the state: an agent that goes low, ok,
            # low again publishes twice — the bus drops a repeated (type, key) for good.)
            at = self.clock.now()
            if row.state == "low":
                await events.emit(
                    USAGE_LOW.name,
                    USAGE_LOW.data(agent=row.agent, line=row.line),
                    dedupe_key=f"{row.agent}:low:{at:%Y-%m-%dT%H:%M:%S.%f}",
                )
                await self._raise_cap(row)
            elif row.state == "out":
                await events.emit(
                    USAGE_OUT.name,
                    USAGE_OUT.data(agent=row.agent, line=row.line),
                    dedupe_key=f"{row.agent}:out:{at:%Y-%m-%dT%H:%M:%S.%f}",
                )
                await self._raise_cap(row)

    async def _raise_cap(self, row: AgentUsage) -> None:
        """The To action a low paid key raises (27.15): "Raise the cap for <key> (limit $N)",
        once per key per cap (the title names both, so a new limit raises a new one)."""
        paid = row.paid
        if paid is None or paid.limit is None or paid.left is None:
            return
        # (Only the key's own money: a harness limit is `out` with a healthy key, and its
        # remedy is the harness's, not a cap.)
        if paid.left > paid.limit * Decimal(str(LOW_RATIO)):
            return
        title = f"Raise the cap for {paid.connection or row.agent} (limit ${paid.limit})"
        # (Once per key per cap: the title names the key and the cap, so a new limit is a new
        # action and a repeat read is not. The text is the line the owner reads.)
        open_one = await self.records.list(
            stored.HumanAction, RecordQuery(where={"state": ActionState.OPEN})
        )
        if any(one.title == title for one in open_one):
            return
        project = await stored.AgentRecords(self.records).agent(row.agent)
        name = project.projects[0] if project is not None and project.projects else None
        if name is None:
            first = await self.records.list(stored.Project, RecordQuery())
            if not first:
                return
            name = first[0].name
        await acted.set_action(
            acted.ActionRecords(self.records),
            project=name,
            title=title,
            text=row.line,
            when=ActionWhen.NOW,
            after=None,
            task=None,
            assignee=None,
        )

    async def _provider_healths(
        self, service: UDLService, agents: list[Agent]
    ) -> tuple[dict[str, ProviderHealth | None], dict[str, str], dict[str, str]]:
        """The provider health, udl connection name and problem (27.17) for each provider prefix
        the agents name (27.14/27.15): one read per prefix, and the connection the key is named
        by."""
        health: dict[str, ProviderHealth | None] = {}
        connection: dict[str, str] = {}
        problem: dict[str, str] = {}
        for prefix in sorted({provider_of(one.model) for one in agents}):
            found = await self._provider_health(service, model=prefix)
            health[prefix] = found[0] if found is not None else None
            connection[prefix] = found[1] if found is not None else ""
            problem[prefix] = found[2] if found is not None else ""
        return health, connection, problem

    async def _provider_health(
        self, service: UDLService, *, model: str = ""
    ) -> tuple[ProviderHealth | None, str, str] | None:
        """The enabled AI provider connection's `health()` (27.14): what the account's key has.
        The connection is the one whose name is `model`'s provider prefix (`openrouter-ds-a/…`
        → `openrouter-ds-a`), else the one whose plugin is, else the first enabled one (a model
        with no prefix, or one that names no connection, runs the runner's default). None when
        udl has no provider set up, or it does not answer — a provider that is down is not this
        call's failure (its own health operation says so).

        When the connection cannot be read at all, its name and why are returned so usage says
        so (27.17); only a missing key says where to set it. The same problem of one connection is
        logged once, and again only after it was fine or the problem changed."""
        connections = await service.db.list_records(AIProviderConnection, RecordQuery())
        connection = pick_connection(connections, provider_of(model))
        if connection is None:
            return None
        secrets: list[str] = []
        try:
            provider = service.registry.get(AI, connection.plugin)
            options = await load_secrets(
                provider.options_model.model_validate(connection.options),
                service.secrets,
            )
            secrets = _secret_values(options)
            service.require_local_for(provider, options)
            made = provider(options, http=service.http, clock=self.clock)
            health = await made.health()
            if health.ok:
                self._provider_problems.pop(connection.name, None)
                return health, connection.name, ""
            why = "; ".join(health.problems) or health.detail or "it did not answer"
            problem = self._provider_problem(connection, why, secrets=secrets)
            self._note_provider_problem(connection.name, problem)
            return None, connection.name, problem
        except (UDLError, PluginError, ValidationError, SecretStoreError) as error:
            missing_key = isinstance(error, MissingSecretError)
            problem = self._provider_problem(
                connection, error, missing_key=missing_key, secrets=secrets
            )
            self._note_provider_problem(connection.name, problem)
            return None, connection.name, problem

    def _note_provider_problem(self, name: str, problem: str) -> None:
        """Log `problem` for connection `name` once until it is fine again or the problem
        changes (27.17)."""
        if self._provider_problems.get(name) != problem:
            log.warning("orch could not read the provider %s: %s", name, problem)
            self._provider_problems[name] = problem

    def _provider_problem(
        self,
        connection: AIProviderConnection,
        error: Exception | str,
        *,
        missing_key: bool = False,
        secrets: Sequence[str] = (),
    ) -> str:
        """Why `connection` could not be read (27.17): a missing key says plainly where to set
        it; anything else says what happened and nothing about a key, with the provider's error
        text redacted of its key and URL tokens."""
        if missing_key:
            return (
                f"udl has no key for {connection.name}; set it in AI, Add or change an AI provider"
            )
        text = _redact_provider_text(str(error), secrets)
        return f"udl cannot read the provider {connection.name}: {text}"

    async def _maker_who(self) -> tuple[str | None, str | None]:
        """The agent making a change, and the person behind it (None for the server's owner)."""
        who = _caller()
        agent_name = (
            who.name if who is not None and who.kind is principals.PrincipalKind.AGENT else None
        )
        return agent_name, self._maker_handle()

    def _maker_key(self) -> str | None:
        """Who made an agent, as `agent:NAME`, `user:HANDLE`, `chat:ID` or `automation:NAME`."""
        who = _caller()
        if who is None:
            return None
        if who.kind is principals.PrincipalKind.AGENT:
            return res.agent(who.name)
        if who.kind is principals.PrincipalKind.CHAT:
            return f"chat:{who.chat if who.chat is not None else who.name}"
        if who.kind is principals.PrincipalKind.SYSTEM or (
            who.kind is principals.PrincipalKind.OWNER and who.roles is not None
        ):
            from udl.automations.events import current_run

            run = current_run.get()
            name = run.action if run is not None else who.name
            return f"automation:{name}"
        if who.kind is principals.PrincipalKind.OWNER and who.roles is None:
            return "user:owner"
        if who.kind is principals.PrincipalKind.USER:
            return f"user:{who.name}"
        return f"{who.kind}:{who.name}"

    async def _maker_statements(self) -> list[Statement]:
        """The statements the maker holds, for checking that it hands on no more than it has."""
        from udl.core.service import operation_workspace
        from udl.people.grants import statements_for

        service = self.service
        if service is None:
            return []
        who = _caller()
        if who is None or (who.kind is principals.PrincipalKind.OWNER and who.roles is None):
            return [Statement(effect="allow", permissions=("*",), resources=("*",))]
        try:
            return list(
                await statements_for(
                    who,
                    operation_workspace(service),
                    hub=service.hub_db,
                    db=service.db,
                    registry=service.registry,
                )
            )
        except UDLError, PluginError:
            return []

    async def _maker_ceiling(self) -> list[Statement] | None:
        """The owner's ceiling on the maker, or None when the caller has no ceiling."""
        from udl.core.service import operation_workspace
        from udl.people.grants import ceiling_for

        service = self.service
        if service is None:
            return None
        who = _caller()
        if who is None:
            return None
        try:
            found = await ceiling_for(
                who,
                operation_workspace(service),
                hub=service.hub_db,
                db=service.db,
                registry=service.registry,
            )
        except UDLError, PluginError:
            return []
        return list(found) if found is not None else None

    def _permission_names(self) -> list[str]:
        """The permission names a needed statement's patterns are checked against."""
        from udl.people.permissions import AREAS, NAMED_PERMISSIONS

        names = {info.name for info in NAMED_PERMISSIONS}
        areas = set(AREAS)
        service = self.service
        if service is not None:
            from udl.people.permissions import catalogue

            with contextlib.suppress(UDLError, PluginError):
                names.update(catalogue(service.operations))
                return sorted(names)
        for area in (*areas, "orch", "github", "downloads"):
            for action in ("read", "write", "admin"):
                names.add(f"{area}.{action}")
        return sorted(names)

    async def _role_statements_of(self, name: str) -> list[Statement] | None:
        if self.service is not None:
            with contextlib.suppress(DoesNotExist, UDLError, PluginError):
                return list(await self.service.roles().get_role_statements(name))
        from udl.people.permissions import workspace_statements

        found = workspace_statements(name)
        return list(found) if found else None

    @staticmethod
    def _maker_covers(
        held: Sequence[Statement],
        permission: str,
        resource: str,
        *,
        check_denies: bool = True,
    ) -> bool:
        from udl.people.policy import matches_permission
        from udl.people.resources import overlaps

        if check_denies:
            for statement in held:
                if statement.effect != "deny":
                    continue
                if not any(
                    matches_permission(pattern, permission, "deny")
                    for pattern in statement.permissions
                ):
                    continue
                if any(overlaps(pattern, resource) for pattern in statement.resources):
                    return False
        return evaluate(held, permission, resource).allowed

    def _hand_on_allowed(
        self,
        needed: Statement,
        maker: Sequence[Statement],
        ceiling: Sequence[Statement] | None,
        universe: Sequence[str],
    ) -> bool:
        from udl.people.policy import matches_permission

        if needed.effect == "deny":
            return True
        for pattern in needed.permissions:
            names = [name for name in universe if matches_permission(pattern, name, "allow")]
            if not names:
                names = [pattern]
            for permission in names:
                for resource in needed.resources:
                    if not self._maker_covers(maker, permission, resource):
                        return False
                    if ceiling is not None and not self._maker_covers(
                        ceiling, permission, resource
                    ):
                        return False
        return True

    async def _may_hand_on_roles(
        self,
        maker: list[Statement],
        roles: Sequence[str],
        ceiling: list[Statement] | None = None,
    ) -> None:
        universe = self._permission_names()
        for name in roles:
            statements = await self._role_statements_of(name)
            if statements is None:
                raise NotAllowed(
                    f"There is no role called {name!r}",
                    hint="Use one of the roles there are.",
                )
            for needed in statements:
                if not self._hand_on_allowed(needed, maker, ceiling, universe):
                    raise NotAllowed(
                        f"You cannot give the role {name!r}: it holds more than you have",
                        hint="Only a role whose every statement you hold yourself can be "
                        "handed on.",
                    )

    @staticmethod
    def _same_provider(first: str, second: str) -> bool:
        if first == second:
            return True
        if not first or not second:
            return False
        return first.split("/", 1)[0] == second.split("/", 1)[0]

    async def _may_use_example(
        self,
        example: stored.Agent,
        agent_maker: str | None,
        maker_handle: str | None,
        *,
        parents: Mapping[str, str | None] | None = None,
    ) -> bool:
        if agent_maker is not None:
            if example.name == agent_maker or example.made_by == res.agent(agent_maker):
                return True
            if parents is not None:
                return _has_above(parents, agent_maker, example.name)
            return await in_subtree(stored.AgentRecords(self.records), agent_maker, example.name)
        if maker_handle is None:
            return example.owner is None
        return example.owner == maker_handle

    async def set_agent(self, request: SetAgentRequest) -> Agent:
        """Create or edit an agent, by its name: what is not given is kept, a new one needs a
        title and a runner, and `manager: ""` makes it report to the humans (62.14).

        Anyone with `orch.agents` may do this, within what it holds itself: a maker without
        `orch.admin` can only use `like` on itself, one below it or one of its own; it cannot
        hand on a role or a project it does not hold, cannot change the machine, harness,
        options, model connection or limits, cannot edit itself or one above it, and is
        counted against `agents_per_maker`. A hub admin or the server's owner is not bound
        by those limits."""
        agents = stored.AgentRecords(self.records)
        original = await agents.agent(request.name)
        free = await self._caller_is_free_maker()
        admin = self._caller_is_admin_or_owner()
        maker_key = self._maker_key()
        agent_maker_name, maker_handle = await self._maker_who()
        agent_maker = await agents.agent(agent_maker_name) if agent_maker_name is not None else None
        if original is not None:
            await self._may_control_agent(original)
            if agent_maker_name is not None and original.name == agent_maker_name:
                raise NotAllowed(
                    f"{original.name!r} cannot edit itself",
                    hint="An agent cannot raise its own rights, limits or options.",
                )
        example: stored.Agent | None = None
        if request.like is not None:
            example = await agents.agent(request.like)
            if example is None or (
                not free
                and not await self._may_use_example(example, agent_maker_name, maker_handle)
            ):
                if free and example is None:
                    raise DoesNotExist(
                        f"There is no agent {request.like!r}",
                        hint="List the agents to see their names.",
                    )
                raise NotAllowed(
                    "There is no agent you may use as a model",
                    hint="A maker without `orch.admin` may use itself, one below it or one "
                    "of its own.",
                )
        given = request.model_dump(exclude={"name", "manager", "owner", "like"}, exclude_none=True)
        if example is not None:
            for field in (
                "runner",
                "runner_options",
                "model",
                "fallbacks",
                "fallback_after",
                "fallback_retry",
                "host",
                "max_nudges",
                "max_open_tasks",
            ):
                if field not in given:
                    given[field] = getattr(example, field)
            if original is None:
                if "brief" not in given:
                    given["brief"] = example.brief
                if "projects" not in given:
                    given["projects"] = list(example.projects)
        from udl.people.permissions import BUILT_IN_ROLES, agent_access_roles
        from udl.plugins.apps.orch.agents import powers_for_access

        effective_role = request.role or (
            AgentRole(given["role"])
            if original is None and given.get("role") is not None
            else (original.role if original is not None else AgentRole.IMPLEMENTER)
        )
        effective_manages = (
            request.manages
            if request.manages is not None
            else (
                original.manages
                if original is not None
                else ManagerPowers.model_validate(given["manages"])
                if given.get("manages") is not None
                else ManagerPowers()
            )
        )
        built_in_agent_roles = {name for name in BUILT_IN_ROLES if name.startswith("agent-")}
        if request.access is not None:
            access = list(request.access)
            known = set(BUILT_IN_ROLES)
            if self.service is not None:
                with contextlib.suppress(UDLError, PluginError):
                    known.update(role.name for role in await self.service.roles().list_roles())
            unknown = [name for name in access if name not in known]
            if unknown:
                raise NotAllowed(
                    f"There is no role called {unknown[0]!r}",
                    hint="Use one of the roles there are: " + ", ".join(sorted(known)) + ".",
                )
            given["access"] = access
            given["manages"] = powers_for_access(access)
        elif original is not None and (
            (request.role is not None and request.role != original.role)
            or (request.manages is not None and request.manages != original.manages)
        ):
            access = list(
                agent_access_roles(
                    str(effective_role),
                    tuple(
                        power
                        for power in ("assign", "answer", "review", "plan", "agents")
                        if getattr(effective_manages, power)
                    ),
                )
            )
            if original.access is not None:
                kept = [name for name in original.access if name not in built_in_agent_roles]
                access = kept + access
            given["access"] = access
            given["manages"] = powers_for_access(access)
        owner_given = request.owner is not None
        new_owner: str | None = None
        if owner_given:
            new_owner = request.owner or None
            if new_owner == "owner":
                new_owner = None
            if new_owner is not None:
                await self._check_owner(new_owner)
        maker = maker_handle
        owner_changed = False
        merged_model = (
            (request.model or "")
            if original is None
            else (original.model if request.model is None else request.model)
        )
        if example is not None and original is None:
            merged_model = request.model or example.model
        merged_fallbacks = (
            (request.fallbacks or [])
            if original is None
            else (original.fallbacks if request.fallbacks is None else request.fallbacks)
        )
        if example is not None and original is None:
            merged_fallbacks = (
                request.fallbacks if request.fallbacks is not None else example.fallbacks
            )
        if merged_model and merged_model in merged_fallbacks:
            raise ConfigError(
                f"The model {merged_model!r} cannot also be one of {request.name!r}'s fallbacks"
            )
        if original is None:
            if given.get("title") is None or given.get("runner") is None:
                raise NotAllowed(
                    f"{request.name!r} is a new agent, so it needs a title and a runner",
                    hint="Set both: a runner is what starts its sessions (e.g. claude-code).",
                )
            if owner_given:
                if new_owner is None:
                    self._require_server_owner(
                        f"Only the server's owner may give {request.name!r} to the server's owner"
                    )
                elif not admin and new_owner != maker:
                    raise NotAllowed(
                        f"Only a hub admin or the server's owner may give {request.name!r} "
                        "to somebody else",
                        hint="Leave `owner` out to make it yours, or ask a hub admin.",
                    )
                given["owner"] = new_owner
            elif maker is not None:
                given["owner"] = maker
            if "access" not in given:
                access = list(
                    agent_access_roles(
                        str(effective_role),
                        tuple(
                            power
                            for power in ("assign", "answer", "review", "plan", "agents")
                            if getattr(effective_manages, power)
                        ),
                    )
                )
                given["access"] = access
                given["manages"] = powers_for_access(access)
            given["made_by"] = maker_key
            found = stored.Agent(name=request.name, **given)
            was_new = True
        else:
            was_new = False
            if owner_given and new_owner != original.owner:
                if new_owner is None:
                    self._require_server_owner(
                        f"Only the server's owner may give {original.name!r} to the server's owner"
                    )
                elif not admin:
                    raise NotAllowed(
                        f"Only a hub admin or the server's owner may change the owner of "
                        f"{original.name!r}",
                        hint="The owner of an agent cannot give it away: it acts with its "
                        "owner's rights.",
                    )
                owner_changed = True
                given["owner"] = new_owner
            found = original.model_copy(update=given)
        if request.manager is not None:
            found = found.model_copy(update={"manager": request.manager or None})
        if not free:
            allowed_fields = {
                "name",
                "like",
                "owner",
                "title",
                "runner",
                "runner_options",
                "model",
                "fallbacks",
                "fallback_after",
                "fallback_retry",
                "host",
                "role",
                "access",
                "manager",
                "manages",
                "projects",
                "brief",
                "max_nudges",
                "max_open_tasks",
                "enabled",
                "paused",
            }
            for field in SetAgentRequest.model_fields:
                if field not in allowed_fields and getattr(request, field) is not None:
                    raise NotAllowed(
                        f"Only a hub admin or the server's owner may set {field}",
                        hint="Ask a hub admin, or leave that field out.",
                    )
            if example is None:
                for field in (
                    "host",
                    "runner",
                    "runner_options",
                    "fallbacks",
                    "fallback_after",
                    "fallback_retry",
                ):
                    wanted = getattr(request, field)
                    if wanted is not None and (
                        original is None or wanted != getattr(original, field)
                    ):
                        raise NotAllowed(
                            f"Only a hub admin or the server's owner may set {field}",
                            hint="Use `like` on an agent you may use, or ask a hub admin.",
                        )
            else:
                for field in (
                    "host",
                    "runner",
                    "runner_options",
                    "fallbacks",
                    "fallback_after",
                    "fallback_retry",
                ):
                    wanted = getattr(request, field)
                    if wanted is not None and wanted != getattr(example, field):
                        raise NotAllowed(
                            f"Only a hub admin or the server's owner may change {field}",
                            hint="Use `like` on an agent you may use, or ask a hub admin.",
                        )
            baseline = example if example is not None else original
            if (
                request.model is not None
                and baseline is not None
                and not self._same_provider(baseline.model, request.model)
            ):
                raise NotAllowed(
                    "Only a model of the same provider connection may be chosen",
                    hint="Use `like` on an agent you may use, or ask a hub admin.",
                )
            # Its place in the tree: below its maker when that supervises, else below the
            # maker's own supervisor.
            allowed_managers: set[str | None]
            if agent_maker is not None:
                if agent_maker.role == AgentRole.MANAGER:
                    allowed_managers = {agent_maker.name}
                else:
                    allowed_managers = {agent_maker.manager}
            elif maker is not None:
                allowed_managers = {None} | {
                    one.name
                    for one in await agents.agents()
                    if one.owner == maker and one.name != found.name
                }
            else:
                allowed_managers = {None}
            if request.manager is not None:
                wanted_manager = request.manager or None
                if wanted_manager not in allowed_managers:
                    raise NotAllowed(
                        "You cannot place an agent there",
                        hint="A maker without `orch.admin` places it below itself when it "
                        "supervises, else below its own supervisor.",
                    )
            elif was_new:
                found = found.model_copy(
                    update={
                        "manager": next(iter(allowed_managers))
                        if len(allowed_managers) == 1
                        else None
                    }
                )
            # Rights: only roles whose every statement the maker holds itself.
            maker_statements = await self._maker_statements()
            ceiling = await self._maker_ceiling()
            await self._may_hand_on_roles(maker_statements, found.access or [], ceiling)
            # Projects: ones named by the caller must all be allowed; ones taken over from
            # `like` or the maker are narrowed to the maker's own.
            narrowed_projects = await self._narrow_maker_projects(
                agent_maker, found.projects, explicit=request.projects is not None
            )
            if narrowed_projects != found.projects:
                found = found.model_copy(update={"projects": narrowed_projects})
            maker_tasks, maker_nudges = await self._maker_limits(agents, agent_maker)
            if original is None or found.max_open_tasks != original.max_open_tasks:
                limit_tasks = _smallest_limit(
                    baseline.max_open_tasks if baseline is not None else None, maker_tasks
                )
                if limit_tasks is not None and found.max_open_tasks > limit_tasks:
                    raise NotAllowed(
                        f"max_open_tasks {found.max_open_tasks} is more than {limit_tasks}",
                        hint="Not above the agent it is like, its maker, or the makers above it.",
                    )
            if original is None or found.max_nudges != original.max_nudges:
                limit_nudges = _smallest_limit(
                    baseline.max_nudges if baseline is not None else None, maker_nudges
                )
                if limit_nudges is not None and found.max_nudges > limit_nudges:
                    raise NotAllowed(
                        f"max_nudges {found.max_nudges} is more than {limit_nudges}",
                        hint="Not above the agent it is like, its maker, or the makers above it.",
                    )
        if owner_changed:
            # (Delete the old owner's tokens before saving: if that fails, the owner stays as it
            # was. The old owner could issue a token in between, so delete them again after.)
            await agents.tokens.delete_for(found.name)
            if self.service is not None:
                with contextlib.suppress(UDLError, PluginError):
                    await self.service.secrets.delete(secret_ref(found.name))
        if was_new and not free and maker_key is not None and not maker_key.startswith("user:"):
            count_limit = self.settings.agents_per_maker
            if count_limit > 0:
                chain = await self._maker_chain(agents, maker_key)
                if chain:
                    async with self._making_lock:
                        chain = await self._maker_chain(agents, maker_key)
                        for key in chain:
                            made = await self._agents_made_by(agents, key)
                            if len(made) >= count_limit:
                                raise NotAllowed(
                                    f"{key!r} has already made {len(made)} agents (at most "
                                    f"{count_limit} by `agents_per_maker`)",
                                    hint="Only the server's owner or a hub admin can change "
                                    "`agents_per_maker`, or remove one of the agents it made.",
                                )
                        saved = await agents.save_agent(found)
                else:
                    saved = await agents.save_agent(found)
            else:
                saved = await agents.save_agent(found)
        else:
            saved = await agents.save_agent(found)
        if owner_changed:
            await agents.tokens.delete_for(saved.name)
            if self.service is not None:
                with contextlib.suppress(UDLError, PluginError):
                    await self.service.secrets.delete(secret_ref(saved.name))
        await self._agent_changed(saved.name, by=agent_maker_name or maker, person=maker)
        return as_shape(Agent, saved)

    def _maker_handle(self) -> str | None:
        """The handle of the person making a call, through an agent's or chat's token: the
        person behind the caller, or None for the server's owner."""
        who = _caller()
        while (
            who is not None
            and who.kind
            in (
                principals.PrincipalKind.SYSTEM,
                principals.PrincipalKind.AGENT,
                principals.PrincipalKind.CHAT,
            )
            and who.on_behalf_of is not None
        ):
            who = who.on_behalf_of
        if who is None or who.is_owner:
            return None
        if who.kind is principals.PrincipalKind.USER:
            return who.name
        return None

    def _caller_is_admin_or_owner(self) -> bool:
        """Whether the caller (not an agent or a chat) is a hub admin or the server's owner."""
        who = _behind(_caller())
        if who is None:
            return True
        if who.kind is principals.PrincipalKind.OWNER:
            return who.roles is None
        return who.kind is principals.PrincipalKind.USER and who.hub_admin

    async def _caller_is_free_maker(self) -> bool:
        """Whether the caller may make agents without a maker's bounds: `orch.admin` on the
        workspace by the usual check, with an unlimited credential (or one with `admin`).
        A chat is always bound."""
        who = _caller()
        if who is None:
            return True
        if who.kind is principals.PrincipalKind.CHAT:
            return False
        if who.scopes is not None and "admin" not in who.scopes:
            return False
        if who.kind is principals.PrincipalKind.OWNER:
            return who.roles is None
        service = self.service
        if service is None:
            return who.is_hub_admin
        found = await readable_for(service, "orch.admin")
        return found.allows(WORKSPACE)

    async def _maker_limits(
        self, agents: stored.AgentRecords, agent_maker: stored.Agent | None
    ) -> tuple[int | None, int | None]:
        """The smallest `max_open_tasks` and `max_nudges` of `agent_maker` and every agent
        above it in `made_by`: the most it may hand on. None means no limit."""
        if agent_maker is None:
            return None, None
        tasks: list[int] = []
        nudges: list[int] = []
        seen: set[str] = set()
        here: stored.Agent | None = agent_maker
        while here is not None and here.name not in seen:
            seen.add(here.name)
            if here.max_open_tasks not in (None, 0):
                tasks.append(here.max_open_tasks)
            if here.max_nudges not in (None, 0):
                nudges.append(here.max_nudges)
            made_by = here.made_by
            if made_by is None or not made_by.startswith("agent:"):
                break
            here = await agents.agent(made_by[len("agent:") :])
        return _smallest_limit(*tasks), _smallest_limit(*nudges)

    async def _maker_chain(self, agents: stored.AgentRecords, key: str) -> list[str]:
        """The maker keys whose `agents_per_maker` limits a new agent by `key` counts under:
        `key` itself and every agent, chat or automation above it in `made_by` (persons are
        not counted)."""
        if key.startswith("user:"):
            return []
        chain = [key]
        current = key
        seen: set[str] = {key}
        while current.startswith("agent:"):
            name = current[len("agent:") :]
            found = await agents.agent(name)
            if found is None or found.made_by is None:
                break
            parent = found.made_by
            if parent.startswith("user:") or parent in seen:
                break
            seen.add(parent)
            chain.append(parent)
            current = parent
        return chain

    async def _agents_made_by(self, agents: stored.AgentRecords, key: str) -> list[stored.Agent]:
        """Agents whose maker chain leads to `key`, including what its helpers made."""
        every = await agents.agents()
        by_name = {one.name: one for one in every}
        counted: list[stored.Agent] = []
        for one in every:
            maker = one.made_by
            seen: set[str] = set()
            while maker is not None and maker.startswith("agent:"):
                if maker == key:
                    counted.append(one)
                    break
                name = maker[len("agent:") :]
                if name in seen:
                    break
                seen.add(name)
                parent = by_name.get(name)
                if parent is None:
                    break
                maker = parent.made_by
            else:
                if maker == key:
                    counted.append(one)
        return counted

    async def _narrow_maker_projects(
        self,
        agent_maker: stored.Agent | None,
        projects: Sequence[str],
        *,
        explicit: bool = False,
    ) -> list[str]:
        """What the maker may hand on (62.14): an agent those it works on, a person those they
        may write in. Ones named by the caller are refused when not allowed; ones taken over
        from `like` or the maker are narrowed."""
        if agent_maker is not None:
            allowed = list(agent_maker.projects)
            if explicit:
                if not projects:
                    if allowed:
                        raise NotAllowed(
                            "You cannot give an agent every project",
                            hint="Choose from your own projects.",
                        )
                    return []
                if allowed and any(project not in allowed for project in projects):
                    raise NotAllowed(
                        "You cannot give an agent a project you do not work on",
                        hint="Choose from your own projects.",
                    )
                return list(projects)
            if not allowed:
                return list(projects)
            if not projects:
                return allowed
            narrowed = [project for project in projects if project in allowed]
            if not narrowed:
                raise NotAllowed(
                    "You cannot give an agent a project you do not work on",
                    hint="Choose from your own projects.",
                )
            return narrowed
        service = self.service
        if service is None:
            return list(projects)
        write = await readable_for(service, "orch.write")
        if explicit:
            if projects:
                if any(not write.allows(res.project(project)) for project in projects):
                    raise NotAllowed(
                        "You cannot give an agent a project you may not write in",
                        hint="Choose projects you may write in.",
                    )
                return list(projects)
            if not write.allows(WORKSPACE):
                raise NotAllowed(
                    "You cannot give an agent every project",
                    hint="Choose projects you may write in.",
                )
            return []
        if projects:
            narrowed = [project for project in projects if write.allows(res.project(project))]
            if not narrowed:
                raise NotAllowed(
                    "You cannot give an agent a project you may not write in",
                    hint="Choose projects you may write in.",
                )
            return narrowed
        if write.allows(WORKSPACE):
            return []
        existing = await stored.ProjectRecords(self.records).projects()
        allowed = [one.name for one in existing if write.allows(res.project(one.name))]
        if not allowed:
            raise NotAllowed(
                "You cannot give an agent every project",
                hint="Choose projects you may write in.",
            )
        return allowed

    def _require_server_owner(self, message: str) -> None:
        who = _behind(_caller())
        if who is not None and not who.is_owner:
            raise NotAllowed(
                message,
                hint="A hub admin may give it to another active member instead.",
            )

    async def delete_agent(self, request: DeleteAgentRequest) -> Deleted:
        """Delete an agent, its sessions and its tokens (admin). Raises InUse while it manages
        another agent, or while it has a task that is not finished."""
        agents = stored.AgentRecords(self.records)
        found = await agents.agent(request.name)
        if found is not None:
            await self._may_control_agent(found)
            who = _caller()
            if who is not None and who.is_agent and who.name == request.name:
                raise NotAllowed(
                    f"{request.name!r} cannot delete itself",
                    hint="Only a person, or an agent's maker, may delete it.",
                )
        await self._remove_agent_from_groups(request.name)
        deleted = await agents.delete_agent(request.name)
        if deleted:
            await self._agent_changed(request.name)
        return Deleted(deleted=deleted)

    async def _remove_agent_from_groups(self, name: str) -> None:
        """Take a deleted agent out of its workspace's groups (57.1), as part of its deletion."""
        if self.service is not None:
            await self.service.groups().remove_member_everywhere(res.agent(name))

    async def pause_agent(self, request: PauseAgentRequest) -> Agent:
        """Pause an agent: nothing is dispatched to it until it is resumed, and its running
        session is left to finish (stopping it is `orch_stop_session`)."""
        return await self._set_paused(request.name, paused=True)

    async def resume_agent(self, request: ResumeAgentRequest) -> Agent:
        """Resume an agent: what it has queued is dispatched again."""
        return await self._set_paused(request.name, paused=False)

    async def get_session(self, request: GetSessionRequest) -> SessionInfo:
        """A session and a page of its transcript, oldest first (`offset` and `limit` page it;
        `total` is how many events it has)."""
        found = await stored.SessionRecords(self.records).session(request.session)
        if found is None:
            raise DoesNotExist(
                f"There is no session {request.session}",
                hint="An agent's current session is in its `orch_get_agent` answer.",
            )
        return await self._session_info(found, offset=request.offset, limit=request.limit)

    async def stop_session(self, request: StopSessionRequest) -> SessionInfo:
        """Stop a session: its runner is told to stop it, and it is ended, so nothing more is
        dispatched to it and its agent's next turn starts a new one."""
        sessions = stored.SessionRecords(self.records)
        found = await sessions.session(request.session)
        if found is None:
            raise DoesNotExist(
                f"There is no session {request.session}",
                hint="An agent's current session is in its `orch_get_agent` answer.",
            )
        agent = await stored.AgentRecords(self.records).agent(found.agent)
        if agent is not None:
            await self._may_control_agent(agent)
        if found.state is not SessionState.ENDED:
            # (The harness is told to stop it only while it runs.)
            try:
                runner = await self.harnesses.runner_for(
                    found.ref.host, found.ref.runner, found.ref.id
                )
                await runner.stop(found.ref)
            except UDLError as error:
                # (A harness that is gone, or a session it no longer has: what is left to do is
                # end it here, which is what keeps the dispatcher off it — and why it could not
                # be told is written where the session's errors are.)
                found = found.model_copy(update={"last_error": f"stopping it: {error}"})
        # (Either way the session is over as far as udl is concerned, so the harnesses stop
        # counting it: a session they still count blocks an install (25.11), and the record's
        # own state says nothing about what the harness still has.)
        self.harnesses.ended(found.ref.host, found.ref.runner, found.ref.id)
        if found.state is not SessionState.ENDED:
            found = await sessions.save_session(
                found.model_copy(update={"state": SessionState.ENDED})
            )
        return await self._session_info(found, limit=0)

    async def send(self, request: SendRequest, *, service: UDLService) -> Sent:
        """A message typed into an agent's session (the owner's only): given as a turn of its
        own, through the agent's runner, and kept in its transcript as it happens.

        A session in a turn is not interrupted: `delivery: "steer"` would need a harness that
        takes input mid-turn, and none of udl's do yet, so it is refused rather than pretended."""
        who = _caller()
        if who is not None and who.is_agent:
            raise NotAllowed(
                "a message into an agent's session is the owner's",
                hint="An agent asks with `orch_ask` (28.1); what a person says reaches it there.",
            )
        agent = await self._require_agent(request.agent)
        await self._may_control_agent(agent)
        sessions = stored.SessionRecords(self.records)
        found = await sessions.current_or_waiting(agent.name)
        if found is None:
            raise NotAllowed(
                f"{agent.name!r} has no session to send to",
                hint="Start one by assigning it a task: its dispatcher takes it from there.",
            )
        if request.delivery == "steer":
            raise NotAllowed(
                "a running turn takes no input yet",
                hint="Send it as a turn: the agent reads it when its current one ends.",
            )
        if found.state in (SessionState.STARTING, SessionState.RUNNING):
            raise NotAllowed(
                f"{agent.name!r} is in a turn",
                hint="Wait for it to answer, or stop the session and send again.",
            )
        turns = Turns(
            records=self.records,
            events=AppEvents(service.bus, "orch", self.event_types()),
            harnesses=self.harnesses,
            clock=self.clock,
            settings=self.settings,
            database=service.db,
        )
        ran = await turns.one(agent, found, request.text, wait=False)
        if ran is None:
            raise NotAllowed(
                f"{agent.name!r} is in a turn",
                hint="Wait for it to answer, or stop the session and send again.",
            )
        if ran.outcome is Outcome.STOPPED:
            raise NotAllowed(
                f"{agent.name!r}'s session ended while the message was sent",
                hint="Its next turn starts a new session; send it again after that.",
            )
        return Sent(session=found.id, turn=ran.turn)

    async def _agent_changed(
        self, name: str, *, by: str | None = None, person: str | None = None
    ) -> None:
        """Publish that an agent itself changed (29.6): a tree, and a page showing it, read again.

        The event is what every tab sees, so one page's edit is another's: it names the agent and
        nothing else, since a page reads the agent it is about rather than trust a payload.
        `by` names the maker and `person` the person behind it (62.14)."""
        service = self.service
        if service is None:
            return
        events = AppEvents(service.bus, self.name, self.event_types())
        await events.emit(
            AGENT_CHANGED.name,
            AgentChanged(agent=name, by=by or "", person=person or ""),
            # ((type, dedupe_key) is unique for good, so the key must be: two changes in one
            # instant — a pause and a resume under a clock that does not move — are two events.)
            dedupe_key=f"{name}:{uuid4()}",
        )

    async def _set_paused(self, name: str, *, paused: bool) -> Agent:
        """`name`'s agent, paused or resumed, as an operation answers with it."""
        agents = stored.AgentRecords(self.records)
        found = await self._require_agent(name)
        await self._may_control_agent(found)
        who = _caller()
        if who is not None and who.is_agent and who.name == name:
            raise NotAllowed(
                f"{name!r} cannot {'pause' if paused else 'resume'} itself",
                hint="Only a person, or an agent's maker, may pause or resume it.",
            )
        saved = await agents.save_agent(found.model_copy(update={"paused": paused}))
        await self._agent_changed(saved.name)
        return as_shape(Agent, saved)

    async def _check_owner(self, owner: str) -> None:
        """Refuse `owner` unless it is an active member of this workspace on the hub (or the
        server's owner)."""
        if not owner or names.handle(owner) is not None or owner.startswith(names.LEGACY_PREFIX):
            raise NotAllowed(
                "An agent's owner is a user's handle, not a person's name",
                hint="Give the handle (for example `alice`), without `user:` or `human:`.",
            )
        hub = self.service.hub_db if self.service is not None else None
        if hub is None:
            return
        workspace = (self.service.workspace if self.service is not None else None) or "default"
        user, role = await name_rewrite.member_of(hub, workspace, owner)
        if user is None:
            raise NotAllowed(
                f"There is no user {owner!r} on this hub",
                hint="Set `owner` to a user's handle who is on this hub.",
            )
        if not name_rewrite.may_act(user, role):
            raise NotAllowed(
                f"{owner!r} is not an active member of this workspace",
                hint="Set `owner` to an active member of the workspace.",
            )

    def _can_control(
        self,
        agent: stored.Agent,
        by_name: Mapping[str, stored.Agent],
        parents: Mapping[str, str | None],
    ) -> bool:
        """Whether the caller may pause, edit, delete or issue a token for `agent`, worked out
        from the agents already read and their one parents map (no read per agent). An agent
        never controls itself."""
        who = _behind(_caller())
        if who is None or who.is_owner or who.is_hub_admin:
            return True
        if who.is_agent:
            if who.name == agent.name:
                return False
            if agent.made_by == res.agent(who.name):
                maker = by_name.get(who.name)
                if maker is not None and agent.owner == maker.owner:
                    return True
            return _has_above(parents, who.name, agent.name)
        person = who
        if who.kind is principals.PrincipalKind.CHAT:
            person = _behind(who.on_behalf_of)
        return bool(
            person is not None
            and (
                person.is_owner
                or person.is_hub_admin
                or (person.kind is principals.PrincipalKind.USER and person.name == agent.owner)
            )
        )

    async def _may_control_agent(self, agent: stored.Agent) -> None:
        """Whether the caller may use `agent` (32.8): its owner, a hub admin, the server's
        owner, or an agent over itself or its reports (26.8, 27.8). Refuses anyone else, naming
        the agent's owner. For an agent caller it walks up from `agent` through `manager`
        rather than reading every agent."""
        who = _behind(_caller())
        if who is None or who.is_owner or who.is_hub_admin:
            return
        if who.is_agent:
            if who.name == agent.name:
                return
            agents = stored.AgentRecords(self.records)
            if agent.made_by == res.agent(who.name):
                maker = await agents.agent(who.name)
                if maker is not None and agent.owner == maker.owner:
                    return
            seen: set[str] = set()
            here: stored.Agent | None = agent
            while here is not None and here.name not in seen:
                seen.add(here.name)
                manager = here.manager
                if manager is None:
                    break
                if manager == who.name:
                    return
                here = await agents.agent(manager)
            raise NotAllowed(
                f"{agent.name!r} is not in {who.name}'s subtree",
                hint="A manager acts for its own reports (27.8): an agent outside them is not "
                "its to move, answer for or review.",
            )
        person = who
        if who.kind is principals.PrincipalKind.CHAT:
            person = _behind(who.on_behalf_of)
        if person is not None and (
            person.is_owner
            or person.is_hub_admin
            or (person.kind is principals.PrincipalKind.USER and person.name == agent.owner)
        ):
            return
        if agent.owner:
            raise NotAllowed(
                f"Only {agent.owner!r}, the owner of {agent.name!r}, may do that",
                hint="Ask the agent's owner to do it, or have a hub admin change its owner.",
            )
        raise NotAllowed(
            f"Only the server's owner, who owns {agent.name!r}, or a hub admin may do that",
            hint="Ask a hub admin to do it, or set the agent's owner.",
        )

    async def _require_agent(self, name: str) -> stored.Agent:
        """The agent called `name`, or DoesNotExist."""
        found = await stored.AgentRecords(self.records).agent(name)
        if found is None:
            raise DoesNotExist(
                f"There is no agent {name!r}",
                hint="List the agents to see their names, or add one with `orch_set_agent`.",
            )
        return found

    async def _open_tasks(
        self,
        agent: stored.Agent,
        tasks: Sequence[stored.Task],
        *,
        sessions_by_task: Mapping[tuple[str, str], stored.AgentSession] | None = None,
    ) -> list[OpenTask]:
        """The open tasks of `agent` (63.5): what each is doing, or what it waits for and since
        when, its job and its pull."""
        sessions = stored.SessionRecords(self.records)
        jobs = stored.GateJobRecords(self.records)
        waits = stored.WaitRecords(self.records)
        links = stored.LinkRecords(self.records)
        questions = stored.QuestionRecords(self.records)
        items: list[OpenTask] = []
        for task in tasks:
            session = (
                sessions_by_task.get((task.project, task.key))
                if sessions_by_task is not None
                else await sessions.of_task(agent.name, task.key, task.project)
            )
            found_pull = await links.pull_of(task.project, task.key)
            pull = found_pull.url if found_pull is not None else None
            job = await jobs.active(task.project, task.key)
            state: Literal["working", "waiting", "set_aside", "idle"] = "idle"
            waits_for: Literal["tests", "ci", "bot", "manager", "answer", "limit"] | None = None
            since = session.updated_at if session is not None else task.updated_at
            job_id: UUID | None = None
            if job is not None:
                state, waits_for, since, job_id = "waiting", "tests", job.queued_at, job.id
                pull = job.pull or pull
            else:
                open_waits = await waits.open_for(task.id)
                blocking = [
                    one
                    for one in await questions.questions(
                        task.project, state=QuestionState.OPEN, task=task.key
                    )
                    if one.blocking
                ]
                if open_waits:
                    latest = max(open_waits, key=lambda one: (one.start, one.created_at))
                    kind = latest.wait_kind
                    if (
                        kind == "other"
                        and session is not None
                        and session.state is SessionState.WAITING
                    ):
                        state, waits_for = "set_aside", None
                    else:
                        state = "waiting"
                        waits_for = kind if kind in ("ci", "bot", "limit", "tests") else "answer"
                    since = latest.start
                elif blocking:
                    state = "waiting"
                    waits_for = "manager" if blocking[0].to != "humans" else "answer"
                    since = blocking[0].created_at
                elif session is not None and session.state in (
                    SessionState.STARTING,
                    SessionState.RUNNING,
                ):
                    state = "working"
                elif session is not None and session.state is SessionState.WAITING:
                    state, waits_for = "set_aside", None
                elif session is not None and session.state is SessionState.LIMITED:
                    state, waits_for = "waiting", "limit"
                elif session is not None and session.state is SessionState.FAILED:
                    state, waits_for = "waiting", "answer"
            items.append(
                OpenTask(
                    project=task.project,
                    key=task.key,
                    title=task.title,
                    state=state,
                    waits_for=waits_for,
                    since=since,
                    job=job_id,
                    pull=pull,
                    stacked_on=task.stacked_on,
                )
            )
        return items

    async def _agent_info(
        self,
        agent: stored.Agent,
        *,
        line: str = "",
        every: Sequence[stored.Agent] | None = None,
        by_name: Mapping[str, stored.Agent] | None = None,
        parents: Mapping[str, str | None] | None = None,
    ) -> AgentInfo:
        """`agent`, as the operations answer with it: its status, its session, its queue (in
        every project: a task's key is only unique within one) and its reports.

        `line` is the agent's usage as one line (27.14), read by the caller: a list of agents
        is polled and leaves it empty (the line costs a transcript read — `orch_usage` is the
        operation for the whole list), while `orch_get_agent` passes the line `orch_usage`
        gives, so the two never disagree. A list passes the agents it read once (`every`,
        `by_name`, `parents`); alone, this reads them once."""
        sessions = stored.SessionRecords(self.records)
        session = await sessions.current_or_waiting(agent.name)
        assigned = await self.records.list(stored.Task, RecordQuery(where={"assignee": agent.name}))
        queue = sorted(
            (one for one in assigned if one.state in (QUEUED, IN_PROGRESS)),
            key=lambda one: (one.position is None, one.position or 0, one.key),
        )
        open_tasks = await self._open_tasks(
            agent, [one for one in queue if one.state == IN_PROGRESS]
        )
        now = self.clock.now()
        live = _live_outages(await stored.ModelOutageRecords(self.records).outages(agent.name), now)
        shape = as_shape(Agent, agent)
        status = shape.status(
            None if session is None else as_shape(AgentSessionShape, session),
            offline=agent.offline,
            now=now,
        )
        if status not in (AgentStatus.PAUSED, AgentStatus.OFFLINE, AgentStatus.LIMITED):
            if any(one.state == "working" for one in open_tasks):
                status = AgentStatus.WORKING
            elif open_tasks and all(one.state in ("waiting", "set_aside") for one in open_tasks):
                status = AgentStatus.WAITING
        if every is None:
            every = await stored.AgentRecords(self.records).agents()
        if by_name is None:
            by_name = {one.name: one for one in every}
        if parents is None:
            parents = _parents_of(every)
        can_control = self._can_control(agent, by_name, parents)
        return AgentInfo(
            agent=shape,
            can_control=can_control,
            status=status,
            session=None if session is None else as_shape(AgentSessionShape, session),
            queue=[_entry(one) for one in queue],
            open=open_tasks,
            limit=agent.max_open_tasks,
            reports=[one.name for one in every if one.manager == agent.name],
            usage=line,
            current_model=(session.model if session is not None and session.model else agent.model),
            switched_from=session.switched_from if session is not None else "",
            outages=[_outage_shape(one) for one in live],
        )

    async def clear_outage(self, request: ClearOutageRequest) -> AgentInfo:
        """Try a model again after an outage (44.2): clear its outage, so the next turn or tick
        chooses it as usual. A session already working on a fallback stays on it until its task
        ends (44.1's rule); clearing the outage only lets the next choice pick the model again.
        A person's action only (an agent's or chat's token is refused)."""
        who = _behind(_caller())
        if who is not None and who.kind in (
            principals.PrincipalKind.AGENT,
            principals.PrincipalKind.CHAT,
        ):
            raise NotAllowed(
                "only a person tries a model again",
                hint="A model's outage is cleared by a person on the agent's page.",
            )
        found = await self._require_agent(request.name)
        await self._may_control_agent(found)
        model = request.model or found.model
        if request.model and request.model not in [found.model, *found.fallbacks]:
            raise ConfigError(
                f"{request.model!r} is not one of {found.name}'s models",
                hint="Clear a model the agent runs or one of its fallbacks.",
            )
        outages = stored.ModelOutageRecords(self.records)
        cleared = await outages.clear(found.name, model)
        if cleared:
            sessions = stored.SessionRecords(self.records)
            for session in await sessions.sessions(found.name):
                if (
                    session.state is SessionState.LIMITED
                    and (session.model or found.model) == model
                ):
                    await sessions.save_session(
                        session.model_copy(
                            update={"state": SessionState.IDLE, "limited_until": None}
                        )
                    )
        await self._agent_changed(found.name)
        return await self._agent_info(found)

    async def _session_info(
        self, session: stored.AgentSession, *, offset: int = 0, limit: int = 50
    ) -> SessionInfo:
        """`session`, with a page of its transcript (`limit` 0: none of it, only the count)."""
        events = await stored.SessionRecords(self.records).transcript(session.id)
        page = events[offset : offset + limit] if limit else []
        return SessionInfo(
            id=session.id,
            agent=session.agent,
            project=session.project,
            task=session.task,
            ref=session.ref,
            state=session.state,
            turns=session.turns,
            nudges=session.nudges,
            limited_until=session.limited_until,
            model=session.model,
            switched_from=session.switched_from,
            switched_at=session.switched_at,
            tokens_in=session.tokens_in,
            tokens_out=session.tokens_out,
            cost=session.cost,
            last_text=session.last_text,
            created_at=session.created_at,
            events=[
                SessionEventShape(turn=one.turn, at=one.created_at, event=one.event) for one in page
            ],
            total=len(events),
        )

    # -- the harnesses (25.11) -----------------------------------------------------------------

    async def list_runners(self, request: ListRunnersRequest) -> RunnerStatusList:
        """Every harness on every host: its version, whether it is signed in and on which plan,
        what it can run there, and what its own doctor says is wrong."""
        return await self.harnesses.all(request)

    async def runner_install(self, request: InstallRunnerRequest) -> RunnerInstalled:
        """Install or update a harness on a host: only its own fixed argv, and never while a
        session is running there."""
        return await self.harnesses.install(request)

    async def runner_setup(
        self, request: SetupRunnerRequest, *, service: UDLService
    ) -> RunnerSetup:
        """Write a harness's deny policies and its agent files on a host (idempotent), and set
        the provider keys it needs: the keys of the AI connections udl has (O-D5: an `op://`
        reference works, because what is set is what the store gave)."""
        return await self.harnesses.setup(
            request,
            roles=[role.value for role in AgentRole],
            env=await self.provider_keys(service.db, service.secrets),
        )

    async def runner_login(self, request: StartLoginRequest) -> LoginAttempt:
        """Sign a harness in, and relay what it asks: the URL it prints, then the code it takes.
        One attempt per host and runner; it ends after ten minutes."""
        return await self.harnesses.login(request)

    async def runner_login_reply(self, request: LoginReplyRequest) -> LoginAttempt:
        """Give a running sign-in what it asked for (a code, or a line)."""
        return await self.harnesses.reply(request)

    async def runner_login_status(self, request: LoginStatusRequest) -> LoginStatus:
        """How a sign-in is going, and whether it ended signed in."""
        return await self.harnesses.status(request)

    async def runner_logout(self, request: LogoutRunnerRequest) -> RunnerSignedOut:
        """Sign a harness out (its `confirm` names `<host>/<runner>`, so it is never a typo)."""
        return await self.harnesses.logout(request)

    async def provider_keys(self, db: DBManager, secrets: SecretStore) -> dict[str, str]:
        """The provider keys a harness's environment is given when it is set up: the ones of the
        AI providers udl is set up with, by the variable their service takes them in.

        A connection's options are read as the provider reads them (`load_secrets`), so a key
        kept as a reference — `op://…`, or whatever the store holds — is read from the store or
        resolved, and what is sent is never the reference. A connection that is off, or one of
        another provider (one that takes no key), sends nothing; and a key udl has not been
        given is not invented: a harness signed in with a plan needs none."""
        wanted = {
            "openrouter": "OPENROUTER_API_KEY",
            "openai": "OPENAI_API_KEY",
        }
        keys: dict[str, str] = {}
        connections = await db.list_records(AIProviderConnection, RecordQuery())
        for connection in connections:
            variable = wanted.get(connection.plugin)
            if variable is None or not connection.enabled:
                continue
            options = await load_secrets(_Key.model_validate(connection.options), secrets)
            key = options.api_key
            if isinstance(key, SecretStr):
                keys[variable] = key.get_secret_value()
        return keys

    # -- the catalogue (26.6) ------------------------------------------------------------------

    async def _visible_projects(self, projects: Sequence[stored.Project]) -> list[stored.Project]:
        """The projects the caller may read (`orch.read`): a guest sees only their projects."""
        service = self.service
        if service is None:
            return list(projects)
        return await _visible_projects_for(service, projects)

    async def _read_filter(self, permission: str = "orch.read") -> ResourceFilter:
        """What the current caller may read for `permission` (57.3): the filter every list uses
        before it pages or counts anything."""
        service = self.service
        if service is None:
            return ResourceFilter((), permission, unrestricted=True)
        return await readable_for(service, permission)

    async def _task_resources(self, wanted: dict[str, set[str]]) -> dict[tuple[str, str], str]:
        """The resources of the tasks in `wanted` (project -> keys), looked up per project in
        one query each; a task missing from the result falls back to its project."""
        found: dict[tuple[str, str], str] = {}
        for project, keys in wanted.items():
            if not keys:
                continue
            query = RecordQuery(where={"project": project})
            if len(keys) <= _KEYS_AT_ONCE:
                query = RecordQuery(where={"project": project}, among={"key": frozenset(keys)})
            for task in await self.records.list(stored.Task, query):
                if task.key in keys:
                    found[(project, task.key)] = _task_resource_of(task)
        return found

    async def _project_for_read(self, project: str | None, read: ResourceFilter) -> str:
        """The project a list is of, or DoesNotExist when the caller may not read it."""
        if project is None:
            return await self._project(None)
        if not read.may_see(res.project(project)):
            raise DoesNotExist(
                f"There is no project called {project!r}",
                hint="List the projects you may read.",
                hidden=True,
            )
        return project

    def _permission_service(self) -> PermissionService:
        """The service a permission check reads (the plugin's own service)."""
        service = self.service
        if service is None:
            raise NotAllowed("This operation needs a running service")
        return service

    async def list_projects(self, request: ListProjectsRequest) -> Projects:
        """Every project udl knows, by name (a guest sees only the projects they are in)."""
        read = await self._read_filter()
        found = [
            one
            for one in await stored.ProjectRecords(self.records).projects()
            if read.may_see(res.project(one.name))
        ]
        return Projects(projects=[as_shape(Project, one) for one in found])

    async def get_project(self, request: GetProjectRequest) -> ProjectInfo:
        """A project, with its repos."""
        projects = stored.ProjectRecords(self.records)
        found = await projects.require(request.name)
        repos = await stored.RepoRecords(self.records, projects).repos(found.name)
        return ProjectInfo(
            project=as_shape(Project, found), repos=[as_shape(Repo, one) for one in repos]
        )

    async def set_project(self, request: SetProjectRequest) -> Project:
        """Create or edit a project, by its name: what is not given is kept (and a new one needs
        a title)."""
        async with _project_guard_lock(request.name):
            projects = stored.ProjectRecords(self.records)
            found = await projects.project(request.name)
            given = request.model_dump(exclude={"name"}, exclude_none=True)
            # (Auto merge and its merger have one writer, `orch_set_auto_merge`: otherwise a
            # chat's owner-level token could turn it on through here, 28.7.)
            for field, unset in (("auto_merge", False), ("merger", None)):
                if field not in given:
                    continue
                if found is None:
                    # (A new project starts with auto merge off: making one on is the switch's.)
                    if given[field] != unset:
                        raise NotAllowed(
                            f"{request.name!r} is a new project, and {field} is "
                            "`orch_set_auto_merge`'s to set",
                            hint="Make it, then turn auto merge on there: it is the owner's alone.",
                        )
                    given.pop(field)
                elif given[field] != getattr(found, field):
                    raise NotAllowed(
                        f"{request.name!r}'s {field} is `orch_set_auto_merge`'s to change",
                        hint="Turn auto merge on or off, and name its merger, there: it is the "
                        "owner's alone.",
                    )
            if found is None:
                if request.title is None:
                    raise NotAllowed(
                        f"{request.name!r} is a new project, so it needs a title",
                        hint="Set one: it is how the project is shown.",
                    )
                found = stored.Project(name=request.name, **given)
            else:
                found = found.model_copy(update=given)
            return as_shape(Project, await projects.save_project(found))

    async def set_auto_merge(self, request: SetAutoMergeRequest) -> Project:
        """Turn auto merge on or off, with its merger (28.7): the owner's alone, since a model
        that could turn it on could give itself the merge.

        Turning it on needs a merger — an agent of role `reviewer` or `manager` that works on this
        project — and turning it off keeps the one stored, so on again is the same merger. It is
        the only writer of both fields: `orch_set_project` and the importer refuse a change."""
        who = _caller()
        if who is not None and not (who.is_owner or who.is_hub_admin):
            # (A chat's token is the person's, but it is a harness's to spend: it is refused
            # here as an agent's is, 27.11's rule for what a chat may not do.)
            raise NotAllowed(
                "only a person turns auto merge on or off",
                hint="A merger merges what it reviewed; who the merger is, is the owner's call.",
            )
        project = await self._project(request.project)
        async with _project_guard_lock(project):
            projects = stored.ProjectRecords(self.records)
            found = await projects.project(project)
            if found is None:
                raise DoesNotExist(f"There is no project called {project!r}")
            merger = request.merger or found.merger
            if request.on:
                if not merger:
                    raise NotAllowed(
                        "auto merge needs a merger",
                        hint="Name the agent that merges: a reviewer or a manager of this project.",
                    )
                agent = await stored.AgentRecords(self.records).agent(merger)
                if agent is None:
                    raise DoesNotExist(f"There is no agent called {merger!r}")
                if agent.role not in (AgentRole.REVIEWER, AgentRole.MANAGER):
                    raise NotAllowed(
                        f"{merger!r} is a merger only if it is a reviewer or a manager",
                        hint=(
                            "A merger reviews what it merges; an implementer merges only its "
                            "own, which is `merge = agent`'s."
                        ),
                    )
                if agent.projects and project not in agent.projects:
                    raise NotAllowed(
                        f"{merger!r} does not work on {project!r}",
                        hint=f"Its projects are {', '.join(agent.projects)}: it cannot merge here.",
                    )
            saved = await projects.save_project(
                found.model_copy(update={"auto_merge": request.on, "merger": merger})
            )
        service = self.service
        if service is None:
            raise PluginError("The orch app is not running on a service")
        events = AppEvents(service.bus, self.name, self.event_types())
        await events.emit(
            PROJECT_CHANGED.name,
            ProjectChanged(
                project=project,
                auto_merge=saved.auto_merge,
                merger=saved.merger,
            ),
            # (A second on, or off, with the same merger is news again: the time is the key, so
            # the bus does not drop it as one it has seen.)
            dedupe_key=(
                f"{project}:auto_merge:{saved.auto_merge}:{saved.merger}:"
                f"{saved.updated_at.isoformat()}"
            ),
        )
        return as_shape(Project, saved)

    async def delete_project(self, request: DeleteProjectRequest) -> Deleted:
        """Delete a project, with its repos, its features, its tasks and their notes and links."""
        deleted = await stored.ProjectRecords(self.records).delete_project(request.name)
        return Deleted(deleted=deleted)

    async def set_repo(self, request: SetRepoRequest) -> Repo:
        """Create or edit a repo of a project, by its name: what is not given is kept (and a new
        one needs its GitHub repository and the account udl reaches it through)."""
        project = await self._project(request.project)
        async with _project_guard_lock(project):
            repos = stored.RepoRecords(self.records, stored.ProjectRecords(self.records))
            found = await repos.repo(project, request.name)
            given = request.model_dump(exclude={"project", "name"}, exclude_none=True)
            if request.tests is not None:
                given["tests"] = dict(request.tests)
            requested_gate = given.pop("gate", None)
            requested_checks = given.pop("checks", None)
            if found is None:
                missing = [name for name in ("github", "account") if name not in given]
                if missing:
                    raise NotAllowed(
                        f"{request.name!r} is a new repo, so it needs {' and '.join(missing)}",
                        hint="A repo is its GitHub repository (owner/repo) and the github "
                        "account udl reaches it through (github:<name>).",
                    )
            if found is None:
                if requested_gate is None and requested_checks is None:
                    fitting: dict[str, Guard] = {}
                    if request.checkouts:
                        fitting, _ = await self._default_guards_for(request.checkouts)
                    guards: dict[str, Guard | Literal["off"]] = (
                        _guard_values(fitting) if fitting else dict(default_repo_guards())
                    )
                else:
                    guards = dict(default_repo_guards())
            else:
                guards = dict(found.guards)
            if requested_gate is not None:
                gate_guard = guards.get("gate")
                if isinstance(gate_guard, Guard):
                    guards["gate"] = gate_guard.model_copy(update={"command": requested_gate})
                else:
                    guards["gate"] = Guard(command=requested_gate, title="gate", on="push")
            if requested_checks is not None:
                _replace_request_guards(guards, requested_checks)
            given["guards"] = guards
            if found is None:
                found = stored.Repo(project=project, name=request.name, **given)
            else:
                found = found.model_copy(update=given)
            if (
                "account" in given
                and self.service is not None
                and await appgit.is_app_repo(self.service, found)
            ):
                appgit.require_git()
            return as_shape(Repo, await repos.save_repo(found))

    async def delete_repo(self, request: DeleteRepoRequest) -> Deleted:
        """Delete a repo of a project (its tasks stay: a task names its repo, it does not hang
        on it)."""
        project = await self._project(request.project)
        repos = stored.RepoRecords(self.records, stored.ProjectRecords(self.records))
        return Deleted(deleted=await repos.delete_repo(project, request.name))

    async def _default_guards_for(
        self, checkouts: Mapping[str, str]
    ) -> tuple[dict[str, Guard], str | None]:
        """The default guards that fit the repo's checkout, or why they could not be read."""
        if not checkouts:
            return {}, "No checkout is recorded for this repo."
        host_name, path = sorted(checkouts.items(), key=lambda item: (item[0] != LOCAL, item[0]))[0]
        service = self.service
        if service is None:
            return {}, "The orch app is not running on a service."
        try:
            hosts = service.hosts
            host = await hosts.get(host_name)
            shell = hosts.shell_of(host)
            return await guards_for(shell, path), None
        except Exception as error:  # noqa: BLE001 - (a read that fails is a one-line problem)
            line = str(error).strip().splitlines()
            return {}, line[0] if line else type(error).__name__

    async def _guard_place(
        self, project: str | None, repo: str | None
    ) -> tuple[stored.Project, stored.Repo | None]:
        """The project record and, when `repo` is named, its repo record; DoesNotExist if not."""
        projects = stored.ProjectRecords(self.records)
        project_name = await self._project(project)
        project_record = await projects.project(project_name)
        if project_record is None:
            raise DoesNotExist(f"There is no project {project_name!r}")
        if repo is None:
            return project_record, None
        repos = stored.RepoRecords(self.records, projects)
        repo_record = await repos.repo(project_name, repo)
        if repo_record is None:
            raise DoesNotExist(f"There is no repo {repo!r} in {project_name!r}")
        return project_record, repo_record

    async def _guard_last(self, project: str, repo: str | None = None) -> dict[str, GuardLast]:
        """Each guard's newest ended result in `project` (for one repo, or any of its repos)."""
        tasks = await stored.TaskRecords(self.records).tasks(project)
        repos_of = {task.key: task.repo for task in tasks}
        found: dict[str, GuardLast] = {}
        newest: dict[str, datetime] = {}
        jobs = await stored.GateJobRecords(self.records).jobs(project=project, limit=200)
        for job in jobs:
            if repo is not None and repos_of.get(job.task) != repo:
                continue
            for line in job.guards:
                if line.state not in (GuardState.PASSED, GuardState.FAILED, GuardState.STOPPED):
                    continue
                when = job.ended_at or line.started_at or job.started_at
                if when is None:
                    continue
                if line.name in newest and when <= newest[line.name]:
                    continue
                newest[line.name] = when
                found[line.name] = GuardLast(
                    state=line.state.value,
                    when=when,
                    seconds=line.seconds,
                    task=job.task,
                )
        return found

    async def _may_change_guards(self, project: str) -> bool:
        """Whether the caller may change this project's guards (`orch.admin` on it)."""
        service = self.service
        if service is None:
            return self._caller_is_admin_or_owner()
        found = await readable_for(service, "orch.admin")
        return found.allows(res.project(project))

    async def list_guards(self, request: ListGuardsRequest) -> Guards:
        """List a project's own guards, or a repo's guards (name -> Guard, or off)."""
        project, repo = await self._guard_place(request.project, request.repo)
        last = await self._guard_last(project.name, repo.name if repo is not None else None)
        may_change = await self._may_change_guards(project.name)
        if repo is None:
            names = set(project.guards)
            return Guards(
                project=project.name,
                guards=_guard_values(project.guards),
                last={name: one for name, one in last.items() if name in names},
                may_change=may_change,
            )
        defaults: dict[str, Guard] = {}
        problem: str | None = None
        if request.defaults:
            defaults, problem = await self._default_guards_for(repo.checkouts)
        names = set(repo.guards) | set(project.guards)
        return Guards(
            project=project.name,
            repo=repo.name,
            guards=dict(repo.guards),
            defaults=defaults,
            defaults_problem=problem,
            last={name: one for name, one in last.items() if name in names},
            may_change=may_change,
        )

    async def check_guard_image(self, request: CheckGuardImageRequest) -> GuardImageCheck:
        """Ask the engine whether the guard's tag points at a newer image than it kept.

        Needs `orch.admin` on the project, like setting a guard. The machine asked must be one
        the project's repositories have a checkout on: that is where udl's container guards run.
        An unexpected error is logged and the answer says only that the machine could not be
        asked."""
        from udl.hosts.container import choose_engine
        from udl.hosts.images import inspect_tag_digest, is_digest

        project, repo = await self._guard_place(request.project, request.repo)
        guards = project.guards if repo is None else repo.guards
        found = guards.get(request.name)
        if not isinstance(found, Guard):
            return GuardImageCheck(name=request.name, problem="there is no such container guard")
        repos = await stored.RepoRecords(self.records).repos(project.name)
        hosts = sorted({host for one in repos for host in one.checkouts})
        if request.host not in hosts:
            if hosts:
                names = ", ".join(hosts)
                problem = (
                    f"The project's repositories have checkouts on: {names}; "
                    f"not on {request.host!r}."
                )
            else:
                problem = "The project's repositories have no checkouts yet."
            return GuardImageCheck(name=request.name, image=found.image, problem=problem)
        tag = found.image_tag or (
            found.image if found.image and not is_digest(found.image) else None
        )
        if tag is None:
            return GuardImageCheck(name=request.name, image=found.image, newer=False)
        service = self.service
        if service is None:
            return GuardImageCheck(
                name=request.name, image=found.image, tag=tag, problem="no service"
            )
        try:
            host = await service.hosts.get(request.host)
            shell = await service.hosts.shell(request.host)
            engine = await choose_engine(shell, host.container_engine)
            digest, problem = await inspect_tag_digest(shell, engine=engine.binary, tag=tag)
        except NotAllowed as error:
            return GuardImageCheck(
                name=request.name, image=found.image, tag=tag, problem=str(error)
            )
        except Exception as error:  # noqa: BLE001 - (the text goes to the log only)
            log.warning("Asking %s about %s failed: %s", request.host, tag, error)
            return GuardImageCheck(
                name=request.name,
                image=found.image,
                tag=tag,
                problem="the machine could not be asked",
            )
        if problem is not None:
            return GuardImageCheck(name=request.name, image=found.image, tag=tag, problem=problem)
        return GuardImageCheck(
            name=request.name,
            image=found.image,
            tag=tag,
            digest=digest,
            newer=found.image is not None and digest != found.image,
        )

    async def set_guard(self, request: SetGuardRequest) -> Guards:
        """Set one guard of a project or a repo, leaving all the other guards as they are."""
        project_name = await self._project(request.project)
        async with _project_guard_lock(project_name):
            project, repo = await self._guard_place(project_name, request.repo)
            projects = stored.ProjectRecords(self.records)
            if repo is None:
                if request.guard == "off":
                    raise NotAllowed(
                        "A project's guard cannot be switched off; remove it, or switch it off "
                        "on a repo.",
                        hint="Set `off` on the repo whose guard it is, or remove the project's "
                        "guard.",
                    )
                project = project.model_copy(
                    update={"guards": {**project.guards, request.name: request.guard}}
                )
                saved = await projects.save_project(project)
                return Guards(project=saved.name, guards=_guard_values(saved.guards))
            repos = stored.RepoRecords(self.records, projects)
            guards: dict[str, Guard | Literal["off"]] = {
                **repo.guards,
                request.name: request.guard,
            }
            saved_repo = await repos.save_repo(repo.model_copy(update={"guards": guards}))
            return Guards(
                project=project.name, repo=saved_repo.name, guards=dict(saved_repo.guards)
            )

    async def remove_guard(self, request: RemoveGuardRequest) -> Deleted:
        """Remove one guard of a project or a repo; removing one that is not there is no error."""
        project_name = await self._project(request.project)
        async with _project_guard_lock(project_name):
            project, repo = await self._guard_place(project_name, request.repo)
            projects = stored.ProjectRecords(self.records)
            if repo is None:
                was = request.name in project.guards
                guards = {
                    name: guard for name, guard in project.guards.items() if name != request.name
                }
                await projects.save_project(project.model_copy(update={"guards": guards}))
                return Deleted(deleted=was)
            repos = stored.RepoRecords(self.records, projects)
            was = request.name in repo.guards
            guards: dict[str, Guard | Literal["off"]] = {
                name: guard for name, guard in repo.guards.items() if name != request.name
            }
            await repos.save_repo(repo.model_copy(update={"guards": guards}))
            return Deleted(deleted=was)

    async def list_features(self, request: ListFeaturesRequest) -> Features:
        """A project's features, in their order."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        found = [
            one
            for one in await stored.FeatureRecords(self.records).features(project)
            if read.may_see(_feature_resource_of(project, one.key))
        ]
        tasks = [
            one
            for one in await stored.TaskRecords(self.records).tasks(project)
            if read.allows(_task_resource_of(one))
        ]
        shapes = [as_shape(Feature, one) for one in found]
        if request.brief:
            shapes = [one.model_copy(update={"spec": ""}) for one in shapes]
        return Features(
            project=project, features=shapes, totals=Totals.of(tasks), brief=request.brief
        )

    async def get_feature(self, request: GetFeatureRequest) -> FeatureInfo:
        """A feature, with its tasks, its links and its notes."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        found = await self._require_feature(project, request.key)
        if not read.may_see(_feature_resource_of(project, request.key)):
            raise DoesNotExist(
                f"There is no feature {request.key!r} in {project!r}",
                hint="List the project's features to see its keys.",
                hidden=True,
            )
        tasks = [
            one
            for one in await stored.TaskRecords(self.records).tasks(project, feature=found.key)
            if read.allows(_task_resource_of(one))
        ]
        links = await LinkRecords(self.records).for_owner(project, OwnerKind.FEATURE, found.key)
        notes = await stored.NoteRecords(self.records).for_owner(OwnerKind.FEATURE, found.id)
        return FeatureInfo(
            feature=as_shape(Feature, found),
            tasks=[as_shape(Task, one) for one in tasks],
            links=[as_shape(Link, one) for one in links],
            notes=await self._note_infos(notes),
            totals=Totals.of(tasks),
        )

    async def set_feature(self, request: SetFeatureRequest) -> Feature:
        """Create or edit a feature, by its key: what is not given is kept (and a new one needs
        a title). Its spec is scanned for links as it is saved (26.4)."""
        project = await self._project(request.project)
        features = stored.FeatureRecords(self.records)
        found = await features.feature(project, request.key)
        given = request.model_dump(exclude={"project", "key"}, exclude_none=True)
        if found is None:
            if request.title is None:
                raise NotAllowed(
                    f"{request.key!r} is a new feature, so it needs a title",
                    hint="Set one: it is how the feature is shown.",
                )
            found = stored.Feature(project=project, key=request.key, **given)
        else:
            found = found.model_copy(update=given)
        return as_shape(Feature, await features.save_feature(found))

    async def progress(self, request: ProgressRequest) -> Progress:
        """A project's progress (27.10): its burn-up, its pace, its forecast, each feature's
        points, what a point costs each model, and the tasks merged lately."""
        read = await self._read_filter()
        if not read.may_see(res.project(request.project)):
            raise DoesNotExist(
                f"There is no project called {request.project!r}",
                hint="List the projects you may read.",
                hidden=True,
            )
        return await Reporting(self.records, now=self.clock.now()).progress(
            request.project,
            since=request.since,
            all_days=request.all,
            read=read,
        )

    async def progress_day(self, request: ProgressDayRequest) -> DayProgress:
        """The tasks merged on one day of a project (45.5), reading only that day."""
        return await Reporting(self.records, now=self.clock.now()).day_progress(
            request.project, request.day
        )

    async def estimate(self, request: EstimateRequest) -> Estimate:
        """One task's size, what it is expected to take at its model's rate, and the time worked
        on it so far (its history, less its waits)."""
        return await Reporting(self.records, now=self.clock.now()).estimate(
            request.project, request.task
        )

    async def list_tasks(self, request: ListTasksRequest) -> Tasks:
        """A project's tasks, by key, narrowed by feature, state, assignee and text."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        if request.feature is not None and not read.may_see(
            _feature_resource_of(project, request.feature)
        ):
            found_feature = await stored.FeatureRecords(self.records).feature(
                project, request.feature
            )
            raise DoesNotExist(
                f"There is no feature {request.feature!r} in {project!r}",
                hint="List the project's features to see its keys.",
                hidden=found_feature is not None,
            )
        found = [
            one
            for one in await stored.TaskRecords(self.records).tasks(
                project, feature=request.feature, state=request.state, assignee=request.assignee
            )
            if read.allows(_task_resource_of(one))
        ]
        if request.tag is not None:
            found = [task for task in found if request.tag in task.tags]
        if request.text:
            needle = request.text.casefold()
            found = [
                task
                for task in found
                if needle in task.title.casefold() or needle in task.spec.casefold()
            ]
        shapes = [as_shape(Task, one) for one in found]
        if request.brief:
            shapes = [one.model_copy(update={"spec": ""}) for one in shapes]
        return Tasks(project=project, tasks=shapes, brief=request.brief)

    async def search(self, request: SearchRequest) -> FoundTasks:
        """The project's tasks a query finds, newest change first (29.15): a word of its key or
        title (case-insensitive), and every `tag:<name>` term a tag it carries. A query of tags
        alone finds by them; a query of words alone by their key and title."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        if request.query.strip() == "":
            # (Nothing asked finds nothing: an empty query would be every task, which is not a
            # search — the page says how to ask instead.)
            return FoundTasks(project=project, query=request.query, tasks=[])
        found = [
            one
            for one in await stored.TaskRecords(self.records).tasks(project)
            if read.allows(_task_resource_of(one))
        ]
        tags, words = _asked(request.query)
        said = [
            task for task in found if all(tag in task.tags for tag in tags) and _says(task, words)
        ]
        said.sort(key=lambda one: (one.updated_at, one.key), reverse=True)
        return FoundTasks(
            project=project,
            query=request.query,
            tasks=[
                Found(
                    key=one.key,
                    title=one.title,
                    feature=one.feature,
                    state=one.state,
                    tags=one.tags,
                )
                for one in said
            ],
        )

    async def get_task(self, request: GetTaskRequest) -> TaskInfo:
        """A task, with its feature, its links, its notes and its open questions."""
        project = await self._project(request.project)
        found = await self._require_task(project, request.key)
        feature = await stored.FeatureRecords(self.records).feature(project, found.feature)
        links = await LinkRecords(self.records).for_owner(project, OwnerKind.TASK, found.key)
        notes = await stored.NoteRecords(self.records).for_owner(OwnerKind.TASK, found.id)
        last_push = await self._last_push(project, found.key)
        return TaskInfo(
            task=as_shape(Task, found),
            feature=as_shape(Feature, feature) if feature is not None else None,
            links=[as_shape(Link, one) for one in links],
            notes=await self._note_infos(notes),
            questions=[],  # (28.1's record: a task has none until questions are stored)
            last_push=last_push,
        )

    async def _last_push(self, project: str, task: str) -> LastPush | None:
        """The task's newest push job with its guards and their output, or None."""
        found = await stored.GateJobRecords(self.records).jobs(
            project=project, task=task, purpose=GatePurpose.PUSH, limit=1
        )
        if not found:
            return None
        newest = found[0]
        return LastPush(
            job=newest.id,
            state=newest.state,
            guard_files=list(newest.guard_files),
            guards=[
                PushGuard(
                    name=one.name,
                    title=one.title,
                    state=str(one.state),
                    required=one.required,
                    exit_code=one.exit_code,
                    seconds=one.seconds,
                    why=one.why,
                    used_again=one.used_again,
                    output=one.output[-2000:]
                    if one.state in (GuardState.FAILED, GuardState.STOPPED)
                    else "",
                )
                for one in newest.guards
            ],
        )

    async def set_task(self, request: SetTaskRequest) -> Task:
        """Create or edit a task, by its key: what is not given is kept, and its state is never
        set here (it moves, `orch_move_task`). A new task needs its feature and a title; without
        a key it takes the feature's next one."""
        project = await self._project(request.project)
        tasks = stored.TaskRecords(self.records)
        found = await tasks.task(project, request.key) if request.key is not None else None
        given = request.model_dump(exclude={"project", "key", "feature"}, exclude_none=True)
        if request.tags is not None:
            # (A set in meaning, a list in storage, and the same list for the same tags: sorted,
            # without repeats, so two tasks tagged alike read alike.)
            given["tags"] = sorted(request.tags)
        if request.repo is not None:
            given["repo"] = await task_repo(self.records, project, request.repo)
        if found is None:
            feature = await self._feature_of(project, request)
            if request.title is None:
                raise NotAllowed(
                    f"{request.key or 'A new task'} is a new task, so it needs a title",
                    hint="Set one: it is how the task is shown, in its queue and its PR.",
                )
            await self._plans_in(project, feature)
            key = request.key or await self._next_key(tasks, project, feature)
            found = stored.Task(project=project, feature=feature, key=key, **given)
        else:
            if request.feature is not None and request.feature != found.feature:
                raise NotAllowed(
                    f"{found.key!r} is a task of {found.feature!r}, not of {request.feature!r}",
                    hint="A task does not move between features: set the one it is of.",
                )
            if names.is_person(found.assignee):
                raise NotAllowed(
                    f"{found.key!r} is a person's task",
                    hint="A person's task is theirs to plan (28.2); an agent plans its reports'.",
                )
            if found.assignee:
                await self._in_subtree(found.assignee)
            else:
                # (A task nobody is on is not anyone's: what holds it is where it is — a manager
                # plans in its reports' features, 27.8.)
                await self._plans_in(project, found.feature)
            found = found.model_copy(update=given)
        if request.size is not None:
            await self._may_size(found, sized=request.size)
        return as_shape(Task, await tasks.save_task(found))

    async def _may_size(self, task: stored.Task, *, sized: Size) -> None:
        """Whether the caller may set a task's size (26.8): udl and a person may; an agent only
        with the `plan` power, never on a task it is the assignee of, and only within its own
        subtree — `plan` sizes its reports' work, as it assigns it (27.8).

        The edit that carries a size is held to the task already (`_in_subtree()` for a task
        someone is on, `_plans_in()` for one nobody is on); this repeats both here, so the power
        is the operation's own rule and not its caller's, and the second walk of the tree is what
        that costs on a sized edit — a rare edit, and the backstop is `_may_size()`."""
        from udl.core.service import principal  # (the caller's, as each interface set it)

        caller = principal()
        if caller is None or caller.kind is not principals.PrincipalKind.AGENT:
            return
        agent = await stored.AgentRecords(self.records).agent(caller.name)
        if (
            agent is None
            or agent.role is not AgentRole.MANAGER
            or not (await self._powers_of(agent)).plan
        ):
            raise NotAllowed(
                f"{caller.name!r} does not size {task.key!r}: it takes the `plan` power",
                hint="A manager's `plan` power is what sizes work; a person may size anything.",
            )
        if task.assignee == caller.name:
            raise NotAllowed(
                f"{task.key!r} is {caller.name!r}'s own task, so it does not size it",
                hint="Who does the work does not say how big it is: its manager, or a person.",
            )
        if task.assignee:
            await self._in_subtree(task.assignee)
        else:
            await self._plans_in(task.project, task.feature)

    async def move_task(self, request: MoveTaskRequest) -> Task:
        """Move a task to another state, through the table (orch.transitions): what it waits on
        is its note while it is blocked, and the move writes the system note that says so."""
        project = await self._project(request.project)
        tasks = stored.TaskRecords(self.records, clock=self.clock)
        found = await self._require_task(project, request.key)
        from udl.core.service import principal  # (the caller's, as each interface set it)

        if request.to in (DONE, MERGED):
            from udl.people.grants import require_permission

            if self.service is None:
                raise NotAllowed("The orch app is not running on a service")
            needed = "decide.done" if request.to == DONE else "decide.merge"
            await require_permission(
                self.service, needed, res.project(project), narrow="orch.review_all"
            )
        moved = await tasks.move(found, request.to, by=_by(principal()), note=request.note)
        if self.service is not None and moved.state in (MERGED, DONE, CANCELLED):
            await self._drop_task_volumes(project, moved.key)
        return as_shape(Task, moved)

    async def _drop_task_volumes(self, project: str, key: str) -> None:
        """Remove a finished task's container cache volumes in the background, per host."""
        if self.service is None:
            return
        from udl.hosts.container import (
            choose_engine,
            cleanup_ended_task_volumes,
            container_hosts,
            udl_id,
        )

        names = container_hosts()
        if not names:
            return
        try:
            hosts = [one for one in await self.service.hosts.all() if one.name in names]
        except Exception:
            log.warning("listing hosts for cache volume cleanup", exc_info=True)
            return
        service = self.service

        async def drop_on(host: Host) -> None:
            try:
                shell = await asyncio.wait_for(service.hosts.shell(host.name), timeout=15)
                engine = await asyncio.wait_for(
                    choose_engine(shell, host.container_engine), timeout=15
                )
                await asyncio.wait_for(
                    cleanup_ended_task_volumes(
                        shell,
                        engine=engine.binary,
                        owner_id=udl_id(),
                        finished={f"{project}/{key}"},
                    ),
                    timeout=60,
                )
            except Exception:
                log.warning("dropping cache volumes of %s/%s", project, key, exc_info=True)

        for host in hosts:
            task: asyncio.Task[None] = asyncio.create_task(drop_on(host))
            _DROP_TASKS.add(task)
            task.add_done_callback(_drop_done)

    async def split_task(self, request: SplitTaskRequest) -> Tasks:
        """Split a task into several: the first keeps its key (so its links and its notes stay
        with it), and each of the others takes the feature's next key.

        Only a task that has not started is split (`open`, `blocked`): the first piece takes
        the task's own title and spec, which an in-progress or a finished task's are not to
        lose (NotAllowed otherwise)."""
        project = await self._project(request.project)
        tasks = stored.TaskRecords(self.records)
        found = await self._require_task(project, request.key)
        if names.is_person(found.assignee):
            raise NotAllowed(
                f"{found.key!r} is a person's task",
                hint="A person's task is theirs to plan (28.2); an agent plans its reports'.",
            )
        if found.assignee:
            await self._in_subtree(found.assignee)
        else:
            await self._plans_in(project, found.feature)
        if found.state not in _UNSTARTED:
            raise NotAllowed(
                f"{found.key!r} is {found.state}: only a task that has not started is split",
                hint="A split rewrites the first piece, so it is done before the work begins.",
            )
        first, *rest = request.into
        keys = [found.key]
        for _ in rest:
            keys.append(await self._next_key(tasks, project, found.feature))
        pieces = [
            found.model_copy(update={"title": first.title, "spec": first.spec}),
            *(
                stored.Task(
                    project=project,
                    feature=found.feature,
                    key=key,
                    title=piece.title,
                    spec=piece.spec,
                    task_kind=found.task_kind,
                    repo=found.repo,
                    needs=list(found.needs),
                )
                for key, piece in zip(keys[1:], rest, strict=True)
            ),
        ]
        note = stored.Note(
            owner_kind=OwnerKind.TASK,
            owner=found.id,
            note_kind=NoteKind.SYSTEM,
            text=f"Split into {_listed(keys)}.",
            author="udl",
        )
        saved = await tasks.save_all(pieces, also=[note])
        return Tasks(project=project, tasks=[as_shape(Task, one) for one in saved])

    async def add_link(self, request: AddLinkRequest) -> Link:
        """Link something to a feature or a task (one URL is one link: adding it
        again gives the one that is there)."""
        project = await self._project(request.project)
        await self._owner_ids(project, request.owner_kind, request.owner)
        try:
            found = await LinkRecords(self.records).add(
                project=project,
                owner_kind=request.owner_kind,
                owner=request.owner,
                kind=request.link_kind,
                url=request.url,
                title=request.title,
            )
        except ValueError as error:
            raise ConfigError(
                str(error), hint="A pull, issue, commit or branch link is a GitHub URL."
            ) from None
        return as_shape(Link, found)

    async def remove_link(self, request: RemoveLinkRequest) -> Deleted:
        """Unlink something from what it hangs on (canonicalised again, so any form of the URL
        finds the one stored)."""
        project = await self._project(request.project)
        links = LinkRecords(self.records)
        url = canonical(request.url)
        for found in await links.for_owner(project, request.owner_kind, request.owner):
            if found.url == url:
                return Deleted(deleted=await links.delete(found))
        return Deleted(deleted=False)

    async def find_links(self, request: FindLinksRequest) -> Links:
        """What hangs on a URL (the other way round from a task's own links): the tasks a PR
        belongs to, however the URL is written."""
        read = await self._read_filter()
        all_links = await LinkRecords(self.records).by_url(request.url)
        resources = await self._task_resources(
            {
                one.project: {link.owner for link in all_links if link.owner_kind == OwnerKind.TASK}
                for one in all_links
            }
        )
        found = [one for one in all_links if read.allows(_link_resource(one, resources))]
        return Links(url=canonical(request.url), links=[as_shape(Link, one) for one in found])

    # -- what a text names (45.22) -------------------------------------------------------------

    async def references(self, request: ReferencesRequest) -> References:
        """What the references in a text point at (45.22): each one resolved against udl and
        GitHub, in the order asked; one that is missing is left out. Records are read once for
        the whole call, GitHub's answers are cached for a few minutes and a call spends only a
        few requests, and a caller who may read only part of a project sees only what hangs on
        a task they may read."""
        read = await self._read_filter()
        service = self.service
        repo = await self._reference_repo(request.project, request.repo)
        state = _ReferenceState(
            project=request.project,
            repo=repo,
            read=read,
            service=service,
            workspace=str(service.workspace or "") if service is not None else "",
            wanted={},
            projects={},
            links={},
            resources={},
            accounts={},
            github_budget=_REF_GITHUB_BUDGET,
            github_deadline=time.monotonic() + _REF_GITHUB_DEADLINE,
            agents_all=None,
            agent_refs={},
        )
        self._collect_wanted(state, request.refs)
        await self._project_data(state, request.project)
        found: list[Reference] = []
        later: list[str] = []
        for text in request.refs:
            one = await self._resolve_reference(text, state)
            if one is not None:
                found.append(one)
            elif text.strip() in state.deferred:
                later.append(text.strip())
        return References(project=request.project, refs=found, later=later)

    def _collect_wanted(self, state: _ReferenceState, refs: Sequence[str]) -> None:
        """Note what each reference asks for, so each project's records are read by key."""
        for text in refs:
            ref = text.strip()
            if not ref:
                continue
            udl = canonical_udl(ref)
            if udl is not None:
                kind, named, key = udl
                where = named or state.project
                if not where:
                    continue
                wanted = state.wanted.setdefault(where, _WantedReferences())
                self._want_udl(wanted, kind, key)
                continue
            address = github_address(ref)
            if address is not None:
                wanted = state.wanted.setdefault(state.project, _WantedReferences())
                if address.kind == "pull" and address.number is not None:
                    wanted.links.add(
                        canonical(f"https://github.com/{address.slug}/pull/{address.number}")
                    )
                elif address.kind == "issue" and address.number is not None:
                    wanted.links.add(
                        canonical(f"https://github.com/{address.slug}/issues/{address.number}")
                    )
                elif address.kind == "commit":
                    wanted.links.add(
                        canonical(f"https://github.com/{address.slug}/commit/{address.sha}")
                    )
                elif address.kind == "branch":
                    branch = quote(address.rest, safe="/")
                    wanted.links.add(canonical(f"https://github.com/{address.slug}/tree/{branch}"))
                elif address.kind == "file":
                    wanted.links.add(canonical(ref))
                continue
            number = parse_number(ref)
            if number is not None and state.repo is not None:
                wanted = state.wanted.setdefault(state.project, _WantedReferences())
                wanted.links.add(canonical(f"https://github.com/{state.repo.github}/pull/{number}"))
                wanted.links.add(
                    canonical(f"https://github.com/{state.repo.github}/issues/{number}")
                )
                continue
            key = parse_key(ref)
            if key is not None:
                kind, name = key
                wanted = state.wanted.setdefault(state.project, _WantedReferences())
                self._want_udl(wanted, kind, name)
                continue
            branch = parse_branch(ref)
            if branch is not None and state.repo is not None:
                wanted = state.wanted.setdefault(state.project, _WantedReferences())
                wanted.links.add(
                    canonical(
                        f"https://github.com/{state.repo.github}/tree/{quote(branch, safe='/')}"
                    )
                )
                continue
            commit = parse_commit(ref)
            if commit is not None and state.repo is not None:
                wanted = state.wanted.setdefault(state.project, _WantedReferences())
                wanted.links.add(
                    canonical(f"https://github.com/{state.repo.github}/commit/{commit}")
                )
                continue
            parsed = parse_file(ref)
            if parsed is not None and state.repo is not None:
                wanted = state.wanted.setdefault(state.project, _WantedReferences())
                wanted.links.add(
                    canonical(
                        f"https://github.com/{state.repo.github}/blob/"
                        f"{quote(state.repo.base_branch, safe='/')}/{quote(parsed.path, safe='/')}"
                    )
                )

    @staticmethod
    def _want_udl(wanted: _WantedReferences, kind: str, key: str) -> None:
        if kind == "task":
            wanted.tasks.add(key)
        elif kind == "feature":
            wanted.features.add(key)
        elif kind == "question":
            wanted.questions.add(key)
        elif kind == "action":
            wanted.actions.add(key)

    async def _reference_repo(self, project: str, name: str | None) -> stored.Repo | None:
        """The repo a text is in: `name` (its own name or GitHub slug), or the project's only
        repo when it has one."""
        repos = stored.RepoRecords(self.records)
        if name:
            found = await repos.repo(project, name)
            if found is not None:
                return found
            for one in await repos.repos(project):
                if one.github.lower() == name.lower():
                    return one
            return None
        every = await repos.repos(project)
        return every[0] if len(every) == 1 else None

    async def _project_data(self, state: _ReferenceState, project: str) -> _ProjectReferences:
        """What the texts name in `project`, read once for the whole call: only the records
        asked for, and in one more query the tasks a found link or question hangs on."""
        known = state.projects.get(project)
        if known is not None:
            return known
        wanted = state.wanted.get(project, _WantedReferences())
        features = {
            one.key: one
            for one in await self.records.list(
                stored.Feature,
                RecordQuery(where={"project": project}, among={"key": frozenset(wanted.features)}),
            )
        }
        tasks = {
            one.key: one
            for one in await self.records.list(
                stored.Task,
                RecordQuery(where={"project": project}, among={"key": frozenset(wanted.tasks)}),
            )
        }
        questions = {
            one.key: one
            for one in await self.records.list(
                stored.Question,
                RecordQuery(where={"project": project}, among={"key": frozenset(wanted.questions)}),
            )
        }
        actions = {
            one.key: one
            for one in await self.records.list(
                stored.HumanAction,
                RecordQuery(where={"project": project}, among={"key": frozenset(wanted.actions)}),
            )
        }
        links = list(
            await self.records.list(
                stored.Link,
                RecordQuery(where={"project": project}, among={"url": frozenset(wanted.links)}),
            )
        )
        links.sort(key=lambda link: link.url)
        extra: set[str] = set()
        for link in links:
            if link.owner_kind == OwnerKind.TASK:
                extra.add(link.owner)
        for question in questions.values():
            if question.task:
                extra.add(question.task)
        for action in actions.values():
            if action.task:
                extra.add(action.task)
            if action.after:
                extra.add(action.after)
        extra -= set(tasks)
        for one in await self.records.list(
            stored.Task,
            RecordQuery(where={"project": project}, among={"key": frozenset(extra)}),
        ):
            tasks[one.key] = one
        rule = await self._rule(state.read.statements)
        await rule.learn(
            [*(one.to for one in questions.values()), *(one.assignee for one in actions.values())]
        )
        data = _ProjectReferences(
            features=features,
            tasks=tasks,
            questions=questions,
            actions=actions,
            links=links,
            rule=rule,
        )
        state.projects[project] = data
        for task in tasks.values():
            state.resources[(project, task.key)] = _task_resource_of(task)
        for link in links:
            state.links.setdefault(link.url, []).append(link)
        return data

    async def _reference_account(
        self, state: _ReferenceState, project: str, github: str
    ) -> str | None:
        """The account of `project`'s repo for `github`, read once per call."""
        key = (project, github)
        if key not in state.accounts:
            state.accounts[key] = await self._repo_account(state.service, project, github)
        return state.accounts[key]

    def _remember_github(
        self, key: tuple[str, str, str], now: float, value: BaseModel | None
    ) -> None:
        """Keep one GitHub answer for a few minutes, bounded to the newest answers."""
        cache = self._reference_cache
        cache[key] = (now + _REF_CACHE_SECONDS, value)
        cache.move_to_end(key)
        while len(cache) > _REF_CACHE_MAX:
            cache.popitem(last=False)

    async def _github_answer(
        self,
        state: _ReferenceState,
        name: str,
        request: dict[str, object],
        *,
        ref: str = "",
        answer_on_refusal: bool = False,
    ) -> BaseModel | None:
        """One GitHub answer, or None when the thing is missing, GitHub is slow, or the call
        has spent its few requests. A successful answer (or a missing one) is cached for a few
        minutes; a timeout or failure is not, so the next call may try again, and the ref is
        named in `later`."""
        service = state.service
        if service is None:
            return None
        now = time.monotonic()
        if now >= state.github_deadline:
            if ref:
                state.deferred.add(ref)
            return None
        key = (state.workspace, name, repr(sorted(request.items())))
        cached = self._reference_cache.get(key)
        if cached is not None:
            expires, value = cached
            if expires > now:
                self._reference_cache.move_to_end(key)
                return value
            del self._reference_cache[key]
        cost = 8 if name == "github_get_pull" else 1
        if state.github_budget < cost:
            if ref:
                state.deferred.add(ref)
            return None
        remaining = state.github_deadline - now
        if remaining <= 0:
            if ref:
                state.deferred.add(ref)
            return None
        state.github_budget -= cost
        # (udl reads GitHub on its own behalf once the caller's rights to the reference are
        # checked: a guest who may read the task it hangs on is not given GitHub's operations.)
        from udl.people.principals import current_principal

        calling = current_principal.set(None)
        try:
            answer = await asyncio.wait_for(
                service.call(name, request),
                timeout=min(_REF_GITHUB_TIMEOUT, remaining),
            )
        except TimeoutError:
            if ref:
                state.deferred.add(ref)
            return None
        except DoesNotExist:
            self._remember_github(key, now, None)
            return None
        except NotAllowed:
            if answer_on_refusal:
                self._remember_github(key, now, None)
                return None
            if ref:
                state.deferred.add(ref)
            return None
        except PluginError, UDLError:
            if ref:
                state.deferred.add(ref)
            return None
        finally:
            current_principal.reset(calling)
        self._remember_github(key, now, answer)
        return answer

    def _link_reference(
        self, ref: str, link: stored.Link, state: _ReferenceState
    ) -> Reference | None:
        """A stored link as a reference: its title, state and, for a pull, checks and review."""
        kind = _LINK_REFERENCE_KINDS.get(link.link_kind)
        if kind is None:
            return None
        owner = None
        data = state.projects.get(link.project)
        if data is not None and link.owner_kind == OwnerKind.TASK:
            owner = data.tasks.get(link.owner)
        return Reference(
            ref=ref,
            kind=kind,
            key=_link_key(kind, link.url),
            title=link.title,
            state=link.state.state,
            url=link.url,
            project=link.project,
            assignee=owner.assignee if owner is not None else None,
            size=owner.size if owner is not None else None,
            updated_at=link.updated_at,
            checks=link.state.checks if kind == "pull" else None,
            review=link.state.review if kind == "pull" else None,
        )

    def _stored_reference_for(
        self,
        ref: str,
        urls: Sequence[str],
        state: _ReferenceState,
        kinds: tuple[str, ...],
    ) -> tuple[Reference | None, bool]:
        """A readable stored link to one of `urls`, and whether any matching link was stored."""
        had = False
        for url in urls:
            for link in state.links.get(canonical(url), []):
                if link.link_kind not in kinds:
                    continue
                if _LINK_REFERENCE_KINDS.get(link.link_kind) is None:
                    continue
                had = True
                if state.read.allows(_link_resource(link, state.resources)):
                    found = self._link_reference(ref, link, state)
                    if found is not None:
                        return found, True
        return None, had

    def _may_read_github(self, state: _ReferenceState, url: str) -> bool:
        """Whether the caller may see a GitHub thing at `url`: the whole project, or a task
        they may read that the thing hangs on."""
        if state.read.allows(res.project(state.project)):
            return True
        for link in state.links.get(canonical(url), []):
            if link.owner_kind != OwnerKind.TASK:
                continue
            if state.read.allows(_link_resource(link, state.resources)):
                return True
        return False

    async def _resolve_reference(self, text: str, state: _ReferenceState) -> Reference | None:
        """One reference text, resolved to what it points at, or None when it is missing."""
        ref = text.strip()
        if not ref:
            return None
        udl = canonical_udl(ref)
        if udl is not None:
            return await self._udl_reference(ref, udl, state)
        address = github_address(ref)
        if address is not None:
            return await self._github_address_reference(ref, address, state)
        number = parse_number(ref)
        if number is not None:
            if state.repo is None:
                return None
            return await self._github_number_reference(ref, state.repo, number, state)
        key = parse_key(ref)
        if key is not None:
            kind, name = key
            return await self._udl_reference(ref, (kind, state.project, name), state)
        branch = parse_branch(ref)
        if branch is not None:
            if state.repo is None:
                return None
            url = f"https://github.com/{state.repo.github}/tree/{quote(branch, safe='/')}"
            stored, had = self._stored_reference_for(ref, [url], state, ("branch",))
            if stored is not None:
                return stored
            if had or not self._may_read_github(state, url):
                return None
            account = await self._reference_account(state, state.project, state.repo.github)
            if account is None:
                return None
            return await self._github_branch_reference(
                ref, state.repo.github, branch, account=account, state=state
            )
        commit = parse_commit(ref)
        if commit is not None:
            if state.repo is None:
                return None
            url = f"https://github.com/{state.repo.github}/commit/{commit}"
            stored, had = self._stored_reference_for(ref, [url], state, ("commit",))
            if stored is not None:
                return stored
            if had or not self._may_read_github(state, url):
                return None
            account = await self._reference_account(state, state.project, state.repo.github)
            if account is None:
                return None
            return await self._github_commit_reference(
                ref, state.repo.github, commit, account=account, state=state
            )
        parsed = parse_file(ref)
        if parsed is not None:
            if state.repo is None:
                return None
            url = (
                f"https://github.com/{state.repo.github}/blob/"
                f"{quote(state.repo.base_branch, safe='/')}/{quote(parsed.path, safe='/')}"
            )
            stored, had = self._stored_reference_for(ref, [url], state, ("file",))
            if stored is not None:
                if parsed.fragment:
                    return stored.model_copy(
                        update={"url": f"{stored.url.partition('#')[0]}#{parsed.fragment}"}
                    )
                return stored
            if had or not self._may_read_github(state, url):
                return None
            account = await self._reference_account(state, state.project, state.repo.github)
            if account is None:
                return None
            return await self._github_file_at(
                ref,
                state.repo.github,
                state.repo.base_branch,
                parsed.path,
                parsed.fragment,
                account=account,
                state=state,
            )
        return None

    async def _udl_reference(
        self, ref: str, udl: tuple[str, str, str], state: _ReferenceState
    ) -> Reference | None:
        """A `udl:` URL or a task key, resolved to its record, when the caller may read it."""
        kind, named, key = udl
        where = named or state.project
        if where and not state.read.may_see(res.project(where)):
            return None
        if kind == "agent":
            return await self._agent_reference(ref, key, state)
        data = await self._project_data(state, where)
        if kind == "task":
            task = data.tasks.get(key)
            if task is None or not state.read.allows(_task_resource_of(task)):
                return None
            return Reference(
                ref=ref,
                kind="task",
                key=key,
                title=task.title,
                state=task.state,
                url=f"udl:task/{where}/{key}",
                project=where,
                summary=plain_summary(task.spec),
                assignee=task.assignee,
                size=task.size,
                updated_at=task.updated_at,
            )
        if kind == "feature":
            feature = data.features.get(key)
            if feature is None or not state.read.may_see(_feature_resource_of(where, key)):
                return None
            return Reference(
                ref=ref,
                kind="feature",
                key=key,
                title=feature.title,
                state=feature.status,
                url=f"udl:feature/{where}/{key}",
                project=where,
                summary=plain_summary(feature.spec),
                updated_at=feature.updated_at,
            )
        if kind == "question":
            question = data.questions.get(key)
            if question is None:
                return None
            resource = _task_resource_or_project(where, question.task, state.resources)
            if not state.read.allows(resource) or not data.rule.sees_question(question):
                return None
            return Reference(
                ref=ref,
                kind="question",
                key=key,
                title=question.title,
                state=question.state.value,
                url=f"udl:question/{where}/{key}",
                project=where,
                summary=plain_summary(question.text),
                updated_at=question.updated_at,
            )
        if kind == "action":
            action = data.actions.get(key)
            if action is None:
                return None
            resource = _task_resource_or_project(
                where, action.task or action.after, state.resources
            )
            if not state.read.allows(resource) or not data.rule.sees_action(action):
                return None
            return Reference(
                ref=ref,
                kind="action",
                key=key,
                title=action.title,
                state=action.state.value,
                url=f"udl:action/{where}/{key}",
                project=where,
                summary=plain_summary(action.text),
                assignee=action.assignee,
                updated_at=action.updated_at,
            )
        return None

    async def _agent_reference(
        self, ref: str, name: str, state: _ReferenceState
    ) -> Reference | None:
        """An agent reference, when the caller may read the project it is shown in."""
        if not state.read.allows(res.project(state.project)):
            return None
        if state.agents_all is None:
            state.agents_all = {
                one.name: one for one in await stored.AgentRecords(self.records).agents()
            }
        agent = state.agents_all.get(name)
        if agent is None:
            return None
        cached = state.agent_refs.get(name)
        if cached is not None:
            return cached.model_copy(update={"ref": ref})
        info = await self._agent_info(agent)
        one = Reference(
            ref=ref,
            kind="agent",
            key=agent.name,
            title=agent.title,
            state=info.status.value,
            url=f"udl:agent/{agent.name}",
            summary=plain_summary(agent.brief),
            updated_at=agent.updated_at,
        )
        state.agent_refs[name] = one
        return one

    async def _github_address_reference(
        self, ref: str, address: GitHubAddress, state: _ReferenceState
    ) -> Reference | None:
        """A GitHub URL, resolved by what part of GitHub it names."""
        url: str | None = None
        kinds: tuple[str, ...] = ()
        number: int | None = None
        if address.kind == "pull":
            number = address.number
            if number is None:
                return None
            url = canonical(f"https://github.com/{address.slug}/pull/{number}")
            kinds = ("pull",)
        elif address.kind == "issue":
            number = address.number
            if number is None:
                return None
            url = canonical(f"https://github.com/{address.slug}/issues/{number}")
            kinds = ("issue",)
        elif address.kind == "commit":
            url = canonical(f"https://github.com/{address.slug}/commit/{address.sha}")
            kinds = ("commit",)
        elif address.kind == "branch":
            branch = quote(address.rest, safe="/")
            url = canonical(f"https://github.com/{address.slug}/tree/{branch}")
            kinds = ("branch",)
        elif address.kind == "file":
            url = canonical(ref)
            kinds = ("file",)
        if url is None:
            return None
        stored, had = self._stored_reference_for(ref, [url], state, kinds)
        if stored is not None:
            if address.kind == "file" and address.fragment:
                return stored.model_copy(
                    update={"url": f"{stored.url.partition('#')[0]}#{address.fragment}"}
                )
            return stored
        if had or not self._may_read_github(state, url):
            return None
        account = await self._reference_account(state, state.project, address.slug)
        if account is None:
            return None
        if address.kind == "pull":
            if number is None:
                return None
            return await self._github_pull_reference(
                ref, address.slug, number, account=account, state=state
            )
        if address.kind == "issue":
            if number is None:
                return None
            return await self._github_issue_reference(
                ref, address.slug, number, account=account, state=state
            )
        if address.kind == "commit":
            return await self._github_commit_reference(
                ref, address.slug, address.sha, account=account, state=state
            )
        if address.kind == "branch":
            return await self._github_branch_reference(
                ref, address.slug, address.rest, account=account, state=state
            )
        pieces = [piece for piece in address.rest.split("/") if piece]
        for index in range(len(pieces) - 1, 0, -1):
            branch = "/".join(pieces[:index])
            found = await self._github_answer(
                state,
                "github_get_branch",
                self._with_account({"repo": address.slug, "branch": branch}, account),
                ref=ref,
            )
            if found is None:
                continue
            path = "/".join(pieces[index:])
            return await self._github_file_at(
                ref,
                address.slug,
                branch,
                path,
                address.fragment,
                account=account,
                state=state,
            )
        return None

    def _with_account(self, request: dict[str, object], account: str | None) -> dict[str, object]:
        """`request` with `account` when there is one."""
        if account is not None:
            return {**request, "account": account}
        return request

    async def _github_pull_reference(
        self,
        ref: str,
        slug: str,
        number: int,
        *,
        account: str | None,
        state: _ReferenceState,
    ) -> Reference | None:
        """A pull, resolved through `github_get_pull`."""
        detail = await self._github_answer(
            state,
            "github_get_pull",
            self._with_account({"repo": slug, "number": number}, account),
            ref=ref,
        )
        if detail is None:
            return None
        answer = PullAnswer.model_validate(detail)
        state_word = pull_state_of(detail)
        return Reference(
            ref=ref,
            kind="pull",
            key=str(number),
            title=answer.title,
            state=state_word.state,
            url=f"https://github.com/{slug}/pull/{number}",
            summary=plain_summary(answer.body),
            updated_at=answer.updated_at,
            checks=state_word.checks,
            review=state_word.review,
        )

    async def _github_issue_reference(
        self,
        ref: str,
        slug: str,
        number: int,
        *,
        account: str | None,
        state: _ReferenceState,
    ) -> Reference | None:
        """An issue, resolved through `github_get_issue`."""
        detail = await self._github_answer(
            state,
            "github_get_issue",
            self._with_account({"repo": slug, "number": number}, account),
            ref=ref,
            answer_on_refusal=True,
        )
        if detail is None:
            return None
        answer = IssueAnswer.model_validate(detail)
        return Reference(
            ref=ref,
            kind="issue",
            key=str(number),
            title=answer.title,
            state=answer.state,
            url=f"https://github.com/{slug}/issues/{number}",
            summary=plain_summary(answer.body),
            updated_at=answer.updated_at,
        )

    async def _github_number_reference(
        self,
        ref: str,
        repo: stored.Repo,
        number: int,
        state: _ReferenceState,
    ) -> Reference | None:
        """A bare `#254`: a stored link first, else the repo's pull with that number, else its
        issue."""
        pull_url = canonical(f"https://github.com/{repo.github}/pull/{number}")
        issue_url = canonical(f"https://github.com/{repo.github}/issues/{number}")
        stored, had = self._stored_reference_for(
            ref, [pull_url, issue_url], state, ("pull", "issue")
        )
        if stored is not None:
            return stored
        if had:
            return None
        if not self._may_read_github(state, pull_url) and not self._may_read_github(
            state, issue_url
        ):
            return None
        account = await self._reference_account(state, repo.project, repo.github)
        if account is None:
            return None
        found = await self._github_pull_reference(
            ref, repo.github, number, account=account, state=state
        )
        if found is not None:
            return found
        return await self._github_issue_reference(
            ref, repo.github, number, account=account, state=state
        )

    async def _github_commit_reference(
        self,
        ref: str,
        slug: str,
        sha: str,
        *,
        account: str | None = None,
        state: _ReferenceState,
    ) -> Reference | None:
        """A commit, resolved through `github_get_commit`."""
        detail = await self._github_answer(
            state,
            "github_get_commit",
            self._with_account({"repo": slug, "sha": sha}, account),
            ref=ref,
        )
        if detail is None:
            return None
        answer = CommitAnswer.model_validate(detail)
        return Reference(
            ref=ref,
            kind="commit",
            key=sha,
            title=answer.title,
            url=f"https://github.com/{slug}/commit/{sha}",
            summary=plain_summary(answer.message),
            updated_at=answer.committed_at,
        )

    async def _github_branch_reference(
        self,
        ref: str,
        slug: str,
        branch: str,
        *,
        account: str | None = None,
        state: _ReferenceState,
    ) -> Reference | None:
        """A branch, resolved through `github_get_branch`."""
        detail = await self._github_answer(
            state,
            "github_get_branch",
            self._with_account({"repo": slug, "branch": branch}, account),
            ref=ref,
        )
        if detail is None:
            return None
        answer = BranchAnswer.model_validate(detail)
        name = answer.name or branch
        return Reference(
            ref=ref,
            kind="branch",
            key=name,
            title=name,
            url=f"https://github.com/{slug}/tree/{quote(name, safe='/')}",
        )

    async def _github_file_at(
        self,
        ref: str,
        slug: str,
        branch: str,
        path: str,
        fragment: str,
        *,
        account: str | None,
        state: _ReferenceState,
    ) -> Reference | None:
        """A file, checked against `github_list_paths` (a truncated listing leaves it out)."""
        detail = await self._github_answer(
            state,
            "github_list_paths",
            self._with_account({"repo": slug, "ref": branch}, account),
            ref=ref,
        )
        if detail is None:
            return None
        answer = PathsAnswer.model_validate(detail)
        if answer.truncated or path not in answer.paths:
            return None
        url = f"https://github.com/{slug}/blob/{quote(branch, safe='/')}/{quote(path, safe='/')}"
        if fragment:
            url = f"{url}#{fragment}"
        return Reference(
            ref=ref,
            kind="file",
            key=path,
            title=path,
            url=url,
        )

    async def import_plan(self, request: ImportPlanRequest) -> ImportReport:
        """Read plan files into udl: their features and their tasks, by key (26.7).

        A feature or a task the plan names and udl does not have is made; one udl has is changed
        where the plan changed it, and left alone where it did not. A task's state is udl's: a
        plan's mark never moves a task udl has moved on, and the report says where they differ.
        A `dry_run` reports what it would do and writes nothing. What the plan names is read
        and every spec is checked (against `SPEC_MAX`) before anything is written, and the write
        is one batch: an import is all of a plan, or none of it — a spec over the limit is a
        NotAllowed that names the feature or task and its length."""
        project = await self._project(request.project)
        plan = merge(*(read_plan_file(name) for name in request.files))
        features = stored.FeatureRecords(self.records)
        tasks = stored.TaskRecords(self.records)
        report = ImportReport(unplaced=plan.unplaced)
        # (A project that imported before 26.7's fix has a `plan` feature: say so, rather than
        # leaving it silently stale beside the new `plan-<stem>` ones. An import whose own plan
        # feature is `plan` — a file named `___.md` — is writing to it, not finding it stale.)
        if PLAN_KEY not in {one.key for one in plan.features} and (
            await features.feature(project, PLAN_KEY) is not None
        ):
            report.kept.append(f"{PLAN_KEY}: an older import's plan feature, left as it is")
        made = await self._planned(features, tasks, project, plan, report)
        # (The phases the plan marks open: their status must not come out `done` because their
        # tasks are, 30.3's import's second bug.)
        open_features = {(project, one.key) for one in plan.features if one.state == OPEN}
        if not request.dry_run:
            await self._write_import(made, open_features=open_features)
        return report

    async def _planned(
        self,
        features: stored.FeatureRecords,
        tasks: stored.TaskRecords,
        project: str,
        plan: ParsedPlan,
        report: ImportReport,
    ) -> list[Record]:
        """What the import would write: every feature and task the plan names that udl does not
        have, and every one it has that the plan changed, as records.

        Nothing is written here, so a dry run and a real import agree; and every spec's length
        is checked (against `SPEC_MAX`), so a too-long one refuses the whole import before
        anything is written rather than half of it."""
        made: list[Record] = []
        for parsed in plan.features:
            if parsed.spec and len(parsed.spec) > SPEC_MAX:
                raise NotAllowed(
                    f"feature {parsed.key}'s spec is {len(parsed.spec)} characters, over the "
                    f"{SPEC_MAX} a spec may be",
                    hint="Split the file, or leave the section out of the plan.",
                )
            found = await features.feature(project, parsed.key)
            title = parsed.title or parsed.key
            if found is None:
                made.append(
                    stored.Feature(
                        project=project,
                        key=parsed.key,
                        title=title,
                        spec=parsed.spec,
                        order=int(parsed.key) if parsed.key.isdigit() else 0,
                    )
                )
                report.created.append(parsed.key)
            else:
                changed: dict[str, object] = {}
                if found.title != title:
                    changed["title"] = title
                if parsed.spec and found.spec != parsed.spec:
                    changed["spec"] = parsed.spec
                if parsed.state == OPEN and found.status == "done":
                    # (A udl that took the buggy import has the phase `done` while its mark is
                    # open: the import opens it again, as the mark says.)
                    changed["status"] = "active"
                if changed:
                    made.append(found.model_copy(update=changed))
                    report.updated.append(parsed.key)
                else:
                    report.unchanged.append(parsed.key)
            for one in parsed.tasks:
                await self._planned_task(tasks, project, parsed.key, one, made, report)
        return made

    async def _planned_task(
        self,
        tasks: stored.TaskRecords,
        project: str,
        feature: str,
        parsed: ParsedTask,
        made: list[Record],
        report: ImportReport,
    ) -> None:
        """One task the plan names, as a record in the same batch as its feature (made, or
        kept): one write is what keeps a task from being left without its feature, not the
        order within it, so there is no per-task check here."""
        if parsed.spec and len(parsed.spec) > SPEC_MAX:
            raise NotAllowed(
                f"task {parsed.key}'s spec is {len(parsed.spec)} characters, over the "
                f"{SPEC_MAX} a spec may be",
                hint="Split the card, or leave the section out of the plan.",
            )
        title = parsed.title or parsed.key
        held = await tasks.task(project, parsed.key)
        if held is None:
            made.append(
                stored.Task(
                    project=project,
                    feature=feature,
                    key=parsed.key,
                    title=title,
                    spec=parsed.spec,
                    needs=parsed.needs,
                    state=parsed.state,
                    size=parsed.size,
                )
            )
            report.created.append(parsed.key)
            return
        changed: dict[str, object] = {}
        if held.title != title:
            changed["title"] = title
        if parsed.spec and held.spec != parsed.spec:
            changed["spec"] = parsed.spec
        if parsed.needs and held.needs != parsed.needs:
            changed["needs"] = parsed.needs
        if parsed.size is not None and held.size != parsed.size:
            changed["size"] = parsed.size
        if changed:
            made.append(held.model_copy(update=changed))
            report.updated.append(parsed.key)
        else:
            report.unchanged.append(parsed.key)
        if parsed.state != held.state:
            report.kept.append(
                f"{parsed.key}: udl has it {held.state}, the plan says {parsed.state}"
            )

    async def _write_import(
        self, made: list[Record], *, open_features: Collection[tuple[str, str]] = frozenset()
    ) -> None:
        """Everything the import planned, as one write — all of it, or none: its features and
        its tasks, with each feature's status following the tasks the batch writes."""
        if not made:
            return
        await stored.TaskRecords(self.records).import_all(made, open_features=open_features)
        for one in made:
            if isinstance(one, stored.Feature):
                await scan_links(self.records, one.project, OwnerKind.FEATURE, one.key, one.spec)
            elif isinstance(one, stored.Task):
                await scan_links(self.records, one.project, OwnerKind.TASK, one.key, one.spec)

    async def add_note(self, request: AddNoteRequest, *, service: UDLService) -> NoteInfo:
        """Write a note on a feature or a task (appended: a correction is another note), as
        whoever is calling: an agent's note is the agent's, and a system note is udl's own.
        `reply_to` is another note of the same owner, and `mentions` are model names from
        `list_mentionable` (a mention this person cannot use is refused before the note is
        written)."""
        if request.note_kind is NoteKind.SYSTEM:
            raise NotAllowed(
                "A system note is udl's own: the moves and the splits write them",
                hint="Write a note of another kind: a progress, a decision, a finding or a review.",
            )
        project = await self._project(request.project)
        owners = await self._owner_ids(project, request.owner_kind, request.owner)
        notes = stored.NoteRecords(self.records)
        reply_to = request.reply_to
        if request.reply_to is not None:
            reply = await notes.get(request.reply_to)
            if (
                reply is None
                or reply.owner_kind is not request.owner_kind
                or reply.owner != owners[0]
            ):
                raise NotAllowed(
                    "A reply must be to a note on the same item",
                    hint="Name a note of this task, feature, question or action as `reply_to`.",
                )
            reply_to = await notes.root(reply)
        chosen: list[Mention] = []
        if request.mentions:
            offered = await self.list_mentionable(
                ListMentionableRequest(project=project), service=service
            )
            by_name = {one.name: one for one in offered.models}
            for wanted in request.mentions:
                found = by_name.get(wanted)
                if found is None:
                    raise NotAllowed(
                        f"You cannot mention {wanted!r} here",
                        hint="Pick a model from `orch_list_mentionable`: "
                        + (", ".join(sorted(by_name)) or "none is available"),
                    )
                chosen.append(
                    Mention(
                        kind=found.kind,
                        name=found.name,
                        runner=found.runner,
                        provider=found.provider,
                        host=found.host,
                        model=found.model,
                    )
                )
            unique: dict[tuple[str | None, str | None, str | None, str], Mention] = {}
            for one in chosen:
                unique.setdefault((one.runner, one.provider, one.host, one.model), one)
            chosen = list(unique.values())
        from udl.core.service import principal  # (the caller's, as each interface set it)

        who = _by(principal()).who
        note = await notes.add(
            stored.Note(
                owner_kind=request.owner_kind,
                owner=owners[0],
                note_kind=request.note_kind,
                text=request.text,
                author=who,
                reply_to=reply_to,
                mentions=chosen,
                asked_by=who if chosen else "",
            )
        )
        events = self.records.events
        if chosen and events is not None:
            await events.emit(
                NOTE_ADDED.name,
                NoteAdded(
                    project=project,
                    owner_kind=request.owner_kind.value,
                    owner=request.owner,
                    note=str(note.id),
                    author=note.author,
                    mentions=[one.name or one.model for one in chosen],
                ),
                dedupe_key=f"note.added:{note.id}",
            )
        return (await self._note_infos([note]))[0]

    async def stop_mention(self, request: StopMentionRequest) -> MentionRunInfo:
        """Stop a waiting or answering mention's answer: it is marked stopped and its token
        stops working. Anyone who may write in the run's project may stop it (an answer costs
        money); an answered, failed or stopped run is left as it is."""
        runs = stored.MentionRunRecords(self.records)
        found = await runs.get(request.run)
        if found is None:
            raise DoesNotExist(f"There is no mention run {request.run}")
        read = await self._read_filter()
        if not read.allows(res.project(found.project)):
            raise DoesNotExist(f"There is no mention run {request.run}")
        if self._mentions is not None:
            stopped = await self._mentions.stop(found)
        else:
            stopped = await mentions.stop_run(
                runs,
                stored.MentionTokenRecords(self.records),
                found,
                self.clock.now(),
            )
        return mentions.mention_run_info(stopped)

    async def retry_mention(self, request: RetryMentionRequest) -> MentionRunInfo:
        """Put a failed or stopped mention run back in the queue, dropping any token it had.
        Only the person who asked may try a mention again; an answered, waiting or answering
        run is left as it is."""
        runs = stored.MentionRunRecords(self.records)
        found = await runs.get(request.run)
        if found is None:
            raise DoesNotExist(f"There is no mention run {request.run}")
        read = await self._read_filter()
        if not read.allows(res.project(found.project)):
            raise DoesNotExist(f"There is no mention run {request.run}")
        if _by(_caller()).who != found.asked_by:
            raise NotAllowed("Only the person who asked may try a mention again")
        if self.service is not None and not await mentions.may_run(
            self.service, self.records, found
        ):
            if not await reading.may(
                self.service, self.records, found.asked_by, "orch.read", res.project(found.project)
            ):
                raise NotAllowed("The person who asked can no longer read this project")
            raise NotAllowed("The person who asked can no longer use harnesses here")
        if self._mentions is not None:
            retried = await self._mentions.retry(found)
        else:
            retried = await mentions.retry_run(
                runs, stored.MentionTokenRecords(self.records), found
            )
        return mentions.mention_run_info(retried)

    async def _note_infos(self, notes: Sequence[stored.Note]) -> list[NoteInfo]:
        """Notes with the answer runs of their mentions (66.2)."""
        runs = stored.MentionRunRecords(self.records)
        by_note = await runs.for_notes([note.id for note in notes])
        shaped: list[NoteInfo] = []
        for note in notes:
            runs_by = by_note.get(note.id, [])
            shaped.append(
                as_shape(NoteInfo, note).model_copy(
                    update={"runs": [mentions.mention_run_info(one) for one in runs_by]}
                )
            )
        return shaped

    async def mark_answers_seen(self, request: MarkAnswersSeenRequest) -> AnswersSeen:
        """Mark the answers to your mentions on an item seen: the page calls this once the
        answer is on screen. Only a person in the browser (or the server's owner) may call it,
        and only their own answers are marked."""
        who = _caller()
        if not principals.browser_caller(who):
            raise NotAllowed("Only a person in the browser may mark their answers seen")
        project = await self._project(request.project)
        owners = await self._owner_ids(project, request.owner_kind, request.owner)
        asked_by = _by(who).name
        runs = stored.MentionRunRecords(self.records)
        now = self.clock.now()
        marked = 0
        for run in await runs.for_owner(project, request.owner_kind, owners[0]):
            if (
                run.state is MentionState.ANSWERED
                and run.asked_by == asked_by
                and run.seen_at is None
            ):
                await runs.save(run.model_copy(update={"seen_at": now}))
                marked += 1
        return AnswersSeen(marked=marked)

    async def list_mentionable(
        self, request: ListMentionableRequest, *, service: UDLService
    ) -> MentionableList:
        """The models this person can use here, from the installed harnesses and AI providers:
        each with a short name, where it runs and whether it costs money per use. A name that
        two hosts or providers share is told apart by the host (or provider) in it."""
        await self._project(request.project)
        found: list[Mentionable] = []
        not_offered: list[str] = []
        who = principals.current_principal.get()
        may_harness = who is None or await reading.principal_may_mention_harness(service, who)
        if service.allows_local() and may_harness:
            try:
                detail = await service.call("orch_list_runners", {})
                runners = RunnerStatusList.model_validate(detail.model_dump())
            except UDLError, PluginError, ValidationError, SecretStoreError:
                runners = None
            if runners is not None:
                for status in runners.items:
                    if status.health.problems:
                        continue
                    if not status.health.installed:
                        not_offered.append(
                            f"{status.runner}@{status.host}: it isn't installed there"
                        )
                        continue
                    if not _runner_keeps_only_udl_tools(service, status.runner):
                        not_offered.append(f"{status.runner}: it cannot switch off its own tools")
                        continue
                    if status.host != "local" and not self.settings.hub_url:
                        not_offered.append(
                            f"{status.runner}@{status.host}: [apps.orch] hub_url is not set"
                        )
                        continue
                    for model in status.models:
                        found.append(
                            Mentionable(
                                name=model.name,
                                runner=status.runner,
                                host=status.host,
                                model=model.id,
                                costs_money=not is_free(model.id),
                            )
                        )
        from udl.plugins.ai.models import AIModelList

        try:
            detail = await service.call("list_ai_models", {})
            models = AIModelList.model_validate(detail.model_dump())
        except UDLError, PluginError, ValidationError, SecretStoreError:
            models = AIModelList()
        known: dict[str, bool | None] = {}
        for model in models.models:
            if model.provider not in known:
                known[model.provider] = await service.ai.local_for(model.provider)
            local = known[model.provider]
            found.append(
                Mentionable(
                    name=model.name,
                    provider=model.provider,
                    host=model.provider,
                    model=model.name,
                    costs_money=None if local is None else not local,
                )
            )

        def host_name(one: Mentionable) -> str:
            return f"{one.name}@{one.host or one.provider or ''}"

        def full_name(one: Mentionable) -> str:
            middle = one.runner or one.provider or ""
            return f"{one.name}@{middle}@{one.host or one.provider or ''}"

        base_counts: dict[str, int] = {}
        host_counts: dict[str, int] = {}
        for one in found:
            base_counts[one.name] = base_counts.get(one.name, 0) + 1
            host_counts[host_name(one)] = host_counts.get(host_name(one), 0) + 1
        used: set[str] = set()
        named: list[Mentionable] = []
        for one in found:
            if base_counts[one.name] == 1:
                name = one.name
            elif host_counts[host_name(one)] == 1:
                name = host_name(one)
            else:
                name = full_name(one)
            if name in used:
                suffix = 2
                while f"{name}#{suffix}" in used:
                    suffix += 1
                name = f"{name}#{suffix}"
            used.add(name)
            named.append(one.model_copy(update={"name": name}))
        return MentionableList(models=named, not_offered=not_offered)

    async def report(self, request: ReportRequest) -> AgentReportInfo:
        """Write a supervisor's report (45.33): what is going on, for the project's dashboard."""
        project = await self._project(request.project)
        who = _caller()
        author = _by(who).who
        person = _behind(who)
        agent = person.name if person is not None and person.is_agent else None
        session = request.session
        if agent is not None and session is None:
            sessions = await self.records.list(
                stored.AgentSession, RecordQuery(where={"agent": agent})
            )
            active = [
                one
                for one in sessions
                if one.state in (SessionState.RUNNING, SessionState.STARTING)
            ]
            if active:
                session = max(active, key=lambda one: one.updated_at).id
        saved = await stored.ReportRecords(self.records).add(
            stored.AgentReport(
                project=project,
                author=author,
                agent=agent,
                session=session,
                text=request.text,
                period_from=request.period_from,
                period_to=request.period_to,
            )
        )
        service = self.service
        if service is not None:
            events = AppEvents(service.bus, self.name, self.event_types())
            await events.emit(
                REPORT_WRITTEN.name,
                ReportWritten(project=project, author=author, id=str(saved.id)),
                dedupe_key=str(saved.id),
            )
        return as_shape(AgentReportInfo, saved)

    async def reports(self, request: ReportsRequest) -> Reports:
        """Supervisor reports, newest first, in pages (45.33), for one project or for every
        project the caller may read (whole projects only)."""
        read = await self._read_filter()
        known = await stored.ProjectRecords(self.records).projects()
        if request.project is not None:
            if request.project not in {one.name for one in known} or not read.allows(
                res.project(request.project)
            ):
                raise DoesNotExist(
                    f"There is no project called {request.project!r}",
                    hint="List the projects you may read.",
                )
            projects = frozenset({request.project})
        else:
            projects = frozenset(one.name for one in known if read.allows(res.project(one.name)))
        reports = stored.ReportRecords(self.records)
        total = await reports.count(projects=projects)
        filtered = (
            await reports.count(projects=projects, until=request.until)
            if request.until is not None
            else total
        )
        page = await reports.reports(
            projects=projects,
            until=request.until,
            limit=request.limit,
            offset=request.offset,
        )
        return Reports(
            project=request.project,
            reports=[as_shape(AgentReportInfo, one) for one in page],
            total=total,
            newer=total - filtered if request.until is not None else 0,
            oldest_at=await reports.oldest_at(projects=projects),
        )

    async def delete_report(self, request: DeleteReportRequest) -> Deleted:
        """Delete a supervisor's report (45.33): its author or somebody who may write to its
        project may do so."""
        reports = stored.ReportRecords(self.records)
        found = await reports.get(request.id)
        if found is None:
            raise DoesNotExist(
                f"There is no report with id {request.id}",
                hint="List the reports you may read to see their ids.",
            )
        author = _by(_caller()).who
        may_write = False
        if self.service is not None:
            write = await readable_for(self.service, "orch.write")
            may_write = write.allows(res.project(found.project))
        if author != found.author and not may_write:
            raise NotAllowed(
                "Only the report's author or somebody who may write to its project may delete it",
                hint="Ask its author or a project contributor to delete it.",
            )
        return Deleted(deleted=await reports.delete(request.id))

    async def _require_feature(self, project: str, key: str) -> stored.Feature:
        """The feature `key` of `project`, or DoesNotExist."""
        found = await stored.FeatureRecords(self.records).feature(project, key)
        if found is None:
            raise DoesNotExist(
                f"There is no feature {key!r} in {project!r}",
                hint="List the project's features to see its keys.",
            )
        return found

    async def _require_task(self, project: str, key: str) -> stored.Task:
        """The task `key` of `project`, or DoesNotExist."""
        found = await stored.TaskRecords(self.records).task(project, key)
        if found is None:
            raise DoesNotExist(
                f"There is no task {key!r} in {project!r}",
                hint="List the project's tasks to see its keys.",
            )
        return found

    async def _feature_of(self, project: str, request: SetTaskRequest) -> str:
        """The feature a new task is of: the one it names, or the one its key is numbered from
        (`26.3` is 26's), which must be there."""
        feature = request.feature
        if feature is None and request.key is not None and "." in request.key:
            feature = request.key.split(".", 1)[0]
        if feature is None:
            raise NotAllowed(
                f"{request.key or 'A new task'} is a new task, so it needs the feature it is of",
                hint="Name the feature (26), or give the key it is to have (26.3).",
            )
        await self._require_feature(project, feature)
        if request.key is not None and "." in request.key:
            numbered = request.key.split(".", 1)[0]
            if numbered != feature:
                raise NotAllowed(
                    f"{request.key!r} is numbered from {numbered!r}, not from {feature!r}",
                    hint="A task's key is `<feature key>.<n>`: give the one its feature numbers.",
                )
        return feature

    async def _next_key(self, tasks: stored.TaskRecords, project: str, feature: str) -> str:
        """The next key a task of `feature` may take: the counter's, past any a project has (a
        project imported with keys already, 22.x, keeps counting past them)."""
        counters = stored.Counters(self.records)
        for _ in range(100):
            key = f"{feature}.{await counters.claim(project, f'{feature}.')}"
            if await tasks.task(project, key) is None:
                return key
        raise NotAllowed(
            f"No key is free for a task of {feature!r} in {project!r}",
            hint="Its counter has run past a hundred taken keys: give the task its key.",
        )

    async def _owner_ids(self, project: str, owner_kind: OwnerKind, owner: str) -> list[UUID]:
        """The ids of the record `owner` names (`owner_kind`/`owner`), or DoesNotExist."""
        if owner_kind is OwnerKind.TASK:
            return [(await self._require_task(project, owner)).id]
        if owner_kind is OwnerKind.FEATURE:
            return [(await self._require_feature(project, owner)).id]
        if owner_kind is OwnerKind.QUESTION:
            found, _ = await self._their_question(project, owner)
            return [found.id]
        if owner_kind is OwnerKind.ACTION:
            action = await acted.ActionRecords(self.records).action(project, owner)
            rule = await self._rule()
            if action is not None:
                await rule.learn([action.assignee])
            if action is None or not rule.sees_action(action):
                raise DoesNotExist(
                    f"There is no action called {owner!r} in {project!r}",
                    hint="Name an action of this project as the note's owner.",
                )
            return [action.id]
        raise NotAllowed(
            f"udl does not keep {owner_kind.value}s yet",
            hint="A note hangs on a task, a feature, a question or an action.",
        )

    async def serve(self, ctx: AppContext) -> None:
        """Orch's service: it rewrites stored person names once (32.8), keeps its pull links
        current (26.4) and dispatches to its agents (27.7), until the lease goes."""
        if ctx.service:
            await name_rewrite.rewrite(
                ctx.records,
                hub=ctx.service.hub_db,
                workspace=ctx.service.workspace,
                idle=timedelta(hours=self.settings.chat_idle),
                now=self.clock.now(),
                secrets=ctx.service.secrets,
            )
            await put_right_task_repos(ctx.records)
        keeping = self._keep_links(ctx.records, ctx.events, ctx.service, ctx.stop)
        owners = self._keep_automation_owners(ctx)
        if self.service is None:  # (an app made outside a service has no agents to dispatch to)
            await asyncio.gather(keeping, owners)
            return
        health = self.monitor(ctx.service)
        gates = gates_jobs.GateJobs(
            ctx.records,
            service=ctx.service,
            clock=self.clock,
            settings=self.settings,
            repo_of=self._repo_of,
            events=ctx.events,
            held=health.held,
        )
        self._gates = gates
        answers = mentions.Mentions(
            records=ctx.records,
            events=ctx.events,
            service=ctx.service,
            clock=self.clock,
            settings=self.settings,
            harnesses=self.harnesses,
        )
        self._mentions = answers
        try:
            await asyncio.gather(
                keeping,
                owners,
                Dispatcher(
                    ctx,
                    harnesses=self.harnesses,
                    health=health,
                    release=self.released,
                    gates=gates,
                ).run(),
                answers.run(ctx.stop),
            )
        finally:
            self._gates = None
            self._mentions = None

    async def _keep_automation_owners(self, ctx: AppContext) -> None:
        """Listen for `automation.owner.missing` events from now on and make the admins' To
        action for each, until `stop` is set (57.4)."""
        from udl.plugins.apps.orch import actions as orch_actions

        waiting = asyncio.ensure_future(asyncio.shield(ctx.stop.wait()))
        try:
            async with ctx.events.subscribe("automation.owner.missing") as subs:
                while True:
                    try:
                        event = await _first(subs.__anext__(), waiting)
                    except StopAsyncIteration:
                        return
                    if event is None or not isinstance(event, AppEvent):
                        return
                    action = event.data.get("action")
                    if not isinstance(action, str):
                        continue
                    try:
                        await orch_actions.take_over_automation(ctx.records, action)
                    except Exception:
                        log.warning(
                            "Could not make a to-do for automation %s", action, exc_info=True
                        )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("watching automation.owner.missing for orch", exc_info=True)
        finally:
            waiting.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await waiting

    async def _keep_links(
        self,
        records: AppRecords,
        events: AppEvents,
        service: UDLService,
        stop: Stopping,
    ) -> None:
        """Listen for `github.pr.*` events from now on, and for each one refresh every `pull`
        link whose URL is that pull through `github_get_pull`, store it, and publish
        `orch.link.changed`; and when a pull merged or closed, do what that sets off (28.3). It
        ends when `stop` is set (the lease going), or when the subscription ends (the runtime
        closing it: the next lease starts this again)."""
        links = LinkRecords(records)
        async with events.subscribe("github.pr.*") as subs:
            waiting = asyncio.ensure_future(asyncio.shield(stop.wait()))
            try:
                await self.follow(
                    links,
                    events,
                    service,
                    subs,
                    waiting,
                    happened=self._pull_happened(service),
                    accounts=service,
                )
            finally:
                waiting.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await waiting

    def _pull_happened(self, service: UDLService) -> PullHappened:
        """What to do when a pull merged or closed: the service's own, bound to `service`."""

        async def happened(event: AppEvent, url: str) -> None:
            await self.pull_happened(event, url, service=service)

        return happened

    async def follow(
        self,
        links: LinkRecords,
        events: EventEmission,
        service: PullReader,
        subs: Subscription,
        waiting: asyncio.Future[object],
        *,
        happened: PullHappened | None = None,
        accounts: UDLService | None = None,
    ) -> None:
        """Handle each event until `waiting` (the app told to stop) ends first. `happened` is
        called for a pull that merged or closed, with the whole service (28.3)."""
        while True:
            try:
                event = await _first(subs.__anext__(), waiting)
            except StopAsyncIteration:
                return
            if event is None:
                return
            if not isinstance(event, AppEvent):  # (what `_first` answers: the event, or None)
                return
            try:
                url = event_url(event)
                if not url:
                    continue
                for found in await links.for_url(url):
                    if found.link_kind != "pull":
                        continue
                    link = await links.refresh(found, github=service, service=accounts)
                    if link.state != found.state:
                        # (Its own name: `link.changed` would be read as the whole name, and
                        # this app's is `orch.link.changed`. The key carries what changed, so a
                        # link that changed again is published again.)
                        await events.emit(
                            LINK_CHANGED.name,
                            LinkChanged(
                                owner_kind=link.owner_kind,
                                owner=link.owner,
                                url=link.url,
                            ),
                            dedupe_key=f"{link.id}:{link.state.model_dump_json()}",
                        )
            except (DoesNotExist, PluginError, UDLError, ValidationError) as error:
                # (A pull that has gone, or one udl cannot read: say so and go on. Anything
                # else is a bug, and the supervisor's backoff is what reports it.)
                log.warning("orch could not refresh a pull link: %s", error)
                continue
            if happened is not None and event.type in (_MERGED, _CLOSED):
                try:
                    await happened(event, url)
                except (DoesNotExist, PluginError, UDLError, ValidationError) as error:
                    log.warning("orch could not finish what %s set off: %s", event.type, error)

    async def pull_happened(self, event: AppEvent, url: str, *, service: UDLService) -> None:
        """A pull merged or closed (28.3): the task its link is on moves as the event says, and
        what a merge sets off runs (`_after_merge`), or its task goes back to work."""
        links = LinkRecords(self.records)
        for found in await links.for_url(url):
            if found.link_kind != "pull":
                continue
            task = await stored.TaskRecords(self.records).task(found.project, found.owner)
            if task is None or task.state in (MERGED, DONE, CANCELLED):
                continue
            project = await stored.ProjectRecords(self.records).project(found.project)
            if project is None:
                continue
            if event.type == _MERGED:
                by = str(event.data.get("merged_by") or "")
                await self._after_merge(
                    service,
                    project=found.project,
                    key=task.key,
                    by=by or "someone",
                    # (Anyone who merges on GitHub is the review bot — its merge is the review —
                    # or a person, whose merge is the review too: an agent cannot merge there.)
                    reviewed=True,
                    promoted=bool(project.promotion),
                )
            else:
                await after_close(
                    self.records,
                    project=found.project,
                    key=task.key,
                    why=await self._closing_comment(service, url, found.project),
                    clock=self.clock,
                )

    async def _closing_comment(self, service: UDLService, url: str, project: str) -> str:
        """The last thing said on a pull that was closed without merging ("" when nothing was):
        what its agent is told, as data."""
        ref = pull_ref(url)
        if ref is None:
            return ""
        repo, number = ref
        request: dict[str, object] = {"repo": repo, "number": number}
        account = await self._repo_account(service, project, repo)
        if account is not None:
            request["account"] = account
        detail = await service.call("github_get_pull", request)
        pull = Pull.model_validate(detail.model_dump())
        return pull.comments[-1].body if pull.comments else ""

    # -- what to do next (27.4) ----------------------------------------------------------------

    async def suggest(self, request: SuggestRequest) -> Suggestions:
        """The tasks to do next, best first, each with the agent it suits and why.

        A task is a candidate once everything it needs is merged (or done) — or `ready`, when it
        may start on that task's branch instead. An active feature, the agent's last task and the
        tasks it unblocks all count. With no agent, each task is paired with the idle agent it
        suits best."""
        project = await self._project(request.project)
        if request.agent:
            await self._in_subtree(request.agent)
        # (An agent on a task of another project is not idle here: a task of this project
        # cannot know about another's, so they are read across every project.)
        on = [one for one in await self.records.list(stored.Task) if one.state == "in_progress"]
        found = suggested.suggest(
            await stored.TaskRecords(self.records).tasks(project),
            await stored.FeatureRecords(self.records).features(project),
            await stored.AgentRecords(self.records).agents(),
            agent=request.agent,
            limit=request.limit,
            busy=sorted({one.assignee for one in on if one.assignee}),
        )
        return Suggestions(project=project, suggestions=found)

    # -- what only a person can do (28.2) -------------------------------------------------------

    async def set_action(self, request: SetActionRequest) -> Action:
        """Add something only a person can do: now, after a task merges, or later.

        An action `after` a task names it, and becomes `now` when that task merges (28.3)."""
        project = await self._project(request.project)
        rule = await self._rule()
        to = await rule.require(request.assignee)
        found = await acted.set_action(
            acted.ActionRecords(self.records),
            project=project,
            title=request.title,
            text=request.text,
            when=request.when,
            after=request.after,
            task=request.task,
            assignee=None if to == HUMANS else to,
            made_by=_by(_caller()).name,
        )
        return _action(found, rule)

    async def _rule(self, statements: Sequence[Statement] | None = None) -> Addressing:
        """Who questions and to-dos are for, as the caller sees them (45.55)."""
        return await rule_for(
            self._permission_service(), now=self.clock.now(), statements=statements
        )

    async def _their_action(self, project: str, key: str) -> Addressing:
        """The rule, with the to-do `key` read: it is there for the caller, or DoesNotExist. An
        agent touches only what is its own."""
        rule = await self._rule()
        found = await acted.ActionRecords(self.records).action(project, key)
        if found is not None:
            await rule.learn([found.assignee])
        if found is None or not rule.sees_action(found):
            if key.startswith("model-"):
                raise DoesNotExist(
                    "A model ask is not stored: it goes away when a model is back.",
                    hint="Clear an outage or set another model on the agent's page.",
                )
            raise DoesNotExist(f"There is no action called {key!r} in {project!r}")
        who = _caller()
        if (
            who is not None
            and who.is_agent
            and not rule.action_is_theirs(found.project, found.assignee)
        ):
            raise NotAllowed(
                f"{key!r} is not yours: it is for {found.assignee or 'the humans'}",
                hint="An agent finishes only the to-dos that are for it, or for a group of it.",
            )
        return rule

    async def list_actions(self, request: ListActionsRequest) -> Actions:
        """What is to be done, in the order it is due: now, then after, then later."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        all_actions = await acted.ActionRecords(self.records).actions(
            project,
            state=request.state if request.state is not None else ActionState.OPEN,
            when=request.when,
            assignee=request.assignee,
        )
        rule = await self._rule(read.statements)
        await rule.learn([one.assignee for one in all_actions])
        wanted: dict[str, set[str]] = {project: set()}
        for one in all_actions:
            key = one.task or one.after
            if key:
                wanted[project].add(key)
        resources = await self._task_resources(wanted)
        return await self._actions_of(
            project, all_actions, resources, read, rule, mine=request.who == "me"
        )

    async def _actions_of(
        self,
        project: str,
        every: Sequence[stored.HumanAction],
        resources: dict[tuple[str, str], str],
        read: ResourceFilter,
        rule: Addressing,
        *,
        mine: bool = False,
    ) -> Actions:
        """Those of `every` that are there for the caller (with `mine`, that are theirs), each
        with its notes (one read for them all)."""
        found = [
            one
            for one in every
            if _readable_task(read, one.project, one.task or one.after, resources)
            and (
                rule.action_is_theirs(one.project, one.assignee) if mine else rule.sees_action(one)
            )
        ]
        notes = await stored.NoteRecords(self.records).for_owners(
            OwnerKind.ACTION, [one.id for one in found]
        )
        said = {
            info.id: info
            for info in await self._note_infos([note for some in notes.values() for note in some])
        }
        return Actions(
            project=project,
            actions=[
                _action(one, rule).model_copy(
                    update={"notes": [said[note.id] for note in notes.get(one.id, [])]}
                )
                for one in found
            ],
        )

    async def finish_action(self, request: FinishActionRequest) -> Action:
        """Finish something that was to be done: the result is written as a note on the task it
        is about, and that task, when it is a person's, is `merged`. Whoever it is for may, and
        whoever may write and sees it."""
        project = await self._project(request.project)
        rule = await self._their_action(project, request.key)
        found = await acted.finish(
            acted.ActionRecords(self.records),
            project=project,
            key=request.key,
            result=request.result,
            by=_principal(),
        )
        return _action(found, rule)

    async def undo_action(self, request: UndoActionRequest) -> Action:
        """Open a finished action again, because it is not done after all. Its result stays as a
        note on its task, and a correction is written behind it."""
        project = await self._project(request.project)
        rule = await self._their_action(project, request.key)
        found = await acted.undo(
            acted.ActionRecords(self.records),
            project=project,
            key=request.key,
            why=request.why,
            by=_principal(),
        )
        return _action(found, rule)

    async def drop_action(self, request: DropActionRequest) -> Action:
        """Drop something that is not going to be done, with the reason."""
        project = await self._project(request.project)
        rule = await self._their_action(project, request.key)
        found = await acted.drop(
            acted.ActionRecords(self.records),
            project=project,
            key=request.key,
            reason=request.reason,
            by=_principal(),
        )
        return _action(found, rule)

    # -- questions (28.1) ----------------------------------------------------------------------

    async def ask(self, request: AskRequest) -> Question:
        """Ask something you cannot answer yourself: of whoever `to` names (a person, an agent, a
        role or a group: only they see it), else of the agent's manager when that manager may
        answer, and of the humans when it may not.

        A blocking question moves the task to `blocked`, so the agent's loop takes its next
        queued one (27.7); a non-blocking one leaves it working."""
        project = await self._project(request.project)
        rule = await self._rule()
        found = await asked.ask(
            stored.QuestionRecords(self.records),
            project=project,
            task=request.task,
            title=request.title,
            text=request.text,
            options=request.options,
            blocking=request.blocking,
            tasks=request.tasks,
            features=request.features,
            asked_by=await self._asker(request.task, project=project),
            to=None if request.to is None else await rule.require(request.to),
            clock=self.clock,
            service=self.service,
        )
        await rule.learn([found.to])
        return _question(found, rule)

    async def block(self, request: BlockRequest) -> Question:
        """Say that only a person can do this (28.1): `orch_ask`, blocking."""
        project = await self._project(request.project)
        rule = await self._rule()
        found = await asked.block(
            stored.QuestionRecords(self.records),
            project=project,
            task=request.task,
            reason=request.reason,
            asked_by=await self._asker(request.task, project=project),
            to=None if request.to is None else await rule.require(request.to),
            clock=self.clock,
            service=self.service,
        )
        await rule.learn([found.to])
        return _question(found, rule)

    async def answer(self, request: AnswerRequest) -> Question:
        """Answer a question: the answer is written as a `decision` note on every task and
        feature it names, and a task it blocked is queued again at the front.

        Whoever it is asked of may answer it, and whoever may answer questions and sees it; an
        agent answers only what was asked of it (a manager its reports' questions)."""
        project = await self._project(request.project)
        rule = await self._may_answer(project, request.key)
        found = await asked.answer(
            stored.QuestionRecords(self.records),
            project=project,
            key=request.key,
            answer=request.answer,
            by=_principal(),
            clock=self.clock,
        )
        await rule.learn([found.to])
        return _question(found, rule)

    async def undo_answer(self, request: UndoAnswerRequest) -> Question:
        """Take an answer back: the question is open again. The answer stays in its thread and on
        every task and feature it names, and a correction is written behind it.

        Whoever may answer the question may take its answer back."""
        project = await self._project(request.project)
        rule = await self._may_answer(project, request.key)
        found = await asked.undo(
            stored.QuestionRecords(self.records),
            project=project,
            key=request.key,
            why=request.why,
            by=_principal(),
            clock=self.clock,
        )
        await rule.learn([found.to])
        return _question(found, rule)

    async def _their_question(self, project: str, key: str) -> tuple[stored.Question, Addressing]:
        """The question `key`, when it is there for the caller, and the rule that says so.
        Raises DoesNotExist for one that is not."""
        rule = await self._rule()
        found = await stored.QuestionRecords(self.records).question(project, key)
        if found is not None:
            await rule.learn([found.to])
        if found is None or not rule.sees_question(found):
            raise DoesNotExist(f"There is no question called {key!r} in {project!r}")
        return found, rule

    async def _may_answer(self, project: str, key: str) -> Addressing:
        """Refuse an agent a question that is not asked of it. A person answers any they see.

        Raises DoesNotExist when there is no such question, and NotAllowed when it is another's."""
        found, rule = await self._their_question(project, key)
        who = _caller()
        if who is not None and who.is_agent and not rule.question_is_theirs(found):
            raise NotAllowed(
                f"{key!r} is not yours to answer: it is asked of {found.to!r}",
                hint="A manager answers what its own reports ask it.",
            )
        return rule

    async def reply(self, request: ReplyRequest) -> Message:
        """Add a follow-up to a question's thread, from either side.

        An agent says its piece only on a question it asked or one asked of it."""
        project = await self._project(request.project)
        await self._may_touch(project, request.key, sides=True)
        said = await asked.reply(
            stored.QuestionRecords(self.records),
            project=project,
            key=request.key,
            text=request.text,
            by=_principal(),
        )
        return Message(text=said.text, author=said.author, at=said.at)

    async def escalate(self, request: EscalateRequest) -> Question:
        """Pass a question up: to the manager's manager when that one may answer, and to the
        humans at the top."""
        project = await self._project(request.project)
        rule = await self._may_touch(project, request.key)
        found = await asked.escalate(
            stored.QuestionRecords(self.records),
            project=project,
            key=request.key,
            why=request.why,
            by=_principal(),
            service=self.service,
        )
        await rule.learn([found.to])
        return _question(found, rule)

    async def close_question(self, request: CloseQuestionRequest) -> Question:
        """Close a question nobody answered, with what was done about it instead.

        An agent closes only what was asked of it; a person closes any."""
        project = await self._project(request.project)
        rule = await self._may_touch(project, request.key)
        found = await asked.close(
            stored.QuestionRecords(self.records),
            project=project,
            key=request.key,
            outcome=request.outcome,
            by=_principal(),
        )
        await rule.learn([found.to])
        return _question(found, rule)

    async def _may_touch(self, project: str, key: str, *, sides: bool = False) -> Addressing:
        """Refuse an agent that may not touch question `key`: what is asked of it, and — with
        `sides` — what it asked itself. A person (or udl itself) may touch any they see.

        Raises DoesNotExist when there is no such question, and NotAllowed when it is another's."""
        found, rule = await self._their_question(project, key)
        who = _caller()
        if who is None or not who.is_agent or rule.question_is_theirs(found):
            return rule
        if not sides or found.asked_by != who.name:
            raise NotAllowed(
                f"{key!r} is not yours: it is asked of {found.to!r}"
                + (f" and was asked by {found.asked_by!r}" if found.asked_by else ""),
                hint="An agent touches the questions asked of it (and, in a thread, its own).",
            )
        return rule

    async def list_questions(self, request: ListQuestionsRequest) -> Questions:
        """The questions waiting, oldest first, narrowed by state, who they are asked of, and the
        task they were asked in. It reads: nothing changes."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        all_questions = await stored.QuestionRecords(self.records).questions(
            project, state=request.state, to=request.to, task=request.task
        )
        rule = await self._rule(read.statements)
        await rule.learn([one.to for one in all_questions])
        resources = await self._task_resources(
            {project: {one.task for one in all_questions if one.task}}
        )
        found = [
            one
            for one in all_questions
            if read.allows(_task_resource_or_project(one.project, one.task, resources))
            and (rule.question_is_theirs(one) if request.who == "me" else rule.sees_question(one))
        ]
        return Questions(project=project, questions=[_question(one, rule) for one in found])

    async def get_question(self, request: GetQuestionRequest) -> AQuestion:
        """One question with everything about it: its thread, and the tasks and features it
        names. It reads: nothing changes."""
        project = await self._project(request.project)
        questions = stored.QuestionRecords(self.records)
        found, rule = await self._their_question(project, request.key)
        thread = await questions.thread(found)
        named = await asked.named(questions, found)
        notes = await stored.NoteRecords(self.records).for_owner(OwnerKind.QUESTION, found.id)
        return AQuestion(
            question=_question(found, rule),
            thread=[Message(text=one.text, author=one.author, at=one.at) for one in thread],
            tasks=[one.key for kind, one in named if kind is OwnerKind.TASK],
            features=[one.key for kind, one in named if kind is OwnerKind.FEATURE],
            notes=await self._note_infos(notes),
        )

    async def _asker(self, key: str, *, project: str) -> str:
        """Who is asking: the caller's name. An agent asks only in its own task, as it pushes
        only its own work."""
        who = _caller()
        if who is None:
            return ""
        person = _behind(who)
        if person is None or not person.is_agent:
            return names.make(_name_of(who))
        found = await stored.TaskRecords(self.records).task(project, key)
        if found is None:
            raise DoesNotExist(f"There is no task called {key!r} in {project!r}")
        if found.assignee != person.name:
            raise NotAllowed(
                f"{key!r} is not yours to ask about: it is {found.assignee or 'nobody'}'s",
                hint="An agent asks only in the task it is on.",
            )
        return person.name

    # -- readiness (27.6) ----------------------------------------------------------------------

    async def readiness(self, request: ReadinessRequest, *, service: UDLService) -> Readiness:
        """Whether the pull of the task `key` may be merged (27.6): ready or not, why not, and
        the review bot's items it still lists. It reads: nothing changes."""
        project = await self._project(request.project)
        task, pull, why = await self._pull_of(service, project, request.key)
        if pull is None:
            return Readiness(ready=False, blockers=[why])
        return await self._assess(task, pull, project)

    async def ready(self, request: ReadyRequest, *, service: UDLService) -> Readiness:
        """Mark the task `key`'s pull ready: it moves to `ready` (or stays there, when it is
        already), with `note` as its progress note, and `orch.task.ready` is published for the
        head.

        Raises NotAllowed with the blockers unless it is ready (27.6): not a draft, cleanly
        mergeable, its checks passed, the review bot's latest comment for this head clean, every
        task it needs merged, and no hold. A task with a hold is not ready however clean it is
        (it is built now and merged later, 28.3)."""
        project = await self._project(request.project)
        task, pull, why = await self._pull_of(service, project, request.key)
        if pull is None:
            raise NotAllowed(
                f"{request.key!r} cannot be ready: {why}",
                hint="Open its pull first (27.5), then ask again.",
            )
        found = await self._assess(task, pull, project)
        if not found.ready:
            raise NotAllowed(
                f"{request.key!r} is not ready: {'; '.join(found.blockers)}",
                hint="Fix what it says, then ask again.",
            )
        from udl.people.principals import current_principal

        who = current_principal.get()
        merging = await stored.ProjectRecords(self.records).project(project)
        # (Asked again — a new push, a retried turn — a task already `ready` is not moved again,
        # but the call still says it: the note names the head, and a new head is a new event.)
        note = stored.Note(
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            note_kind=NoteKind.PROGRESS,
            text=request.note or f"Ready to merge: {pull.head_sha[:7]}.",
            author="udl",
        )
        moved = task
        if task.state != READY:
            moved = transitions.move(task, READY, by=_UDL)
            # (The app's clock: this move ends a working stretch, and a stretch's hours are what
            # 27.10 learns a model's rate from.)
            await stored.TaskRecords(self.records, clock=self.clock).save_all(
                [moved], also=[note, stored.move_note(task, moved, _UDL)]
            )
        else:
            await stored.NoteRecords(self.records).add(note)
        events = AppEvents(service.bus, self.name, self.event_types())
        await events.emit(
            TASK_READY.name,
            TaskReady(
                project=project,
                task=request.key,
                pull=await self._pull_url(project, request.key),
                sha=pull.head_sha,
            ),
            dedupe_key=f"{project}:{request.key}:{pull.head_sha}",
        )
        if (
            merging is not None
            and merging.merge == MergePolicy.AGENT
            and who is not None
            and who.is_agent
            and task.assignee == who.name
        ):
            # (27.6's deferred branch: where a project lets its own agent merge, an agent that
            # marks its pull ready merges it, through the same merge `orch_merge` makes. It goes
            # to `ready` first — a task is merged from `ready`, never from `in_progress`, and
            # 28.5's `orch.task.ready` is true of it either way.)
            link = await self._pull_url(project, request.key)
            ref = pull_ref(link)
            if ref is None:
                raise NotAllowed(f"{request.key!r} has no pull to merge")
            repo, number = ref
            await self._merge_now(
                service,
                project=project,
                task=moved,
                pull=pull,
                confirm=f"{repo}#{number}",
                by=who.name,
                reviewed=False,
                promoted=bool(merging.promotion),
            )
        return found

    # -- merging (28.3) ------------------------------------------------------------------------

    async def merge_list(self, request: MergeListRequest, *, service: UDLService) -> MergeList:
        """What there is to merge (28.3): the ready ones in merge order, grouped by repo; the ones
        still coming, with what they wait on; the held ones; and what merged in the last 14 days,
        with what followed each. It reads: nothing changes."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        tasks = await stored.TaskRecords(self.records).tasks(project)
        return await self._merge_list(project, tasks, read, service=service)

    async def _merge_list(
        self,
        project: str,
        all_tasks: Sequence[stored.Task],
        may: ResourceFilter,
        *,
        service: UDLService,
    ) -> MergeList:
        """`project`'s merge list, of its tasks the caller may read."""
        found = await stored.ProjectRecords(self.records).project(project)
        if found is None:
            raise DoesNotExist(f"There is no project called {project!r}")
        resources = {(one.project, one.key): _task_resource_of(one) for one in all_tasks}
        tasks = [one for one in all_tasks if _readable_task(may, one.project, one.key, resources)]
        since = self.clock.now() - timedelta(days=merged.DAYS)
        # (One read per record kind for the whole list, not one per task (45.15), and the pulls
        # read all at once. A pull that cannot be read is that row's blocker, not the list's.)
        read = await self._merge_rows(service, found, tasks, since=since)
        rows = [row for row in read if row is not None]
        ready = order([one for one in rows if one.state == READY and not one.hold])
        if found.auto_merge:
            # (The first ready pull the merger may act on is the one it is on; the rest are next
            # in its queue. Its own task, where the project has no review bot, is nobody's but a
            # person's — marked so, and passed over — and a `changes asked` row keeps its state.)
            by_key = {one.key: one for one in tasks}
            marked: list[MergeRow] = []
            on_it = True
            for one in ready:
                own = (
                    found.merger is not None
                    and not found.review_bot
                    and (by_key.get(one.task) is not None)
                    and by_key[one.task].assignee == found.merger
                )
                # (Only what it can merge now is its to be on: a pull with a blocker of its own —
                # a check still running, a pull stacked on one not merged — or the merger's own
                # with no review bot, or one it asked changes of, waits where it is. A pull
                # stacked on one of those is blocked by it, so it waits too, 28.7.)
                if one.blockers or own or one.merger is MergerState.CHANGES_ASKED:
                    marked.append(
                        one.model_copy(
                            update={
                                "blockers": (
                                    [*one.blockers, "waiting for a person: the merger's own task"]
                                    if own and not one.blockers
                                    else list(one.blockers)
                                )
                            }
                        )
                    )
                    continue
                marked.append(
                    one.model_copy(
                        update={
                            "merger": MergerState.REVIEWING if on_it else MergerState.NEXT,
                        }
                    )
                )
                on_it = False
            ready = marked
        return MergeList(
            auto_merge=found.auto_merge,
            merger=found.merger,
            ready=ready,
            coming=[one for one in rows if one.state not in (READY, MERGED, DONE) and not one.hold],
            held=[one for one in rows if one.hold],
            done=order(
                [
                    one
                    for one in rows
                    if one.state in (MERGED, DONE) and (one.since is None or one.since >= since)
                ]
            ),
        )

    async def inbox(self, request: InboxRequest, *, service: UDLService) -> Inbox:
        """Everything that waits on a person (28.4): what is ready to merge, the open questions,
        what only a person can do, and what every agent is doing — in one read.

        The three lists keep each one's own rules (28.3's merge order, blocking questions first
        and newest first within them, actions now/after/later), so one call is what a person
        reads today in human-comms.md. It reads: nothing changes."""
        read = await self._read_filter()
        visibility = await _visibility_for(self._permission_service())
        principal = principals.current_principal.get()
        who = request.who
        if who is None:
            who = "all" if principal is None or principal.is_owner or principal.is_agent else "me"
        if request.project is None:
            visible = await self._visible_projects(
                await stored.ProjectRecords(self.records).projects()
            )
            if not visible:
                # (No project they may read and none named: the inbox is empty, and names no
                # project — the same answer whether any project exists or not.)
                return Inbox(
                    project=None,
                    who=who,
                    merge=MergeList(),
                    updated_at=self.clock.now(),
                )
        project = await self._project_for_read(request.project, read)
        # (Every task, read once for the three lists.)
        tasks = await stored.TaskRecords(self.records).tasks(project)
        merge = MergeList()
        if request.pulls:
            merge = await self._merge_list(project, tasks, read, service=service)
        hub = service.hub_db
        from udl.people.grants import needs_permission_check

        policy_checked = (
            hub is not None and principal is not None and needs_permission_check(principal)
        )
        if policy_checked and not visibility.statements:
            # (No permissions at all: nothing is visible to this caller.)
            empty_merge = merge.model_copy(
                update={"ready": [], "coming": [], "held": [], "done": []}
            )
            return Inbox(
                project=project,
                who=who,
                merge=empty_merge,
                auto_merge=merge.auto_merge,
                merger=merge.merger,
                questions=[],
                actions=[],
                agents=[],
                hosts=[],
                updated_at=self.clock.now(),
            )
        # (A question an agent is asked waits on that agent, not on a person, so it isn't here.
        # Blocking first, then newest first: what blocks an agent today is what a person reads
        # first, and the rest are the most recent asks. The records carry the times the shape
        # does not, so the inbox reads them itself.)
        open_questions = await stored.QuestionRecords(self.records).questions(
            project, state=QuestionState.OPEN
        )
        open_actions = await acted.ActionRecords(self.records).actions(
            project, state=ActionState.OPEN
        )
        rule = await self._rule(read.statements)
        await rule.learn(
            [*(one.to for one in open_questions), *(one.assignee for one in open_actions)]
        )
        mine = who == "me"
        inbox_resources = {(project, one.key): _task_resource_of(one) for one in tasks}
        questions = [
            _question(one, rule)
            for one in sorted(
                [
                    one
                    for one in open_questions
                    if _readable_task(read, one.project, one.task, inbox_resources)
                    and not rule.waits_on_an_agent(one.to)
                    and (rule.question_is_theirs(one) if mine else rule.sees_question(one))
                ],
                key=lambda one: (not one.blocking, -one.created_at.timestamp()),
            )
        ]
        to_do = await self._actions_of(
            project,
            open_actions,
            inbox_resources,
            read,
            rule,
            mine=mine,
        )
        stored_agents = await stored.AgentRecords(self.records).agents()
        agents = await self._agent_lines(self.service, visibility, stored_agents)
        now = self.clock.now()
        actions = list(to_do.actions)
        owners = {one.name: one.owner for one in stored_agents}
        member_projects: dict[str, set[str]] = {}

        async def asks_here(line: AgentLine, owner: str | None) -> bool:
            tasks = await self.records.list(stored.Task, RecordQuery(where={"assignee": line.name}))
            worked = {task.project for task in tasks}
            if worked:
                return project in worked
            if owner is None or owner == "owner":
                return True
            handle = names.handle(owner) or owner
            if handle not in member_projects:
                members = await self.records.list(
                    stored.ProjectMember, RecordQuery(where={"user": handle})
                )
                member_projects[handle] = {member.project for member in members}
            return project in member_projects[handle]

        for line in agents:
            if (
                line.models_out_until is not None
                and line.models_out_until - now > MODEL_OUT_ASK_AFTER
                and await asks_here(line, owners.get(line.name))
            ):
                ask = _model_action(project, line, line.models_out_until, owners.get(line.name))
                await rule.learn([ask.assignee])
                theirs = rule.action_is_theirs(project, ask.assignee)
                if theirs or (rule.oversees and not mine):
                    actions.append(ask.model_copy(update={"for_me": theirs}))
        to_do = to_do.model_copy(update={"actions": actions})

        if mine and not rule.allows(project, "decide.merge"):
            merge = merge.model_copy(update={"ready": [], "coming": [], "held": [], "done": []})
        answers: list[MentionAnswer] = []
        asked_by = _by(_caller()).name
        for run in await stored.MentionRunRecords(self.records).answered_for(
            asked_by, project=project, unseen=True
        ):
            answers.append(
                MentionAnswer(
                    run=run.id,
                    note=run.note,
                    answer_note=run.answer_note,
                    project=run.project,
                    owner_kind=run.owner_kind,
                    owner_key=run.owner_key,
                    name=run.name or run.model.name or run.model.model,
                    at=run.answered_at or run.started_at,
                )
            )
        return Inbox(
            project=project,
            who=who,
            merge=merge,
            auto_merge=merge.auto_merge,
            merger=merge.merger,
            questions=questions,
            actions=list(to_do.actions),
            agents=agents,
            hosts=await self._host_lines() if visibility.full else [],
            answers=answers,
            updated_at=self.clock.now(),
        )

    async def waiting(self, request: WaitingRequest, *, service: UDLService) -> Waiting:
        """What waits on the person in this workspace (45.17), across every project they may
        see: the open questions to people, the actions due, and the pulls ready to merge, by
        the inbox's own rule for `who=me`. It reads: nothing changes, and the reads do not grow
        with the projects or tasks.

        (A merge line says "ready" only as far as udl knows: no pull is fetched here, so a pull
        the inbox shows under "coming" — its checks still running — may still be listed here.)"""
        read = await self._read_filter()
        principal = principals.current_principal.get()
        hub = service.hub_db
        from udl.people.grants import needs_permission_check

        policy_checked = (
            hub is not None and principal is not None and needs_permission_check(principal)
        )
        now = self.clock.now()
        projects = await self.records.list(stored.Project, RecordQuery())
        visibility = _visibility_from(read, projects)
        visible = {one.name for one in projects if read.may_see(res.project(one.name))}
        lines = await self._chats_waiting()
        if not visible or (policy_checked and not read.statements):
            return Waiting(lines=lines, updated_at=now)
        # (Open questions and open actions: the state is in the query, and only the projects the
        # caller may see are asked for. Whose they are is the rule's to say.)
        stored_questions = await self.records.list(
            stored.Question,
            RecordQuery(
                where={"state": QuestionState.OPEN},
                among={"project": frozenset(visible)},
            ),
        )
        stored_actions = await self.records.list(
            stored.HumanAction,
            RecordQuery(
                where={"state": ActionState.OPEN},
                among={"project": frozenset(visible)},
            ),
        )
        rule = await self._rule(read.statements)
        await rule.learn(
            [*(one.to for one in stored_questions), *(one.assignee for one in stored_actions)]
        )
        stored_questions = [one for one in stored_questions if rule.question_is_theirs(one)]
        stored_actions = [
            one for one in stored_actions if rule.action_is_theirs(one.project, one.assignee)
        ]
        named_keys = {one.task for one in stored_questions if one.task}
        named_keys.update(
            key for one in stored_actions if (key := one.task or one.after) is not None
        )
        named_tasks: list[stored.Task] = []
        if named_keys:
            named_tasks = await self.records.list(
                stored.Task,
                RecordQuery(among={"project": frozenset(visible), "key": frozenset(named_keys)}),
            )
        ready_tasks = await self.records.list(
            stored.Task,
            RecordQuery(where={"state": READY}, among={"project": frozenset(visible)}),
        )
        resources = {
            (task.project, task.key): _task_resource_of(task)
            for task in (*named_tasks, *ready_tasks)
        }
        for one in stored_questions:
            if one.project not in visible or not _readable_task(
                read, one.project, one.task, resources
            ):
                continue
            lines.append(
                WaitingLine(
                    kind="question",
                    key=one.key,
                    title=one.title,
                    project=one.project,
                    blocking=one.blocking,
                    since=one.created_at,
                    task=one.task,
                )
            )
        # (Open actions, and the model asks of agents whose models are all out.)
        actions: list[tuple[Action, datetime | None]] = [
            (_action(one, rule), one.created_at)
            for one in stored_actions
            if one.project in visible
            and _readable_task(read, one.project, one.task or one.after, resources)
        ]
        stored_agents = await stored.AgentRecords(self.records).agents()
        if stored_agents:
            agent_lines = await self._agent_lines(service, visibility, stored_agents)
            owners = {one.name: one.owner for one in stored_agents}
            members: dict[str, set[str]] | None = None
            for line in agent_lines:
                if (
                    line.models_out_until is None
                    or line.models_out_until - now <= MODEL_OUT_ASK_AFTER
                ):
                    continue
                worked_tasks = await self.records.list(
                    stored.Task,
                    RecordQuery(
                        where={"assignee": line.name},
                        among={"project": frozenset(visible)},
                    ),
                )
                owner = owners.get(line.name)
                targets: set[str] = {task.project for task in worked_tasks}
                if not targets:
                    if owner is None or owner == "owner":
                        targets = set(visible)
                    else:
                        handle = names.handle(owner) or owner
                        if members is None:
                            members = {}
                            for member in await self.records.list(
                                stored.ProjectMember,
                                RecordQuery(among={"project": frozenset(visible)}),
                            ):
                                members.setdefault(member.user, set()).add(member.project)
                        targets = members.get(handle, set())
                for project in sorted(targets & visible):
                    ask = _model_action(project, line, line.models_out_until, owner)
                    await rule.learn([ask.assignee])
                    if rule.action_is_theirs(project, ask.assignee):
                        actions.append((ask, None))
        for one, since in actions:
            if one.when is not ActionWhen.NOW:
                continue
            lines.append(
                WaitingLine(
                    kind="action",
                    key=one.key,
                    title=one.title,
                    project=one.project,
                    blocking=False,
                    since=since,
                    task=one.task,
                )
            )
        # (Pulls ready to merge: only ready tasks' links are read; no pull is fetched.)
        ready_pairs = {(task.project, task.key) for task in ready_tasks}
        links_by_task: dict[tuple[str, str], list[stored.Link]] = {}
        if ready_pairs:
            found_links = await self.records.list(
                stored.Link,
                RecordQuery(
                    where={"owner_kind": OwnerKind.TASK},
                    among={
                        "project": frozenset(visible),
                        "owner": frozenset(key for _, key in ready_pairs),
                    },
                ),
            )
            for link in found_links:
                if (
                    link.owner_kind is OwnerKind.TASK
                    and (
                        link.project,
                        link.owner,
                    )
                    in ready_pairs
                ):
                    links_by_task.setdefault((link.project, link.owner), []).append(link)
        for task in ready_tasks:
            if task.project not in visible or task.hold is not None:
                continue
            if not _readable_task(read, task.project, task.key, resources):
                continue
            if not rule.allows(task.project, "decide.merge"):
                continue
            link = stored.choose_pull(links_by_task.get((task.project, task.key), []))
            if link is None or pull_ref(link.url) is None:
                continue
            lines.append(
                WaitingLine(
                    kind="merge",
                    key=task.key,
                    title=task.title,
                    project=task.project,
                    blocking=False,
                    since=task.updated_at,
                    task=task.key,
                )
            )
        # (Unseen mention answers asked by this person (66.2): one read across their projects.)
        for run in await stored.MentionRunRecords(self.records).answered_for(
            _by(_caller()).name, unseen=True
        ):
            if run.project not in visible:
                continue
            answer_name = run.name or run.model.name or run.model.model
            answered_title = (
                f"{answer_name} answered"
                if run.owner_kind in (OwnerKind.TASK, OwnerKind.FEATURE)
                else f"{answer_name} answered on {run.owner_key}"
            )
            lines.append(
                WaitingLine(
                    kind="answer",
                    key=run.owner_key,
                    title=answered_title,
                    project=run.project,
                    blocking=False,
                    since=run.answered_at or run.started_at,
                    task=run.owner_key if run.owner_kind is OwnerKind.TASK else None,
                    owner_kind=run.owner_kind,
                )
            )
        lines.sort(
            key=lambda one: (
                not one.blocking,
                -(one.since.timestamp() if one.since is not None else 0.0),
            )
        )
        return Waiting(lines=lines, updated_at=now)

    async def _chats_waiting(self) -> list[WaitingLine]:
        """The caller's own chats whose harness waits to hear whether it may use a tool (45.57):
        theirs alone, whatever else they may open."""
        who = _behind(_caller())
        if who is not None and not (who.is_owner or who.kind is principals.PrincipalKind.USER):
            return []
        mine = names.make(_name_of(who))
        # (A harness waits this long. One that udl was stopped under never closed what it asked.)
        since = utcnow() - timedelta(minutes=self.settings.chat_permission_minutes)
        lines: list[WaitingLine] = []
        for one in await self.records.list(
            stored.ChatPermission, RecordQuery(where={"state": ChatPermissionState.PENDING})
        ):
            if one.owner != mine or one.created_at < since:
                continue
            chat = await self.records.get(stored.Chat, one.chat)
            if chat is None or chat.state in (SessionState.ENDED, SessionState.FAILED):
                continue
            about = chat.about.item.split(":") if chat.about is not None else []
            called = "" if chat.title == UNNAMED_CHAT else f": {chat.title}"
            lines.append(
                WaitingLine(
                    kind="permission",
                    key=str(chat.id),
                    title=f"A chat asks to use {one.tool}{called}",
                    project=":".join(about[1:-1]) or None,
                    blocking=True,
                    since=one.created_at,
                )
            )
        return lines

    @property
    def gate_jobs(self) -> gates_jobs.GateJobs | None:
        """The gate jobs worker (63.1), when this udl serves."""
        return self._gates

    def monitor(self, service: UDLService) -> healths.Health:
        """The hosts' health as this app keeps it (27.13): one monitor per service, so the
        dispatcher's checks and a push's freshness are the same ones."""
        if self._monitor is None or self._monitor_for is not service:
            self._monitor = healths.Health(
                records=self.records,
                db=service.db,
                clock=self.clock,
                settings=self.settings.health,
                reading=self._reading(service),
                gates_allowed=self.settings.gates_per_host,
            )
            self._monitor_for = service
        return self._monitor

    def _reading(self, service: UDLService) -> healths.Reading:
        """How one host is read: its own shell, the paths udl uses there, and the clock."""

        async def reading(name: str) -> HostHealth:
            host = await service.hosts.get(name)
            shell = await service.hosts.shell(name)
            return await healths.read(
                name, shell=shell, paths=await self._paths_of(host), clock=self.clock
            )

        return reading

    async def _paths_of(self, host: Host) -> list[str]:
        """Every path udl uses on `host`: its work directory, and each repo's checkout there."""
        paths = [host.work_dir]
        for project in await stored.ProjectRecords(self.records).projects():
            for repo in await stored.RepoRecords(self.records).repos(project.name):
                found = repo.checkouts.get(host.name)
                if found and found not in paths:
                    paths.append(found)
        return paths

    async def host_health(
        self, request: HostHealthRequest, *, service: UDLService
    ) -> HostHealthList:
        """How each host is (27.13): its memory, swap, I/O pressure, disks, harnesses and gates,
        with what the thresholds make of them. It reads: the dispatcher's own check is what
        opens and closes issues, and raises the action a person reads."""
        await service.hosts.get(LOCAL)  # (it is made the first time it is asked for)
        names = (
            [request.host]
            if request.host is not None
            else [one.name for one in await service.hosts.all()]
        )
        return HostHealthList(hosts=await self.monitor(service).see(names))

    async def _host_lines(self) -> list[HostLine]:
        """The hosts that are in trouble (27.13), one line each: what the inbox strip shows
        beside the agents, so a person reading it knows why nothing is moving."""
        held = self.settings.health.on_breach in ("act", "act_and_tell")
        by_host: dict[str, list[str]] = {}
        for one in await stored.HostIssueRecords(self.records).open():
            by_host.setdefault(one.host, []).append(one.issue.replace("_", " "))
        return [
            HostLine(
                name=host,
                held=held,
                line=f"{host} — {'held' if held else 'in trouble'}: {', '.join(kinds)}",
            )
            for host, kinds in sorted(by_host.items())
        ]

    async def _agent_lines(
        self,
        service: UDLService | None,
        visibility: _Visibility,
        stored_agents: Sequence[stored.Agent] | None = None,
    ) -> list[AgentLine]:
        """What every visible agent is doing, by name: its role, its state from its session, the
        task it is on (27.1's records and 27.7's sessions, derived — never stored), and what it
        has left (27.15, the same line `orch_usage` gives). A caller without workspace `orch.read`
        sees only the agents `list_agents` gives them, and no task on a project they may not
        read. `stored_agents` is handed in when the caller has read them already."""
        agents = stored.AgentRecords(self.records)
        sessions = stored.SessionRecords(self.records)
        if stored_agents is None:
            stored_agents = await agents.agents()
        shapes = [as_shape(agents_shape.Agent, one) for one in stored_agents]
        health_for: dict[str, ProviderHealth | None] = {}
        connection_for: dict[str, str] = {}
        problem_for: dict[str, str] = {}
        if service is not None:
            health_for, connection_for, problem_for = await self._provider_healths(service, shapes)
        rows = {
            one.agent: one
            for one in await usage_of_all(
                self.records,
                shapes,
                health_for=health_for or None,
                connection_for=connection_for,
                problem_for=problem_for,
                allowance_for={one.name: allowance_of(self.settings, one.model) for one in shapes},
                clock=self.clock,
            )
        }
        lines: list[AgentLine] = []
        for stored_agent in stored_agents:
            if (
                not visibility.full
                and stored_agent.projects
                and not (visibility.projects & set(stored_agent.projects))
            ):
                continue
            current = await sessions.current_or_waiting(stored_agent.name)
            if (
                not visibility.full
                and current is not None
                and current.task
                and visibility.reads(current.project)
            ):
                worked = await stored.TaskRecords(self.records).task(current.project, current.task)
                if worked is not None and not visibility.reads_task(worked):
                    continue
            agent = as_shape(agents_shape.Agent, stored_agent)
            task = current.task or None if current is not None else None
            if task is not None and current is not None and not visibility.reads(current.project):
                task = None
            now = self.clock.now()
            live = _live_outages(
                await stored.ModelOutageRecords(self.records).outages(stored_agent.name), now
            )
            line = AgentLine(
                name=agent.name,
                title=agent.title,
                role=agent.role,
                state=agent.status(
                    None if current is None else as_shape(agents_shape.AgentSession, current),
                    offline=stored_agent.offline,
                    now=now,
                ),
                task=task,
                since=current.updated_at if current is not None else None,
                usage=(
                    ""
                    if rows.get(agent.name) is None or rows[agent.name].line == "nothing to measure"
                    else rows[agent.name].line
                ),
                current_model=(
                    current.model if current is not None and current.model else agent.model
                ),
                switched_from=current.switched_from if current is not None else "",
                outages=[_outage_shape(one) for one in live],
                models_out_until=_models_out_until(agent.model, agent.fallbacks, live),
            )
            lines.append(
                line.model_copy(
                    update={"line": agent_line(line.name, line.role, line.state, line.task)}
                )
            )
        return lines

    async def _merge_rows(
        self,
        service: UDLService | None,
        project: stored.Project,
        tasks: Sequence[stored.Task],
        *,
        since: datetime | None = None,
    ) -> list[MergeRow | None]:
        """The merge rows worth making, with the links, notes and reviews read once per kind for
        the whole project (45.15). Merged and done rows older than `since` are dropped by the
        caller, so they are not made and their notes are not read: only the rows that will show
        are. `tasks` (all of them) is still handed along for what a task needs."""
        shown = [
            one
            for one in tasks
            if one.state not in (MERGED, DONE) or since is None or one.updated_at >= since
        ]
        links: dict[str, list[stored.Link]] = {}
        for link in await stored.LinkRecords(self.records).for_project(project.name):
            if link.owner_kind == OwnerKind.TASK:
                links.setdefault(link.owner, []).append(link)
        notes = await stored.NoteRecords(self.records).for_owners(
            OwnerKind.TASK, [task.id for task in shown if task.state in (MERGED, DONE)]
        )
        reviews: dict[str, list[stored.Review]] = {}
        for review in await stored.ReviewRecords(self.records).for_project(project.name):
            reviews.setdefault(review.task, []).append(review)
        open_ones = [one for one in shown if one.state not in (MERGED, DONE) and one.key in links]
        known = None
        if service is not None and open_ones:
            known = await self._known(project, tasks, of=open_ones)
        guard_files: dict[str, list[str]] = {}
        for job in await stored.GateJobRecords(self.records).jobs(project=project.name):
            if job.purpose is GatePurpose.PUSH and job.task not in guard_files:
                guard_files[job.task] = list(job.guard_files)
        return list(
            await asyncio.gather(
                *(
                    self._merge_row(
                        service,
                        project,
                        one,
                        tasks,
                        known=known,
                        links=links.get(one.key, []),
                        notes=notes.get(one.id, []),
                        reviews=reviews.get(one.key, []),
                        guard_files=guard_files.get(one.key, []),
                    )
                    for one in shown
                )
            )
        )

    async def _merge_row(
        self,
        service: UDLService | None,
        project: stored.Project,
        task: stored.Task,
        tasks: Sequence[stored.Task],
        *,
        known: _Known | None,
        links: Sequence[stored.Link],
        notes: Sequence[stored.Note],
        reviews: Sequence[stored.Review],
        guard_files: Sequence[str] = (),
    ) -> MergeRow | None:
        """`task` as a merge list reads it, or None when it has no pull to show (one that is open,
        cancelled, or taken for another agent). `service` is None to read no GitHub (a merged
        task's row needs none). What is known of the project, and the task's links, notes and
        reviews, are handed in, read once for all."""
        if task.state in (OPEN, CANCELLED, MOVED):
            return None
        link = stored.choose_pull(links)
        if link is None:
            return None
        ref = pull_ref(link.url)
        if ref is None:
            return None
        repo, number = ref
        blockers: list[str] = []
        threads: list[PullThread] = []
        if task.state not in (MERGED, DONE) and service is not None and known is not None:
            try:
                request: dict[str, object] = {
                    "repo": repo,
                    "number": number,
                    "max_age": _LIST_MAX_AGE,
                }
                account = known.accounts.get(repo.lower())
                if account is not None:
                    request["account"] = account
                detail = await service.call("github_get_pull", request)
                pull = Pull.model_validate(detail.model_dump())
                judged = self._judged(task, pull, known, reviews)
                blockers, threads = judged.blockers, judged.threads
            except (DoesNotExist, PluginError, UDLError, ValidationError) as error:
                # (That row's blocker: one pull udl cannot read does not hide the others.)
                blockers = [f"its pull could not be read: {error}"]
        if task.hold is not None:
            blockers = [f"it is on hold: {task.hold}"]
        # (Who merged it, for a row that is done: the note `after_merge` writes says so, and
        # whether it was the merger's own merge.)
        merged_by = ""
        if task.state in (MERGED, DONE):
            for note in reversed(notes):
                said = _merged_by(note.text)
                if said is not None:
                    merged_by = said
                    break
        # (The newest verdict on this pull: `changes asked` is the merger's, and a review of a
        # head the pull has since moved past says nothing about this one.)
        asked = reviews[0] if reviews else None
        if asked is not None and link.state.head_sha and asked.head != link.state.head_sha:
            asked = None
        return MergeRow(
            guard_files=list(guard_files),
            merger=(
                MergerState.CHANGES_ASKED
                if (
                    project.auto_merge
                    and project.merger is not None
                    and asked is not None
                    and asked.verdict == "changes"
                    and asked.by == project.merger
                )
                else None
            ),
            project=project.name,
            task=task.key,
            feature=task.feature,
            title=task.title,
            repo=repo,
            number=number,
            url=link.url,
            sha=link.state.head_sha,
            checks=link.state.checks,
            review=link.state.review,
            merged_by=merged_by,
            state=task.state,
            needs=list(task.needs),
            blockers=blockers,
            threads=threads,
            hold=task.hold is not None,
            since=task.updated_at,
            followed=[one.key for one in tasks if task.key in one.needs],
        )

    async def close_thread(self, request: CloseThreadRequest, *, service: UDLService) -> PullThread:
        """Close a finished review thread of the pull of the task `key` (GitHub: resolve it). A
        repository may want every one closed before it merges. One that nobody answered is closed
        only with a `reply`, which is written in it first, so every closed thread says what became
        of it. Whoever may merge the pull may close its threads."""
        project = await self._project(request.project)
        found = await stored.ProjectRecords(self.records).project(project)
        if found is None:
            raise DoesNotExist(f"There is no project called {project!r}")
        task = await stored.TaskRecords(self.records).task(project, request.key)
        if task is None:
            raise DoesNotExist(f"There is no task called {request.key!r} in {project!r}")
        _may_merge(found, task, principals.current_principal.get())
        link = await self._pull_url(project, request.key)
        ref = pull_ref(link)
        if ref is None:
            raise NotAllowed(
                f"{request.key!r} has no review thread to close: it has no pull",
                hint="Link its pull first, then ask again.",
            )
        repo, number = ref
        asked: dict[str, object] = {
            "repo": repo,
            "number": number,
            "thread": request.thread,
            "reply": request.reply or None,
        }
        account = await self._repo_account(service, project, repo)
        if account is not None:
            asked["account"] = account
        # (udl's own call on the caller's behalf, as a merge is: an agent that merges its own
        # pull is not given GitHub's operations.)
        calling = principals.current_principal.set(None)
        try:
            closed = await service.call("github_close_thread", asked)
        finally:
            principals.current_principal.reset(calling)
        return Thread.model_validate(closed.model_dump()).shown()

    async def merge(self, request: MergeRequest, *, service: UDLService) -> Merged:
        """Merge the pull of the task `key` (28.3), once more against its current head: it must be
        ready, `confirm` must say which pull it is (`owner/repo#number`), and the head that was
        checked is the commit merged, so a pull that changed since is not merged blind.

        A person merges, or — where the project's `merge` is `agent` — the task's own assignee.
        After it the task is `merged` (and `done` at once when a person merged and nothing follows
        the base), and each task stacked on it is told to rebase and push again. Its worktree is
        taken away by 27.5's `remove()`, which this PR does not reach (it is in #52, not in
        `main`)."""
        project = await self._project(request.project)
        task, pull, why = await self._pull_of(service, project, request.key)
        if pull is None:
            raise NotAllowed(
                f"{request.key!r} cannot be merged: {why}",
                hint="Open its pull first (27.5), then ask again.",
            )
        found = await stored.ProjectRecords(self.records).project(project)
        if found is None:
            raise DoesNotExist(f"There is no project called {project!r}")
        who = principals.current_principal.get()
        auto = _may_merge(found, task, who)
        if auto and task.assignee == found.merger and not found.review_bot:
            # (Nobody reviews the reviewer: with no bot to say whether its own pull is good, the
            # merger's own task waits for a person, 28.7.)
            raise NotAllowed(
                f"{request.key!r} is waiting for a person: the merger's own task",
                hint=(
                    "A merger merges its own task only where the project has a review bot; "
                    "without one, it is a person's to merge."
                ),
            )
        if request.sha != pull.head_sha:
            raise NotAllowed(
                f"{request.key!r} has moved since it was listed: {request.sha[:7]} is now "
                f"{pull.head_sha[:7]}",
                hint="Ask for the merge list again, and merge what it now says.",
            )
        ready = await self._assess(task, pull, project)
        if not ready.ready:
            raise NotAllowed(
                f"{request.key!r} is not ready: {'; '.join(ready.blockers)}",
                hint="Fix what it says, then ask again.",
            )
        link = await self._pull_url(project, request.key)
        ref = pull_ref(link)
        if ref is None:
            raise NotAllowed(f"{request.key!r} has no pull to merge")
        repo, number = ref
        expected = f"{repo}#{number}"
        if request.confirm != expected:
            raise ConfigError(
                f"Merging {expected} is confirmed by confirm={expected}",
                hint=f"Say which pull it is: confirm={expected}.",
            )
        # (Nothing is merged on GitHub that udl then can't call merged, 45.60. A task that is only
        # behind catches up once GitHub merged it, in `after_merge`.)
        if task.state in (BLOCKED, CANCELLED, MOVED):
            raise NotAllowed(
                f"{request.key!r} is {task.state}, so its pull is not merged",
                hint="Move it back to work first (`orch_move_task`), then merge.",
            )
        return await self._merge_now(
            service,
            project=project,
            task=task,
            pull=pull,
            confirm=expected,
            by=_by_name(who),
            # (An auto merge is a review — the merger approved this head — so a project with
            # nothing after its base sees it done, as a person's merge does.)
            reviewed=auto or who is None or not who.is_agent,
            promoted=bool(found.promotion),
            auto=auto,
        )

    async def _merge_now(
        self,
        service: UDLService,
        *,
        project: str,
        task: stored.Task,
        pull: Pull,
        confirm: str,
        by: str,
        reviewed: bool,
        promoted: bool,
        auto: bool = False,
    ) -> Merged:
        """Merge `task`'s pull at `pull.head_sha` and do what a merge sets off: the one place a
        merge is made, whether a person asked for it or its own agent marked it ready."""
        link = await self._pull_url(project, task.key)
        before = task.state
        ref = pull_ref(link)
        if ref is None:
            raise NotAllowed(f"{task.key!r} has no pull to merge")
        repo, number = ref
        # (The merge is udl's on the caller's behalf: `github_merge_pull` is not an agent's to
        # call, and who may merge at all is decided by the caller. It is no MCP tool either, so
        # a merge asked for over MCP is made as udl's own too (45.52). An automation's is not: it
        # runs with nobody looking on, and stays refused.)
        from udl.people.principals import current_principal

        calling = current_principal.set(None)
        through = current_caller.get()
        called = current_caller.set(None if through is Interface.MCP else through)
        try:
            merge_request: dict[str, object] = {
                "repo": repo,
                "number": number,
                "sha": pull.head_sha,
                "confirm": confirm,
            }
            account = await self._repo_account(service, project, repo)
            if account is not None:
                merge_request["account"] = account
            await service.call("github_merge_pull", merge_request)
        finally:
            current_caller.reset(called)
            current_principal.reset(calling)
        try:
            moved = await self._after_merge(
                service,
                project=project,
                key=task.key,
                by=by,
                reviewed=reviewed,
                promoted=promoted,
                auto=auto,
            )
        except Exception as error:
            # (The pull is merged whatever became of the plan, and a caller told only what
            # failed here would read it as not merged, 45.60.)
            raise UDLError(
                f"{confirm} is merged on GitHub at {pull.head_sha[:7]}, but {task.key!r} could "
                f"not follow: {error}",
                hint="Don't merge it again: move the task to merged (`orch_move_task`).",
            ) from error
        # (28.6: a merged task's worktree and branch are taken away, so the next merge is not
        # held up by a checkout of work that is already in `main`.)
        moved = await self._removed(service, moved, by=by)
        if moved.state != before:
            events = AppEvents(service.bus, self.name, self.event_types())
            await events.emit(
                TASK_MERGED.name,
                TaskMerged(
                    project=project,
                    task=task.key,
                    pull=link,
                    sha=pull.head_sha,
                    by=by,
                    auto=auto,
                ),
                dedupe_key=f"{project}:{task.key}:{pull.head_sha}",
            )
        # (28.8, after the merge's own event and result, and still before `Merged` comes back:
        # several hosts times a few git commands each is a slow tail on `orch_merge`, but it is
        # behind the merge, so a checkout that hangs delays the answer, never the merge itself.
        # One guard, over the follow and its emit: a checkout must not fail a merge.)
        await self._follow_checkout(service, project=project, key=task.key, repo=repo)
        return Merged(task=task.key, url=link, sha=pull.head_sha, state=moved.state)

    async def _follow_checkout(
        self, service: UDLService, *, project: str, key: str, repo: str
    ) -> None:
        """Bring each host's checkout of `repo` to the base (28.8), after a merge.

        `repo` is the repository the merged pull was of (`owner/name`), so a project with several
        repos follows the right one's base. A checkout that cannot follow — another branch,
        uncommitted changes, diverged, or a host that did not answer — is noted on the task and
        named in an `orch.checkout.behind` event, deduped per merge so a checkout left behind
        twice is said twice. It never fails the merge: everything here is after it."""
        try:
            behind = await follow_checkouts(
                self.records,
                project=project,
                key=key,
                repo=repo,
                shells=service.hosts,
                clock=self.clock,
                service=service,
            )
            if not behind:
                return
            events = AppEvents(service.bus, self.name, self.event_types())
            merged = await stored.TaskRecords(self.records).task(project, key)
            stamp = merged.updated_at.isoformat() if merged is not None else ""
            for one in behind:
                await events.emit(
                    CHECKOUT_BEHIND.name,
                    one,
                    dedupe_key=f"{one.project}:{one.host}:{one.checkout}:{stamp}:{one.why}",
                )
        except (PluginError, UDLError, TimeoutError) as error:
            # (One guard over the follow and its emit: a checkout must not fail a merge, and a
            # failure here is named on the task rather than raised.)
            task = await stored.TaskRecords(self.records).task(project, key)
            if task is not None:
                await stored.NoteRecords(self.records).add(
                    stored.Note(
                        owner_kind=OwnerKind.TASK,
                        owner=task.id,
                        note_kind=NoteKind.SYSTEM,
                        text=f"The checkouts could not be followed after this merge: {error}",
                    )
                )

    async def _removed(
        self, service: UDLService, task: stored.Task, *, by: str | None
    ) -> stored.Task:
        """`task` with its worktree and its branch taken away, now that it is merged (27.5's
        `remove()`), and its record saying it has neither.

        It never fails a merge: the pull is merged whatever became of the checkout, so anything
        that stops a removal (a repo it cannot find, a host udl cannot reach, a checkout that is
        already gone) is written on the task's notes and the task comes back as it was.

        Nor does it take away the worktree of the agent that made the merge itself — with
        `merge = agent`, `orch_ready` merges from inside that worktree, and its own session is
        running in the folder a removal would take away. That worktree stays, with a note saying
        so, and goes when the session ends (`released`, 28.6a) — by which time nothing runs in
        it. `by=None` is that end: nobody's session is in it then."""
        if not task.worktree or not task.branch:
            return task
        if by is not None and by == task.assignee:
            return await self._left(
                task, "its worktree stays while its session is in it: it goes when the session ends"
            )
        try:
            agent = await stored.AgentRecords(self.records).agent(task.assignee or "")
            if agent is None:
                return await self._left(
                    task,
                    "its worktree could not be taken away: udl does not know its agent's host",
                )
            repo = await self._repo_of(task)
            hosts = service.hosts
            host = await hosts.get(agent.host)
            found = space.Worktree(
                host=host.name,
                path=task.worktree,
                branch=task.branch,
                base=repo.base_branch,
            )
            await space.remove(found, repo=repo, shell=await hosts.shell(host.name))
        except (PluginError, UDLError) as error:
            return await self._left(task, f"its worktree could not be taken away: {error}")
        return await stored.TaskRecords(self.records).save_task(
            task.model_copy(update={"worktree": None, "branch": None})
        )

    async def released(self, task: stored.Task) -> stored.Task:
        """`task`'s worktree and its branch, taken away now that its session has ended (28.6a).

        Where `merge = agent`, an agent merges its own task from inside its worktree, so the
        merge leaves that worktree there: the dispatcher calls this when the session ends, and
        nothing is running in the folder by then. The removal is a merge's own (`_removed`), with
        its rules: it never fails anything, and what it did, or why not, is on the task's notes.
        A task that is not merged, or has no worktree, is left as it is."""
        service = self.service
        if service is None or not task.worktree or not task.branch:
            return task
        if task.state not in (MERGED, DONE):
            return task
        let_go = await self._removed(service, task, by=None)
        # (A release that failed leaves the worktree, so a later end of the task's session tries
        # again: it says so only when what it has to say is not on the notes already.)
        said = (
            "its worktree and branch were taken away when its session ended"
            if let_go.worktree is None
            else ""
        )
        notes = await stored.NoteRecords(self.records).for_owner(OwnerKind.TASK, task.id)
        if said and not any(one.text == said for one in notes):
            await stored.NoteRecords(self.records).system(OwnerKind.TASK, task.id, said)
        return let_go

    async def _left(self, task: stored.Task, why: str) -> stored.Task:
        """`task` as it is, with `why` its worktree is still there on its notes — once: an end
        that keeps failing says the same thing each time, and a note per end would bury the task's
        history in it."""
        notes = await stored.NoteRecords(self.records).for_owner(OwnerKind.TASK, task.id)
        if not any(one.text == why for one in notes):
            await stored.NoteRecords(self.records).system(OwnerKind.TASK, task.id, why)
        return task

    async def promotion(self, request: PromotionRequest) -> PromotionList:
        """What a promotion would carry (28.3): the tasks merged and not done, per repo, for a
        project whose branches go on after the base."""
        read = await self._read_filter()
        project = await self._project_for_read(request.project, read)
        found = await stored.ProjectRecords(self.records).project(project)
        if found is None:
            raise DoesNotExist(f"There is no project called {project!r}")
        tasks = [
            one
            for one in await stored.TaskRecords(self.records).tasks(project)
            if read.allows(_task_resource_of(one))
        ]
        read = await self._merge_rows(None, found, [one for one in tasks if one.state == MERGED])
        rows = list(read)
        return PromotionList(
            project=project,
            promotion=list(found.promotion),
            rows=order([one for one in rows if one is not None]),
        )

    async def promote(self, request: PromoteRequest) -> Promoted:
        """Mark the tasks a promotion carried done (28.3), after its pull merged: `note` is written
        on each as a `progress` note. A task that is not `merged` is refused."""
        project = await self._project(request.project)
        found = await stored.ProjectRecords(self.records).project(project)
        if found is None:
            raise DoesNotExist(f"There is no project called {project!r}")
        if not found.promotion:
            raise NotAllowed(
                f"{project!r} has no branches after its base: nothing is promoted",
                hint="A project with no `promotion` merges straight to `done` (28.3).",
            )
        tasks = stored.TaskRecords(self.records)
        # (All or nothing: every task is checked before one is written, so a mistyped key in the
        # list does not leave half a promotion done.)
        checked: list[stored.Task] = []
        for key in request.tasks:
            task = await tasks.task(project, key)
            if task is None:
                raise DoesNotExist(f"There is no task called {key!r} in {project!r}")
            if task.state != MERGED:
                raise NotAllowed(
                    f"{key!r} is not merged: it is {task.state!r}",
                    hint="Only what a promotion carried (merged, not done) is marked done.",
                )
            checked.append(task)
        moved = [transitions.move(one, DONE, by=_REVIEWER) for one in checked]
        notes = [
            stored.Note(
                owner_kind=OwnerKind.TASK,
                owner=one.id,
                note_kind=NoteKind.PROGRESS,
                text=request.note or "Promoted: it is done.",
                author=_REVIEWER.who,
            )
            for one in moved
        ]
        notes += [
            stored.move_note(one, moved_one, _REVIEWER)
            for one, moved_one in zip(checked, moved, strict=True)
        ]
        await tasks.save_all(moved, also=notes)
        return Promoted(tasks=[one.key for one in moved])

    async def _after_merge(
        self,
        service: UDLService,
        *,
        project: str,
        key: str,
        by: str,
        reviewed: bool,
        promoted: bool,
        auto: bool = False,
    ) -> stored.Task:
        """What a merge sets off (28.3), however it happened: `merge.after_merge` (the task's
        state, the rebase notes, the actions waiting on it)."""
        changed = await after_merge(
            self.records,
            project=project,
            key=key,
            by=by,
            reviewed=reviewed,
            promoted=promoted,
            auto=auto,
            clock=self.clock,
        )
        return changed[0]

    async def _repo_account(
        self, service: UDLService | None, project: str, github: str
    ) -> str | None:
        """The account `project`'s repo for `github` uses, when it is connected."""
        if service is None:
            return None
        return await stored.RepoRecords(self.records).account_for(project, github, service=service)

    async def _pull_of(
        self, service: UDLService, project: str, key: str
    ) -> tuple[stored.Task, Pull | None, str]:
        """The task `key` of `project`, and its pull as readiness reads it (None and why when it
        has none), read through udl's own `github_get_pull`."""
        task = await stored.TaskRecords(self.records).task(project, key)
        if task is None:
            raise DoesNotExist(f"There is no task called {key!r} in {project!r}")
        found = await stored.LinkRecords(self.records).pull_of(project, key)
        if found is None:
            return task, None, "it has no pull"
        ref = pull_ref(found.url)
        if ref is None:
            return task, None, f"its pull link is not a pull ({found.url})"
        repo, number = ref
        # (udl reads GitHub on its own behalf: a merger may be a reviewer, which is not given
        # GitHub's operations as tools, 28.7.)
        from udl.people.principals import current_principal

        calling = current_principal.set(None)
        try:
            request: dict[str, object] = {"repo": repo, "number": number}
            account = await self._repo_account(service, project, repo)
            if account is not None:
                request["account"] = account
            detail = await service.call("github_get_pull", request)
        finally:
            current_principal.reset(calling)
        return task, Pull.model_validate(detail.model_dump()), ""

    async def _pull_url(self, project: str, key: str) -> str:
        """The URL of the task `key`'s pull, or "" when it has none."""
        found = await stored.LinkRecords(self.records).pull_of(project, key)
        return found.url if found is not None else ""

    async def _assess(self, task: stored.Task, pull: Pull, project: str) -> Readiness:
        """`readiness()` for `task`, with its project's review bot and every task's state."""
        found = await stored.ProjectRecords(self.records).project(project)
        if found is None:
            raise DoesNotExist(f"There is no project called {project!r}")
        known = await self._known(
            found, await stored.TaskRecords(self.records).tasks(project), of=[task]
        )
        reviews = await stored.ReviewRecords(self.records).for_task(project, task.key)
        return self._judged(task, pull, known, reviews)

    def _judged(
        self, task: stored.Task, pull: Pull, known: _Known, reviews: Sequence[stored.Review]
    ) -> Readiness:
        """`readiness()` for `task`, by what is known of its project and its pull's reviews
        (newest first)."""
        manager = known.managers.get(task.assignee or "")
        said = next((one for one in reviews if one.head == pull.head_sha), None)
        return assess(
            pull,
            bot=known.project.review_bot,
            task=task,
            tasks=known.states,
            manager=manager,
            # (Only this manager's review is its OK: one saved under another name — a report's
            # own, say — is not the manager's verdict, 27.8.)
            approval=said.verdict if said is not None and said.by == manager else None,
            app_slug=known.slugs.get(task.repo or ""),
        )

    async def _known(
        self, project: stored.Project, tasks: Sequence[stored.Task], *, of: Sequence[stored.Task]
    ) -> _Known:
        """What judging the pulls of the tasks `of` needs of `project`, whose tasks are `tasks`."""
        accounts: dict[str, str] = {}
        slugs: dict[str, str] = {}
        service = self.service
        if service is not None:
            records = stored.RepoRecords(self.records)
            for repo in await records.repos(project.name):
                github = repo.github.lower()
                if github not in accounts:
                    ref = await records.account_of(repo, service=service)
                    if ref is None:
                        continue
                    accounts[github] = ref
                slug = await self._app_slug(service, accounts[github])
                if slug is not None:
                    slugs[repo.name] = slug
        managers: dict[str, str] = {}
        assignees = {one.assignee for one in of if one.assignee}
        workers = {one for one in assignees if not names.is_person(one)}
        if workers:
            agents = await stored.AgentRecords(self.records).agents()
            reviews: dict[str, bool] = {}
            for worker in workers:
                # (The nearest agent above it that has the `review` power, 27.8.)
                for above in managers_of(agents, worker):
                    if above.name not in reviews:
                        reviews[above.name] = (await self._powers_of(above)).review
                    if reviews[above.name]:
                        managers[worker] = above.name
                        break
        return _Known(
            project=project,
            states={one.key: one.state for one in tasks},
            accounts=accounts,
            slugs=slugs,
            managers=managers,
        )

    async def _app_slug(self, service: UDLService, ref: str) -> str | None:
        """The slug of the GitHub app the account `ref` is, when it is one."""
        try:
            account = await service.accounts.get(ref)
        except DoesNotExist:
            return None
        slug = account.options.get("app_slug")
        return slug if isinstance(slug, str) and slug else None

    async def _powers_of(self, agent: stored.Agent) -> ManagerPowers:
        """An agent's manager powers, from the same statements its call is checked with (57.4),
        so a workspace's own role bound to it counts as much as a built-in one."""
        from udl.plugins.apps.orch.agents import powers_of

        if self.service is None:
            return agent.powers()
        return await powers_of(self.service, agent)

    async def _plans_in(self, project: str, feature: str) -> None:
        """Refuse a change to a feature's tasks when none of the caller's reports works on it
        (27.8: `plan` is its reports' work, so it reaches their features and no other).

        The whole subtree counts, as it does for every other power: a manager's reports' reports
        work in features that are its own. A person, or an agent without the `plan` power, plans
        anywhere; a feature whose only work is a person's (`user:<handle>`) has no report of
        anyone's in it, so no manager plans there."""
        who = _caller()
        if who is None or not who.is_agent:
            return
        found = await stored.AgentRecords(self.records).agent(who.name)
        if found is None or not (await self._powers_of(found)).plan:
            return
        below = await bosses.subtree(stored.AgentRecords(self.records), who.name)
        tasks = await stored.TaskRecords(self.records).tasks(project)
        if any(one.feature == feature and one.assignee in below for one in tasks):
            return
        raise NotAllowed(
            f"{feature!r} has none of {who.name}'s reports' tasks",
            hint="A manager plans in the features its reports work on (27.8).",
        )

    async def _in_subtree(self, other: str) -> None:
        """Refuse an agent acting on `other` unless it is itself or reports to it (27.8: a
        manager's powers reach its own subtree, never another manager's reports)."""
        who = _caller()
        if who is None or not who.is_agent:
            return
        if await in_subtree(stored.AgentRecords(self.records), who.name, other):
            return
        raise NotAllowed(
            f"{other!r} is not in {who.name}'s subtree",
            hint="A manager acts for its own reports (27.8): an agent outside them is not its "
            "to move, answer for or review.",
        )

    async def review_task(self, request: ReviewRequest) -> Reviewed:
        """A manager's verdict on a report's pull, for the head it read (27.8).

        It is the `review` power's: the caller must have it, and the task must be one of its
        reports'. A review is per head, so a new push needs a new one; readiness asks for it when
        the task's manager has the power. What it says is a `decision` note on the task with the
        manager as author, in the same write."""
        who = _caller()
        if who is None or not who.is_agent:
            raise NotAllowed("a review is an agent's: a person merges, and does not need one")
        agents = stored.AgentRecords(self.records)
        found = await agents.agent(who.name)
        if found is None or not (await self._powers_of(found)).review:
            raise NotAllowed(
                f"{who.name} has no review power",
                hint="A manager reviews its reports' work when its `manages.review` is on (27.8).",
            )
        project = await self._project(request.project)
        tasks = stored.TaskRecords(self.records)
        task = await tasks.task(project, request.key)
        if task is None:
            raise DoesNotExist(f"There is no task called {request.key!r} in {project!r}")
        if (task.assignee or "") == who.name:
            raise NotAllowed(
                f"{request.key!r} is {who.name}'s own work",
                hint="A review is someone else's: a manager reviews its reports' work (27.8).",
            )
        # (A merger reviews what it merges, whether or not it is its report's: 28.7 widens 27.8's
        # subtree rule for it, and for its project's ready tasks only.)
        found_project = await stored.ProjectRecords(self.records).project(project)
        merging = (
            found_project is not None
            and found_project.auto_merge
            and found_project.merger == who.name
            and task.state == READY
        )
        if not merging and (
            not task.assignee or not await in_subtree(agents, who.name, task.assignee)
        ):
            raise NotAllowed(
                f"{request.key!r} is not one of {who.name}'s reports' tasks",
                hint="A manager reviews its own reports' work (27.8).",
            )
        head = request.head or await stored.LinkRecords(self.records).head_of(project, request.key)
        if head is None:
            raise NotAllowed(
                f"{request.key!r} has no pull to review",
                hint="Open its pull first (27.5), then review it.",
            )
        review = stored.Review(
            project=project,
            task=task.key,
            head=head,
            verdict=request.verdict,
            reasons=request.reasons,
            by=who.name,
        )
        said = f"review: {request.verdict} {head[:7]}"
        if request.reasons:
            said = f"{said} — {request.reasons}"
        note = stored.Note(
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            note_kind=NoteKind.DECISION,
            text=said,
            author=who.name,
        )
        moved = None
        if request.verdict == "changes" and task.state == READY and merging:
            # (The merger's changes verdict sends a ready pull back to its agent: the reasons are
            # the note above, which the dispatcher tells the agent of, 28.7.)
            actor = Principal(kind="system", name=who.name, role="move")
            moved = transitions.move(task, IN_PROGRESS, by=actor)
            # (The verdict, its note and the move are one write: the pull goes back to work with
            # the review that sent it.)
            await stored.TaskRecords(self.records, clock=self.clock).save_all(
                [moved], also=[review, note, stored.move_note(task, moved, actor)]
            )
        else:
            await self.records.save_all([review, note])
        return Reviewed(
            project=project,
            task=task.key,
            head=head,
            verdict=request.verdict,
            reasons=request.reasons,
            by=who.name,
            at=review.at,
            state=moved.state if moved is not None else task.state,
        )

    # -- the queue (27.3) ----------------------------------------------------------------------

    async def _check_assignable(self, name: str) -> None:
        """On a hub, a person assigned a task or action must be an active member of this
        workspace, or `user:owner`; a standalone udl takes any name (32.8)."""
        hub = self.service.hub_db if self.service is not None else None
        if hub is None or not names.is_person(name):
            return
        handle = names.handle(name) or ""
        if not handle.strip() or handle == "owner":
            return
        workspace = (self.service.workspace if self.service is not None else None) or "default"
        if not await name_rewrite.is_active_member(hub, workspace, handle):
            raise NotAllowed(
                f"{name!r} is not an active member of this workspace",
                hint=f"Assign it to an active member, or to {names.make('owner')}.",
            )

    async def assign(self, request: AssignTaskRequest) -> TaskQueue:
        """Assign a task to an agent: it joins that agent's queue (at its end, or at a position).

        A task another agent holds leaves that agent's queue, and a system note says who must
        stop. A person's task is assigned to `user:<handle>` (28.2's To action), never to an
        agent. The answer is the agent's queue, in the order it will work it."""
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        agent = names.normalize(request.agent)
        await self._check_assignable(agent)
        if not names.is_person(agent):
            found_agent = await stored.AgentRecords(self.records).agent(agent)
            if found_agent is not None:
                await self._may_control_agent(found_agent)
        await self._in_subtree(agent)
        held = await tasks.task(project, request.key)
        if held is not None and held.assignee:
            # (A task another manager's report or a person holds is not the caller's to move:
            # moving it would stop that report's session, 27.8.)
            await self._in_subtree(held.assignee)
        await queues.assign(tasks, request.key, agent, project=project, position=request.position)
        return await self._queue(tasks, project=project, agent=agent)

    async def reorder_queue(self, request: ReorderQueueRequest) -> TaskQueue:
        """Set an agent's queue to exactly these keys, in this order.

        Every task on the queue is named once: one that is not on it is not the reorder's to
        move, and one left out would be lost. The answer is the queue as it now is."""
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        agent = names.normalize(request.agent)
        if not names.is_person(agent):
            found_agent = await stored.AgentRecords(self.records).agent(agent)
            if found_agent is not None:
                await self._may_control_agent(found_agent)
        await self._in_subtree(agent)
        await queues.reorder(tasks, project=project, agent=agent, keys=request.keys)
        return await self._queue(tasks, project=project, agent=agent)

    async def unassign(self, request: UnassignTaskRequest) -> TaskQueue:
        """Take a task out of its agent's queue: it is open again, and nobody's.

        The answer is the queue it left, with no gap in it."""
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        task = await tasks.task(project, request.key)
        if task is None:
            raise DoesNotExist(f"There is no task called {request.key!r} in {project!r}")
        agent = task.assignee or ""
        await queues.unassign(tasks, project=project, key=request.key)
        return await self._queue(tasks, project=project, agent=agent)

    async def get_queue(self, request: QueueRequest) -> TaskQueue:
        """What an agent's queue is: its tasks, in the order it will work them.

        A person's own list is asked for the same way, by `user:<handle>`."""
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        agent = names.normalize(request.agent)
        return await self._queue(tasks, project=project, agent=agent)

    async def my_task(self, request: MyTaskRequest) -> MyTaskResponse:
        """What an agent is to work next: the task it is in progress on, else the first on its
        queue, and nothing when it has none.

        The dispatcher asks this when it starts a session (27.7); an agent asks it when it is
        told to go on."""
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        found = None
        sessions = stored.SessionRecords(self.records)
        current = await sessions.current(request.agent)
        if current is not None and current.task:
            open_task = await tasks.task(project, current.task)
            if open_task is not None and open_task.state == IN_PROGRESS:
                jobs = stored.GateJobRecords(self.records)
                waits = await stored.WaitRecords(self.records).open_for(open_task.id)
                if not waits and await jobs.active(project, open_task.key) is None:
                    found = open_task
        if found is None:
            working = await tasks.tasks(project, assignee=request.agent, state=IN_PROGRESS)
            for one in sorted(
                working, key=lambda task: (task.position is None, task.position or 0, task.key)
            ):
                waits = await stored.WaitRecords(self.records).open_for(one.id)
                jobs = stored.GateJobRecords(self.records)
                if not waits and await jobs.active(project, one.key) is None:
                    found = one
                    break
        if found is None:
            found = await queues.next_task(tasks, project=project, agent=request.agent)
        if found is None:
            return MyTaskResponse()
        feature = await stored.FeatureRecords(self.records).feature(project, found.feature)
        project_record = await stored.ProjectRecords(self.records).project(project)
        notes = await stored.NoteRecords(self.records).for_owner(OwnerKind.TASK, found.id)
        return MyTaskResponse(
            task=_entry(found),
            feature_spec="" if feature is None else feature.spec,
            spec=found.spec,
            rules="" if project_record is None else project_record.rules,
            notes=[
                MyTaskNote(note_kind=note.note_kind, text=note.text, author=note.author, at=note.at)
                for note in notes
            ],
        )

    # -- a pull's readiness, waited for (27.5) --------------------------------------------------

    async def pr_status(self, request: PrStatusRequest, *, service: UDLService) -> Readiness:
        """Whether the task `key`'s pull may be merged (27.6), and with `wait`, holding until
        GitHub's checks and the review bot have finished with this head (or until the time it
        is given runs out).

        A pull that is not ready for a reason waiting cannot change (a draft, a failed check,
        an open item) is answered at once, as is one that has no pull yet."""
        project = await self._project(request.project)
        started = self.clock.now()
        limit = timedelta(minutes=request.minutes or self.settings.wait_minutes)
        while True:
            task, pull, why = await self._pull_of(service, project, request.key)
            if pull is None:
                return Readiness(ready=False, blockers=[why])
            found = await self._assess(task, pull, project)
            waited = round((self.clock.now() - started).total_seconds(), 1)
            spent = self.clock.now() - started >= limit
            if not request.wait or found.ready or spent or not _not_yet(found):
                return found.model_copy(update={"waited": waited})
            await self.clock.sleep(timedelta(seconds=self.settings.poll_seconds))

    # -- the worktree, the gate and the push (27.5) ---------------------------------------------

    async def push(self, request: PushRequest, *, service: UDLService) -> PushResult:
        """Push a task's work: its branch to origin, then its pull request (27.5).

        Only the task's own agent may (or udl's owner), in the task's worktree on the agent's
        host: nothing uncommitted, rebased on the base, the repo's gate run in its host's lane,
        and on a pass the push, the pull, and the pull's link on the task."""
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        task = await tasks.task(project, request.key)
        if task is None:
            raise NotAllowed(
                f"There is no task {request.key!r} in {project!r}",
                hint="List them with `udl orch queue`.",
            )
        from udl.core.service import principal  # (the caller's, as each interface set it)

        who = principal()
        if who is not None and who.is_agent and who.name != task.assignee:
            raise NotAllowed(
                f"{task.key!r} is not yours to push: it is {task.assignee or 'nobody'}'s",
                hint="An agent pushes only the work it is assigned.",
            )
        repo = await self._repo_of(task)
        agent = (
            await stored.AgentRecords(self.records).agent(task.assignee)
            if task.assignee and not names.is_person(task.assignee)
            else None
        )
        hosts = service.hosts
        host = await hosts.get(agent.host if agent is not None else LOCAL)
        monitor = self.monitor(service)
        await monitor.freshly(host.name)
        if await monitor.held(host.name):
            issues = await stored.HostIssueRecords(self.records).for_host(host.name)
            raise NotAllowed(
                f"{host.name!r} is held: it is in trouble",
                hint="\n".join(f"{one.issue}: {one.detail} {one.hint}" for one in issues)
                or "A check found it unhealthy; `udl orch hosts health` says what.",
            )
        shell = await hosts.shell(host.name)
        gates = self._gates
        inline = False
        if gates is None:
            from udl.automations.runtime import automations_state

            state, _ = await automations_state(service)
            inline = not state.runs
            gates = gates_jobs.GateJobs(
                self.records,
                service=service,
                clock=self.clock,
                settings=self.settings,
                repo_of=self._repo_of,
                events=AppEvents(service.bus, self.name, self.event_types()),
            )
        checked = await space.check_push(
            task, repo=repo, shell=shell, records=self.records, service=service
        )
        passed = await gates.passed_gate(
            project=task.project,
            task=task.key,
            host=host.name,
            sha=checked.sha,
            base=checked.base,
            repo=repo,
            task_record=task,
            shell=shell,
        )
        if passed is not None:
            ran = gates_jobs.GateJobs.gate_run(passed)
            if ran is not None:
                result = await space.finish_push(
                    task,
                    check=checked,
                    repo=repo,
                    shell=shell,
                    service=service,
                    records=self.records,
                    title=request.title,
                    body=request.body,
                    ran=ran,
                    max_mib=self.settings.push_max_mib,
                    guards=passed.guards,
                    guard_files=passed.guard_files,
                )
                return result.model_copy(
                    update={"ahead": 0, "job": passed.id, "state": GateState.PASSED}
                )
        if inline:
            now = self.clock.now()
            transient = stored.GateJob(
                id=uuid4(),
                project=task.project,
                task=task.key,
                agent=task.assignee or (who.name if who is not None else "owner"),
                host=host.name,
                purpose=GatePurpose.PUSH,
                check="gate",
                sha=checked.sha,
                origin_sha=checked.origin_sha,
                base=checked.base,
                state=GateState.RUNNING,
                title=request.title or "",
                body=request.body or "",
                queued_at=now,
                started_at=now,
                attempts=1,
            )
            try:
                outcome = await gates.run_push_guards(
                    transient,
                    task,
                    repo=repo,
                    host=host,
                    shell=shell,
                    lane=None,
                    within=timedelta(minutes=self.settings.gate_minutes),
                    persist=False,
                )
            except StepNotRun as blocked:
                raise NotAllowed(blocked.problem) from blocked
            except gates_jobs.GuardChangedWorktree as changed:
                raise NotAllowed(changed.message) from changed
            result = await space.finish_push(
                task,
                check=checked,
                repo=repo,
                shell=shell,
                service=service,
                records=self.records,
                title=request.title,
                body=request.body,
                ran=outcome.run,
                max_mib=self.settings.push_max_mib,
                guards=outcome.guards,
                guard_files=outcome.guard_files,
            )
            return result.model_copy(update={"ahead": 0})
        job = await gates.submit(
            project=task.project,
            task=task.key,
            agent=task.assignee or (who.name if who is not None else "owner"),
            host=host.name,
            purpose=GatePurpose.PUSH,
            check="gate",
            sha=checked.sha,
            origin_sha=checked.origin_sha,
            base=checked.base,
            title=request.title or "",
            body=request.body or "",
        )
        if not request.wait:
            ahead = await gates.ahead(job)
            return gates_jobs.GateJobs.result(job, task=task, ahead=ahead)
        project_record = await stored.ProjectRecords(self.records).project(task.project)
        if project_record is None:
            project_record = stored.Project(name=task.project, title=task.project)
        wait_for = guard_plan.wait_time(
            [
                (one.guard.step, one.guard.within)
                for one in guard_plan.guards_of(project_record, repo)
                if one.guard.on == "push" and one.guard.enabled
            ],
            self.settings.gate_minutes,
            space.GATE_MARGIN,
        )
        ended = await gates.wait(job.id, within=wait_for)
        if ended is None:
            raise NotAllowed(
                f"The gate job {job.id} is gone",
                hint="List the gate jobs with `udl orch gates list`.",
            )
        if ended.state in (GateState.WAITING, GateState.RUNNING):
            raise NotAllowed(
                f"The gate job {job.id} has not ended yet",
                hint="List the gate jobs with `udl orch gates list`.",
            )
        if ended.state is not GateState.PASSED:
            raise NotAllowed(
                ended.why or f"the gate job {ended.state.value}",
                hint=ended.output or None,
            )
        return gates_jobs.GateJobs.result(ended, task=task, ahead=0)

    async def run_checks(self, request: RunChecksRequest) -> PushResult:
        """Run a repo check (63.2): the gate, or a named check, in the task's worktree.

        Only the task's own agent (or someone with `orch.write`) may; the check is a GateJob of
        purpose `checks` on the agent's host, with the same caps and lane as a push's gate."""
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        task = await tasks.task(project, request.key)
        if task is None:
            raise NotAllowed(
                f"There is no task {request.key!r} in {project!r}",
                hint="List them with `udl orch queue`.",
            )
        from udl.core.service import principal  # (the caller's, as each interface set it)

        who = principal()
        if who is not None and who.is_agent and who.name != task.assignee:
            raise NotAllowed(
                f"{task.key!r} is not yours to check: it is {task.assignee or 'nobody'}'s",
                hint="An agent runs checks only on its own task.",
            )
        repo = await self._repo_of(task)
        project_record = await stored.ProjectRecords(self.records).project(task.project)
        if project_record is None:
            project_record = stored.Project(name=task.project, title=task.project)
        all_guards = guard_plan.guards_of(project_record, repo)
        check_name = request.check
        named = {
            one.name: one.guard
            for one in all_guards
            if one.guard.on == "request" and one.guard.enabled
        }
        if check_name == "gate":
            gate_placed = next((one for one in all_guards if one.name == "gate"), None)
            gate_guard = gate_placed.guard if gate_placed is not None else None
            if gate_guard is None or not gate_guard.enabled:
                raise NotAllowed(
                    f"{repo.name!r} has no gate to run",
                    hint="Add a guard named `gate` in the repo's settings, or run a named check.",
                )
        elif check_name not in named:
            check_names = ", ".join(sorted(named))
            raise NotAllowed(
                f"{repo.name!r} has no check {check_name!r}"
                + (f" (its checks: {check_names})" if check_names else ""),
                hint=(
                    f"The checks: {check_names}"
                    if check_names
                    else "It has no named checks: run `gate`, or add them in the repo's settings."
                ),
            )
        agent = (
            await stored.AgentRecords(self.records).agent(task.assignee)
            if task.assignee and not names.is_person(task.assignee)
            else None
        )
        service = self.service
        if service is None:
            raise NotAllowed("The orch app is not running on a service")
        hosts = service.hosts
        host = await hosts.get(agent.host if agent is not None else LOCAL)
        monitor = self.monitor(service)
        await monitor.freshly(host.name)
        if await monitor.held(host.name):
            issues = await stored.HostIssueRecords(self.records).for_host(host.name)
            raise NotAllowed(
                f"{host.name!r} is held: it is in trouble",
                hint="\n".join(f"{one.issue}: {one.detail} {one.hint}" for one in issues)
                or "A check found it unhealthy; `udl orch hosts health` says what.",
            )
        shell = await hosts.shell(host.name)
        gates = self._gates
        inline = False
        if gates is None:
            from udl.automations.runtime import automations_state

            state, _ = await automations_state(service)
            inline = not state.runs
            gates = gates_jobs.GateJobs(
                self.records,
                service=service,
                clock=self.clock,
                settings=self.settings,
                repo_of=self._repo_of,
            )
        checked = await space.check_checks(
            task, repo=repo, shell=shell, records=self.records, service=service
        )
        job = await gates.submit(
            project=task.project,
            task=task.key,
            agent=task.assignee or (who.name if who is not None else "owner"),
            host=host.name,
            purpose=GatePurpose.CHECKS,
            check=check_name,
            sha=checked.sha,
            origin_sha=checked.origin_sha,
            base=checked.base,
            title="",
            body="",
        )
        if inline:
            ended = await gates.run_now(job.id)
            if ended is None:
                raise NotAllowed(
                    f"The gate job {job.id} is gone",
                    hint="List the gate jobs with `udl orch gates`.",
                )
            if ended.state is not GateState.PASSED:
                raise NotAllowed(
                    ended.why or f"the check {ended.state.value}",
                    hint=ended.output or None,
                )
            return gates_jobs.GateJobs.result(ended, task=task, ahead=0)
        if not request.wait:
            ahead = await gates.ahead(job)
            return gates_jobs.GateJobs.result(job, task=task, ahead=ahead)
        project_record = await stored.ProjectRecords(self.records).project(task.project)
        if project_record is None:
            project_record = stored.Project(name=task.project, title=task.project)
        chosen_guard = next(
            (
                one.guard
                for one in guard_plan.guards_of(project_record, repo)
                if one.name == check_name and one.guard.enabled
            ),
            None,
        )
        wait_for = guard_plan.wait_time(
            [
                (
                    chosen_guard.step if chosen_guard else 1,
                    chosen_guard.within if chosen_guard else None,
                )
            ],
            self.settings.gate_minutes,
            space.GATE_MARGIN,
        )
        ended = await gates.wait(job.id, within=wait_for)
        if ended is None:
            raise NotAllowed(
                f"The gate job {job.id} is gone",
                hint="List the gate jobs with `udl orch gates`.",
            )
        if ended.state in (GateState.WAITING, GateState.RUNNING):
            raise NotAllowed(
                f"The gate job {job.id} has not ended yet",
                hint="List the gate jobs with `udl orch gates`.",
            )
        if ended.state is not GateState.PASSED:
            raise NotAllowed(
                ended.why or f"the check {ended.state.value}",
                hint=ended.output or None,
            )
        return gates_jobs.GateJobs.result(ended, task=task, ahead=0)

    async def run_test(self, request: RunTestRequest) -> PushResult:
        """Run one of a repo's test commands (63.7): its argv and then `args`, in the worktree.

        Only the task's own agent (or someone with `orch.write`) may; the test is a GateJob of
        purpose `test`, does not take a gate lane slot, and an agent has at most
        `tests_per_agent` at once."""
        if len(request.args) > 50:
            raise NotAllowed("a test run takes at most 50 arguments")
        for arg in request.args:
            if len(arg) > 1000:
                raise NotAllowed("each test argument is at most 1,000 characters")
            if "\x00" in arg:
                raise NotAllowed("a test argument cannot contain NUL")
        tasks = stored.TaskRecords(self.records)
        project = await self._project(request.project)
        task = await tasks.task(project, request.key)
        if task is None:
            raise NotAllowed(
                f"There is no task {request.key!r} in {project!r}",
                hint="List them with `udl orch queue`.",
            )
        from udl.core.service import principal

        who = principal()
        if who is not None and who.is_agent and who.name != task.assignee:
            raise NotAllowed(
                f"{task.key!r} is not yours to test: it is {task.assignee or 'nobody'}'s",
                hint="An agent runs tests only on its own task.",
            )
        repo = await self._repo_of(task)
        command = repo.tests.get(request.test)
        if command is None:
            test_names = ", ".join(sorted(repo.tests))
            raise NotAllowed(
                f"{repo.name!r} has no test {request.test!r}"
                + (f" (its tests: {test_names})" if test_names else ""),
                hint="A person sets a repo's tests in its settings.",
            )
        agent_name = task.assignee or (who.name if who is not None else "owner")
        service = self.service
        if service is None:
            raise NotAllowed("The orch app is not running on a service")
        agent = (
            await stored.AgentRecords(self.records).agent(agent_name)
            if task.assignee and not names.is_person(task.assignee)
            else None
        )
        host = await service.hosts.get(agent.host if agent is not None else LOCAL)
        shell = await service.hosts.shell(host.name)
        gates = self._gates
        inline = False
        if gates is None:
            from udl.automations.runtime import automations_state

            state, _ = await automations_state(service)
            inline = not state.runs
            gates = gates_jobs.GateJobs(
                self.records,
                service=service,
                clock=self.clock,
                settings=self.settings,
                repo_of=self._repo_of,
            )
        sha = ""
        if task.worktree:
            try:
                ran = await shell.run(
                    ["git", "-C", task.worktree, "rev-parse", "HEAD"],
                    within=timedelta(seconds=30),
                    check=False,
                )
                sha = (ran.stdout or "").strip()
            except PluginFailed, ToolUnavailable, TimeoutError:
                sha = ""
        job = await gates.submit(
            project=task.project,
            task=task.key,
            agent=agent_name,
            host=host.name,
            purpose=GatePurpose.TEST,
            check=request.test,
            sha=sha,
            origin_sha="",
            base="",
            title="",
            body="",
            args=list(request.args),
            minutes=command.minutes,
            waited=request.wait,
        )
        if inline:
            ended = await gates.run_now(job.id)
            if ended is None:
                raise NotAllowed(f"The test job {job.id} is gone")
            return gates_jobs.GateJobs.result(ended, task=task, ahead=0)
        if not request.wait:
            ahead = await gates.ahead(job)
            return gates_jobs.GateJobs.result(job, task=task, ahead=ahead)
        ended = await gates.wait(
            job.id,
            within=guard_plan.wait_time([(1, command.minutes)], command.minutes, space.GATE_MARGIN),
        )
        if ended is None:
            raise NotAllowed(f"The test job {job.id} is gone")
        return gates_jobs.GateJobs.result(ended, task=task, ahead=0)

    async def gates(self, request: GatesRequest) -> Gates:
        """The gate jobs of a project, newest first, with their state and result (63.1)."""
        project = await self._project(request.project)
        found = await stored.GateJobRecords(self.records).jobs(
            project=project,
            task=request.task,
            host=request.host,
            limit=request.limit,
        )
        return Gates(items=[gates_jobs.GateJobs.summary(one) for one in found])

    async def get_gate(self, request: GetGateRequest) -> GateInfo:
        """One gate job, with the end of what it printed (63.1)."""
        found = await stored.GateJobRecords(self.records).job(request.job)
        if found is None:
            raise DoesNotExist(f"There is no gate job {request.job}")
        return gates_jobs.GateJobs.info(found)

    async def stop_gate(self, request: StopGateRequest) -> GateInfo:
        """Stop a waiting or running gate job (63.1)."""
        jobs = stored.GateJobRecords(self.records)
        found = await jobs.job(request.job)
        if found is None:
            raise DoesNotExist(f"There is no gate job {request.job}")
        from udl.core.service import principal  # (the caller's, as each interface set it)

        who = principal()
        if who is not None and who.is_agent:
            task = await stored.TaskRecords(self.records).task(found.project, found.task)
            if task is None or task.assignee != who.name:
                owner = task.assignee if task is not None else "nobody"
                raise NotAllowed(
                    f"{found.task!r} is not yours to stop: it is {owner}'s",
                    hint="An agent stops only a gate job of its own task.",
                )
        gates = self._gates
        if gates is None and self.service is not None:
            gates = gates_jobs.GateJobs(
                self.records,
                service=self.service,
                clock=self.clock,
                settings=self.settings,
                repo_of=self._repo_of,
                events=AppEvents(self.service.bus, self.name, self.event_types()),
            )
        if gates is None:
            raise NotAllowed("The orch app is not running on a service")
        stopped = await gates.stop(request.job, request.reason)
        if stopped is None:
            raise DoesNotExist(f"There is no gate job {request.job}")
        return gates_jobs.GateJobs.info(stopped)

    async def list_tests(self, request: FoundTestsRequest) -> FoundTests:
        """Tests an agent of udl started in its own terminal that udl found (63.8)."""
        project = await self._project(request.project)
        found = await stored.FoundTestRecords(self.records).all()
        items = [
            FoundTestSummary(
                id=one.id,
                host=one.host,
                agent=one.agent,
                project=one.project,
                task=one.task,
                name=one.name,
                command=one.command,
                first_seen=one.first_seen,
            )
            for one in found
            if one.project == project and (request.task is None or one.task == request.task)
        ]
        items.sort(key=lambda one: one.first_seen, reverse=True)
        return FoundTests(items=items[: request.limit])

    async def stop_test(self, request: StopTestRequest) -> FoundTestSummary:
        """End a found test, through its pidfds, after checking it is still the same run."""
        from udl.plugins.apps.orch import reaper as reaper_module

        found = await stored.FoundTestRecords(self.records).by_id(request.test)
        if found is None:
            raise DoesNotExist(f"There is no found test {request.test}")
        from udl.core.service import principal

        who = principal()
        if who is not None and who.is_agent:
            task = await stored.TaskRecords(self.records).task(found.project, found.task)
            if task is None or task.assignee != who.name:
                owner = task.assignee if task is not None else "nobody"
                raise NotAllowed(
                    f"{found.task!r} is not yours to stop: it is {owner}'s",
                    hint="An agent stops only a found test of its own task.",
                )
        ended = await reaper_module.end_found(found)
        if ended:
            await stored.FoundTestRecords(self.records).delete(found.id)
        return FoundTestSummary(
            id=found.id,
            host=found.host,
            agent=found.agent,
            project=found.project,
            task=found.task,
            name=found.name,
            command=found.command,
            first_seen=found.first_seen,
            ended=ended,
        )

    async def _repo_of(self, task: stored.Task) -> stored.Repo:
        """The repo a task's work is in: the one it names, or the project's only one."""
        repos = stored.RepoRecords(self.records)
        if task.repo:
            found = await repos.repo(task.project, task.repo)
            if found is not None:
                return found
            raise NotAllowed(
                f"{task.key!r} names the repo {task.repo!r}, and {task.project!r} has none of it",
                hint="Name one it has, or add it first.",
            )
        every = await repos.repos(task.project)
        if len(every) == 1:
            return every[0]
        raise NotAllowed(
            f"Which repo? {task.project!r} has {len(every)}",
            hint="Name the task's repo.",
        )

    async def _project(self, project: str | None) -> str:
        """The project an operation is of: `project`, or the only one udl has. Raises NotAllowed
        when there is none, or more than one and none is named."""
        if project is not None:
            return project
        projects = await self._visible_projects(
            await stored.ProjectRecords(self.records).projects()
        )
        if len(projects) == 1:
            return projects[0].name
        if not projects:
            raise NotAllowed(
                "There is no project to work in",
                hint="Add one first: a project is what features, tasks and queues are of.",
            )
        named = ", ".join(found.name for found in projects)
        raise NotAllowed(
            f"Which project? udl has {len(projects)} ({named})",
            hint="Name the project its task is in.",
        )

    async def _queue(self, tasks: stored.TaskRecords, *, project: str, agent: str) -> TaskQueue:
        """`agent`'s queue, as the operations answer with it."""
        found = await queues.queue_of(tasks, project=project, agent=agent)
        return TaskQueue(project=project, agent=agent, tasks=[_entry(task) for task in found])


def _not_yet(found: Readiness) -> bool:
    """Whether everything still in the way is only a matter of time — the checks running, the
    bot not done with this head, GitHub not knowing yet — so a wait is worth it (27.5)."""
    return bool(found.blockers) and len(found.pending) == len(found.blockers)


def _caller() -> Caller | None:
    """Who the operation runs for as the interface set it (an owner, or an agent with its own
    token), or None for udl's own Python."""
    from udl.core.service import principal  # (the caller's, as each interface set it)

    return principal()


def _name_of(who: Caller | None) -> str:
    """What `who` is called, as a person's handle in a chat: udl's owner, the agent's name, or
    the person behind a system caller (an automation)."""
    person = _behind(who)
    if person is None or person.is_owner:
        return "owner"
    if names.is_person(person.name):
        return names.handle(person.name) or "owner"
    return person.name


def _chat_visible(chat: stored.Chat, who: Caller | None) -> bool:
    """Whether `who` may see `chat` in a list (as `chat_list` and `chat_for` decide)."""
    return opens_chat(chat.owner, str(chat.id), who)


def opens_chat(owner: str, chat: str, who: Caller | None) -> bool:
    """Whether `who` may open the chat `chat` of `owner`: udl's owner, a hub admin, the chat's own
    token or the person it belongs to."""
    if who is None or who.is_owner or who.is_hub_admin:
        return True
    if who.is_chat and str(who.chat) == chat:
        return True
    person = _behind(who)
    if person is not None and person.kind is principals.PrincipalKind.USER:
        handle = _name_of(person)
        if handle != "owner" and owner == names.make(handle):
            return True
    return False


async def chat_for(
    records: AppRecords, chat: UUID, who: principals.Principal | None
) -> stored.Chat:
    """The chat called `chat`, if `who` may touch it: the person it belongs to (`user:<handle>`,
    with `_behind`), that chat's own token, udl's owner or a hub admin. Everybody else gets the
    same DoesNotExist as for a chat that is not there."""
    found = await stored.ChatRecords(records).by_id(chat)
    if found is None:
        raise DoesNotExist(f"There is no chat {chat}", hint="It may have been deleted.")
    if who is None or who.is_owner or who.is_hub_admin:
        return found
    if who.is_chat and who.chat == found.id:
        return found
    person = _behind(who)
    if person is not None and person.kind is principals.PrincipalKind.USER:
        handle = _name_of(person)
        if handle != "owner" and found.owner == names.make(handle):
            return found
    raise DoesNotExist(f"There is no chat {chat}", hint="It may have been deleted.", hidden=True)


def _principal() -> Principal | None:
    """`_caller()`, as orch's own `Principal`: a person, an agent, or None for udl itself."""
    who = _caller()
    if who is None:
        return None
    person = _behind(who)
    if person is not None and person.is_agent:
        return Principal(kind="agent", name=person.name)
    return Principal(kind="human", name=names.make(_name_of(who)))


def _question(found: stored.Question, rule: Addressing) -> Question:
    """`found` as the operations answer with it, to the one `rule` is of."""
    return Question(
        key=found.key,
        project=found.project,
        asked_by=found.asked_by,
        to=found.to,
        for_me=rule.question_is_theirs(found),
        returned=rule.returned(found.to),
        title=found.title,
        text=found.text,
        options=found.options,
        blocking=found.blocking,
        task=found.task,
        state=found.state,
        answer=found.answer,
        answered_by=found.answered_by,
        outcome=found.outcome,
        escalated=found.escalated,
    )


def _action(found: stored.HumanAction, rule: Addressing) -> Action:
    """`found` as the operations answer with it, to the one `rule` is of."""
    return Action(
        key=found.key,
        project=found.project,
        title=found.title,
        text=found.text,
        when=found.when,
        after=found.after,
        task=found.task,
        assignee=found.assignee,
        made_by=found.made_by,
        for_me=rule.action_is_theirs(found.project, found.assignee),
        returned=rule.returned(found.assignee),
        state=found.state,
        result=found.result,
    )


def allowance_of(settings: OrchSettings, model: str) -> int | None:
    """The free allowance `settings` gives `model` (27.15): the first `[apps.orch] allowances`
    entry whose `provider:model-glob` matches it, else None (the provider's own rule)."""
    provider = provider_of(model)
    for key, value in settings.allowances.items():
        named, _, glob = key.partition(":")
        if named == provider and fnmatch(model, f"{provider}/{glob}"):
            return value
    return None


def pick_connection(
    connections: list[AIProviderConnection], wanted: str
) -> AIProviderConnection | None:
    """The connection `wanted` names (27.14): by name first (one key per agent, as the ERNIE
    setup has), then by plugin, then the first enabled one when nothing matches."""
    enabled = [one for one in connections if one.enabled]
    for one in enabled:
        if wanted and one.name == wanted:
            return one
    for one in enabled:
        if wanted and one.plugin == wanted:
            return one
    return enabled[0] if enabled else None


MODEL_OUT_ASK_AFTER: Final = timedelta(hours=6)
"""When every model of an agent is out for longer than this, the inbox asks a person to pick
another model (44.2)."""


def _live_outages(outages: Sequence[stored.ModelOutage], now: datetime) -> list[stored.ModelOutage]:
    """The outages still live at `now`, earliest back first (44.2)."""
    return sorted(
        (one for one in outages if one.until > now), key=lambda one: (one.until, one.model)
    )


def _outage_shape(one: stored.ModelOutage) -> ModelOutageShape:
    """An outage as `AgentInfo` and `AgentLine` answer with it (44.2)."""
    return ModelOutageShape(model=one.model, until=one.until, why=one.why, since=one.since)


def _models_out_until(
    model: str, fallbacks: Sequence[str], live: Sequence[stored.ModelOutage]
) -> datetime | None:
    """When every model the agent may use is out: the earliest time one is back; None when at
    least one has no live outage (44.2)."""
    candidates = list(dict.fromkeys([model, *fallbacks]))
    if not candidates:
        return None
    by_model = {one.model: one for one in live}
    if any(one not in by_model for one in candidates):
        return None
    return min(by_model[one].until for one in candidates)


def _model_action(project: str, line: AgentLine, until: datetime, owner: Name | None) -> Action:
    """The To action asking for another model when every model of `line` is out for a long
    while (44.2). Its key is stable for the agent, so a page's refresh keeps the same row; its
    assignee is the agent's owner (32.8), so it is in that person's inbox."""
    digest = hashlib.sha256(line.name.encode()).hexdigest()[:12]
    return Action(
        key=f"model-{digest}",
        project=project,
        title=f"Choose another model for {line.name}",
        text=(
            f"Every model {line.name} can use is out until {until.isoformat()}. "
            "Set another model or a fallback on its page."
        ),
        when=ActionWhen.NOW,
        agent=line.name,
        assignee=names.make(owner or "owner"),
    )


def _entry(task: stored.Task) -> QueueEntry:
    """`task` as the queue's operations answer with it."""
    return QueueEntry(
        key=task.key,
        project=task.project,
        feature=task.feature,
        title=task.title,
        state=task.state,
        position=task.position,
        assignee=task.assignee,
        repo=task.repo,
    )


async def _first(waiting: Awaitable[object], stopped: asyncio.Future[object]) -> object | None:
    """The next event, or None when `stopped` is set first (the app is shutting down)."""
    waiter = asyncio.ensure_future(waiting)
    try:
        done, _ = await asyncio.wait({waiter, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if waiter in done:
            return waiter.result()
        waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiter
        return None
    finally:
        waiter.cancel()
