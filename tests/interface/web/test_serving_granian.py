"""
----------------------------
- test_serving_granian.py -
----------------------------

A real Granian server offers `http.response.pathsend`, so the web UI's files must still arrive
compressed and with their own ETags (45.15).
"""

# System Imports
import gzip
import os
import subprocess
import sys
import time
from compression import zstd
from pathlib import Path

# Package Imports
import httpx
import pytest

# Local Imports
from support.ports import free_port

PROBE = """
import os
from pathlib import Path

from granian import Granian
from granian.constants import Interfaces
from udl.config import (
    APISettings,
    AutomationsSettings,
    DBConnectionConfig,
    DBSettings,
    SecretsSettings,
    Settings,
    WebSettings,
)
from udl.hub.config import HubSettings
from udl.interfaces.api.app import create_app
import udl.interfaces.web.app as web_app

web_app.DIST = Path(os.environ["UDL_PROBE_DIST"])
port = int(os.environ["UDL_PROBE_PORT"])
settings = Settings(
    api=APISettings(host="127.0.0.1", port=port),
    db=DBSettings(
        connections=[
            DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
        ]
    ),
    automations=AutomationsSettings(enabled=False),
    secrets=SecretsSettings(store="memory"),
    web=WebSettings(enabled=True),
    hub=HubSettings.model_validate(
        {
            "enabled": True,
            "public_url": f"http://127.0.0.1:{port}",
            "db": [
                {
                    "name": "hub",
                    "plugin": "memory",
                    "url": "memory://",
                    "primary": True,
                }
            ],
            "workspace_db": "sqlite:///__TMP__/w/{workspace}.db",
        }
    ),
)
app = create_app(settings)

if __name__ == "__main__":
    Granian(
        "granian_web_probe:app",
        address="127.0.0.1",
        port=port,
        interface=Interfaces.ASGI,
        workers=1,
    ).serve()
"""


def test_the_real_server_sends_ui_files_compressed_and_with_their_etags(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    index = b"<!doctype html><html><body><div id='root'></div></body></html>"
    (dist / "index.html").write_bytes(index)
    body = b"console.log('udl');\n" * 300
    (dist / "big.js").write_bytes(body)
    script = tmp_path / "granian_web_probe.py"
    script.write_text(PROBE.replace("__TMP__", str(tmp_path)))
    port = free_port()
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), env["PYTHONPATH"]] if env.get("PYTHONPATH") else [str(tmp_path)]
    )
    env["UDL_PROBE_PORT"] = str(port)
    env["UDL_PROBE_DIST"] = str(dist)
    process = subprocess.Popen(  # noqa: S603 - the interpreter running the tests
        [sys.executable, str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx.get(f"{url}/healthz", timeout=1).raise_for_status()
                break
            except httpx.HTTPError:
                if process.poll() is not None or time.monotonic() > deadline:
                    output = process.stdout.read().decode() if process.stdout else ""
                    pytest.fail(f"Granian did not start:\n{output}")
                time.sleep(0.1)
        with httpx.Client() as client:
            for encoding in ("gzip", "zstd", "identity"):
                with client.stream(
                    "GET", f"{url}/ui/", headers={"Accept-Encoding": encoding}
                ) as answer:
                    raw = b"".join(answer.iter_raw())
                assert answer.status_code == 200
                assert raw == index
                with client.stream(
                    "GET", f"{url}/ui/big.js", headers={"Accept-Encoding": encoding}
                ) as big:
                    raw_big = b"".join(big.iter_raw())
                assert big.status_code == 200
                if encoding == "gzip":
                    assert big.headers["content-encoding"] == "gzip"
                    assert gzip.decompress(raw_big) == body
                    assert int(big.headers["content-length"]) == len(raw_big) < len(body)
                elif encoding == "zstd":
                    assert big.headers["content-encoding"] == "zstd"
                    assert zstd.decompress(raw_big) == body
                    assert int(big.headers["content-length"]) == len(raw_big) < len(body)
                else:
                    assert "content-encoding" not in big.headers
                    assert raw_big == body
                    assert int(big.headers["content-length"]) == len(raw_big)
                again = client.get(
                    f"{url}/ui/big.js",
                    headers={"Accept-Encoding": encoding, "If-None-Match": big.headers["etag"]},
                )
                assert again.status_code == 304
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
        if process.stdout is not None:
            process.stdout.close()
