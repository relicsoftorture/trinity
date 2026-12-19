"""Phone/LAN access must authenticate remote clients and keep PC-only routes local."""
import time

from fastapi.testclient import TestClient

from puppytrinity import server


def test_phone_login_session_expiry_and_logout(monkeypatch):
    server._sessions.clear()
    server._fails.clear()
    monkeypatch.setattr(server.config, "load", lambda: {**server.config.DEFAULTS,
                                                         "lan_password": "correct horse battery"})
    monkeypatch.delenv("PUPPYTRINITY_LAN_ACTIVE", raising=False)
    monkeypatch.setattr(server, "lan_addresses", lambda port: [])
    try:
        with TestClient(server.app, client=("192.168.1.90", 43210)) as client:
            assert client.get("/", follow_redirects=False).status_code == 303
            assert client.get("/api/generate/status").status_code == 403
            assert client.get("/api/vault/status").status_code == 403

            bad = client.post("/login", data={"password": "wrong"}, follow_redirects=False)
            assert bad.status_code == 401
            good = client.post("/login", data={"password": "correct horse battery"}, follow_redirects=False)
            assert good.status_code == 303
            token = client.cookies.get("af_session")
            assert token and server._sessions[token] > time.time()
            cookie = good.headers.get("set-cookie", "").lower()
            assert "httponly" in cookie and "samesite=strict" in cookie

            assert client.get("/").status_code == 200
            assert client.get("/api/settings").status_code == 200
            assert client.get("/api/generate/status").status_code == 403
            assert client.get("/api/vault/status").status_code == 403

            server._sessions[token] = time.time() - 1
            assert client.get("/", follow_redirects=False).status_code == 303
            client.post("/login", data={"password": "correct horse battery"}, follow_redirects=False)
            assert client.get("/logout", follow_redirects=False).status_code == 303
            assert client.get("/", follow_redirects=False).status_code == 303
    finally:
        server._sessions.clear()
        server._fails.clear()
