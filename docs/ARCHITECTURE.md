# Architecture

```mermaid
sequenceDiagram
    autonumber
    participant UI as Browser (frontend/app.js)
    participant API as FastAPI (main.py)
    participant TR as triage.py
    participant FT as fhir_tools.py
    participant LLM as MedGemma (Ollama / LM Studio)

    UI->>API: POST /api/chat {message | checkin, history}
    API->>TR: assess(text, discomfort, location)
    TR-->>API: level + reasons
    API-->>UI: event: triage (banner shows immediately)
    opt check-in
        API->>FT: log_symptom_checkin() → FHIR Observation
    end
    API->>FT: get_record_overview()
    alt AGENT_MODE=navigator
        API->>LLM: plan tools (JSON)
    end
    API->>FT: run tools (labs, meds, allergies, …)
    API-->>UI: event: step / tool (trace in chat)
    opt EXTRACT_FACTS
        API->>LLM: extract key facts per tool
    end
    API->>LLM: persona + facts + record data + guardrail, stream=true
    LLM-->>API: tokens
    API-->>UI: event: token … event: done
```

## Components

| File | Responsibility |
|---|---|
| `backend/main.py` | HTTP API, LLM client (auto-detection, `reasoning_effort`, single-generation semaphore), agent loop, uploads, voice proxies |
| `backend/fhir_tools.py` | `FHIRStore` (an in-memory index over one patient bundle, persisted to `data/patient_bundle.json`), tool functions, observation formatting, lab-report parsing |
| `backend/triage.py` | Deterministic red-flag rules with clause-scoped negation |
| `frontend/app.js` | SSE-over-fetch client, safe markdown renderer, sidebar, slider, uploads, STT/TTS |

## SSE events (`POST /api/chat`)

| Event | Payload | UI effect |
|---|---|---|
| `triage` | `{level, headline, reasons, categories}` | Urgent banner; face goes to `alert` |
| `state` | `{face}` | Face animation (`thinking` / `speaking` / `idle`) |
| `step` | `{label, detail}` | Line in the "Checking your health record" trace |
| `tool` | `{name, label, args, summary}` | Line in the trace |
| `token` | `{text}` | Appended to the reply |
| `error` | `{message}` | Reply shown as an error |
| `done` | `{facts, tools}` | End of turn |

## Other endpoints

`GET /api/health` · `GET /api/patient` · `POST /api/upload` (PDF / image / FHIR JSON) · `POST /api/triage` ·
`POST /api/reset` · `POST /api/transcribe` (mlx-whisper) · `POST /api/tts` (proxy to a local TTS server)

## Design decisions

- **Triage runs before, and independently of, the model.** A 4–8B model cannot be relied on to escalate
  consistently. The rules lean towards over-flagging.
- **Keyword routing is always merged into the plan.** In navigator mode, the model's JSON plan is merged
  with keyword routes, so a malformed plan never leaves the answer without data.
- **Facts plus raw data.** The final prompt gets both the extracted facts and compact raw tool output.
  If fact extraction drops something, the answer can still be grounded.
- **Thinking off.** Gemma-4-based MedGemma builds think by default. Over the OpenAI-compatible API that
  produces empty `content` until the token budget runs out, so `reasoning_effort: "none"` is sent. If a
  server rejects it with a 400, the request is retried once without it.
- **One generation at a time.** An `asyncio.Semaphore(1)` stops concurrent requests from piling up on the GPU.
