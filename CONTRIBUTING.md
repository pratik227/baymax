# Contributing to Baymax

Thank you for helping. A few ground rules come first, because this app talks about health.

## Ground rules

1. **Never commit real patient data.** Use synthetic data only (Synthea, or `scripts/generate_sample_fhir.py`).
   PRs that contain anything resembling real PHI will be closed and the history scrubbed.
2. **No cloud calls.** Baymax must work fully offline against `localhost`. Do not add CDNs, analytics,
   telemetry, or hosted APIs. Optional features that use the network must be opt-in and clearly labelled.
3. **Safety changes need tests.** Every change to `backend/triage.py` needs tests in `tests/test_triage.py`
   for both a phrasing that should be flagged and a negated or benign phrasing that should not.
   Prefer flagging too much over flagging too little.
4. **Keep it light.** Don't add model calls to the default (`lite`) path without a good reason. Many users run
   this on a laptop.

## Development setup

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest            # no model needed; the LLM is stubbed out
.venv/bin/ruff check .
./run.sh                    # needs Ollama or LM Studio with a MedGemma model for real chats
```

## Pull requests

- Keep PRs focused. Describe what changed, why, and how you tested it.
- Include screenshots for UI changes.
- Run `pytest` and `ruff check .` before pushing. CI runs both.
- The frontend is plain HTML/CSS/JS with no build step. Please keep it that way.

## Adding a FHIR tool

1. Write the function in `backend/fhir_tools.py`. Return small, JSON-serialisable dicts.
2. Register it in `TOOLS` with a one-line `description` (the planner reads it) and a friendly `label`
   (the UI shows it).
3. Add a keyword route in `ROUTES` in `backend/main.py` so `lite` mode can use it.
4. Add tests in `tests/test_fhir_tools.py`.
