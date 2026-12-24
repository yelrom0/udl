"""
------------------
- test_sessions.py -
------------------

Web sessions (udl.interfaces.web.sessions): signing in with the API key gives the browser a
cookie that the API accepts in place of the header, while another site still cannot drive udl —
a write with the cookie needs the CSRF header, and a write from another origin is refused
whoever it is. The MCP server takes the key alone.
"""

# System Imports
import socket
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict
from uuid import UUID

# Package Imports
import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.sse import EventSourceResponse
from pydantic import SecretStr
from starlette.requests import Request
from starlette.routing import BaseRoute

# Local Imports
from support.api import client_for
from support.clock import FakeClock
from support.interfaces import A, Harness
from udl.config import APISettings, WebSettings
from udl.errors import NotAllowed
from udl.interfaces.api.app import create_app
from udl.interfaces.web.sessions import (
    CSRF_HEADER,
    SESSION_COOKIE,
    SessionStore,
    authenticate,
)
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import Agent as AgentRecord
from udl.plugins.apps.orch.records import AgentRecords
from udl.plugins.apps.orch.tokens import issue_token

KEY = "s3cret"


def secured(
    tmp_path: Path,
    *,
    session_hours: int = 12,
    pairing_minutes: int = 5,
    clock: FakeClock | None = None,
    public_url: str | None = None,
) -> Harness:
    """A udl that needs its API key (and serves the UI, where sessions live)."""
    return Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        web=WebSettings(
            enabled=True,
            session_hours=session_hours,
            pairing_minutes=pairing_minutes,
            public_url=public_url,
        ),
    )


async def sign_in(client: httpx.AsyncClient, key: str = KEY) -> httpx.Response:
    return await client.post("/session", json={"api_key": key})


def own_origin(client: httpx.AsyncClient) -> str:
    """This server's own origin, as a browser names it (where the client reaches it)."""
    return str(client.base_url).rstrip("/")


def keep(client: httpx.AsyncClient, token: str) -> None:
    """The browser keeps the session's cookie. (httpx's per-request `cookies=` is deprecated.)"""
    client.cookies.set(SESSION_COOKIE, token)


def session_cookie(answer: httpx.Response) -> str:
    """The session's token, from the answer's Set-Cookie."""
    for header in answer.headers.get_list("set-cookie"):
        if header.startswith(f"{SESSION_COOKIE}="):
            return header.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError(f"no {SESSION_COOKIE} cookie in {answer.headers.get_list('set-cookie')}")


async def test_signing_in_with_the_key_sets_a_session_cookie(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await sign_in(client)

    assert answer.status_code == 204
    assert session_cookie(answer)
    # (A script cannot read it, and another site's request does not send it.)
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "path=/" in cookie
    # (Over plain HTTP it cannot be `Secure`, or the browser would drop it.)
    assert "secure" not in cookie


async def test_the_cookie_signs_in_the_api(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        sites = await client.get("/sites")
        client.cookies.clear()
        keyed = await client.get("/sites", headers={"X-API-Key": KEY})

    assert sites.status_code == 200
    assert keyed.status_code == 200


async def test_a_wrong_key_is_a_401_and_no_cookie(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await sign_in(client, "wrong")

    assert answer.status_code == 401
    assert "set-cookie" not in answer.headers


async def test_a_new_token_on_each_sign_in(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        first = session_cookie(await sign_in(client))
        second = session_cookie(await sign_in(client))

    assert first != second
    assert len(first) >= 43  # (32 bytes, base64url: a 256-bit token)


async def test_ten_tries_a_minute_and_the_eleventh_is_a_429(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answers = [await sign_in(client, "wrong") for _ in range(10)]
        eleventh = await sign_in(client)

    assert [answer.status_code for answer in answers] == [401] * 10
    assert eleventh.status_code == 429


async def test_signing_out_ends_the_session(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        signed_out = await client.delete("/session")
        sites = await client.get("/sites")

    assert signed_out.status_code == 204
    # (The browser is told to drop it too.)
    assert "set-cookie" in signed_out.headers
    assert sites.status_code == 401


async def test_signing_out_from_another_origin_is_refused(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        refused = await client.delete("/session", headers={"Origin": "https://evil.example"})
        sites = await client.get("/sites")

    assert refused.status_code == 403
    assert sites.status_code == 200


async def test_a_write_with_a_session_needs_the_csrf_header(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        refused = await client.post("/probe", json={"url": A})
        allowed = await client.post(
            "/probe", json={"url": A}, headers={CSRF_HEADER: "1", "Origin": own_origin(client)}
        )

    # (Forbidden, not Unauthorized: the session is good, the write is not one udl's page made.)
    assert refused.status_code == 403
    assert allowed.status_code != 403
    assert allowed.status_code != 401


async def test_a_read_with_a_session_needs_no_csrf_header(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        sites = await client.get("/sites")

    assert sites.status_code == 200


async def test_a_write_with_a_session_and_no_origin_is_refused(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        # (A browser sends Origin on every write: one that does not is not udl's own page.)
        answer = await client.post("/probe", json={"url": A}, headers={CSRF_HEADER: "1"})

    assert answer.status_code == 403


async def test_a_write_with_the_key_needs_no_origin(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await client.post("/probe", json={"url": A}, headers={"X-API-Key": KEY})

    assert answer.status_code != 403
    assert answer.status_code != 401


async def test_a_sign_in_from_another_origin_is_refused(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await client.post(
            "/session", json={"api_key": KEY}, headers={"Origin": "https://evil.example"}
        )
        ours = await client.post(
            "/session", json={"api_key": KEY}, headers={"Origin": own_origin(client)}
        )
        script = await client.post("/session", json={"api_key": KEY})  # (no Origin: a script)

    assert answer.status_code == 403
    assert "set-cookie" not in answer.headers
    assert ours.status_code == 204
    assert script.status_code == 204


async def test_a_write_from_another_origin_is_refused_with_a_session(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        answer = await client.post(
            "/probe",
            json={"url": A},
            headers={CSRF_HEADER: "1", "Origin": "https://evil.example"},
        )

    assert answer.status_code == 403


async def test_a_write_from_another_origin_is_refused_with_the_key(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await client.post(
            "/probe",
            json={"url": A},
            headers={"X-API-Key": KEY, "Origin": "https://evil.example"},
        )

    assert answer.status_code == 403


async def test_a_write_from_this_origin_is_allowed(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await client.post(
            "/probe",
            json={"url": A},
            headers={"X-API-Key": KEY, "Origin": "http://127.0.0.1:8765"},
        )

    assert answer.status_code != 403
    assert answer.status_code != 401


async def test_a_read_from_another_origin_is_allowed(tmp_path: Path) -> None:
    # (Another site cannot read the answer: the browser's CORS rule refuses it, and udl sends
    # no Access-Control-Allow-Origin. A read is not what CSRF drives.)
    async with client_for(secured(tmp_path)) as client:
        answer = await client.get(
            "/sites", headers={"X-API-Key": KEY, "Origin": "https://evil.example"}
        )

    assert answer.status_code == 200


async def test_without_a_key_signing_in_sets_no_cookie_and_the_api_is_open(
    tmp_path: Path,
) -> None:
    async with client_for(Harness(tmp_path, web=WebSettings(enabled=True))) as client:
        answer = await client.post("/session", json={"api_key": "anything"})
        sites = await client.get("/sites")

    assert answer.status_code == 204
    assert "set-cookie" not in answer.headers
    assert sites.status_code == 200


async def test_a_body_that_is_not_a_sign_in_is_a_400(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await client.post("/session", json={"key": KEY})

    assert answer.status_code == 400


async def test_a_pairing_code_too_long_for_a_real_one_is_refused(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await client.post("/session", json={"pairing": "x" * 44})
        real_length = await client.post("/session", json={"pairing": "x" * 43})

    assert answer.status_code == 400
    assert real_length.status_code == 401


async def test_the_mcp_server_takes_the_key_and_not_the_cookie(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        by_cookie = await client.post("/mcp", json={}, headers={"Accept": "application/json"})
        client.cookies.clear()
        by_key = await client.post(
            "/mcp", json={}, headers={"X-API-Key": KEY, "Accept": "application/json"}
        )

    assert by_cookie.status_code == 401
    assert by_key.status_code != 401


async def test_the_mcp_server_refuses_a_write_from_another_origin(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        answer = await client.post(
            "/mcp",
            json={},
            headers={
                "X-API-Key": KEY,
                "Origin": "https://evil.example",
                "Accept": "application/json",
            },
        )
        ours = await client.post(
            "/mcp",
            json={},
            headers={
                "X-API-Key": KEY,
                "Origin": str(client.base_url).rstrip("/"),  # (this server's own origin)
                "Accept": "application/json",
            },
        )

    assert answer.status_code == 403
    assert ours.status_code != 403


async def test_a_delete_with_a_session_needs_the_csrf_header(tmp_path: Path) -> None:
    async with client_for(secured(tmp_path)) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        refused = await client.delete("/sites/alpha.example")
        allowed = await client.delete(
            "/sites/alpha.example", headers={CSRF_HEADER: "1", "Origin": own_origin(client)}
        )

    assert refused.status_code == 403
    assert allowed.status_code != 403
    assert allowed.status_code != 401


# ---------------------------------------------------------------------------------------------
# Pairing a browser (29.17)
# ---------------------------------------------------------------------------------------------


class PairingAnswer(TypedDict):
    """What `POST /web/pairing` answers: the links, and when the code expires."""

    links: list[str]
    expires_at: str | None


async def new_pairing(client: httpx.AsyncClient) -> PairingAnswer:
    """A pairing code from the API (as `udl web pair` or the CLI asks for it)."""
    answer = await client.post("/web/pairing", headers={"X-API-Key": KEY}, json={})
    assert answer.status_code == 200, answer.text
    body: PairingAnswer = answer.json()
    return body


def code_of(link: str) -> str:
    """The code in a pairing link's fragment (never sent to the server)."""
    return link.split("#", 1)[1]


async def test_a_pairing_code_signs_a_browser_in_with_a_session_cookie(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with client_for(harness) as client:
        answer = await new_pairing(client)
        link = answer["links"][0]
        ua = "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0"
        paired = await client.post(
            "/session", json={"pairing": code_of(link)}, headers={"User-Agent": ua}
        )
        assert paired.status_code == 204, paired.text
        token = session_cookie(paired)
        keep(client, token)
        sites = await client.get("/sites")
        browsers = await client.get("/web/browsers", headers={"X-API-Key": KEY})

    assert sites.status_code == 200
    assert browsers.status_code == 200
    [browser] = browsers.json()["browsers"]
    assert browser["label"] == "Firefox on Linux"
    assert "hash" not in browser
    assert token not in browsers.text


async def test_a_pairing_code_works_once_and_the_same_answer_for_spent_unknown_or_expired(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, clock=clock)
    async with client_for(harness) as client:
        answer = await new_pairing(client)
        link = answer["links"][0]
        code = code_of(link)
        first = await client.post("/session", json={"pairing": code})
        spent = await client.post("/session", json={"pairing": code})
        unknown = await client.post("/session", json={"pairing": "not-a-code"})
        await clock.advance(timedelta(minutes=6))
        expired = await client.post("/session", json={"pairing": code})

    assert first.status_code == 204
    assert spent.status_code == 401
    assert unknown.status_code == 401
    assert expired.status_code == 401
    assert spent.json()["message"] == unknown.json()["message"]
    assert spent.json()["message"] == expired.json()["message"]
    assert "set-cookie" not in spent.headers
    assert "set-cookie" not in unknown.headers
    assert "set-cookie" not in expired.headers


async def test_a_pairing_from_another_origin_is_refused(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with client_for(harness) as client:
        answer = await new_pairing(client)
        link = answer["links"][0]
        evil = await client.post(
            "/session",
            json={"pairing": code_of(link)},
            headers={"Origin": "https://evil.example"},
        )
        ours = await client.post(
            "/session",
            json={"pairing": code_of(link)},
            headers={"Origin": own_origin(client)},
        )

    assert evil.status_code == 403
    assert "set-cookie" not in evil.headers
    assert ours.status_code == 204


async def test_the_eleventh_pairing_try_in_a_minute_is_a_429(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with client_for(harness) as client:
        answer = await new_pairing(client)
        link = answer["links"][0]
        wrong = [await client.post("/session", json={"pairing": "wrong"}) for _ in range(10)]
        eleventh = await client.post("/session", json={"pairing": code_of(link)})

    assert [one.status_code for one in wrong] == [401] * 10
    assert eleventh.status_code == 429


async def test_pairing_and_api_key_together_or_neither_is_a_400(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with client_for(harness) as client:
        answer = await new_pairing(client)
        link = answer["links"][0]
        neither = await client.post("/session", json={})
        both = await client.post("/session", json={"api_key": KEY, "pairing": code_of(link)})

    assert neither.status_code == 400
    assert both.status_code == 400


async def test_an_agent_token_is_refused_pairing(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with harness.service() as service:
        await AgentRecords(AppRecords(service.db)).save_agent(
            AgentRecord.model_validate({"name": "fake-a", "title": "Fake A", "runner": "fake"})
        )
        token = await issue_token(service, "fake-a")
    async with client_for(harness) as client:
        answer = await client.post("/web/pairing", headers={"X-API-Key": token}, json={})

    assert answer.status_code == 403


async def test_a_chat_principal_is_refused_pair_browser(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with harness.service() as service:
        current_principal.set(
            Principal(kind=PrincipalKind.CHAT, name="user:owner", chat=UUID(int=1))
        )
        with pytest.raises(NotAllowed):
            await service.call("pair_browser", {})


async def test_a_loopback_request_with_no_cookie_is_still_a_401(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with client_for(harness) as client:
        answer = await client.get("/sites")
        localhost = await client.get(
            "/sites", headers={"Host": f"localhost:{client.base_url.port}"}
        )

    assert answer.status_code == 401
    assert localhost.status_code == 401


async def test_a_session_outlives_the_app(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with client_for(harness) as client:
        token = session_cookie(await sign_in(client))
    async with client_for(harness) as client:
        keep(client, token)
        sites = await client.get("/sites")

    assert sites.status_code == 200


async def test_a_slid_session_sends_the_cookie_again_with_its_new_max_age(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = secured(tmp_path, session_hours=720, clock=clock)
    async with client_for(harness) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        await clock.advance(timedelta(hours=1, minutes=1))
        slid = await client.get("/sites")
        await clock.advance(timedelta(minutes=30))
        quiet = await client.get("/sites")

    assert slid.status_code == 200
    assert "set-cookie" in slid.headers
    assert session_cookie(slid) == token
    assert "max-age=2592000" in slid.headers["set-cookie"].lower()
    assert quiet.status_code == 200
    assert "set-cookie" not in quiet.headers


def all_routes(routes: list[BaseRoute]) -> list[BaseRoute]:
    """Every route, descending into FastAPI's included routers."""
    found: list[BaseRoute] = []
    for route in routes:
        original = getattr(route, "original_router", None)
        if original is not None:
            found.extend(all_routes(original.routes))
        else:
            found.append(route)
    return found


async def test_every_stream_route_does_not_slide_a_session(tmp_path: Path) -> None:
    """(A stream's route answers with its own Response, so a cookie set there would be lost;
    the page's next ordinary call slides the session instead. Every stream route is checked,
    discovered by its response class, so a new one cannot be forgotten.)"""
    clock = FakeClock()
    harness = secured(tmp_path, session_hours=720, clock=clock)
    app = create_app(harness.settings, make_service=harness.service)
    streams = [
        route
        for route in all_routes(app.router.routes)
        if isinstance(route, APIRoute) and route.response_class is EventSourceResponse
    ]
    assert {
        "/events/stream",
        "/orch/sessions/{session}/stream",
        "/orch/chats/{chat}/stream",
        "/downloads/{id}/events",
    } <= {route.path for route in streams}
    async with harness.db:
        store = SessionStore(harness.settings, harness.db, clock=clock)
        for route in streams:
            token = await store.sign_in(route.path)
            await clock.advance(timedelta(hours=1, minutes=1))
            before = next(record for record in await store.browsers() if record.label == route.path)
            scope = {
                "type": "http",
                "method": "GET",
                "path": route.path,
                "route": route,
                "headers": [(b"cookie", f"{SESSION_COOKIE}={token}".encode())],
                "app": SimpleNamespace(state=SimpleNamespace(sessions=store)),
            }
            request = Request(scope)

            await authenticate(harness.settings, request)

            assert getattr(request.state, "slid_session", None) is None
            after = next(record for record in await store.browsers() if record.label == route.path)
            assert after.last_seen_at == before.last_seen_at
            assert after.expires_at == before.expires_at
            slid = await store.check(token)
            assert slid.live
            assert slid.slid


async def test_list_browsers_and_forget_one(tmp_path: Path) -> None:
    harness = secured(tmp_path)
    async with client_for(harness) as client:
        token = session_cookie(await sign_in(client))
        keep(client, token)
        listed = await client.get("/web/browsers", headers={"X-API-Key": KEY})
        assert listed.status_code == 200
        [browser] = listed.json()["browsers"]
        assert "hash" not in browser
        assert "id" in browser
        assert "label" in browser
        forgotten = await client.delete(
            f"/web/browsers/{browser['id']}", headers={"X-API-Key": KEY}
        )
        again = await client.get("/sites")
        missing = await client.delete(
            "/web/browsers/00000000-0000-4000-8000-000000000009", headers={"X-API-Key": KEY}
        )

    assert forgotten.json() == {"deleted": True}
    assert again.status_code == 401
    assert missing.json() == {"deleted": False}


async def test_pairing_links_use_the_public_url_or_loopback_and_the_hostname(
    tmp_path: Path,
) -> None:
    harness = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY), host="0.0.0.0", port=9999),  # noqa: S104
        web=WebSettings(enabled=True),
    )
    async with client_for(harness) as client:
        answer = await new_pairing(client)
    links = answer["links"]
    assert len(links) == 2
    assert links[0].startswith("http://127.0.0.1:9999/ui/pair#")
    assert links[1].startswith(f"http://{socket.gethostname()}:9999/ui/pair#")
    assert code_of(links[0]) == code_of(links[1])
    assert answer["expires_at"] is not None

    public = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY)),
        web=WebSettings(enabled=True, public_url="https://udl.example"),
    )
    async with client_for(public) as client:
        named = await new_pairing(client)
    assert all(link.startswith("https://udl.example/ui/pair#") for link in named["links"])


async def test_pairing_links_use_one_listening_address_when_that_is_what_api_host_names(
    tmp_path: Path,
) -> None:
    harness = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY), host="192.0.2.10", port=9999),
        web=WebSettings(enabled=True),
    )
    async with client_for(harness) as client:
        answer = await new_pairing(client)

    links = answer["links"]
    assert len(links) == 1
    assert links[0].startswith("http://192.0.2.10:9999/ui/pair#")


async def test_pairing_without_an_api_key_gives_the_plain_link(tmp_path: Path) -> None:
    harness = Harness(tmp_path, web=WebSettings(enabled=True))
    async with client_for(harness) as client:
        answer = await client.post("/web/pairing", json={})

    assert answer.status_code == 200
    body = answer.json()
    assert body["links"] == [f"http://127.0.0.1:{harness.settings.api.port}/ui/"]
    assert body["expires_at"] is None


async def test_no_code_or_token_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    harness = secured(tmp_path)
    caplog.set_level("DEBUG")
    async with client_for(harness) as client:
        answer = await new_pairing(client)
        link = answer["links"][0]
        code = code_of(link)
        paired = await client.post("/session", json={"pairing": code})
        token = session_cookie(paired)
        keyed = await sign_in(client)

    assert code not in caplog.text
    assert token not in caplog.text
    assert KEY not in caplog.text
    assert keyed.status_code == 204


async def test_over_https_the_session_cookie_is_host_prefixed_and_cleared_by_name(
    tmp_path: Path,
) -> None:
    harness = secured(tmp_path, public_url="https://hub.example")
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="https://hub.example") as client,
    ):
        answer = await client.post("/session", json={"api_key": KEY})
        assert answer.status_code == 204, answer.text
        header = answer.headers["set-cookie"]
        assert header.startswith("__Host-udl_session="), header
        lower = header.lower()
        assert "secure" in lower
        assert "path=/" in lower
        assert "domain=" not in lower
        token = header.split(";", 1)[0].split("=", 1)[1]
        client.cookies.set("__Host-udl_session", token)
        signed_out = await client.delete("/session", headers={"Origin": "https://hub.example"})

    assert signed_out.status_code == 204, signed_out.text
    cleared = signed_out.headers.get_list("set-cookie")
    assert any(
        one.startswith("__Host-udl_session=")
        and "max-age=0" in one.lower()
        and "secure" in one.lower()
        for one in cleared
    ), cleared


async def test_on_plain_http_localhost_the_session_cookie_keeps_its_plain_name(
    tmp_path: Path,
) -> None:
    harness = secured(tmp_path, public_url="http://localhost:8765")
    async with client_for(harness) as client:
        answer = await sign_in(client)
        token = session_cookie(answer)
        keep(client, token)
        signed_out = await client.delete("/session", headers={"Origin": own_origin(client)})

    assert answer.status_code == 204
    header = answer.headers["set-cookie"]
    assert header.startswith("udl_session="), header
    assert "secure" not in header.lower()
    assert signed_out.status_code == 204, signed_out.text
    cleared = signed_out.headers.get_list("set-cookie")
    assert any(one.startswith("udl_session=") and "max-age=0" in one.lower() for one in cleared), (
        cleared
    )
    assert all("secure" not in one.lower() for one in cleared), cleared
