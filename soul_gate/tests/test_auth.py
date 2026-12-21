"""
Auth binding tests: a token only ever speaks for the agent it was issued to.

Run from soul_gate/:  SOUL_GATE_SECRET=<64 hex chars> python -m pytest tests
"""
import base64
import json
import os
import sys

import pytest

os.environ.setdefault("SOUL_GATE_SECRET", "a" * 64)
os.environ.setdefault("SOUL_GATE_ALLOWED_ORIGINS", "https://gateway.example")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402
from api.main import app  # noqa: E402

client = TestClient(app)
CONTENT = "I hold to what I said yesterday, even when it costs me."


def register(agent_type="ai", name="x"):
    r = client.post("/register", json={"agent_type": agent_type, "agent_metadata": {"name": name}})
    assert r.status_code == 200
    return r.json()["agent_id"], r.json()["encoded_token"]


@pytest.fixture
def alice():
    return register(name="alice")


@pytest.fixture
def mallory():
    return register(name="mallory")


# ── /interact (and so the vault) ──

def test_interact_with_own_token_passes(alice):
    agent_id, token = alice
    r = client.post("/interact", json={"agent_id": agent_id, "encoded_token": token, "content": CONTENT})
    assert r.json()["success"] is True


def test_interact_with_someone_elses_token_is_rejected(alice, mallory):
    alice_id, _ = alice
    _, mallory_token = mallory
    r = client.post("/interact", json={"agent_id": alice_id, "encoded_token": mallory_token, "content": CONTENT})
    body = r.json()
    assert body["success"] is False
    assert "TOKEN_AGENT_MISMATCH" in body["message"]


def test_vault_read_with_someone_elses_token_is_rejected(alice, mallory):
    alice_id, _ = alice
    _, mallory_token = mallory
    r = client.post("/vault/read", json={"agent_id": alice_id, "encoded_token": mallory_token, "content": CONTENT})
    body = r.json()
    assert body["granted"] is False
    assert "key" not in body


def test_forged_signature_is_rejected(alice):
    agent_id, token = alice
    data = json.loads(base64.b64decode(token))
    data["signature"] = "0" * 128
    forged = base64.b64encode(json.dumps(data).encode()).decode()
    r = client.post("/interact", json={"agent_id": agent_id, "encoded_token": forged, "content": CONTENT})
    assert r.json()["success"] is False


def test_garbage_token_is_rejected(alice):
    agent_id, _ = alice
    r = client.post("/interact", json={"agent_id": agent_id, "encoded_token": "not-a-token", "content": CONTENT})
    assert r.json()["success"] is False


# ── /check-permission ──

def test_check_permission_requires_token(alice):
    agent_id, _ = alice
    r = client.post("/check-permission", json={"agent_id": agent_id, "permission": "read:public"})
    assert r.status_code == 422  # encoded_token is a required field


def test_check_permission_with_own_token(alice):
    agent_id, token = alice
    r = client.post("/check-permission", json={"agent_id": agent_id, "encoded_token": token, "permission": "read:public"})
    assert r.status_code == 200
    assert r.json()["agent_id"] == agent_id


def test_check_permission_for_another_agent_is_rejected(alice, mallory):
    alice_id, _ = alice
    _, mallory_token = mallory
    r = client.post("/check-permission", json={"agent_id": alice_id, "encoded_token": mallory_token, "permission": "read:public"})
    assert r.status_code == 401
    assert r.json()["detail"] == "TOKEN_AGENT_MISMATCH"


# ── /report ──

def test_report_without_token_is_rejected(alice):
    agent_id, _ = alice
    assert client.get(f"/report/{agent_id}").status_code == 401


def test_report_with_another_agents_token_is_rejected(alice, mallory):
    alice_id, _ = alice
    _, mallory_token = mallory
    r = client.get(f"/report/{alice_id}", headers={"X-Soul-Token": mallory_token})
    assert r.status_code == 401


def test_report_with_own_token(alice):
    agent_id, token = alice
    client.post("/interact", json={"agent_id": agent_id, "encoded_token": token, "content": CONTENT})
    r = client.get(f"/report/{agent_id}", headers={"X-Soul-Token": token})
    assert r.status_code == 200
    assert r.json()["agent_id"] == agent_id


# ── CORS ──

def test_cors_allows_listed_origin():
    r = client.get("/health", headers={"Origin": "https://gateway.example"})
    assert r.headers.get("access-control-allow-origin") == "https://gateway.example"


def test_cors_refuses_other_origins():
    r = client.get("/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers
