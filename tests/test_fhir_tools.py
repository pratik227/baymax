import json

import pytest

import fhir_tools as ft


def test_sample_bundle_is_valid_fhir_shape():
    bundle = json.loads(ft.SAMPLE_BUNDLE.read_text())
    assert bundle["resourceType"] == "Bundle"
    types = {e["resource"]["resourceType"] for e in bundle["entry"]}
    assert {"Patient", "Observation", "MedicationRequest", "AllergyIntolerance", "Condition"} <= types
    ids = [e["resource"]["id"] for e in bundle["entry"]]
    assert len(ids) == len(set(ids)), "resource ids must be unique"


def test_patient_summary_strips_synthea_suffixes():
    p = ft.get_patient_summary()
    assert p["name"] == "Jordan Rivera"
    assert p["age"] > 40


def test_recent_labs_filter_and_history():
    labs = ft.get_recent_labs("cholesterol")["labs"]
    names = {l["name"] for l in labs}
    assert "LDL cholesterol" in names
    ldl = next(l for l in labs if l["name"] == "LDL cholesterol")
    assert ldl["value"] == "112 mg/dL" and ldl["flag"] == "HIGH"
    assert len(ldl["previous"]) == 2


def test_abnormal_only():
    labs = ft.get_recent_labs(abnormal_only=True)["labs"]
    assert labs and all(l.get("flag") for l in labs)


def test_active_meds_excludes_stopped():
    meds = [m["medication"] for m in ft.get_active_medications()["medications"]]
    assert any("lisinopril" in m for m in meds)
    assert not any("amoxicillin" in m for m in meds)
    all_meds = ft.get_active_medications(include_inactive=True)["medications"]
    assert any("amoxicillin" in m["medication"] for m in all_meds)


def test_allergies():
    subs = [a["substance"] for a in ft.get_allergies()["allergies"]]
    assert "Penicillin G" in subs
    assert any("Peanut" in s for s in subs)


def test_vitals_blood_pressure_formatting():
    bp = next(v for v in ft.get_vitals()["vitals"] if v["name"] == "Blood pressure")
    assert bp["value"] == "128/82 mmHg"


def test_log_symptom_checkin_persists():
    out = ft.log_symptom_checkin(discomfort=14, location="Back", symptoms="dull ache")
    assert out["discomfort"] == 10  # clamped to the 0-10 scale
    hist = ft.get_symptom_history()["checkins"]
    assert hist[0]["discomfort_0_10"] == 10
    assert ft.ACTIVE_BUNDLE.exists()
    ft.store.load()  # survives a reload from disk
    assert ft.get_symptom_history()["checkins"][0]["Body location"] == "Back"


def test_execute_tool_is_defensive():
    assert "error" in ft.execute_tool("nope", {})
    assert "labs" in ft.execute_tool("get_recent_labs", {"test_name": "A1c", "bogus_arg": 1})
    assert "error" in ft.execute_tool("log_symptom_checkin", {"discomfort": "not a number"})


REPORT = """Quest Diagnostics   Collected 11/02/2026
LDL Cholesterol 128 mg/dL H 0 - 99
HDL 52 mg/dL 40-60
Hemoglobin A1c 6.4 % 4.0 - 5.6
TSH 2.10 mIU/L 0.40-4.00
Potassium 4.1 mmol/L 3.5-5.1
"""


def test_extract_labs_from_text():
    labs = {l["name"]: l for l in ft.extract_labs_from_text(REPORT)}
    assert labs["LDL cholesterol"]["value"] == 128 and labs["LDL cholesterol"]["flag"] == "H"
    assert labs["Hemoglobin A1c"]["high"] == 5.6
    assert set(labs) >= {"HDL cholesterol", "TSH", "Potassium"}


def test_uploaded_labs_become_observations():
    added = ft.add_lab_observations(ft.extract_labs_from_text(REPORT), "report.pdf")
    a1c = next(a for a in added if a["name"] == "Hemoglobin A1c")
    assert a1c["flag"] == "HIGH" and a1c["source"] == "uploaded report"
    latest = ft.get_recent_labs("A1c")["labs"][0]
    assert latest["value"].startswith("6.4")


def test_load_bundle_rejects_non_fhir():
    with pytest.raises(ValueError):
        ft.store.load_bundle({"hello": "world"}, persist=False)


def test_sidebar_summary_keys():
    s = ft.sidebar_summary()
    assert {"patient", "vitals", "medications", "allergies", "conditions", "abnormal_labs"} <= set(s)
