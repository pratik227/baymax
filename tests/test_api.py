import json

import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def client(monkeypatch):
    async def offline(force=False):
        return False
    monkeypatch.setattr(main.llm, "detect", offline)  # never hit a real model in tests
    return TestClient(main.app)


def events(resp):
    out = []
    for block in resp.text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_static_and_patient(client):
    assert client.get("/").status_code == 200
    assert client.get("/app.js").status_code == 200
    assert client.get("/api/patient").json()["patient"]["first_name"] == "Jordan"


def test_health_reports_offline(client):
    assert client.get("/api/health").json()["llm_online"] is False


def test_chat_emits_triage_before_anything_else(client):
    ev = events(client.post("/api/chat", json={"message": "crushing chest pain"}))
    assert ev[0][0] == "triage" and ev[0][1]["level"] == "emergency"
    assert any(e == "error" for e, _ in ev)  # model offline is reported, not crashed
    assert ev[-1][0] == "done"


def test_checkin_is_logged_even_when_model_offline(client):
    ev = events(client.post("/api/chat", json={"checkin": {"discomfort": 6, "location": "Back"}}))
    assert any(e == "tool" and d["name"] == "log_symptom_checkin" for e, d in ev)
    assert client.get("/api/patient").json()["checkins"][0]["discomfort_0_10"] == 6


def test_empty_chat_rejected(client):
    assert client.post("/api/chat", json={"message": "  "}).status_code == 400


def test_upload_fhir_bundle_and_reset(client):
    bundle = {"resourceType": "Bundle", "type": "collection", "entry": [
        {"resource": {"resourceType": "Patient", "id": "p1", "name": [{"given": ["Sam"], "family": "Lee"}],
                      "birthDate": "1990-01-01", "gender": "male"}}]}
    r = client.post("/api/upload", files={"file": ("p.json", json.dumps(bundle), "application/json")})
    assert r.status_code == 200 and r.json()["patient"]["name"] == "Sam Lee"
    client.post("/api/reset")
    assert client.get("/api/patient").json()["patient"]["first_name"] == "Jordan"


def test_upload_rejects_unknown_type(client):
    r = client.post("/api/upload", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 415


def test_heuristic_plan_routes_medication_questions():
    names = [p["name"] for p in main.heuristic_plan("Can I take ibuprofen?")]
    assert "get_active_medications" in names and "get_allergies" in names


def test_parse_tool_json_tolerates_sloppy_output():
    raw = "Sure! {'tools': [{'name': 'get_recent_labs', 'args': {'test_name': 'A1c'}},]}"
    assert main.parse_tool_json(raw) == [{"name": "get_recent_labs", "args": {"test_name": "A1c"}}]
    assert main.parse_tool_json('{"tools":[{"name":"rm_rf"}]}') == []


def test_strip_thoughts():
    assert main.strip_thoughts("<unused94>hmm<unused95>Hello.") == "Hello."
