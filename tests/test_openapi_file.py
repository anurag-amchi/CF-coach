"""The committed frontend/openapi.json must match the code (decision #76)."""

from cf_coach.api.openapi_export import OPENAPI_FILE, openapi_text


def test_openapi_file_is_current():
    assert OPENAPI_FILE.exists(), "run: uv run python -m cf_coach.api.openapi_export"
    committed = OPENAPI_FILE.read_text(encoding="utf-8")
    assert committed == openapi_text(), (
        "frontend/openapi.json is out of date. Run "
        "`uv run python -m cf_coach.api.openapi_export`, then `npm run gen:api` in frontend/"
    )
