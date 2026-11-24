"""Write docs/openapi.json from the FastAPI app (no server needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from basecognition.api.app import create_app  # noqa: E402
from basecognition.app import build_service  # noqa: E402
from basecognition.config import Config  # noqa: E402

app = create_app(build_service(Config(store=":memory:")))
(ROOT / "docs/openapi.json").write_text(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n")
print("wrote docs/openapi.json")
