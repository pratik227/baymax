# Changelog

## [0.2.0] - 2026-12-09

### Changed
- **Python 3.12 or newer is now required** (Python 3.10 is end-of-life; FastAPI 0.165+ and uvicorn 0.55+ need 3.11+).
- `run.sh` checks the Python version, picks 3.12+ automatically, and rebuilds an outdated `.venv`.
- Dependencies: fastapi >= 0.165.2, uvicorn >= 0.55.0, httpx >= 0.29.0, pytest >= 9.2.0, mlx-whisper >= 0.4.3.
- CI tests on Python 3.12, 3.13 and 3.14. Actions: checkout, setup-python and setup-node moved to v7.

## [0.1.0] - 2026-12-09

### Added
- FastAPI backend with an OpenAI-compatible local LLM client (Ollama / LM Studio auto-detection).
- EHR-Navigator-style agent: discover → plan → fetch → extract → answer, streamed over SSE.
- FHIR tools: labs (with trends), vitals, medications, allergies, conditions, immunizations,
  symptom history, uploaded documents, symptom check-in logging.
- Rule-based triage guardrail with negation handling and an urgent-care banner.
- Baymax UI: animated face, 1–10 discomfort slider, record sidebar, drag-and-drop uploads.
- PDF lab parsing (pypdf + heuristics), image lab reading via MedGemma vision, FHIR bundle import.
- Optional voice: mlx-whisper STT, Kokoro or macOS system-voice TTS.
- Low-load defaults: `lite` agent mode, thinking disabled, one generation at a time.
- Synthetic Synthea-style sample patient, pytest suite, CI.
