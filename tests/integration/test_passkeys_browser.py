"""
--------------------------
- test_passkeys_browser.py -
--------------------------

A real browser signs in with a passkey (32.3): Chromium's virtual authenticator makes the
credential over CDP, the browser performs the WebAuthn ceremonies, and the hub's session
cookie is set by the sign-in verify response.
"""

# System Imports
import asyncio
import socket
from collections.abc import AsyncIterator
from typing import Any

# Package Imports
import pytest
import uvicorn
from playwright.async_api import BrowserContext, Page, async_playwright
from pydantic import SecretStr

# Local Imports
from support.browser import needs_chromium
from udl.config import APISettings, Settings, WebSettings
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import SESSION_COOKIE
from udl.people.records import User, UserStatus

KEY = "s3cret"

_JS_HELPERS = """
const b64url = (buffer) => {
  const bytes = new Uint8Array(buffer);
  let text = "";
  for (const byte of bytes) text += String.fromCharCode(byte);
  return btoa(text).replace(/\\+/g, "-").replace(/\\//g, "_").replace(/=+$/, "");
};
const fromB64url = (text) => {
  const padding = "=".repeat((4 - (text.length % 4)) % 4);
  const padded = text.replace(/-/g, "+").replace(/_/g, "/") + padding;
  const raw = atob(padded);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
  return bytes.buffer;
};
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def settings_for(port: int) -> Settings:
    return Settings(
        api=APISettings(host="127.0.0.1", port=port, api_key=SecretStr(KEY)),
        web=WebSettings(enabled=True),
        hub=HubSettings.model_validate(
            {
                "enabled": True,
                "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
                "public_url": f"http://localhost:{port}",
            }
        ),
    )


async def add_virtual_authenticator(page: Page) -> None:
    cdp = await page.context.new_cdp_session(page)
    method = "send"
    send: Any = getattr(cdp, method)
    await send("WebAuthn.enable")
    await send(
        "WebAuthn.addVirtualAuthenticator",
        {
            "options": {
                "protocol": "ctap2",
                "transport": "internal",
                "hasResidentKey": True,
                "hasUserVerification": True,
                "isUserVerified": True,
                "automaticPresenceSimulation": True,
            }
        },
    )


@pytest.fixture
async def origin() -> AsyncIterator[str]:
    needs_chromium()
    port = free_port()
    settings = settings_for(port)
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:  # noqa: ASYNC110 - (a server has no event for it)
                await asyncio.sleep(0.01)
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        await hub.upsert_record(User(handle="alice", status=UserStatus.ACTIVE, hub_admin=True))
        yield f"http://localhost:{port}"
    finally:
        server.should_exit = True
        await task


async def test_a_browser_registers_and_signs_in_with_a_passkey(origin: str) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        context: BrowserContext = await browser.new_context()
        page = await context.new_page()
        try:
            await page.goto(f"{origin}/healthz")
            await add_virtual_authenticator(page)

            registered = await page.evaluate(
                f"""
                async (key) => {{
                    {_JS_HELPERS}
                    const options = await fetch("/auth/passkeys/register/options", {{
                        method: "POST",
                        headers: {{"Content-Type": "application/json", "X-API-Key": key}},
                        body: JSON.stringify({{user: "alice"}}),
                    }}).then((answer) => answer.json());
                    const publicKey = {{
                        ...options,
                        challenge: fromB64url(options.challenge),
                        user: {{...options.user, id: fromB64url(options.user.id)}},
                        excludeCredentials: (options.excludeCredentials || []).map(
                            (item) => ({{...item, id: fromB64url(item.id)}})
                        ),
                    }};
                    const credential = await navigator.credentials.create({{publicKey}});
                    const responseJSON = {{
                        clientDataJSON: b64url(credential.response.clientDataJSON),
                        attestationObject: b64url(credential.response.attestationObject),
                        transports: credential.response.getTransports
                            ? credential.response.getTransports()
                            : ["internal"],
                    }};
                    const response = await fetch("/auth/passkeys/register/verify", {{
                        method: "POST",
                        headers: {{"Content-Type": "application/json", "X-API-Key": key}},
                        body: JSON.stringify({{
                            user: "alice",
                            name: "Chromium",
                            credential: {{
                                id: credential.id,
                                rawId: b64url(credential.rawId),
                                type: credential.type,
                                response: responseJSON,
                            }},
                        }}),
                    }});
                    return {{status: response.status, text: await response.text()}};
                }}
                """,
                KEY,
            )
            assert registered["status"] == 200, registered["text"]
            await context.clear_cookies()

            signed_in = await page.evaluate(
                f"""
                async () => {{
                    {_JS_HELPERS}
                    const options = await fetch("/auth/passkeys/sign-in/options", {{
                        method: "POST",
                        headers: {{"Content-Type": "application/json"}},
                        body: JSON.stringify({{user: "alice"}}),
                    }}).then((answer) => answer.json());
                    const publicKey = {{
                        ...options,
                        challenge: fromB64url(options.challenge),
                        allowCredentials: (options.allowCredentials || []).map(
                            (item) => ({{...item, id: fromB64url(item.id)}})
                        ),
                    }};
                    const assertion = await navigator.credentials.get({{publicKey}});
                    const response = await fetch("/auth/passkeys/sign-in/verify", {{
                        method: "POST",
                        headers: {{"Content-Type": "application/json"}},
                        body: JSON.stringify({{
                            credential: {{
                                id: assertion.id,
                                rawId: b64url(assertion.rawId),
                                type: assertion.type,
                                response: {{
                                    clientDataJSON: b64url(assertion.response.clientDataJSON),
                                    authenticatorData: b64url(assertion.response.authenticatorData),
                                    signature: b64url(assertion.response.signature),
                                }},
                            }},
                        }}),
                    }});
                    return {{status: response.status, text: await response.text()}};
                }}
                """
            )
            assert signed_in["status"] == 200, signed_in["text"]
            cookies = {
                cookie["name"]: cookie["value"]
                for cookie in await context.cookies()
                if "name" in cookie and "value" in cookie
            }
            sites = await page.evaluate("() => fetch('/sites').then((answer) => answer.status)")
        finally:
            await browser.close()

    assert SESSION_COOKIE in cookies
    assert sites == 200
