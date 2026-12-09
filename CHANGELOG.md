# Changelog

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
