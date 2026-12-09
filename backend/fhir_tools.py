"""FHIR context engine: loads a patient's FHIR R4 bundle and exposes structured
retrieval tools that the agent calls step by step before answering.

Everything stays on disk under ../data. No network access.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("BAYMAX_DATA_DIR", BASE_DIR.parent / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
SAMPLE_BUNDLE = BASE_DIR / "sample_fhir.json"
ACTIVE_BUNDLE = DATA_DIR / "patient_bundle.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)

LOINC = "http://loinc.org"


# --------------------------------------------------------------------------- helpers
def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _concept_text(cc: dict | None) -> str:
    if not cc:
        return ""
    if cc.get("text"):
        return cc["text"]
    for c in cc.get("coding", []):
        if c.get("display"):
            return c["display"]
    return ""


def _code(cc: dict | None) -> str:
    for c in (cc or {}).get("coding", []):
        if c.get("code"):
            return c["code"]
    return ""


def _status(cc: dict | None) -> str:
    return _code(cc) or ""


def _clean(name: str) -> str:
    """Strip Synthea's numeric name suffixes (Jordan842 -> Jordan)."""
    return re.sub(r"\d+$", "", name)


def _short_lab_name(display: str) -> str:
    """'Cholesterol in LDL [Mass/volume] in Serum…' -> 'Cholesterol in LDL'."""
    s = re.split(r"\s*\[", display)[0]
    s = re.sub(r"/Hemoglobin\.total.*", "", s)
    s = re.sub(r"\s+in (Serum|Blood|Plasma).*$", "", s)
    return s.strip() or display


FRIENDLY = {
    "4548-4": "Hemoglobin A1c", "2345-7": "Fasting glucose", "2093-3": "Total cholesterol",
    "18262-6": "LDL cholesterol", "2085-9": "HDL cholesterol", "2571-8": "Triglycerides",
    "2951-2": "Sodium", "2823-3": "Potassium", "2160-0": "Creatinine", "33914-3": "eGFR",
    "6299-2": "BUN", "1742-6": "ALT", "718-7": "Hemoglobin", "6690-2": "White blood cells",
    "777-3": "Platelets", "3016-3": "TSH", "1989-3": "Vitamin D (25-OH)",
    "85354-9": "Blood pressure", "8867-4": "Heart rate", "9279-1": "Respiratory rate",
    "8310-5": "Temperature", "59408-5": "Oxygen saturation", "29463-7": "Weight",
    "8302-2": "Height", "39156-5": "BMI", "72514-3": "Pain severity (0-10)",
}


def _fmt_num(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _quantity_str(q: dict | None) -> str:
    if not q:
        return ""
    unit = q.get("unit") or q.get("code") or ""
    unit = {"Cel": "°C", "mm[Hg]": "mmHg", "/min": "/min", "10*3/uL": "×10³/µL",
            "m[IU]/L": "mIU/L", "mL/min/{1.73_m2}": "mL/min/1.73m²"}.get(unit, unit)
    return f"{_fmt_num(q.get('value'))} {unit}".strip()


# --------------------------------------------------------------------------- store
class FHIRStore:
    """In-memory index over one patient's FHIR bundle, persisted to data/."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.bundle: dict = {}
        self.by_type: dict[str, list[dict]] = defaultdict(list)
        self.load()

    # ---- persistence
    def load(self) -> None:
        path = ACTIVE_BUNDLE if ACTIVE_BUNDLE.exists() else SAMPLE_BUNDLE
        self.load_bundle(json.loads(path.read_text()), persist=False)

    def load_bundle(self, bundle: dict, persist: bool = True) -> None:
        if bundle.get("resourceType") == "Patient":  # bare Patient resource
            bundle = {"resourceType": "Bundle", "type": "collection", "entry": [{"resource": bundle}]}
        if bundle.get("resourceType") != "Bundle":
            raise ValueError("Expected a FHIR Bundle (or Patient) resource")
        with self._lock:
            self.bundle = bundle
            self.by_type = defaultdict(list)
            for e in bundle.get("entry", []):
                r = e.get("resource")
                if r and r.get("resourceType"):
                    self.by_type[r["resourceType"]].append(r)
            if not self.by_type.get("Patient"):
                raise ValueError("Bundle has no Patient resource")
            if persist:
                self.save()

    def save(self) -> None:
        with self._lock:
            ACTIVE_BUNDLE.write_text(json.dumps(self.bundle, indent=1))

    def reset_to_sample(self) -> None:
        if ACTIVE_BUNDLE.exists():
            ACTIVE_BUNDLE.unlink()
        shutil.rmtree(UPLOAD_DIR, ignore_errors=True)
        UPLOAD_DIR.mkdir(exist_ok=True)
        self.load()

    def add_resource(self, resource: dict) -> dict:
        with self._lock:
            resource.setdefault("id", str(uuid.uuid4()))
            self.bundle.setdefault("entry", []).append({"fullUrl": f"urn:uuid:{resource['id']}", "resource": resource})
            self.by_type[resource["resourceType"]].append(resource)
            self.save()
        return resource

    # ---- accessors
    @property
    def patient(self) -> dict:
        return self.by_type["Patient"][0]

    @property
    def patient_ref(self) -> dict:
        return {"reference": f"urn:uuid:{self.patient.get('id')}"}

    def observations(self, category: str | None = None) -> list[dict]:
        obs = self.by_type.get("Observation", [])
        if category:
            obs = [o for o in obs if any(c.get("code") == category
                                         for cat in o.get("category", []) for c in cat.get("coding", []))]
        return sorted(obs, key=lambda o: o.get("effectiveDateTime") or o.get("issued") or "", reverse=True)


# --------------------------------------------------------------------------- formatting
def summarize_observation(o: dict) -> dict:
    code = _code(o.get("code"))
    name = FRIENDLY.get(code) or _short_lab_name(_concept_text(o.get("code")))
    if "valueQuantity" in o:
        value = _quantity_str(o["valueQuantity"])
    elif o.get("component"):
        parts = {_code(c.get("code")): c.get("valueQuantity", {}).get("value") for c in o["component"]}
        if "8480-6" in parts and "8462-4" in parts:
            value = f"{_fmt_num(parts['8480-6'])}/{_fmt_num(parts['8462-4'])} mmHg"
        else:
            value = ", ".join(f"{_concept_text(c.get('code'))}: {_quantity_str(c.get('valueQuantity'))}" for c in o["component"])
    elif "valueString" in o:
        value = o["valueString"]
    elif "valueCodeableConcept" in o:
        value = _concept_text(o["valueCodeableConcept"])
    else:
        value = ""
    ref = ""
    if o.get("referenceRange"):
        rr = o["referenceRange"][0]
        if rr.get("text"):
            ref = rr["text"]
        else:
            lo, hi = rr.get("low", {}).get("value"), rr.get("high", {}).get("value")
            if lo is not None and hi is not None:
                ref = f"{_fmt_num(lo)}–{_fmt_num(hi)}"
            elif lo is not None:
                ref = f"≥ {_fmt_num(lo)}"
            elif hi is not None:
                ref = f"< {_fmt_num(hi)}"
    flag = ""
    for i in o.get("interpretation", []):
        flag = _code(i)
    out = {"name": name, "value": value, "date": (o.get("effectiveDateTime") or o.get("issued") or "")[:10],
           "loinc": code}
    if ref:
        out["reference_range"] = ref
    if flag and flag != "N":
        out["flag"] = {"H": "HIGH", "L": "LOW", "HH": "CRITICAL HIGH", "LL": "CRITICAL LOW", "A": "ABNORMAL"}.get(flag, flag)
    if any(t.get("code") == "uploaded" for t in o.get("meta", {}).get("tag", [])):
        out["source"] = "uploaded report"
    if o.get("note"):
        out["note"] = " ".join(n.get("text", "") for n in o["note"])
    return out


# --------------------------------------------------------------------------- tools
store = FHIRStore()


def get_record_overview() -> dict:
    """What is in this record (the agent's 'discover' step)."""
    counts = Counter({k: len(v) for k, v in store.by_type.items()})
    lab_names = sorted({summarize_observation(o)["name"] for o in store.observations("laboratory")})
    dates = [o.get("effectiveDateTime", "")[:10] for o in store.by_type.get("Observation", []) if o.get("effectiveDateTime")]
    return {
        "patient": get_patient_summary(),
        "resource_counts": dict(counts),
        "lab_tests_available": lab_names,
        "observation_date_range": [min(dates), max(dates)] if dates else None,
    }


def get_patient_summary() -> dict:
    p = store.patient
    name = (p.get("name") or [{}])[0]
    given = " ".join(_clean(g) for g in name.get("given", [])[:1])
    full = f"{given} {_clean(name.get('family', ''))}".strip()
    age = None
    if p.get("birthDate"):
        b = datetime.fromisoformat(p["birthDate"]).date()
        t = datetime.now().date()
        age = t.year - b.year - ((t.month, t.day) < (b.month, b.day))
    return {"name": full or "Patient", "first_name": given or "friend", "gender": p.get("gender"),
            "birth_date": p.get("birthDate"), "age": age}


def get_recent_labs(test_name: str | None = None, limit: int = 20, abnormal_only: bool = False) -> dict:
    """Most recent lab results, optionally filtered by test name and/or abnormal flag."""
    labs = [summarize_observation(o) for o in store.observations("laboratory")]
    if test_name:
        q = test_name.lower()
        aliases = {"a1c": "hemoglobin a1c", "sugar": "glucose", "cholesterol": "cholesterol", "lipid": "cholesterol",
                   "kidney": "creatinine|egfr|bun", "thyroid": "tsh", "liver": "alt", "blood count": "hemoglobin|white|platelet",
                   "cbc": "hemoglobin|white|platelet", "triglyceride": "triglyceride", "ldl": "ldl", "hdl": "hdl"}
        pattern = next((v for k, v in aliases.items() if k in q), re.escape(q))
        labs = [l for l in labs if re.search(pattern, l["name"], re.I)] or labs
    if abnormal_only:
        labs = [l for l in labs if l.get("flag")]
    # keep history: up to 3 most recent values per test, newest first
    per_test: dict[str, list] = defaultdict(list)
    for l in labs:
        if len(per_test[l["name"]]) < 3:
            per_test[l["name"]].append(l)
    results = []
    for rows in per_test.values():
        latest = dict(rows[0])
        if len(rows) > 1:
            latest["previous"] = [f"{r['value']} ({r['date']})" for r in rows[1:]]
        results.append(latest)
    return {"labs": results[: max(1, int(limit))]}


def get_vitals(limit: int = 1) -> dict:
    """Latest vital signs (limit = how many visits back)."""
    grouped: dict[str, list] = defaultdict(list)
    for o in store.observations("vital-signs"):
        s = summarize_observation(o)
        if len(grouped[s["name"]]) < max(1, int(limit)):
            grouped[s["name"]].append(s)
    return {"vitals": [v for rows in grouped.values() for v in rows]}


def get_active_medications(include_inactive: bool = False) -> dict:
    meds = []
    for m in store.by_type.get("MedicationRequest", []) + store.by_type.get("MedicationStatement", []):
        status = m.get("status", "")
        if not include_inactive and status not in ("active", "on-hold", "intended"):
            continue
        meds.append({
            "medication": _concept_text(m.get("medicationCodeableConcept")) or m.get("medicationReference", {}).get("display", ""),
            "status": status,
            "instructions": "; ".join(d.get("text", "") for d in m.get("dosageInstruction", []) or m.get("dosage", [])),
            "started": (m.get("authoredOn") or m.get("effectiveDateTime") or "")[:10],
            **({"status_reason": _concept_text(m.get("statusReason"))} if m.get("statusReason") else {}),
        })
    return {"medications": meds}


def get_allergies() -> dict:
    out = []
    for a in store.by_type.get("AllergyIntolerance", []):
        reactions = []
        for r in a.get("reaction", []):
            mani = ", ".join(_concept_text(m) for m in r.get("manifestation", []))
            reactions.append(f"{mani} ({r.get('severity', 'unknown severity')})")
        out.append({"substance": _concept_text(a.get("code")), "category": ", ".join(a.get("category", [])),
                    "criticality": a.get("criticality", ""), "status": _status(a.get("clinicalStatus")),
                    "reactions": reactions})
    return {"allergies": out}


def get_conditions(include_resolved: bool = False) -> dict:
    out = []
    for c in store.by_type.get("Condition", []):
        status = _status(c.get("clinicalStatus"))
        if not include_resolved and status not in ("active", "recurrence", "relapse"):
            continue
        name = re.sub(r"\s*\((disorder|finding)\)", "", _concept_text(c.get("code")))
        out.append({"condition": name, "status": status, "since": (c.get("onsetDateTime") or "")[:10]})
    return {"conditions": out}


def get_immunizations() -> dict:
    return {"immunizations": [{"vaccine": _concept_text(i.get("vaccineCode")), "date": (i.get("occurrenceDateTime") or "")[:10]}
                              for i in sorted(store.by_type.get("Immunization", []),
                                              key=lambda i: i.get("occurrenceDateTime", ""), reverse=True)]}


def get_symptom_history(limit: int = 10) -> dict:
    rows = []
    for o in store.observations("survey"):
        if _code(o.get("code")) != "72514-3":
            continue
        comps = {_concept_text(c.get("code")): c.get("valueString") for c in o.get("component", [])}
        rows.append({"date": o.get("effectiveDateTime", "")[:16].replace("T", " "),
                     "discomfort_0_10": o.get("valueInteger"),
                     **{k: v for k, v in comps.items() if v}})
    return {"checkins": rows[: max(1, int(limit))]}


def get_uploaded_documents(query: str | None = None) -> dict:
    docs = []
    for d in sorted(store.by_type.get("DocumentReference", []), key=lambda d: d.get("date", ""), reverse=True):
        text = d.get("description", "")
        att = (d.get("content") or [{}])[0].get("attachment", {})
        excerpt = att.get("x-extracted-text", "")
        if query and query.lower() not in (excerpt + text).lower():
            continue
        docs.append({"title": att.get("title", "document"), "date": d.get("date", "")[:10], "summary": text,
                     "text_excerpt": excerpt[:1500]})
    return {"documents": docs[:5]}


def log_symptom_checkin(discomfort: int, location: str = "", symptoms: str = "", notes: str = "") -> dict:
    """Record a structured symptom check-in as a FHIR Observation (LOINC 72514-3 pain severity)."""
    discomfort = max(0, min(10, int(discomfort)))
    comps = []
    for label, val in (("Body location", location), ("Symptoms", symptoms), ("Notes", notes)):
        if val:
            comps.append({"code": {"text": label}, "valueString": str(val)[:500]})
    res = store.add_resource({
        "resourceType": "Observation",
        "status": "final",
        "meta": {"tag": [{"system": "urn:baymax", "code": "self-reported"}]},
        "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "survey"}]}],
        "code": {"coding": [{"system": LOINC, "code": "72514-3",
                             "display": "Pain severity - 0-10 verbal numeric rating [Score] - Reported"}]},
        "subject": store.patient_ref,
        "effectiveDateTime": _now_iso(),
        "valueInteger": discomfort,
        "component": comps,
    })
    return {"logged": True, "id": res["id"], "discomfort": discomfort, "location": location, "symptoms": symptoms}


# --------------------------------------------------------------------------- uploads
LAB_PATTERNS: list[tuple[str, str, str, str]] = [
    # regex for name, LOINC, display, default unit
    (r"h(?:emo)?g(?:lo)?b(?:in)?\s*a1c|hba1c|a1c", "4548-4", "Hemoglobin A1c", "%"),
    (r"(?:fasting\s+)?glucose", "2345-7", "Glucose", "mg/dL"),
    (r"total\s+cholesterol|cholesterol,?\s*total", "2093-3", "Total cholesterol", "mg/dL"),
    (r"ldl(?:[\s-]*c(?:holesterol)?)?", "18262-6", "LDL cholesterol", "mg/dL"),
    (r"hdl(?:[\s-]*c(?:holesterol)?)?", "2085-9", "HDL cholesterol", "mg/dL"),
    (r"triglycerides?", "2571-8", "Triglycerides", "mg/dL"),
    (r"sodium", "2951-2", "Sodium", "mmol/L"),
    (r"potassium", "2823-3", "Potassium", "mmol/L"),
    (r"creatinine", "2160-0", "Creatinine", "mg/dL"),
    (r"e?gfr", "33914-3", "eGFR", "mL/min/1.73m2"),
    (r"bun|urea nitrogen", "6299-2", "BUN", "mg/dL"),
    (r"alt|sgpt|alanine aminotransferase", "1742-6", "ALT", "U/L"),
    (r"ast|sgot|aspartate aminotransferase", "1920-8", "AST", "U/L"),
    (r"hemoglobin|hgb|hb", "718-7", "Hemoglobin", "g/dL"),
    (r"wbc|white blood cells?|leukocytes", "6690-2", "White blood cells", "10*3/uL"),
    (r"platelets?|plt", "777-3", "Platelets", "10*3/uL"),
    (r"tsh|thyrotropin", "3016-3", "TSH", "mIU/L"),
    (r"vitamin\s*d|25[\s-]*oh", "1989-3", "Vitamin D (25-OH)", "ng/mL"),
    (r"ferritin", "2276-4", "Ferritin", "ng/mL"),
    (r"vitamin\s*b12|b12", "2132-9", "Vitamin B12", "pg/mL"),
]
_NUM = r"(-?\d+(?:\.\d+)?)"
_UNIT = r"([a-zA-Z%µ/\^*0-9.\[\]{}]+(?:/[a-zA-Z0-9.\[\]{}²]+)?)?"
_RANGE = r"(?:[^\n\d]{0,20}(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?))?"


def extract_labs_from_text(text: str) -> list[dict]:
    """Heuristic line-by-line extraction of common lab values from report text."""
    found: dict[str, dict] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or len(line) > 200:
            continue
        for pat, loinc, display, unit in LAB_PATTERNS:
            if loinc in found:
                continue
            m = re.match(rf"^\s*(?:{pat})\b[^\n\d]{{0,30}}?{_NUM}\s*{_UNIT}\s*(H|L|High|Low)?{_RANGE}", line, re.I)
            if m:
                val = float(m.group(1))
                u = m.group(2) or unit
                if re.fullmatch(r"(H|L|High|Low)", u or "", re.I):
                    u = unit
                lab = {"loinc": loinc, "name": display, "value": val, "unit": u}
                if m.group(3):
                    lab["flag"] = m.group(3)[0].upper()
                if m.group(4) and m.group(5):
                    lab["low"], lab["high"] = float(m.group(4)), float(m.group(5))
                found[loinc] = lab
                break
    return list(found.values())


def add_lab_observations(labs: list[dict], source_title: str, when: str | None = None) -> list[dict]:
    added = []
    when = when or _now_iso()
    for lab in labs:
        try:
            value = float(lab["value"])
        except (TypeError, ValueError, KeyError):
            continue
        low, high = lab.get("low"), lab.get("high")
        flag = (lab.get("flag") or "").upper()[:1]
        if not flag and low is not None and high is not None:
            flag = "H" if value > float(high) else "L" if value < float(low) else "N"
        res = {
            "resourceType": "Observation", "status": "final",
            "meta": {"tag": [{"system": "urn:baymax", "code": "uploaded", "display": source_title}]},
            "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "laboratory"}]}],
            "code": {"coding": [{"system": LOINC, "code": lab.get("loinc", ""), "display": lab.get("name", "")}],
                     "text": lab.get("name", "")},
            "subject": store.patient_ref, "effectiveDateTime": when, "issued": _now_iso(),
            "valueQuantity": {"value": value, "unit": lab.get("unit", "")},
        }
        if low is not None or high is not None:
            rr = {}
            if low is not None:
                rr["low"] = {"value": float(low)}
            if high is not None:
                rr["high"] = {"value": float(high)}
            res["referenceRange"] = [rr]
        if flag in ("H", "L", "N"):
            res["interpretation"] = [{"coding": [{"code": flag}]}]
        added.append(summarize_observation(store.add_resource(res)))
    return added


def add_document_reference(title: str, content_type: str, text: str, description: str, path: Path) -> dict:
    return store.add_resource({
        "resourceType": "DocumentReference", "status": "current",
        "type": {"coding": [{"system": LOINC, "code": "11502-2", "display": "Laboratory report"}]},
        "subject": store.patient_ref, "date": _now_iso(), "description": description,
        "content": [{"attachment": {"contentType": content_type, "title": title, "url": f"file://{path}",
                                    "x-extracted-text": text[:20000]}}],
    })


def extract_pdf_text(path: Path) -> str:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    return "\n".join((page.extract_text() or "") for page in reader.pages[:30])


# --------------------------------------------------------------------------- sidebar
def sidebar_summary() -> dict:
    vitals = {v["name"]: v for v in get_vitals(1)["vitals"]}
    order = ["Blood pressure", "Heart rate", "Oxygen saturation", "Temperature", "Respiratory rate", "Weight", "BMI"]
    return {
        "patient": get_patient_summary(),
        "vitals": [vitals[k] for k in order if k in vitals],
        "medications": get_active_medications()["medications"],
        "allergies": get_allergies()["allergies"],
        "conditions": get_conditions()["conditions"],
        "abnormal_labs": get_recent_labs(abnormal_only=True, limit=8)["labs"],
        "checkins": get_symptom_history(5)["checkins"],
        "documents": [{"title": d["title"], "date": d["date"]} for d in get_uploaded_documents()["documents"]],
    }


# --------------------------------------------------------------------------- registry
TOOLS: dict[str, dict[str, Any]] = {
    "get_recent_labs": {
        "fn": get_recent_labs,
        "description": "Lab results with reference ranges and previous values. args: test_name (optional, e.g. 'A1c', 'cholesterol', 'kidney'), abnormal_only (bool).",
        "label": "Reviewing your lab results",
    },
    "get_vitals": {
        "fn": get_vitals,
        "description": "Latest vital signs: blood pressure, heart rate, temperature, SpO2, weight, BMI. args: limit (visits back, default 1).",
        "label": "Checking your vital signs",
    },
    "get_active_medications": {
        "fn": get_active_medications,
        "description": "Current medications with dosing instructions. args: include_inactive (bool).",
        "label": "Looking at your medications",
    },
    "get_allergies": {
        "fn": get_allergies,
        "description": "Allergies and intolerances with reactions and severity.",
        "label": "Checking your allergies",
    },
    "get_conditions": {
        "fn": get_conditions,
        "description": "Diagnosed health conditions / problem list. args: include_resolved (bool).",
        "label": "Reviewing your health conditions",
    },
    "get_immunizations": {
        "fn": get_immunizations,
        "description": "Vaccination history.",
        "label": "Checking your vaccinations",
    },
    "get_symptom_history": {
        "fn": get_symptom_history,
        "description": "Previous self-reported discomfort check-ins (0-10 scale) with location and symptoms.",
        "label": "Recalling your earlier check-ins",
    },
    "get_uploaded_documents": {
        "fn": get_uploaded_documents,
        "description": "Text of lab reports the patient uploaded. args: query (optional keyword).",
        "label": "Reading your uploaded reports",
    },
    "log_symptom_checkin": {
        "fn": log_symptom_checkin,
        "description": "Save a symptom check-in when the patient reports a discomfort rating. args: discomfort (0-10 int, required), location, symptoms, notes.",
        "label": "Writing this check-in to your record",
    },
}


def execute_tool(name: str, args: dict | None) -> dict:
    spec = TOOLS.get(name)
    if not spec:
        return {"error": f"unknown tool {name}"}
    fn: Callable = spec["fn"]
    args = args if isinstance(args, dict) else {}
    try:
        import inspect
        allowed = set(inspect.signature(fn).parameters)
        return fn(**{k: v for k, v in args.items() if k in allowed})
    except Exception as exc:  # tools must never crash the agent loop
        return {"error": f"{type(exc).__name__}: {exc}"}


def tool_catalog() -> str:
    return "\n".join(f"- {n}: {s['description']}" for n, s in TOOLS.items())
