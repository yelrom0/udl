"""How to connect an AI program to udl (65.3).

One place for the prompt, the steps for each program, and the read operation that checks a
connection. The prompt, the Account page, `udl setup` and docs/people.md all show these steps.
The text never holds a token, key, person's name or email address.
"""

from __future__ import annotations

from pydantic import BaseModel

WHAT_IS_UDL = (
    "udl is a tool and hub that gives an AI program the same workspace tools and data you can "
    "use, through its MCP server."
)
"""One sentence on what udl is, shown in the prompt."""

MCP_NAME = "udl"
"""The MCP server's name in every program's configuration."""


def read_operation(*, hub: bool) -> str:
    """The read operation that confirms the connection: `get_me` on a hub, `get_status` on a
    standalone udl. 65.4 changes this one function to change the prompt and the page."""
    return "get_me" if hub else "get_status"


class AIProgram(BaseModel):
    """One program's setup steps and anything that goes with them."""

    key: str
    name: str
    steps: list[str]
    note: str | None = None


class AISetup(BaseModel):
    """What `udl setup --json` returns and the Account page shows."""

    text: str
    address: str
    workspace: str
    hub: bool
    check_operation: str
    programs: list[AIProgram]


def programs(*, address: str, hub: bool) -> list[AIProgram]:
    """The steps for each program, from the programs' own `--help` (run with a temporary home
    folder) or their guides."""
    if hub:
        return [
            AIProgram(
                key="claude-code",
                name="Claude Code",
                steps=[
                    f"claude mcp add --transport http {MCP_NAME} {address}",
                    f"claude mcp login {MCP_NAME}",
                ],
                note="Sign in when Claude Code asks, or run the second command.",
            ),
            AIProgram(
                key="codex",
                name="Codex",
                steps=[
                    f"codex mcp add {MCP_NAME} --url {address}",
                    f"codex mcp login {MCP_NAME}",
                ],
                note="Sign in through the browser when Codex asks.",
            ),
            AIProgram(
                key="opencode",
                name="OpenCode",
                steps=[
                    f"opencode mcp add {MCP_NAME} --url {address}",
                    f"opencode mcp auth {MCP_NAME}",
                ],
                note="OpenCode's guide also shows adding a remote MCP server in its config.",
            ),
            AIProgram(
                key="other",
                name="Other MCP programs",
                steps=[
                    f'{{"mcpServers": {{"{MCP_NAME}": {{"type": "http", "url": "{address}"}}}}}}'
                ],
                note=(
                    "Add this MCP server (streamable HTTP) where the program's own guide says; "
                    "its configuration is the program's own."
                ),
            ),
            AIProgram(
                key="another-computer",
                name="Another computer",
                steps=[
                    f"claude mcp add --transport http {MCP_NAME} {address}",
                    f"claude mcp login --no-browser {MCP_NAME}",
                    f"codex mcp add {MCP_NAME} --url {address}",
                    f"codex mcp login --no-browser {MCP_NAME}",
                    f"opencode mcp add {MCP_NAME} --url {address}",
                    f"opencode mcp auth {MCP_NAME}",
                ],
                note=(
                    "Paste the address udl shows after Allow into the terminal; for other "
                    "programs use the plain configuration above."
                ),
            ),
        ]
    local = "udl mcp"
    return [
        AIProgram(
            key="claude-code",
            name="Claude Code",
            steps=[f"claude mcp add {MCP_NAME} -- {local}"],
        ),
        AIProgram(
            key="codex",
            name="Codex",
            steps=[f"codex mcp add {MCP_NAME} -- {local}"],
        ),
        AIProgram(
            key="opencode",
            name="OpenCode",
            steps=[f"opencode mcp add {MCP_NAME} -- {local}"],
        ),
        AIProgram(
            key="other",
            name="Other MCP programs",
            steps=[f'{{"mcpServers": {{"{MCP_NAME}": {{"command": "udl", "args": ["mcp"]}}}}}}'],
            note=(
                "Add this MCP server (stdio) where the program's own guide says; its "
                "configuration is the program's own."
            ),
        ),
    ]


def _describe(program: AIProgram) -> str:
    line = f"- {program.name}: "
    if program.steps:
        line += "; then ".join(f"`{step}`" for step in program.steps)
    if program.note:
        line += f". {program.note}"
    return line


def setup_for(*, base_url: str | None, workspace: str, hub: bool) -> AISetup:
    """The prompt and steps for this udl: a hub's workspace address, or `udl mcp` on a
    standalone udl. `base_url` is the hub's public address (or the local API address); it is
    ignored without a hub."""
    if hub:
        base = (base_url or "").rstrip("/")
        address = f"{base}/w/{workspace}/mcp"
        where = f"This udl's address: {address}\nWorkspace: {workspace}"
    else:
        address = "udl mcp"
        where = "This udl runs on this machine: `udl mcp` (stdio, no key needed)."
    check = read_operation(hub=hub)
    found = programs(address=address, hub=hub)
    lines = [
        "You are connecting an AI program to udl.",
        "",
        WHAT_IS_UDL,
        "",
        where,
        "",
        f"To check that the connection works, call the `{check}` tool.",
        "",
        "What to do for each program:",
        *(_describe(program) for program in found),
    ]
    if not hub:
        lines.extend(
            [
                "",
                "A standalone udl is reachable only on this machine; for another computer, "
                "connect the program through a hub.",
            ]
        )
    else:
        lines.extend(
            [
                "",
                "After you allow the connection in the browser, the program appears under "
                "Connected programs on your Account page.",
            ]
        )
    return AISetup(
        text="\n".join(lines),
        address=address,
        workspace=workspace,
        hub=hub,
        check_operation=check,
        programs=found,
    )
