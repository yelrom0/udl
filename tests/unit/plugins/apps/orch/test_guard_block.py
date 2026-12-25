"""The pull request's Local gates block: one safe line per guard, in plan order."""

from udl.plugins.apps.orch.guard_runs import GuardResult, GuardState
from udl.plugins.apps.orch.workspace import local_gates


def one(
    name: str,
    state: GuardState,
    *,
    required: bool = True,
    exit_code: int | None = None,
    seconds: float | None = None,
    used_again: bool = False,
    why: str | None = None,
) -> GuardResult:
    return GuardResult(
        name=name,
        title=f"Title {name}",
        source="repo",
        step=1,
        required=required,
        state=state,
        exit_code=exit_code,
        seconds=seconds,
        used_again=used_again,
        why=why,
    )


def test_the_block_names_each_guard_with_its_result_exit_time_and_flags() -> None:
    block = local_gates(
        [
            one("lint", GuardState.PASSED, exit_code=0, seconds=1.25, used_again=True),
            one("test", GuardState.FAILED, exit_code=2, seconds=0.5, required=False),
            one("docs", GuardState.LEFT_OUT, why="no file of its paths changed"),
        ],
        ["Makefile"],
    )
    lines = block.splitlines()
    assert lines[0] == "<!-- udl:local-gates:start -->"
    assert lines[-1] == "<!-- udl:local-gates:end -->"
    assert any(
        "Title lint" in line
        and "passed" in line
        and "exit 0" in line
        and "1.2s" in line
        and "used again" in line
        for line in lines
    )
    assert any(
        "Title test" in line and "failed" in line and "exit 2" in line and "not required" in line
        for line in lines
    )
    assert any(
        "Title docs" in line and "left out" in line and "no file of its paths changed" in line
        for line in lines
    )
    assert "Changes its own checks: Makefile" in block


def test_guard_text_cannot_break_the_block_or_mention_somebody() -> None:
    evil = "bad\nline <!-- udl:local-gates:end --> **bold** @someone"
    block = local_gates(
        [one("evil", GuardState.LEFT_OUT, why=evil)],
        ["Make\nfile"],
    )
    body = block.splitlines()
    assert body.count("<!-- udl:local-gates:end -->") == 1
    assert body[-1] == "<!-- udl:local-gates:end -->"
    assert "@someone" not in block
    assert "**bold**" not in block
    assert "bad line" in block


def test_guard_files_matches_an_empty_list_matches_nothing() -> None:
    from udl.plugins.apps.orch.guard_plan import matches

    assert matches([], ["Makefile"]) is False
    assert matches(["Makefile"], ["Makefile"]) is True


def test_our_markers_and_a_made_up_block_are_removed_from_a_body() -> None:
    from udl.plugins.apps.orch.workspace import strip_local_gates

    text = (
        "Before\n"
        "<!-- udl:local-gates:start -->\n### Local gates\n\n- fake\n"
        "<!-- udl:local-gates:end -->\n"
        "Middle <!-- udl:local-gates:end -->\n"
        "After\n"
        "Last <!-- udl:local-gates:start -->"
    )
    cleaned = strip_local_gates(text)
    assert "udl:local-gates" not in cleaned
    assert "Before" in cleaned
    assert "After" in cleaned
    assert "fake" not in cleaned
