"""Baymax: local personal healthcare companion.

FastAPI backend that talks to a local OpenAI-compatible LLM (Ollama or LM Studio)
running MedGemma, and navigates the patient's FHIR record step by step, in the
style of Google's EHR Navigator agent:

    1. discover  - what is in this record?
    2. plan      - which record lookups does this question need?
    3. fetch     - call each tool, and pull out the key facts from each result
    4. (repeat)  - optionally one more round if the model needs more data
    5. answer    - combine the facts into one gentle, plain-language reply

Zero cloud calls: the only network traffic is to localhost.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import fhir_tools as ft
import triage

# --------------------------------------------------------------------------- config
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
CANDIDATE_URLS = [u for u in [os.getenv("LLM_BASE_URL"), "http://localhost:11434/v1", "http://localhost:1234/v1"] if u]
PREFERRED_MODEL = os.getenv("LLM_MODEL", "")            # e.g. "medgemma2", blank = auto-detect
# AGENT_MODE=lite (default): keyword planning + ONE model call per message. Light on your Mac.
# AGENT_MODE=navigator: full EHR-Navigator loop (LLM planning, per-tool fact extraction, 2 rounds).
#   About 4-8 model calls per message: better grounding, much more compute.
AGENT_MODE = os.getenv("AGENT_MODE", "lite").lower()
NAVIGATOR = AGENT_MODE == "navigator"
MAX_TOOL_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "2" if NAVIGATOR else "1"))
EXTRACT_FACTS = os.getenv("EXTRACT_FACTS", "1" if NAVIGATOR else "0") == "1"
LLM_PLANNER = os.getenv("LLM_PLANNER", "1" if NAVIGATOR else "0") == "1"
# Gemma-4-based MedGemma builds "think" by default, which burns tokens and returns empty content.
REASONING_EFFORT = os.getenv("LLM_REASONING_EFFORT", "none")   # "" to omit the parameter
MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "500"))
TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.4"))
TTS_URL = os.getenv("TTS_URL", "")                       # e.g. http://localhost:8880/v1/audio/speech (Kokoro-FastAPI)
TTS_VOICE = os.getenv("TTS_VOICE", "am_michael")
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "mlx-community/whisper-small.en-mlx")

PERSONA = (
    "You are a gentle, polite, and caring personal healthcare companion inspired by Baymax. "
    "Speak calmly, warmly, and with occasional endearing literal-mindedness. Start assessments by asking "
    "simple, structured questions (such as rating discomfort from 1 to 10). Use the patient's FHIR health "
    "record context when provided, explain medical terms simply, and always advise consulting a licensed "
    "healthcare professional for diagnosis or urgent symptoms."
)
STYLE = (
    "Style rules:\n"
    "- Keep replies short: usually 2-5 sentences or a few bullet points.\n"
    "- Ask at most one or two questions at a time.\n"
    "- When you use a value from the record, mention it with its date (e.g. 'your A1c was 6.0% in Oct 2025').\n"
    "- The RECORD DATA below is the patient's own health record, already retrieved for you. Use it directly: "
    "never ask the patient for anything it already contains (allergies, medications, conditions, labs).\n"
    "- Never invent record data. If the record does not contain something, say so.\n"
    "- Before discussing any medicine, check it against the patient's allergies, current medications and "
    "conditions from the record, and point out relevant cautions in plain words.\n"
    "- You do not diagnose or prescribe. You help the patient understand and decide when to seek care.\n"
    "- You may end a conversation kindly with 'Are you satisfied with your care?' when it feels natural."
)


# --------------------------------------------------------------------------- LLM client
class LLM:
    def __init__(self) -> None:
        self.base_url: str | None = None
        self.model: str | None = None
        self.models: list[str] = []
        self.last_check = 0.0
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=3.0))
        self.gate = asyncio.Semaphore(1)        # one generation at a time: never stack load on the GPU
        self.send_reasoning = bool(REASONING_EFFORT)

    async def detect(self, force: bool = False) -> bool:
        if not force and self.model and time.time() - self.last_check < 30:
            return True
        self.last_check = time.time()
        for url in CANDIDATE_URLS:
            try:
                r = await self.client.get(f"{url}/models", timeout=2.0)
                r.raise_for_status()
                models = [m["id"] for m in r.json().get("data", [])]
            except Exception:
                continue
            if not models:
                continue
            self.base_url, self.models = url, models
            if PREFERRED_MODEL and PREFERRED_MODEL in models:
                self.model = PREFERRED_MODEL
            else:
                med = [m for m in models if "medgemma" in m.lower()]
                self.model = PREFERRED_MODEL if PREFERRED_MODEL and not med else (med[0] if med else models[0])
            return True
        self.base_url = self.model = None
        self.models = []
        return False

    def _payload(self, messages, **kw) -> dict:
        p = {"model": self.model, "messages": messages, "temperature": kw.get("temperature", TEMPERATURE),
             "max_tokens": kw.get("max_tokens", MAX_TOKENS), "stream": kw.get("stream", False)}
        if self.send_reasoning:
            p["reasoning_effort"] = REASONING_EFFORT
        return p

    async def complete(self, messages: list[dict], **kw) -> str:
        if not await self.detect():
            raise RuntimeError("LLM offline")
        async with self.gate:
            r = await self.client.post(f"{self.base_url}/chat/completions", json=self._payload(messages, **kw))
            if r.status_code == 400 and self.send_reasoning:   # server rejects reasoning_effort: drop it
                self.send_reasoning = False
                r = await self.client.post(f"{self.base_url}/chat/completions", json=self._payload(messages, **kw))
        r.raise_for_status()
        return strip_thoughts(r.json()["choices"][0]["message"].get("content") or "")

    async def stream(self, messages: list[dict], **kw) -> AsyncIterator[str]:
        if not await self.detect():
            raise RuntimeError("LLM offline")
        async with self.gate:
            async for tok in self._stream(messages, **kw):
                yield tok

    async def _stream(self, messages: list[dict], retry: bool = True, **kw) -> AsyncIterator[str]:
        payload = self._payload(messages, stream=True, **kw)
        async with self.client.stream("POST", f"{self.base_url}/chat/completions", json=payload) as r:
            if r.status_code == 400 and self.send_reasoning and retry:
                self.send_reasoning = False
                async for tok in self._stream(messages, retry=False, **kw):
                    yield tok
                return
            if r.status_code >= 400:
                body = (await r.aread()).decode(errors="ignore")[:300]
                raise RuntimeError(f"LLM error {r.status_code}: {body}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    delta = json.loads(data)["choices"][0].get("delta", {})
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue
                if delta.get("content"):
                    yield delta["content"]


llm = LLM()

THOUGHT_RE = re.compile(r"<unused94>.*?(?:<unused95>|$)", re.S)


def strip_thoughts(text: str) -> str:
    """MedGemma 27B may emit a thinking block between <unused94> ... <unused95>."""
    return THOUGHT_RE.sub("", text).strip()


def gemma_safe(messages: list[dict]) -> list[dict]:
    """Gemma templates want strictly alternating user/assistant turns after the system prompt."""
    out: list[dict] = []
    for m in messages:
        role = m["role"] if m["role"] in ("system", "user", "assistant") else "user"
        if out and out[-1]["role"] == role and role != "system" and isinstance(m["content"], str):
            out[-1] = {"role": role, "content": f"{out[-1]['content']}\n\n{m['content']}"}
        else:
            out.append({"role": role, "content": m["content"]})
    # must start with a user turn after system
    first = next((i for i, m in enumerate(out) if m["role"] != "system"), None)
    if first is not None and out[first]["role"] == "assistant":
        out.insert(first, {"role": "user", "content": "Hello."})
    return out


# --------------------------------------------------------------------------- agent
ROUTES: list[tuple[str, list[tuple[str, dict]]]] = [
    (r"\blabs?\b|results?|blood\s*(?:test|work)|a1c|glucose|sugar|cholesterol|ldl|hdl|lipid|triglycer|kidney|creatinine|egfr|thyroid|tsh|liver|alt\b|vitamin|hemoglobin|cbc|potassium|sodium",
     [("get_recent_labs", {})]),
    (r"blood\s*pressure|\bbp\b|heart\s*rate|pulse|weight|bmi|temperature|fever|oxygen|spo2|vitals?",
     [("get_vitals", {"limit": 3})]),
    (r"medic|\bmeds?\b|pills?|drugs?|dose|dosage|prescri|tablet|taking|can i take|ibuprofen|advil|tylenol|aspirin|antibiotic|statin|lisinopril|amlodipine",
     [("get_active_medications", {}), ("get_allergies", {})]),
    (r"allerg|react|peanut|penicillin|hives|rash|itch",
     [("get_allergies", {})]),
    (r"condition|diagnos|history|hypertension|diabet|prediabet|asthma|problem list|chronic",
     [("get_conditions", {})]),
    (r"vaccin|immuni|shot|booster|flu shot",
     [("get_immunizations", {})]),
    (r"check-?in|last time|earlier|before|trend|history of (?:my )?pain|getting (?:better|worse)",
     [("get_symptom_history", {})]),
    (r"upload|report|pdf|document|scan",
     [("get_uploaded_documents", {}), ("get_recent_labs", {})]),
    (r"pain|hurt|ache|sore|discomfort|sick|unwell|dizz|nause|tired|fatigue|cough|headache|symptom",
     [("get_conditions", {}), ("get_active_medications", {}), ("get_allergies", {})]),
    (r"how am i|overall|summary|summari[sz]e|my health|everything|overview",
     [("get_conditions", {}), ("get_vitals", {}), ("get_recent_labs", {"abnormal_only": True}), ("get_active_medications", {})]),
]


def heuristic_plan(text: str) -> list[dict]:
    plan: dict[str, dict] = {}
    for pattern, calls in ROUTES:
        if re.search(pattern, text, re.I):
            for name, args in calls:
                plan.setdefault(name, args)
    return [{"name": n, "args": a} for n, a in plan.items()]


def parse_tool_json(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        try:  # common small-model slip: single quotes / trailing commas
            data = json.loads(re.sub(r",\s*([}\]])", r"\1", m.group(0).replace("'", '"')))
        except json.JSONDecodeError:
            return []
    calls = data.get("tools") or data.get("tool_calls") or []
    out = []
    for c in calls if isinstance(calls, list) else []:
        if isinstance(c, str):
            c = {"name": c}
        if isinstance(c, dict) and c.get("name") in ft.TOOLS and c["name"] != "log_symptom_checkin":
            out.append({"name": c["name"], "args": c.get("args") or c.get("arguments") or {}})
    return out


def compact(obj: Any, limit: int = 2500) -> str:
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return s if len(s) <= limit else s[:limit] + "…(truncated)"


def history_text(history: list[dict], n: int = 6) -> str:
    lines = []
    for m in history[-n:]:
        content = m.get("content") if isinstance(m.get("content"), str) else ""
        lines.append(f"{m.get('role', 'user').upper()}: {content[:400]}")
    return "\n".join(lines)


async def plan_tools(question: str, history: list[dict], overview: dict, gathered: dict[str, Any], round_no: int) -> list[dict]:
    have = ", ".join(gathered) or "nothing yet"
    prompt = (
        "You are the planning step of a medical-record navigation agent. Decide which record lookups are needed "
        "to answer the patient's latest message. Do not answer the patient.\n\n"
        f"RECORD OVERVIEW:\n{compact(overview, 1500)}\n\n"
        f"AVAILABLE TOOLS:\n{ft.tool_catalog()}\n\n"
        f"CONVERSATION SO FAR:\n{history_text(history)}\n\n"
        f"LATEST PATIENT MESSAGE: {question}\n\n"
        f"ALREADY FETCHED: {have}\n\n"
        'Reply with ONLY a JSON object, no prose, like {"tools":[{"name":"get_recent_labs","args":{"test_name":"A1c"}}]}. '
        + ('Use {"tools":[]} if no further lookups are needed.' if round_no > 1 else
           'Use {"tools":[]} for greetings or small talk.')
    )
    try:
        raw = await llm.complete([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=200)
        return parse_tool_json(raw)
    except Exception:
        return []


async def extract_facts(question: str, tool: str, result: dict) -> str:
    prompt = (
        f"Patient question: {question}\n\nRecord data from {tool}:\n{compact(result, 4000)}\n\n"
        "List the facts from this data that are relevant to the question, as short bullet points. Keep exact "
        "values, units, dates, and HIGH/LOW flags. Do not add advice or anything not in the data. "
        "If nothing is relevant, reply exactly: None relevant."
    )
    try:
        return await llm.complete([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=300)
    except Exception:
        return ""


def sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class ChatMessage(BaseModel):
    role: str
    content: str


class CheckIn(BaseModel):
    discomfort: int = Field(ge=0, le=10)
    location: str = ""
    symptoms: str = ""


class ChatRequest(BaseModel):
    message: str = ""
    history: list[ChatMessage] = []
    checkin: CheckIn | None = None


def checkin_text(c: CheckIn) -> str:
    parts = [f"My discomfort level right now is {c.discomfort}/10."]
    if c.location:
        parts.append(f"Location: {c.location}.")
    if c.symptoms:
        parts.append(f"Symptoms: {c.symptoms}.")
    return " ".join(parts)


async def run_agent(req: ChatRequest) -> AsyncIterator[str]:
    question = req.message.strip()
    if req.checkin:
        question = (checkin_text(req.checkin) + (" " + question if question else "")).strip()
    history = [m.model_dump() for m in req.history][-12:]

    # 0. Safety first: deterministic red-flag triage, independent of the model.
    t = triage.assess(question, req.checkin.discomfort if req.checkin else None,
                      req.checkin.location if req.checkin else "")
    if t.flagged:
        yield sse("triage", t.to_dict())

    yield sse("state", {"face": "thinking"})
    gathered: dict[str, Any] = {}
    facts: dict[str, str] = {}

    # Structured check-ins are always written to the record.
    if req.checkin:
        c = req.checkin
        res = ft.execute_tool("log_symptom_checkin", {"discomfort": c.discomfort, "location": c.location,
                                                      "symptoms": c.symptoms})
        yield sse("tool", {"name": "log_symptom_checkin", "label": ft.TOOLS["log_symptom_checkin"]["label"],
                           "args": c.model_dump(), "summary": f"Saved {c.discomfort}/10"})
        gathered["log_symptom_checkin"] = res
        gathered["get_symptom_history"] = ft.get_symptom_history(5)

    online = await llm.detect()
    if not online:
        yield sse("error", {"message": "I cannot reach my local brain. Please start Ollama (`ollama serve`) or LM "
                                       "Studio's server, and make sure a MedGemma model is loaded."})
        yield sse("state", {"face": "idle"})
        yield sse("done", {})
        return

    # 1. Discover what is in the record.
    overview = ft.get_record_overview()
    yield sse("step", {"label": "Looking at what is in your health record", "detail":
                       f"{sum(overview['resource_counts'].values())} FHIR resources"})

    # 2-4. Plan -> fetch -> extract facts, up to MAX_TOOL_ROUNDS.
    for round_no in range(1, MAX_TOOL_ROUNDS + 1):
        planned = await plan_tools(question, history, overview, gathered, round_no) if LLM_PLANNER else []
        if round_no == 1:  # union with keyword routing, so a weak plan never leaves the model blind
            for h in heuristic_plan(question + " " + (history[-1]["content"] if history else "")):
                if all(p["name"] != h["name"] for p in planned):
                    planned.append(h)
        planned = [p for p in planned if p["name"] not in gathered][:5]
        if not planned:
            break
        yield sse("step", {"label": f"Plan: {', '.join(p['name'] for p in planned)}", "detail": f"round {round_no}"})

        results = []
        for p in planned:
            res = ft.execute_tool(p["name"], p["args"])
            gathered[p["name"]] = res
            results.append((p, res))
            first = next(iter(res.values()), []) if isinstance(res, dict) else []
            yield sse("tool", {"name": p["name"], "label": ft.TOOLS[p["name"]]["label"], "args": p["args"],
                               "summary": f"{len(first)} item(s)" if isinstance(first, list) else "done"})

        if EXTRACT_FACTS:
            yield sse("step", {"label": "Picking out the key facts", "detail": f"{len(results)} result(s)"})
            extracted = [await extract_facts(question, p["name"], r) for p, r in results]
            for (p, _), f in zip(results, extracted):
                if f and "none relevant" not in f.lower():
                    facts[p["name"]] = f

        if MAX_TOOL_ROUNDS == 1:
            break

    # 5. Synthesize the answer.
    patient = ft.get_patient_summary()
    context_parts = [f"Patient: {patient['first_name']}, {patient['age']} y/o {patient['gender']}."]
    if facts:
        context_parts.append("KEY FACTS EXTRACTED FROM THE RECORD:\n" + "\n".join(f"[{k}]\n{v}" for k, v in facts.items()))
    if gathered:
        context_parts.append("RECORD DATA (JSON, from the patient's FHIR record):\n" + "\n".join(f"{k}: {compact(v, 1800)}" for k, v in gathered.items()))
    system = "\n\n".join(filter(None, [PERSONA, STYLE, "\n\n".join(context_parts), triage.guardrail_instruction(t)]))

    messages = [{"role": "system", "content": system}]
    messages += [{"role": m["role"], "content": m["content"]} for m in history]
    messages.append({"role": "user", "content": question})

    yield sse("state", {"face": "speaking"})
    buf, in_thought = "", False
    try:
        async for tok in llm.stream(gemma_safe(messages)):
            buf += tok
            if "<unused94>" in buf:
                in_thought = True
            if in_thought:
                if "<unused95>" in buf:
                    in_thought, buf = False, buf.split("<unused95>", 1)[1]
                else:
                    continue
            if buf and not re.search(r"<[a-z0-9]{0,8}$", buf):  # hold a possibly-split <unused94> tag
                yield sse("token", {"text": buf})
                buf = ""
        if buf and not in_thought:
            yield sse("token", {"text": buf})
    except Exception as exc:
        yield sse("error", {"message": f"Something went wrong while I was thinking: {exc}"})
    yield sse("done", {"facts": facts, "tools": list(gathered)})


# --------------------------------------------------------------------------- app
app = FastAPI(title="Baymax Local Health Companion")


@app.get("/api/health")
async def health():
    online = await llm.detect(force=True)
    stt = False
    try:
        import mlx_whisper  # noqa: F401
        stt = True
    except Exception:
        pass
    return {"llm_online": online, "base_url": llm.base_url, "model": llm.model, "models": llm.models,
            "local_stt": stt, "local_tts": bool(TTS_URL), "agent_mode": AGENT_MODE, "tool_rounds": MAX_TOOL_ROUNDS,
            "extract_facts": EXTRACT_FACTS, "llm_planner": LLM_PLANNER}


@app.get("/api/patient")
async def patient():
    return ft.sidebar_summary()


@app.post("/api/chat")
async def chat(req: ChatRequest):
    if not req.message.strip() and not req.checkin:
        raise HTTPException(400, "Empty message")
    return StreamingResponse(run_agent(req), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/triage")
async def triage_check(body: dict):
    return triage.assess(body.get("text", ""), body.get("discomfort"), body.get("location", "")).to_dict()


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    name = Path(file.filename or "upload").name
    data = await file.read()
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(413, "File too large (25 MB max)")
    ctype = file.content_type or ""
    lower = name.lower()

    # A FHIR bundle replaces the active patient record.
    if lower.endswith(".json"):
        try:
            ft.store.load_bundle(json.loads(data))
        except (ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(400, f"Not a valid FHIR bundle: {exc}") from exc
        return {"kind": "fhir", "message": "Loaded new FHIR patient record.", "patient": ft.get_patient_summary()}

    dest = ft.UPLOAD_DIR / f"{int(time.time())}_{name}"
    dest.write_bytes(data)

    if lower.endswith(".pdf") or ctype == "application/pdf":
        text = ft.extract_pdf_text(dest)
        labs = ft.extract_labs_from_text(text)
        if not labs and text.strip() and await llm.detect():
            labs = await llm_extract_labs(text=text)
        added = ft.add_lab_observations(labs, name)
        ft.add_document_reference(name, "application/pdf", text,
                                  f"Uploaded PDF lab report, {len(added)} result(s) extracted", dest)
        note = "" if text.strip() else " (no text layer found: scanned PDFs need OCR; try uploading a photo instead)"
        return {"kind": "pdf", "message": f"Read {name}: {len(added)} lab value(s) added{note}.", "labs": added}

    if ctype.startswith("image/") or lower.endswith((".png", ".jpg", ".jpeg", ".webp", ".heic")):
        labs, text = [], ""
        if await llm.detect():
            labs = await llm_extract_labs(image=data, mime=ctype or "image/png")
            text = "\n".join(f"{l.get('name')}: {l.get('value')} {l.get('unit', '')}" for l in labs)
        added = ft.add_lab_observations(labs, name)
        ft.add_document_reference(name, ctype or "image/*", text,
                                  f"Uploaded lab image, {len(added)} result(s) read by MedGemma vision", dest)
        msg = f"Read {name}: {len(added)} lab value(s) added." if added else \
            f"Saved {name}, but I could not read lab values from it (your model may not support images)."
        return {"kind": "image", "message": msg, "labs": added}

    raise HTTPException(415, "Please upload a PDF, an image, or a FHIR .json bundle")


async def llm_extract_labs(text: str = "", image: bytes | None = None, mime: str = "image/png") -> list[dict]:
    instruction = (
        "Extract every laboratory test result from this lab report. Reply with ONLY JSON: "
        '{"labs":[{"name":"LDL cholesterol","value":112,"unit":"mg/dL","low":0,"high":100,"flag":"H"}]}. '
        "Use numbers for value/low/high and omit fields you cannot see."
    )
    if image is not None:
        content: Any = [{"type": "text", "text": instruction},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(image).decode()}"}}]
    else:
        content = f"{instruction}\n\nREPORT TEXT:\n{text[:8000]}"
    try:
        raw = await llm.complete([{"role": "user", "content": content}], temperature=0.0, max_tokens=1200)
        m = re.search(r"\{.*\}", raw, re.S)
        labs = json.loads(m.group(0)).get("labs", []) if m else []
    except Exception:
        return []
    # map names to LOINC where we recognise them
    for lab in labs:
        for pat, loinc, _display, _unit in ft.LAB_PATTERNS:
            if re.fullmatch(rf"(?:{pat}).*", str(lab.get("name", "")), re.I):
                lab.setdefault("loinc", loinc)
                break
    return [l for l in labs if isinstance(l, dict) and "value" in l]


@app.post("/api/reset")
async def reset():
    ft.store.reset_to_sample()
    return {"ok": True}


@app.post("/api/transcribe")
async def transcribe(file: UploadFile = File(...)):
    """Local speech-to-text with mlx-whisper (optional: pip install -r requirements-voice.txt)."""
    try:
        import mlx_whisper
    except ImportError:
        raise HTTPException(501, "Local Whisper not installed") from None
    suffix = Path(file.filename or "audio.webm").suffix or ".webm"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(await file.read())
        path = tmp.name
    try:
        result = await asyncio.to_thread(mlx_whisper.transcribe, path, path_or_hf_repo=WHISPER_MODEL)
        return {"text": (result.get("text") or "").strip()}
    finally:
        os.unlink(path)


@app.post("/api/tts")
async def tts(body: dict):
    """Proxy to a local OpenAI-compatible TTS server (e.g. Kokoro-FastAPI). Optional."""
    if not TTS_URL:
        raise HTTPException(501, "No local TTS server configured (set TTS_URL)")
    payload = {"model": "kokoro", "input": body.get("text", "")[:4000], "voice": body.get("voice", TTS_VOICE),
               "response_format": "mp3", "speed": body.get("speed", 0.95)}
    async with httpx.AsyncClient(timeout=120) as c:
        r = await c.post(TTS_URL, json=payload)
    if r.status_code >= 400:
        raise HTTPException(502, f"TTS server error: {r.text[:200]}")
    return Response(r.content, media_type=r.headers.get("content-type", "audio/mpeg"))


@app.get("/")
async def index():
    return FileResponse(FRONTEND_DIR / "index.html")


app.mount("/", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.exception_handler(Exception)
async def unhandled(_, exc: Exception):
    return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=int(os.getenv("PORT", "8000")), reload=False)
