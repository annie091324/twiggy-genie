import os
import sys
import tempfile
from pathlib import Path

import pytest

_tmp = tempfile.mkdtemp(prefix="twiggy-test-")
os.environ["TWIGGY_DB"] = os.path.join(_tmp, "test.db")
os.environ["LLM_API_KEY"] = ""          # tests never call an LLM
os.environ.pop("GROQ_API_KEY", None)
os.environ["SIM_STAGE_SECONDS"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def make_user(client):
    def _make(diet="veg", allergens=(), city="Bengaluru", budget=500):
        r = client.post("/api/eval/token", json={"diet": diet, "allergens": list(allergens),
                                                 "city": city, "budget": budget})
        assert r.status_code == 200
        tok = r.json()["token"]
        return {"Authorization": f"Bearer {tok}"}, tok
    return _make
