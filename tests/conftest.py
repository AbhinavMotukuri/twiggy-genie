import os
import socket
import tempfile
import threading
import time

_tmp = tempfile.mkdtemp()
# Default: a throwaway SQLite file. Set TEST_DATABASE_URL to run the suite on Postgres too.
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db"
os.environ["SIM_STEP_SECONDS"] = "1"


import httpx  # noqa: E402
import pytest  # noqa: E402
import uvicorn  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client(live_server):
    """HTTP client against the live test server (the MCP session manager can only start once per process)."""
    with httpx.Client(base_url=live_server, trust_env=False, timeout=30) as c:
        yield c


def make_token(client, **profile):
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 5000, **profile}
    r = client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def live_server():
    """A real HTTP server, so MCP clients (and Genie) can connect over the network."""
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    os.environ["MCP_SELF_URL"] = f"http://127.0.0.1:{port}/mcp"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=5)
