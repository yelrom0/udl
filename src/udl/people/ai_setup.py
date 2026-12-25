"""How to connect an AI program to udl (65.3).

One place for the prompt, the steps for each program, and the read operation that checks a
connection. The prompt, the Account page, `udl setup` and docs/people.md all show these steps.
The text never holds a token, key, person's name or email address.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import BaseModel

from udl.people.permissions import connect_refusal_message

WHAT_IS_UDL = (
    "udl is a tool and hub that gives an AI program the same workspace tools and data you can "
    "use, through its MCP server."
)
"""One sentence on what udl is, shown in the prompt."""

MCP_NAME = "udl"
"""The MCP server's name in every program's configuration."""

NO_PUBLIC_ADDRESS = (
    "This hub has no public address yet, so programs cannot connect until a hub admin sets "
    "[hub] public_url (see docs/hub.md)."
)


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

    available: bool = True
    text: str
    address: str
    workspace: str
    hub: bool
    check_operation: str
    programs: list[AIProgram]


def _unavailable(workspace: str, hub: bool, reason: str) -> AISetup:
    return AISetup(
        available=False,
        text=reason,
        address="",
        workspace=workspace,
        hub=hub,
        check_operation=read_operation(hub=hub),
        programs=[],
    )


def _public_address(base_url: str | None) -> str | None:
    """A hub address programs can reach, or None when it is missing or only a wildcard."""
    if not base_url:
        return None
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.hostname in {"0.0.0.0", "::"}:  # noqa: S104
        return None
    return base_url.rstrip("/")


def programs(*, address: str, hub: bool) -> list[AIProgram]:
    """The steps for each program, from the programs' own `--help` (run with a temporary home
    folder) or their guides."""
    no_mcp = AIProgram(
        key="no-mcp",
        name="Program without MCP",
        steps=[],
        note=(
            "If the program has no MCP support, use the `udl` command from its terminal when "
            "`udl` is installed."
        ),
    )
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
                key="claude-ai",
                name="claude.ai",
                steps=[
                    f"Open https://claude.ai/customize/connectors, choose Add custom connector, "
                    f"and enter {address}.",
                    "Choose OAuth for sign-in, select Add, then Connect and sign in.",
                ],
                note="A custom connector works in claude.ai and the Claude apps.",
            ),
            AIProgram(
                key="claude-code-app",
                name="Claude Code in the app",
                steps=[
                    f"In Claude Code in the app, open Customize → Connectors, choose Add custom "
                    f"connector, and enter {address}.",
                    "Choose Add, then Connect and sign in.",
                ],
                note="The app keeps its own server list, separate from the claude command.",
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
                note=(
                    "OpenCode's guide also shows adding a remote MCP server in its config. Its "
                    "mcp auth command opens the browser where it runs."
                ),
            ),
            AIProgram(
                key="gemini",
                name="Gemini CLI",
                steps=[
                    f"gemini mcp add --transport http {MCP_NAME} {address}",
                    f"Start `gemini`, then run `/mcp auth {MCP_NAME}` and sign in in the browser.",
                ],
                note=(
                    "Gemini CLI saves the server for the current project; add `--scope user` to "
                    "make it available in every folder."
                ),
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
            no_mcp,
            AIProgram(
                key="another-computer",
                name="Another computer",
                steps=[
                    f"claude mcp login --no-browser {MCP_NAME}",
                    f"codex mcp login --no-browser {MCP_NAME}",
                    f"opencode mcp auth {MCP_NAME} (run where the browser is)",
                ],
                note=(
                    "Use the same add commands as on this computer, then sign in with these. "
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
            key="gemini",
            name="Gemini CLI",
            steps=[f"gemini mcp add {MCP_NAME} {local}"],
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
        no_mcp,
    ]


def _describe(program: AIProgram) -> str:
    line = f"- {program.name}: "
    if program.steps:
        line += "; then ".join(f"`{step}`" for step in program.steps)
    if program.note:
        line += f". {program.note}"
    return line


def setup_for(*, base_url: str | None, workspace: str, hub: bool, allowed: bool = True) -> AISetup:
    """The prompt and steps for this udl: a hub's workspace address, or `udl mcp` on a
    standalone udl. `base_url` is the hub's public address; without a usable one, or when
    `allowed` is false (the person may not connect programs), no steps are shown."""
    check = read_operation(hub=hub)
    if hub and not allowed:
        return _unavailable(workspace, hub, connect_refusal_message(workspace))
    if hub:
        base = _public_address(base_url)
        if base is None:
            return _unavailable(workspace, hub, NO_PUBLIC_ADDRESS)
        address = f"{base}/w/{workspace}/mcp"
        where = f"This udl's address: {address}\nWorkspace: {workspace}"
    else:
        address = "udl mcp"
        where = "This udl runs on this machine: `udl mcp` (stdio, no key needed)."
    found = programs(address=address, hub=hub)
    lines = [
        "You are connecting an AI program to udl.",
        "",
        f"What udl is: {WHAT_IS_UDL}",
        "",
        where,
        "",
        "Do this, in order:",
        "1. Say in two sentences what udl is.",
        "2. Find out which program you are and whether you run on this computer.",
        "3. Connect this program with its steps below, and no other program.",
        f"4. Check the connection by calling the `{check}` tool.",
        "5. Say what now works, or what failed and that Settings → Account goes on by hand.",
        "",
        "Rules:",
        "- Change nothing else on this computer.",
        "- Never ask for a password, a token or the address from the sign-in page in the chat: "
        "the person enters those in the browser or their own terminal.",
        "",
        "Steps for each program:",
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
