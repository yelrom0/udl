"""
------------------
- test_importer.py -
------------------

The markdown importer (26.7): a plan file's tracker and its cards, read as features and tasks
(`parse_plan`), and the import that puts them in udl (`orch_import_plan`).

The parser's tests run on copies of udl's own two plan files, in `tests/fixtures/plans/`, and on
small plans written for the case at hand: nothing in a tracker is silently dropped (every `- [`
line is in the report as placed or unplaced), and a dry run over the two copies places every one
of them.
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from udl.core.service import UDLService
from udl.errors import ConfigError, DoesNotExist, NotAllowed
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.importer import (
    PLAN_KEY,
    ParsedFeature,
    ParsedPlan,
    ParsedTask,
    merge,
    parse_plan,
    read_plan_file,
)
from udl.plugins.apps.orch.models import (
    SPEC_MAX,
    FeatureInfo,
    Features,
    ImportReport,
    Suggestions,
    TaskInfo,
    Tasks,
)
from udl.plugins.apps.orch.records import FeatureRecords

PLANS = Path(__file__).resolve().parents[4] / "fixtures" / "plans"
"""Where udl's own plan files are copied, for the parser to be tested on a file that does not
change under the test."""


_MARKS = """
# A plan

## Progress tracker

- [ ] **Phase 30: Everything, marked**

  - [ ] 30.1 open
  - [x] 30.2 done
  - [~] 30.3 merged
  - [r] 30.4 ready
  - [!] 30.5 blocked, BLOCKED: waiting on the user
  - [m] 30.6 moved
"""


def a_plan(*lines: str) -> str:
    """A plan file of the lines given, under a tracker."""
    return "# A plan\n\n## Progress tracker\n\n" + "\n".join(lines) + "\n"


def feature_of(plan: ParsedPlan, key: str) -> ParsedFeature:
    """The feature `key` of `plan`."""
    for feature in plan.features:
        if feature.key == key:
            return feature
    raise AssertionError(f"{key} is not a feature of the plan")


def task_of(plan: ParsedPlan, key: str) -> ParsedTask:
    """The task `key` of `plan`, whichever feature it is of."""
    for feature in plan.features:
        for task in feature.tasks:
            if task.key == key:
                return task
    raise AssertionError(f"{key} is not a task of the plan")


# ---------------------------------------------------------------------------------------------
# The tracker: a phase is a feature, its children are its tasks
# ---------------------------------------------------------------------------------------------


def test_a_phase_is_a_feature_and_its_children_are_its_tasks() -> None:
    plan = parse_plan((PLANS / "planning.md").read_text(), source="planning.md")

    feature = feature_of(plan, "26")
    assert feature.title == "Work tracking: projects, features, tasks, links"
    assert [task.key for task in feature.tasks][:3] == ["26.1", "26.2", "26.3"]
    assert task_of(plan, "26.6").state == "merged"


def test_a_dry_run_over_udl_s_plan_places_every_marked_line() -> None:
    plan = parse_plan((PLANS / "planning.md").read_text(), source="planning.md")

    assert plan.unplaced == []
    assert {feature.key for feature in plan.features} >= {"8", "23", "26", "30"}


def test_every_marked_line_of_the_tracker_is_placed_or_reported() -> None:
    # (Nothing in a tracker is silently dropped: a line it cannot read is in the report, with
    # its line number, and every other `- [` line is a feature or a task.)
    text = a_plan(
        "- [ ] **Phase 30: A phase**",
        "",
        "  - [ ] 30.1 a task",
        "  - [ ] not a task at all",
        "- [ ] **Phase 31: Another**",
        "  - [x] 31.1 another task",
    )

    plan = parse_plan(text, source="plan.md")

    assert [feature.key for feature in plan.features] == ["30", "31"]
    assert [task.key for task in plan.features[1].tasks] == ["31.1"]
    assert [(line.line, line.text, line.why) for line in plan.unplaced] == [
        (8, "  - [ ] not a task at all", "not a task's line: no key")
    ]


def test_a_line_before_any_phase_has_no_feature_to_be_of() -> None:
    plan = parse_plan(a_plan("  - [ ] 30.1 a task before its phase"), source="plan.md")

    assert plan.features == []
    assert [line.why for line in plan.unplaced] == ["a task before any phase"]


def test_a_phase_s_own_section_is_its_spec() -> None:
    text = (
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n  - [ ] 30.1 one\n"
        "\n## Phase 30: A phase\n\nWhat the phase is for.\n\n### Tasks\n\n30.1 does one thing.\n"
        "\n## Phase 31: Another\n\nAnother phase's own words.\n"
    )

    plan = parse_plan(text, source="plan.md")

    assert feature_of(plan, "30").spec.startswith("What the phase is for.")
    assert "30.1 does one thing." in feature_of(plan, "30").spec
    assert feature_of(plan, "31").spec.strip() == "Another phase's own words."


def test_a_multi_phase_file_s_other_sections_are_the_plan_s() -> None:
    # (Decisions, Concepts, Spec: what is not a phase's is the plan's own, under the key `plan`.)
    text = (
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n  - [ ] 30.1 one\n"
        "\n## Decisions\n\nD-1: it is decided.\n\n## Phase 30: A phase\n\nIts own words.\n"
    )

    plan = parse_plan(text, source="plan.md")

    assert feature_of(plan, PLAN_KEY).title == "The plan"
    assert "D-1: it is decided." in feature_of(plan, PLAN_KEY).spec


# ---------------------------------------------------------------------------------------------
# The marks
# ---------------------------------------------------------------------------------------------


def test_the_marks_are_the_states() -> None:
    plan = parse_plan(_MARKS, source="plan.md")

    states = {task.key: task.state for task in plan.features[0].tasks}

    assert states == {
        "30.1": "open",
        "30.2": "done",
        "30.3": "merged",
        "30.4": "ready",
        "30.5": "blocked",
        "30.6": "moved",
    }


def test_a_blocked_line_keeps_what_it_waits_on() -> None:
    plan = parse_plan(_MARKS, source="plan.md")

    assert task_of(plan, "30.5").blocked_on == "waiting on the user"


def test_a_mark_the_parser_does_not_know_is_reported() -> None:
    plan = parse_plan(
        a_plan("- [ ] **Phase 30: A phase**", "  - [?] 30.1 a strange mark"), source="plan.md"
    )

    assert [line.why for line in plan.unplaced] == ["not a mark I know: '?'"]


def test_a_tracker_s_sub_bullets_join_the_task_s_spec() -> None:
    plan = parse_plan(
        a_plan(
            "- [ ] **Phase 30: A phase**",
            "  - [ ] 30.1 a task:",
            "    - one thing",
            "    - another thing",
        ),
        source="plan.md",
    )

    # (As written, 26.7: the markers are what the page renders as a list.)
    assert task_of(plan, "30.1").spec == "- one thing\n- another thing"


def test_an_indented_line_before_a_task_s_first_item_is_not_the_task_s() -> None:
    """(A line wrapped under the task's own line — its title, say — is not one of its items, and
    it ends the block before it starts: the task's items are the list under its line, as a card's
    are, so the bullet after it is nobody's rather than a late item.)"""
    text = (
        "# UDL Phase 22: Proxmox plugin\n\n## Progress tracker\n\n"
        "- [ ] **22.0** Workspace:\n"
        "  and the rest of its title\n"
        "  - a checkout\n"
    )

    plan = parse_plan(text, source="a plan.md")

    assert task_of(plan, "22.0").spec == ""
    assert "and the rest of its title" not in task_of(plan, "22.0").spec


def test_prose_after_a_tracker_bullet_ends_the_block_and_stays_the_plan_s() -> None:
    """(An unindented line is nobody's: it ends the task's items and is the tracker's prose, as a
    numbered list at the left margin is.)"""
    text = (
        "# UDL Phase 22: Proxmox plugin\n\n## Progress tracker\n\n"
        "- [ ] **22.0** Workspace:\n"
        "  - a checkout\n"
        "Then the plan says something.\n"
    )

    plan = parse_plan(text, source="a plan.md")

    assert task_of(plan, "22.0").spec.splitlines() == ["- a checkout"]
    assert "Then the plan says something." in feature_of(plan, "22").spec


def test_a_numbered_sub_list_joins_the_task_s_spec() -> None:
    """A list nested under a task line is the task's, numbered or not (26.7's card: "sub-bullets
    under a task line join its spec")."""
    plan = parse_plan(
        a_plan(
            "- [ ] **Phase 30: A phase**",
            "  - [ ] 30.1 a task:",
            "    1. first step",
            "    2. second step",
            "    3. third step",
        ),
        source="plan.md",
    )

    assert task_of(plan, "30.1").spec == "1. first step\n2. second step\n3. third step"


def test_a_numbered_sub_list_is_not_the_feature_s() -> None:
    """The steps are the task's own words, not the plan's: what a tracker's prose keeps is the
    lines that are nobody's."""
    plan = parse_plan(
        a_plan(
            "- [ ] **Phase 30: A phase**",
            "  - [ ] 30.1 a task:",
            "    1. first step",
            "    2. second step",
        ),
        source="plan.md",
    )

    assert feature_of(plan, "30").spec == ""
    assert all("first step" not in one.spec for one in plan.features)


def test_a_numbered_list_not_under_a_task_line_goes_where_it_went() -> None:
    """A list that is not nested under a task line is still the tracker's prose (the plan
    feature's), as it was before."""
    text = (
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n"
        "  - [ ] 30.1 a task\n\n1. a step of nobody's\n2. another\n"
    )

    plan = parse_plan(text, source="plan.md")

    assert task_of(plan, "30.1").spec == ""
    assert "a step of nobody's" in feature_of(plan, "plan").spec


def test_a_stars_and_a_paren_numbered_list_join_too() -> None:
    """Any marker a markdown list has: `*`, `+`, `1.`, `1)`."""
    plan = parse_plan(
        a_plan(
            "- [ ] **Phase 30: A phase**",
            "  - [ ] 30.1 a task:",
            "    * a star",
            "    + a plus",
            "    1) a paren",
        ),
        source="plan.md",
    )

    assert task_of(plan, "30.1").spec == "* a star\n+ a plus\n1) a paren"


def test_two_paragraphs_in_the_tracker_stay_two_paragraphs() -> None:
    """The prose pass drops only the lines a task claimed, not the blank ones between its
    paragraphs: two paragraphs in the tracker's prose stay two paragraphs."""
    text = (
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n"
        "  - [ ] 30.1 a task\n\nA first paragraph.\n\nA second paragraph.\n"
    )

    plan = parse_plan(text, source="plan.md")

    assert feature_of(plan, "plan").spec == "A first paragraph.\n\nA second paragraph."


def test_a_numbered_step_after_a_blank_line_is_the_plan_s_prose() -> None:
    """A blank line ends the task's sub-list (as `_read_tracker` says): a numbered item after it
    belongs to nobody, so it stays the tracker's prose rather than being dropped."""
    text = (
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n"
        "  - [ ] 30.1 a task:\n\n    1. a step of nobody's\n"
    )

    plan = parse_plan(text, source="plan.md")

    assert task_of(plan, "30.1").spec == ""
    assert "a step of nobody's" in feature_of(plan, "plan").spec


def test_a_step_under_an_unreadable_mark_is_not_the_task_s() -> None:
    """A mark the parser does not know leaves no task, so what follows it is the tracker's
    prose — not a task's spec, and not silently dropped."""
    text = (
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n"
        "  - [?] 30.1 a strange mark\n    1. a step of nobody's\n"
    )

    plan = parse_plan(text, source="plan.md")

    assert [line.why for line in plan.unplaced] == ["not a mark I know: '?'"]
    assert "a step of nobody's" in feature_of(plan, "plan").spec


def test_a_mixed_sub_list_is_the_task_s_alone() -> None:
    """A `- ` bullet under a task does not hand the rest of the list to the plan: every item
    under the line is the task's, and each is on one place only."""
    plan = parse_plan(
        a_plan(
            "- [ ] **Phase 30: A phase**",
            "  - [ ] 30.1 a task:",
            "    - a bullet",
            "    1. a step",
            "    * a star",
        ),
        source="plan.md",
    )

    assert task_of(plan, "30.1").spec == "- a bullet\n1. a step\n* a star"
    assert plan.features == [] or all(one.spec == "" for one in plan.features)


def test_a_card_s_numbered_and_starred_items_are_its_own() -> None:
    """A card's list is its spec too: `*`, `+` and `1.` are items, not continuation text."""
    text = (
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n"
        "  - [ ] 30.1 a task\n\n**30.1 A task** · needs 30.2\n"
        "  - a bullet\n  * a star\n  1. a step\n"
    )

    plan = parse_plan(text, source="plan.md")

    assert task_of(plan, "30.1").spec == "- a bullet\n* a star\n1. a step"


def test_the_proxmox_file_s_live_check_has_its_steps() -> None:
    """22.11's three steps are numbered, not bulleted: they are its own, not the plan's — and
    they are kept as written, so the page renders them as the numbered list they are (26.7)."""
    plan = parse_plan((PLANS / "03-proxmox.md").read_text(), source="03-proxmox.md")

    assert task_of(plan, "22.11").spec.splitlines() == [
        "1. The user creates the pool and the API token in Proxmox.",
        "2. Claude connects an account and runs the read-only operations against the real host.",
        "3. The user runs `snapshot` and `rollback` on a throwaway VM.",
    ]


def test_a_tracker_line_s_sub_bullets_keep_their_nesting() -> None:
    """(26.7: a sub-bullet under a task line is the task's, and a sub-bullet under that one is
    nested — the page's markdown renders the markers, not the bare text.)"""
    text = (
        "# UDL Phase 22: Proxmox plugin\n\n## Progress tracker\n\n"
        "- [ ] **22.0** Workspace:\n"
        "  - a checkout\n"
        "    - of the repo\n"
        "  - and a branch\n"
    )

    plan = parse_plan(text, source="a plan.md")

    assert task_of(plan, "22.0").spec.splitlines() == [
        "- a checkout",
        "  - of the repo",
        "- and a branch",
    ]


def test_a_wrapped_line_under_a_tracker_bullet_stays_with_it() -> None:
    """(A line wrapped under a list item is that item's, as it is under a card.)"""
    text = (
        "# UDL Phase 22: Proxmox plugin\n\n## Progress tracker\n\n"
        "- [ ] **22.0** Workspace:\n"
        "  - a checkout of the repo, and a branch\n"
        "    on top of main\n"
    )

    plan = parse_plan(text, source="a plan.md")

    assert task_of(plan, "22.0").spec.splitlines() == [
        "- a checkout of the repo, and a branch",
        "  on top of main",
    ]


# ---------------------------------------------------------------------------------------------
# A single-phase file: the heading is the feature
# ---------------------------------------------------------------------------------------------


def test_a_single_phase_file_s_heading_is_the_feature() -> None:
    plan = parse_plan((PLANS / "03-proxmox.md").read_text(), source="03-proxmox.md")

    assert [feature.key for feature in plan.features] == ["22"]
    assert feature_of(plan, "22").title == "Proxmox plugin"
    assert [task.key for task in feature_of(plan, "22").tasks][:3] == ["22.0", "22.1", "22.2"]
    assert plan.unplaced == []


def test_a_single_phase_file_s_other_sections_are_the_feature_s() -> None:
    text = (
        "# UDL Phase 22: Proxmox plugin (`proxmox`)\n\n## Progress tracker\n\n"
        "- [ ] **22.0** Workspace:\n  - a checkout\n\n## Decisions\n\nP-D1: a decision.\n"
    )

    plan = parse_plan(text, source="03-proxmox.md")

    assert "P-D1: a decision." in feature_of(plan, "22").spec


# ---------------------------------------------------------------------------------------------
# A card: a task's spec and its needs
# ---------------------------------------------------------------------------------------------


def test_a_card_is_a_task_s_spec_and_its_needs() -> None:
    text = (
        "# The orchestrator\n\n## Phase 26: Work tracking\n\n"
        "**26.7 Markdown import** · needs 26.6\n"
        "- Build: the importer reads a plan file.\n"
        "  - And its cards.\n"
        "\n**26.8 Task sizes** · needs 26.3, 26.6, 26.7\n"
        "- Build: a size.\n"
    )

    plan = parse_plan(text, source="02-agent-orchastrator.md")

    assert task_of(plan, "26.7").needs == ["26.6"]
    assert task_of(plan, "26.7").spec.startswith("- Build: the importer reads a plan file.")
    assert "And its cards." in task_of(plan, "26.7").spec
    assert task_of(plan, "26.8").needs == ["26.3", "26.6", "26.7"]
    assert "a size" in task_of(plan, "26.8").spec


def test_a_card_s_spec_keeps_its_markdown() -> None:
    """(26.7's fix: the user saw the imported specs' formatting "messed up" in the web UI — a
    card's nested list came in as bare lines, and the page's markdown joined them into one
    paragraph. A card's spec is its body as written: the list markers, the nesting, the numbered
    steps and the wrapped lines kept, only dedented.)"""
    text = (
        "# A plan\n\n"
        "## Phase 8: Groundwork\n\n"
        "**8.1 Projects** · needs 8.0\n"
        "- Build: `ProjectRecords`:\n"
        "  - `create(name)` and `list()`.\n"
        "  - A project's own counters, which are one row per prefix.\n"
        "1. First step.\n"
        "2. Second step.\n"
        "- A step that is long and\n"
        "  wraps onto the next line.\n"
        "\n"
        "The phase's own words.\n"
    )

    plan = parse_plan(text, source="a.md")

    said = task_of(plan, "8.1").spec
    assert said == (
        "- Build: `ProjectRecords`:\n"
        "  - `create(name)` and `list()`.\n"
        "  - A project's own counters, which are one row per prefix.\n"
        "1. First step.\n"
        "2. Second step.\n"
        "- A step that is long and\n"
        "  wraps onto the next line."
    ), "the card's body as written, and nothing after it"
    assert said.splitlines()[1].startswith("  - "), "a nested item keeps its nesting"
    assert "The phase's own words." not in said


def test_a_card_s_indented_body_is_dedented_by_what_it_shares() -> None:
    """(Dedented only by the indentation all its lines share: a body indented two spaces comes
    out at the margin, and its own nesting is kept.)"""
    plan = parse_plan(
        "# A plan\n\n## Phase 8: Groundwork\n\n"
        "**8.1 Projects**\n"
        "  - Build: one.\n"
        "    - nested.\n"
        "  - Build: two.\n",
        source="a.md",
    )

    assert task_of(plan, "8.1").spec == "- Build: one.\n  - nested.\n- Build: two."


def test_a_blank_line_inside_a_card_s_body_stays_a_paragraph_break() -> None:
    """(It is the card's body: a blank line in it is the paragraph it wrote, and the blanks
    after it are not.)"""
    plan = parse_plan(
        "# A plan\n\n## Phase 8: Groundwork\n\n"
        "**8.1 Projects**\n"
        "- One paragraph.\n"
        "\n"
        "- Another paragraph.\n"
        "\n"
        "Prose of the phase's.\n",
        source="a.md",
    )

    assert task_of(plan, "8.1").spec == "- One paragraph.\n\n- Another paragraph."
    assert "Prose of the phase's." in feature_of(plan, "8").spec


def test_an_indented_line_before_a_card_s_first_item_is_not_the_card_s() -> None:
    """(A blank line right after the card's line is not an item: an indented line after it — an
    aside, a code block — is the phase's, as it was before the card kept its body.)"""
    plan = parse_plan(
        "# A plan\n\n## Phase 8: Groundwork\n\n"
        "**8.1 Projects**\n"
        "\n"
        "    An aside, four spaces in.\n"
        "\n"
        "Prose of the phase's.\n",
        source="a.md",
    )

    assert task_of(plan, "8.1").spec == ""
    said = feature_of(plan, "8").spec
    assert "An aside, four spaces in." in said
    assert "Prose of the phase's." in said


def test_a_card_is_of_the_phase_it_is_under() -> None:
    text = (
        "## Phase 26: Work tracking\n\n**26.7 Markdown import** · needs 26.6\n- Build: one.\n"
        "\n## Phase 27: Agents\n\n**27.4 Suggest** · needs 26.3\n- Build: another.\n"
    )

    plan = parse_plan(text, source="02-agent-orchastrator.md")

    assert [feature.key for feature in plan.features] == ["26", "27"]
    assert [task.key for task in plan.features[0].tasks] == ["26.7"]


def test_a_range_of_needs_is_each_of_them() -> None:
    text = (
        "## Phase 17: Hosts\n\n**17.8 One** · needs 17.5\u201317.7\n- Build: one.\n"
        "\n**17.9 Two** · needs 8.5\n- Build: two.\n"
    )

    plan = parse_plan(text, source="02-agent-orchastrator.md")

    assert task_of(plan, "17.8").needs == ["17.5", "17.6", "17.7"]
    assert task_of(plan, "17.9").needs == ["8.5"]


# ---------------------------------------------------------------------------------------------
# Merging the files: the tracker's titles and marks, the cards' specs and needs
# ---------------------------------------------------------------------------------------------


def test_a_card_fills_in_what_the_tracker_only_names() -> None:
    tracker = parse_plan(
        a_plan("- [ ] **Phase 26: Work tracking**", "  - [~] 26.7 Markdown import"),
        source="planning.md",
    )
    cards = parse_plan(
        "## Phase 26: Work tracking\n\n**26.7 Markdown import** · needs 26.6\n- Build: one.\n",
        source="02-agent-orchastrator.md",
    )

    plan = merge(tracker, cards)

    task = task_of(plan, "26.7")
    assert task.state == "merged"
    assert task.needs == ["26.6"]
    assert task.spec.startswith("- Build: one.")
    assert len(plan.features) == 1


# ---------------------------------------------------------------------------------------------
# The import: `orch_import_plan`
# ---------------------------------------------------------------------------------------------


def a_file(tmp_path: Path, text: str, name: str = "plan.md") -> Path:
    """A plan file at `tmp_path`."""
    path = tmp_path / name
    path.write_text(text)
    return path


async def test_an_import_creates_the_features_and_their_tasks(
    service: UDLService, tmp_path: Path
) -> None:
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A new phase**\n"
        "  - [ ] 30.1 A new task\n  - [x] 30.2 A done one\n\n## Phase 30: A new phase\n"
        "\nWhat it is for.\n",
    )

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    assert report.created == ["30", "30.1", "30.2"]
    assert (report.updated, report.unchanged, report.kept, report.unplaced) == ([], [], [], [])
    feature = await service.call("orch_get_feature", {"key": "30"})
    assert isinstance(feature, FeatureInfo)
    assert feature.feature.title == "A new phase"
    assert "What it is for." in feature.feature.spec
    task = await service.call("orch_get_task", {"key": "30.2"})
    assert isinstance(task, TaskInfo)
    assert task.task.state == "done"


async def test_a_second_import_changes_nothing(service: UDLService, tmp_path: Path) -> None:
    path = a_file(
        tmp_path,
        a_plan("- [ ] **Phase 30: A new phase**", "  - [ ] 30.1 A new task"),
    )
    await service.call("orch_import_plan", {"files": [str(path)]})

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    assert (report.created, report.updated) == ([], [])
    assert report.unchanged == ["30", "30.1"]


async def test_an_edit_updates_what_changed(service: UDLService, tmp_path: Path) -> None:
    path = a_file(tmp_path, a_plan("- [ ] **Phase 30: A phase**", "  - [ ] 30.1 A task"))
    await service.call("orch_import_plan", {"files": [str(path)]})

    path = a_file(tmp_path, a_plan("- [ ] **Phase 30: A phase**", "  - [ ] 30.1 A better task"))
    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    assert (report.created, report.unchanged) == ([], ["30"])
    assert report.updated == ["30.1"]
    task = await service.call("orch_get_task", {"key": "30.1"})
    assert isinstance(task, TaskInfo)
    assert task.task.title == "A better task"


async def test_a_task_that_moved_on_in_udl_keeps_its_state(
    service: UDLService, tmp_path: Path
) -> None:
    # (The plan says open; udl has the task ready. The import says so and does not undo it.)
    path = a_file(tmp_path, a_plan("- [ ] **Phase 26: Work tracking**", "  - [ ] 26.1 Projects"))
    await service.call("orch_move_task", {"key": "26.1", "to": "queued"})

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    assert report.kept == ["26.1: udl has it queued, the plan says open"]
    task = await service.call("orch_get_task", {"key": "26.1"})
    assert isinstance(task, TaskInfo)
    assert task.task.state == "queued"


async def test_a_dry_run_writes_nothing(service: UDLService, tmp_path: Path) -> None:
    path = a_file(tmp_path, a_plan("- [ ] **Phase 31: Not yet**", "  - [ ] 31.1 A task"))

    report = await service.call("orch_import_plan", {"files": [str(path)], "dry_run": True})

    assert isinstance(report, ImportReport)
    assert report.created == ["31", "31.1"]
    with pytest.raises(DoesNotExist):
        await service.call("orch_get_feature", {"key": "31"})


async def test_an_import_reports_the_lines_it_could_not_place(
    service: UDLService, tmp_path: Path
) -> None:
    path = a_file(
        tmp_path,
        a_plan("- [ ] **Phase 30: A phase**", "  - [ ] this line is not a task"),
    )

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    assert report.created == ["30"]
    assert [(line.source, line.line, line.why) for line in report.unplaced] == [
        (str(path), 6, "not a task's line: no key")
    ]


async def test_a_file_that_is_not_there_is_refused(service: UDLService, tmp_path: Path) -> None:
    with pytest.raises(DoesNotExist, match=r"nowhere\.md"):
        await service.call("orch_import_plan", {"files": [str(tmp_path / "nowhere.md")]})


async def test_what_an_import_leaves_suggests_the_plan_s_own_order(
    service: UDLService,
) -> None:
    # (27.4's Done when, over the imported plan: the suggestions put 22.1 before 22.2 — the
    # import leaves tasks a suggestion can rank, not a pile of keys.)
    await service.call(
        "orch_import_plan",
        {"files": [str(PLANS / "planning.md"), str(PLANS / "03-proxmox.md")]},
    )

    answer = await service.call("orch_suggest", {"limit": 100})

    assert isinstance(answer, Suggestions)
    keys = [one.task for one in answer.suggestions if one.feature == "22"]
    assert keys.index("22.1") < keys.index("22.2")


async def test_a_spec_over_the_limit_is_refused_by_a_dry_run_and_by_the_import(
    service: UDLService, tmp_path: Path
) -> None:
    """A spec longer than a spec may be is an ordinary udl error that names the feature and its
    length, in a dry run as much as in a real import — and nothing at all is written."""
    long = "x" * 100_001
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A good phase**\n"
        "  - [ ] 30.1 A good task\n- [ ] **Phase 31: A bad phase**\n"
        "\n## Phase 30: A good phase\n\nWhat it is for.\n\n"
        "## Phase 31: A bad phase\n\n" + long + "\n",
    )

    for dry_run in (True, False):
        with pytest.raises(NotAllowed) as refused:
            await service.call("orch_import_plan", {"files": [str(path)], "dry_run": dry_run})

        assert "feature 31" in str(refused.value)
        assert str(SPEC_MAX) in str(refused.value)
        assert "characters" in str(refused.value)

    # (Nothing the import would have made: the good phase and its task are not there either —
    # the write is all or nothing, and the old code would have written them before it failed.)
    listed = await service.call("orch_list_features", {})
    assert isinstance(listed, Features)
    assert [one.key for one in listed.features] == ["26"]
    tasks = await service.call("orch_list_tasks", {})
    assert isinstance(tasks, Tasks)
    assert [one.key for one in tasks.tasks] == ["26.1", "26.2"]


async def test_a_task_s_spec_over_the_limit_is_refused_with_its_own_name(
    service: UDLService, tmp_path: Path
) -> None:
    long = "y" * 100_001
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n"
        "  - [ ] 30.1 A task\n  - " + long + "\n\n## Phase 30: A phase\n\nWhat it is for.\n",
    )

    for dry_run in (True, False):
        with pytest.raises(NotAllowed, match=r"task 30\.1"):
            await service.call("orch_import_plan", {"files": [str(path)], "dry_run": dry_run})

    listed = await service.call("orch_list_features", {})
    assert isinstance(listed, Features)
    assert [one.key for one in listed.features] == ["26"]


async def test_a_filename_that_is_not_a_key_still_imports(
    service: UDLService, tmp_path: Path
) -> None:
    """A file's name becomes its plan feature's key: punctuation is folded to `-`, it is cut to
    what a key may be, and a name with nothing usable keeps the bare `plan` — never a raw
    ValidationError (the traceback this PR is meant to remove)."""
    spaced = a_file(
        tmp_path,
        "# One\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n\n"
        "## Decisions\n\nIts own words.\n",
        name="my plan (old).md",
    )
    long = a_file(
        tmp_path,
        "# Two\n\n## Progress tracker\n\n- [ ] **Phase 31: Another**\n\n"
        "## Decisions\n\nIts words.\n",
        name=f"{'y' * 60}.md",
    )
    dots = a_file(
        tmp_path,
        "# Three\n\n## Progress tracker\n\n- [ ] **Phase 32: A third**\n\n"
        "## Decisions\n\nIts words.\n",
        name="notes (final).md",
    )

    first = await service.call("orch_import_plan", {"files": [str(spaced)]})
    second = await service.call("orch_import_plan", {"files": [str(long)]})
    third = await service.call("orch_import_plan", {"files": [str(dots)]})

    assert isinstance(first, ImportReport)
    assert isinstance(second, ImportReport)
    assert isinstance(third, ImportReport)
    assert "plan-my-plan-old" in first.created
    assert f"plan-{'y' * 35}" in second.created
    assert "plan-notes-final" in third.created


async def test_a_file_with_no_name_to_make_a_key_of_is_not_called_stale(
    service: UDLService, tmp_path: Path
) -> None:
    """A file named `___.md` has no key of its own, so its sections land on the bare `plan`:
    importing it again is writing to that feature, not finding an older import's left behind."""
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n\n"
        "## Decisions\n\nIts words.\n",
        name="___.md",
    )

    first = await service.call("orch_import_plan", {"files": [str(path)]})
    second = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(first, ImportReport)
    assert isinstance(second, ImportReport)
    assert first.kept == []
    assert second.kept == []


async def test_an_old_plan_feature_is_not_left_orphaned(
    service: UDLService, tmp_path: Path
) -> None:
    """A project that imported before this change has a `plan` feature: a re-import says so in
    its report rather than leaving it silently stale beside the new `plan-<stem>` ones."""
    await FeatureRecords(AppRecords(service.db)).create_feature(
        "udl", "The plan", key="plan", spec="Old words."
    )
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n  - [ ] 30.1 A task\n"
        "\n## Decisions\n\nNew words.\n",
        name="planning.md",
    )

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    assert "plan-planning" in report.created
    assert report.kept == ["plan: an older import's plan feature, left as it is"]
    left = await service.call("orch_get_feature", {"key": "plan"})
    assert isinstance(left, FeatureInfo)
    assert left.feature.spec == "Old words."


async def test_two_multi_phase_files_keep_their_own_plan_features(
    service: UDLService, tmp_path: Path
) -> None:
    """Two files, each with sections that are no phase's own: they land on a feature each, so
    neither's words are lost on the other's (and a re-import matches by key)."""
    first = a_file(
        tmp_path,
        "# One\n\n## Progress tracker\n\n- [ ] **Phase 30: A phase**\n  - [ ] 30.1 A task\n"
        "\n## Decisions\n\nThe first plan's own words.\n",
        name="planning.md",
    )
    second = a_file(
        tmp_path,
        "# Two\n\n## Progress tracker\n\n- [ ] **Phase 31: Another**\n  - [ ] 31.1 A task\n"
        "\n## Concepts\n\nThe second plan's own words.\n",
        name="02-orchestrator.md",
    )

    report = await service.call("orch_import_plan", {"files": [str(first), str(second)]})

    assert isinstance(report, ImportReport)
    assert "plan-planning" in report.created
    assert "plan-02-orchestrator" in report.created
    one = await service.call("orch_get_feature", {"key": "plan-planning"})
    two = await service.call("orch_get_feature", {"key": "plan-02-orchestrator"})
    assert isinstance(one, FeatureInfo)
    assert isinstance(two, FeatureInfo)
    assert "The first plan's own words." in one.feature.spec
    assert "The second plan's own words." in two.feature.spec
    assert "The second plan's own words." not in one.feature.spec

    again = await service.call("orch_import_plan", {"files": [str(first), str(second)]})
    assert isinstance(again, ImportReport)
    assert again.updated == []
    assert "plan-planning" in again.unchanged
    assert "plan-02-orchestrator" in again.unchanged


async def test_udl_s_three_plan_files_import_with_nothing_unplaced(
    service: UDLService, tmp_path: Path
) -> None:
    """26.7's own bug: udl's three plan files, imported for real, succeed — each file's own
    sections on its own plan feature, so none of them is over a spec's limit."""
    files = [
        str(PLANS / "planning.md"),
        str(PLANS / "02-agent-orchastrator.md"),
        str(PLANS / "03-proxmox.md"),
    ]

    report = await service.call("orch_import_plan", {"files": files})

    assert isinstance(report, ImportReport)
    assert report.unplaced == []
    assert "22" in report.created
    listed = await service.call("orch_list_features", {})
    assert isinstance(listed, Features)
    assert any(one.key == "plan-planning" for one in listed.features)


async def test_a_features_status_follows_the_tasks_an_import_writes(
    service: UDLService, tmp_path: Path
) -> None:
    """A feature whose imported tasks are all `[x]` and whose own mark is `[x]` comes out
    `done`, and one with a task past `open` comes out `active` — the import writes through
    TaskRecords, which follows. (An open phase whose tasks are all done is `active`, not `done`:
    the phase's own mark decides that, 30.3's import's second bug.)"""
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [x] **Phase 30: Finished**\n  - [x] 30.1 One\n"
        "  - [x] 30.2 Two\n- [ ] **Phase 31: Started**\n  - [ ] 31.1 One\n  - [~] 31.2 Two\n",
    )

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    done = await service.call("orch_get_feature", {"key": "30"})
    started = await service.call("orch_get_feature", {"key": "31"})
    assert isinstance(done, FeatureInfo)
    assert isinstance(started, FeatureInfo)
    assert done.feature.status == "done"
    assert started.feature.status == "active"


async def test_the_two_plan_files_of_udl_import_with_nothing_unplaced(
    service: UDLService,
) -> None:
    # (26.7's Done when: a dry run over udl's two plan files places every marked line.)
    report = await service.call(
        "orch_import_plan",
        {
            "files": [str(PLANS / "planning.md"), str(PLANS / "03-proxmox.md")],
            "dry_run": True,
        },
    )

    assert isinstance(report, ImportReport)
    assert report.unplaced == []
    assert "22" in report.created


# ---------------------------------------------------------------------------------------------
# The lines the review found misread
# ---------------------------------------------------------------------------------------------


def test_a_card_whose_key_ends_in_a_letter_is_read() -> None:
    # (27.3a is a task of its own: its card is not 27.3's, and 27.3's bullets stop at it.)
    plan = parse_plan(
        "# A plan\n\n"
        "**27.3 Queues** · needs 27.2\n"
        "- Its own bullet.\n\n"
        "**27.3a One write** · needs 27.3\n"
        "- Its own too.\n",
        source="a.md",
    )

    assert task_of(plan, "27.3").needs == ["27.2"]
    assert task_of(plan, "27.3").spec == "- Its own bullet."
    assert task_of(plan, "27.3a").needs == ["27.3"]
    assert task_of(plan, "27.3a").spec == "- Its own too."


def test_bold_prose_is_not_a_card() -> None:
    # (A card's key is `N.M`, as a task's line is: `**2026 roadmap**` is prose, not a task.)
    plan = parse_plan(
        "# A plan\n\n"
        "**27.3 Queues** · needs 27.2\n"
        "- Its own bullet.\n"
        "- Another.\n\n"
        "**2026 roadmap**\n",
        source="a.md",
    )

    assert "2026" not in {feature.key for feature in plan.features}
    assert [task.key for task in feature_of(plan, "27").tasks] == ["27.3"]
    assert plan.unplaced == []


def test_a_phase_with_an_unknown_mark_files_its_children_nowhere() -> None:
    # (A mark the parser does not know leaves no phase: its children are not the last one's.)
    plan = parse_plan(
        a_plan(
            "- [ ] **Phase 26: Work tracking**",
            "  - [ ] 26.1 open",
            "- [?] **Phase 27: Agents**",
            "  - [ ] 27.1 tokens",
        ),
        source="a.md",
    )

    assert [task.key for task in feature_of(plan, "26").tasks] == ["26.1"]
    assert "27.1" not in {task.key for feature in plan.features for task in feature.tasks}
    assert [(line.line, line.why) for line in plan.unplaced] == [
        (7, "not a mark I know: '?'"),
        (8, "a task before any phase"),
    ]


def test_a_blocked_bold_line_keeps_its_reason() -> None:
    plan = parse_plan(
        "# UDL Phase 22: Proxmox plugin\n\n"
        "## Progress tracker\n\n"
        "- [!] **22.0** Workspace: BLOCKED: Q-3, the account\n",
        source="a.md",
    )

    found = task_of(plan, "22.0")
    assert found.state == "blocked"
    assert found.blocked_on == "Q-3, the account"


def test_a_plan_file_is_markdown(tmp_path: Path) -> None:
    # (A record keeps a file's sections, so only a plan's own kind of file is read.)
    given = tmp_path / "notes.txt"
    given.write_text("# A plan\n\n## Progress tracker\n\n- [ ] **Phase 26: Work**\n")

    with pytest.raises(ConfigError, match="markdown"):
        read_plan_file(str(given))


def test_a_phase_s_spec_leaves_its_cards_out() -> None:
    """(26.7: a phase's feature spec is its own prose — the cards are its tasks, not its spec,
    and prose after a card's bullets is the phase's, not the card's.)"""
    plan = parse_plan(
        "# A plan\n\n"
        "## Phase 26: Work tracking\n\n"
        "The phase's own words.\n\n"
        "**26.1 Projects** · needs 26.0\n"
        "- a step\n"
        "  - a sub-step\n\n"
        "**Phase 26 is done when:** the work is tracked.\n\n"
        "**26.2 Links**\n",
        source="a.md",
    )

    found = feature_of(plan, "26")
    said = " ".join(found.spec.split())
    assert said == "The phase's own words. **Phase 26 is done when:** the work is tracked."
    assert sorted(task.key for task in found.tasks) == ["26.1", "26.2"]
    assert task_of(plan, "26.1").spec == "- a step\n  - a sub-step"
    assert task_of(plan, "26.2").spec == ""


def test_the_plan_files_have_no_spec_over_the_limit() -> None:
    """(26.7: udl's own three plan files parse with no spec over `SPEC_MAX` and no phase's spec
    holding a Built note — a phase's spec no longer holds its cards a second time.)"""
    for name, stem in (
        ("planning.md", "planning"),
        ("02-agent-orchastrator.md", "02-agent-orchastrator"),
        ("03-proxmox.md", "03-proxmox"),
    ):
        plan = parse_plan((PLANS / name).read_text(), source=name, stem=stem)
        for feature in plan.features:
            assert len(feature.spec) <= SPEC_MAX, feature.key
            assert "**Built (" not in feature.spec, feature.key
            for task in feature.tasks:
                assert len(task.spec) <= SPEC_MAX, task.key


def test_an_indented_continuation_is_the_card_s_and_not_the_phase_s() -> None:
    """(26.7: a bullet continued on an indented line is the card's, so the phase's spec leaves
    it out — every line the card takes, not only the bullet's first.)"""
    plan = parse_plan(
        "# A plan\n\n"
        "## Phase 26: Work tracking\n\n"
        "**26.1 Projects**\n"
        "- a step\n"
        "  continued here\n\n"
        "Prose.\n",
        source="a.md",
    )

    assert task_of(plan, "26.1").spec == "- a step\n  continued here"
    assert " ".join(feature_of(plan, "26").spec.split()) == "Prose."


def test_a_phase_s_cards_are_in_no_spec_and_nothing_is_dropped() -> None:
    """(Every line is in a spec or in the report as unplaced: the cards are not lost, and no
    card's words are in the feature's spec.)"""
    plan = parse_plan(
        "# A plan\n\n"
        "## Phase 26: Work tracking\n\n"
        "Prose.\n\n"
        "**26.1 Projects**\n"
        "- a step\n\n"
        "**26.2 Links**\n",
        source="a.md",
    )

    said = "\n".join(task.spec for feature in plan.features for task in feature.tasks)
    assert "a step" in said
    feature = feature_of(plan, "26")
    assert " ".join(feature.spec.split()) == "Prose."
    assert plan.unplaced == []


# ---------------------------------------------------------------------------------------------
# The two things 30.3's real import read wrongly (26.7's fix)
# ---------------------------------------------------------------------------------------------


def test_a_card_whose_spec_is_a_numbered_list_keeps_it() -> None:
    """(30.3's real import: 30.4's card is followed by `1. … 2. … 3. …`, not by `- …`, and its
    spec came in empty. A card's spec is the prose under it, whatever the list style: a numbered
    list is the card's, as a bulleted one is.)"""
    plan = parse_plan(
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: Live**\n"
        "  - [ ] 30.4 Live check\n\n"
        "## Phase 30: Live\n\n"
        "**30.4 (Claude + user) Live check** · needs 30.3\n"
        "1. The user makes the account.\n"
        "2. Claude connects the hosts.\n"
        "3. The user drags a task.\n",
        source="a.md",
    )

    assert task_of(plan, "30.4").spec.splitlines() == [
        "1. The user makes the account.",
        "2. Claude connects the hosts.",
        "3. The user drags a task.",
    ]
    assert "The user makes the account." not in feature_of(plan, "30").spec


def test_a_card_s_numbered_steps_with_a_paren_are_its_own_too() -> None:
    """(`1)` is a list item as `1.` is: the marker does not decide whose words they are.)"""
    plan = parse_plan(
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: Live**\n"
        "  - [ ] 30.4 Live check\n\n"
        "**30.4 (Claude + user) Live check**\n"
        "1) The user makes the account.\n"
        "2) Claude connects the hosts.\n",
        source="a.md",
    )

    assert task_of(plan, "30.4").spec.splitlines() == [
        "1) The user makes the account.",
        "2) Claude connects the hosts.",
    ]


async def test_an_open_phase_whose_tasks_are_all_done_is_active(
    service: UDLService, tmp_path: Path
) -> None:
    """(30.3's real import: Phase 29's own mark is `[ ]` — its Done when waits on 30.4 — and it
    came in `done` because all its tasks were. The phase line's mark decides, as a task line's
    does: open with every task done is `active`, never `done`.)"""
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [ ] **Phase 30: Waiting on the user**\n"
        "  - [x] 30.1 One\n  - [x] 30.2 Two\n",
    )

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    feature = await service.call("orch_get_feature", {"key": "30"})
    assert isinstance(feature, FeatureInfo)
    assert feature.feature.status == "active", "its own mark is open, whatever its tasks say"


async def test_a_phase_marked_done_is_done(service: UDLService, tmp_path: Path) -> None:
    """(And `[x]` is `done`, as the tasks being all done would say.)"""
    path = a_file(
        tmp_path,
        "# A plan\n\n## Progress tracker\n\n- [x] **Phase 30: Finished**\n"
        "  - [x] 30.1 One\n  - [x] 30.2 Two\n",
    )

    report = await service.call("orch_import_plan", {"files": [str(path)]})

    assert isinstance(report, ImportReport)
    feature = await service.call("orch_get_feature", {"key": "30"})
    assert isinstance(feature, FeatureInfo)
    assert feature.feature.status == "done"


async def test_a_re_import_keeps_the_card_s_numbered_steps(service: UDLService) -> None:
    """(30.4's card in udl's own plan file is followed by `1. … 2. … 3. … 4. …`: the import
    writes those four steps as its spec, and a re-import finds them the same and leaves the card
    `unchanged` — which is what a re-import into the user's udl does now that Claude has fixed
    them by hand.)"""
    files = [str(PLANS / "planning.md"), str(PLANS / "02-agent-orchastrator.md")]
    await service.call("orch_import_plan", {"files": files})

    again = await service.call("orch_import_plan", {"files": files})

    assert isinstance(again, ImportReport)
    assert "30.4" in again.unchanged, "the card's spec was read the same way twice"
    assert "30.4" not in again.updated
    task = await service.call("orch_get_task", {"key": "30.4"})
    assert isinstance(task, TaskInfo)
    assert task.task.spec.splitlines() == [
        "1. The user makes the 1Password service account (read access to one vault) and runs "
        "`udl secrets onepassword login`.",
        "2. Claude connects OpenRouter (by reference), GitHub, and the hosts `local` and "
        "`thevault`; creates `deepseek-a` (`opencode`, local) and one `claude-code` agent as "
        "`reviewer`.",
        "3. The user drags a small real udl task to `deepseek-a`. It must reach Ready to merge "
        "by itself; Claude reviews and merges it.",
        "4. The same with an agent on thevault, on a small Liively task in a `liively` project "
        "entered by hand (its open human-comms.md items entered as questions and actions).",
    ], "the card's four numbered steps are its spec"


async def test_a_re_import_opens_a_phase_the_buggy_import_left_done(
    service: UDLService,
) -> None:
    """(A udl that took 30.3's import has Phase 29 `done` while its mark is `[ ]`: the import
    compares the mark with the status it has, and writes the phase `active` again — a dry run
    says it would, and the real one does.)"""
    files = [str(PLANS / "planning.md"), str(PLANS / "02-agent-orchastrator.md")]
    await service.call("orch_import_plan", {"files": files})
    await service.call("orch_set_feature", {"key": "29", "status": "done"})

    dry = await service.call("orch_import_plan", {"files": files, "dry_run": True})

    assert isinstance(dry, ImportReport)
    assert "29" in dry.updated, "the dry run says the phase would be opened again"
    still = await service.call("orch_get_feature", {"key": "29"})
    assert isinstance(still, FeatureInfo)
    assert still.feature.status == "done", "a dry run writes nothing"

    await service.call("orch_import_plan", {"files": files})

    opened = await service.call("orch_get_feature", {"key": "29"})
    assert isinstance(opened, FeatureInfo)
    assert opened.feature.status == "active", "its own mark is open"


def test_two_files_disagreeing_on_a_phase_s_mark_leave_it_open() -> None:
    """(The first file's mark used to win, so the result depended on the order of `files`. An
    open mark wins: a phase one file still has open is not a phase that is done.)"""
    tracker = a_plan("- [x] **Phase 30: A phase**", "  - [x] 30.1 A task")

    plan = merge(
        parse_plan(tracker, source="a.md"),
        parse_plan(tracker.replace("- [x] **Phase 30", "- [ ] **Phase 30"), source="b.md"),
    )

    assert feature_of(plan, "30").state == "open"
