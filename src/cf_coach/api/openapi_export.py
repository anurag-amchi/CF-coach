"""Write the API's OpenAPI schema to frontend/openapi.json (slice 3c, decision #76).

The frontend's TypeScript types are generated from that file (`npm run gen:api` in
frontend/), so the browser code and the Pydantic models in contract.py can't drift apart.
tests/test_openapi_file.py fails when the committed file is older than the code.

    uv run python -m cf_coach.api.openapi_export
"""

import json
from pathlib import Path

from cf_coach.api.app import app

# src/cf_coach/api/openapi_export.py -> parents[3] is the repo root.
OPENAPI_FILE = Path(__file__).resolve().parents[3] / "frontend" / "openapi.json"


def openapi_text() -> str:
    """The schema as stable text: same code in, same bytes out (so git diffs stay small)."""
    return json.dumps(app.openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> None:
    OPENAPI_FILE.write_text(openapi_text(), encoding="utf-8")
    print(f"wrote {OPENAPI_FILE}")


if __name__ == "__main__":
    main()
