"""Test setup: isolate data in a temp dir and never touch a real LLM."""
import os
import sys
import tempfile
from pathlib import Path

# Must be set before fhir_tools is imported: keeps tests away from the real data/ folder.
os.environ.setdefault("BAYMAX_DATA_DIR", tempfile.mkdtemp(prefix="baymax-test-"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_record():
    import fhir_tools
    fhir_tools.store.reset_to_sample()
    yield
    fhir_tools.store.reset_to_sample()
