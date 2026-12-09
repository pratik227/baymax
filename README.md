<div align="center">

<img src="docs/baymax-mark.svg" width="96" alt="" />

# Baymax: a local personal healthcare companion

**A gentle health companion that reads your FHIR health record and talks to MedGemma, all on your Mac. No cloud.**

[![CI](https://github.com/pratik227/baymax/actions/workflows/ci.yml/badge.svg)](https://github.com/pratik227/baymax/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688?logo=fastapi&logoColor=white)
![MedGemma](https://img.shields.io/badge/model-MedGemma-4285F4?logo=google&logoColor=white)
![FHIR R4](https://img.shields.io/badge/FHIR-R4-E0565B)
![Apple Silicon](https://img.shields.io/badge/runs%20on-Apple%20Silicon-000000?logo=apple&logoColor=white)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

<img src="docs/screenshot-home.png" alt="Baymax home screen: animated face, patient record sidebar, suggested questions" width="900" />

</div>

> [!IMPORTANT]
> **Baymax is not a medical device and does not give medical advice.** It helps you understand your own
> records and decide when to seek care. For diagnosis, talk to a licensed clinician. **In an emergency, call 911**
> (or your local emergency number).

## Why

Health questions are personal, and so is health data. Baymax runs a medical language model
([MedGemma](https://developers.google.com/health-ai-developer-foundations/medgemma)) on your own machine
through Ollama or LM Studio. It reads your record in the standard **FHIR** format, and it looks up your
labs, medications and allergies **before** it answers. Nothing leaves `localhost`.

## Features

- 🩺 **Record-aware answers.** An agent loop modelled on Google's
  [EHR Navigator](https://huggingface.co/spaces/google/ehr-navigator-agent-with-medgemma) looks up the
  relevant parts of the FHIR record (labs with trends, vitals, medications, allergies, conditions) and
  answers in plain language. The chat shows each lookup it made.
- 🚨 **Triage guardrail.** Rule-based red-flag detection runs *before* the model: chest pain, severe
  breathlessness, stroke signs, anaphylaxis, heavy bleeding, overdose, self-harm. A hit immediately shows
  an urgent-care banner with a call button. It handles negation ("no chest pain" is not flagged).
- 🎚️ **1–10 discomfort check-ins.** A slider with body location and notes. Each check-in is saved to the
  record as a FHIR `Observation` (LOINC 72514-3).
- 📄 **Lab report uploads.** Drop in a PDF (text is parsed into FHIR Observations), a photo (read by
  MedGemma vision), or a whole FHIR `.json` bundle (for example, any Synthea patient).
- 🤖 **The face.** A blinking two-circle face that scans while thinking, pulses while listening, and bobs
  while speaking.
- 🎙️ **Optional voice.** On-device speech-to-text with `mlx-whisper`. Replies are spoken with macOS
  system voices or a local Kokoro TTS server.
- 🔒 **Private by design.** Binds to `127.0.0.1`, uses no CDNs or analytics, and keeps all data in `data/`.

<div align="center">
<img src="docs/screenshot-checkin-triage.png" alt="Discomfort slider at 7/10 for chest, with the emergency banner shown" width="900" />
<br /><sub>A 7/10 chest check-in triggers the emergency banner before the model says anything.</sub>
</div>

## Quick start

Requires macOS on Apple Silicon (Linux works too), Python 3.10+, and [Ollama](https://ollama.com) or
[LM Studio](https://lmstudio.ai).

```bash
# 1. Get a MedGemma model
ollama pull medgemma2            # any model with "medgemma" in its name is auto-detected

# 2. Clone and run
git clone https://github.com/pratik227/baymax.git && cd baymax
./run.sh                         # first run creates .venv and installs dependencies

# 3. Open the app
open http://127.0.0.1:8000
```

The app ships with a synthetic patient, so it works straight away. LM Studio users: load a MedGemma
build and click **Developer → Start Server** (port 1234). Baymax finds it automatically.

<details>
<summary><b>Manual setup (without <code>run.sh</code>)</b></summary>

```bash
brew install python@3.12
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cd backend && uvicorn main:app --host 127.0.0.1 --port 8000
```
</details>

## How it works

```mermaid
flowchart LR
    U([Patient message<br/>or 1–10 check-in]) --> T{Triage rules}
    T -- red flag --> B[[Urgent-care banner]]
    T --> D[Discover:<br/>what's in the record]
    D --> P[Plan:<br/>which lookups?]
    P --> F[Fetch:<br/>FHIR tools]
    F -->|navigator mode| X[Extract key facts]
    X -->|need more?| P
    F --> A[Answer:<br/>MedGemma, Baymax voice]
    X --> A
    A --> S([Streamed reply])
    R[(FHIR bundle<br/>data/)] <--> F
```

1. **Triage.** `triage.py` checks the message against red-flag rules. A hit is streamed to the UI first,
   and the model is told to lead with emergency guidance.
2. **Discover → Plan → Fetch.** The agent sees an overview of the record, then picks tools: keyword
   routing in `lite` mode, or MedGemma JSON planning in `navigator` mode.
3. **Extract** (navigator mode only). MedGemma picks out the relevant facts from each tool result, and may
   request a second round.
4. **Answer.** One streamed reply, grounded in the facts and the record data.

| Tool | Returns |
|---|---|
| `get_recent_labs` | Labs with reference ranges, HIGH/LOW flags and the previous two values |
| `get_vitals` | Blood pressure, heart rate, SpO₂, temperature, weight, BMI |
| `get_active_medications` | Current medications and dosing instructions |
| `get_allergies` | Substances, reactions, severity, criticality |
| `get_conditions` | Problem list |
| `get_immunizations` | Vaccine history |
| `get_symptom_history` | Previous 1–10 check-ins |
| `get_uploaded_documents` | Text of uploaded lab reports |
| `log_symptom_checkin` | Writes a check-in to the record |

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Performance: keeping your Mac cool

MedGemma 2 (8B) uses about **7.5 GB** of unified memory while loaded. The defaults keep load low:

| Setting | Default | What it does |
|---|---|---|
| `AGENT_MODE` | `lite` | One model call per message. `navigator` runs the full plan/extract loop (4–8 calls) for better grounding. |
| `LLM_REASONING_EFFORT` | `none` | Turns off MedGemma 2's "thinking". With it on, replies are about 5× slower and can come back **empty**. |
| `LLM_MAX_TOKENS` | `500` | Caps reply length. |
| *(built-in)* | | Only one generation runs at a time. Requests queue instead of stacking on the GPU. |

```bash
OLLAMA_KEEP_ALIVE=2m ollama serve   # unload the model 2 minutes after the last message
ollama stop medgemma2               # free the memory right now
AGENT_MODE=navigator ./run.sh       # full EHR-Navigator loop
```

<details>
<summary><b>All configuration options</b></summary>

| Variable | Default |
|---|---|
| `LLM_BASE_URL` | auto: `http://localhost:11434/v1` (Ollama), then `http://localhost:1234/v1` (LM Studio) |
| `LLM_MODEL` | auto: first model whose name contains `medgemma` |
| `LLM_TEMPERATURE` | `0.4` |
| `LLM_REASONING_EFFORT` | `none` (set it to an empty string to omit the parameter) |
| `LLM_MAX_TOKENS` | `500` |
| `AGENT_MODE` | `lite` (or `navigator`) |
| `MAX_TOOL_ROUNDS` / `EXTRACT_FACTS` / `LLM_PLANNER` | follow `AGENT_MODE`; can be set individually |
| `TTS_URL` / `TTS_VOICE` | unset / `am_michael` |
| `WHISPER_MODEL` | `mlx-community/whisper-small.en-mlx` |
| `BAYMAX_DATA_DIR` | `./data` |
| `PORT` | `8000` |
</details>

## Voice (optional)

| | Fully local option | Fallback |
|---|---|---|
| **Speech to text** | `brew install ffmpeg && .venv/bin/pip install -r requirements-voice.txt` (mlx-whisper on the Apple GPU; the weights download once) | Browser Web Speech API. **In Chrome this sends audio to Google**, so Baymax asks first. |
| **Text to speech** | [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) + `TTS_URL=http://localhost:8880/v1/audio/speech ./run.sh` | macOS system voices (on-device) |

## Using your own records

- **FHIR:** drop a FHIR R4 `Bundle` `.json` on the sidebar. It replaces the active patient. Synthea output
  works as is. Export from a patient portal where one is offered (for example, Apple Health → Health Records).
- **PDF lab reports:** common analytes (lipids, A1c, glucose, CMP, CBC, TSH, vitamin D, …) are parsed into
  Observations. Scanned PDFs without a text layer need OCR, so upload a photo instead.
- **Reset:** "Reset to sample patient" in the sidebar, or delete `data/`.

## Project structure

```
├── backend/
│   ├── main.py              # FastAPI app, LLM client, agent loop, SSE streaming, uploads, voice
│   ├── fhir_tools.py        # FHIR store, tool functions, lab parsing
│   ├── triage.py            # red-flag guardrail
│   └── sample_fhir.json     # synthetic Synthea-style patient (107 resources)
├── frontend/                # index.html, styles.css, app.js (vanilla, no build step)
├── tests/                   # pytest suite (no model needed)
├── scripts/generate_sample_fhir.py
├── docs/                    # architecture notes, screenshots
├── run.sh
└── requirements*.txt
```

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest          # 47 tests, under 1 s, no LLM needed (the model is stubbed out)
.venv/bin/ruff check .
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Changes to the triage rules need tests for both a positive and a
negated phrasing.

## Roadmap

- [ ] OCR for scanned PDFs (Apple Vision framework via `ocrmac`)
- [ ] SMART on FHIR import from patient portals
- [ ] Lab trend charts in the sidebar
- [ ] Medication–NSAID / allergy interaction checks as deterministic rules
- [ ] Multilingual triage rules

## Acknowledgements

- [MedGemma](https://developers.google.com/health-ai-developer-foundations/medgemma) by Google, used under
  the [Health AI Developer Foundations terms](https://developers.google.com/health-ai-developer-foundations/terms).
- The [EHR Navigator agent](https://huggingface.co/spaces/google/ehr-navigator-agent-with-medgemma) demo,
  for the discover → plan → fetch → extract → answer pattern.
- [Synthea](https://github.com/synthetichealth/synthea), for the format of the synthetic patient data.

## License and disclaimer

The code is released under the [MIT License](LICENSE). Model weights are covered by their own licenses.

"Baymax" refers to the healthcare companion character from Disney's *Big Hero 6*, which inspired this
project. This is an independent, non-commercial fan project. It is not affiliated with or endorsed by
Disney, and it uses no Disney artwork. All patient data in this repository is synthetic.

This software is provided for educational and personal use. It is not a medical device, has not been
clinically validated, and must not be relied on for diagnosis or treatment decisions.
