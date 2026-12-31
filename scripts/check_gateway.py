"""Check each gateway policy with real requests (costs well under one US cent).

Uses temporary keys with tiny limits, so the applications' own budgets and rate
limits are untouched. The keys expire by themselves after 10 minutes. Requests go
through the app, exactly as the UI's do.
"""

import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from dotenv import dotenv_values  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import AppConfig, Settings  # noqa: E402
from app.main import create_app  # noqa: E402

URL = "http://localhost:4000"
APP = "customer-support"


def with_temporary_key(check, route=APP, **limits):
    """Run check(send) where send() posts one question using a key with these limits."""
    admin_key = dotenv_values(ROOT / ".env")["LITELLM_MASTER_KEY"]
    key = f"sk-check-{secrets.token_hex(16)}"
    body = {"key": key, "duration": "10m", "models": [APP, "backup", "broken-primary"], **limits}
    httpx.post(
        f"{URL}/key/generate",
        headers={"Authorization": f"Bearer {admin_key}"},
        json=body,
        timeout=30,
    ).raise_for_status()
    settings = Settings(f"{URL}/v1", {APP: AppConfig(route=route, api_key=key)})
    with TestClient(create_app(settings)) as client:
        return check(
            lambda: client.post("/api/chat", json={"application": APP, "message": "Say hi"})
        )


def summary(response):
    body = response.json()
    fields = {k: body.get(k) for k in ("model", "cost_usd", "fallback_used")}
    return f"{response.status_code}, {fields}"


def normal(send):
    response = send()
    passed = response.status_code == 200 and (response.json()["cost_usd"] or 0) > 0
    return passed, summary(response)


def rate_limit(send):
    responses = [send() for _ in range(3)]
    codes = [r.status_code for r in responses]
    retry_after = responses[-1].headers.get("retry-after")
    return codes == [200, 200, 429] and bool(retry_after), f"{codes}, Retry-After: {retry_after}"


def spend_limit(send):
    codes = [send().status_code]
    while codes[-1] == 200 and len(codes) < 6:  # cost is recorded just after a reply
        time.sleep(1)
        codes.append(send().status_code)
    return codes[0] == 200 and codes[-1] == 402, str(codes)


def fallback(send):
    response = send()
    passed = response.status_code == 200 and response.json()["fallback_used"] is True
    return passed, summary(response)


def no_access(send):
    code = send().status_code
    return code == 502, f"{code} (502 is how the app reports a refused model)"


CHECKS = {
    "Normal request succeeds and has a cost": (normal, {}),
    "Rate limit of 2/minute blocks the 3rd request": (rate_limit, {"rpm_limit": 2}),
    "Tiny budget is enforced with 402": (spend_limit, {"max_budget": 0.000001}),
    "Broken primary falls back to the backup": (fallback, {"route": "broken-primary"}),
    "Key cannot use a model it was not given": (no_access, {"models": ["backup"]}),
}


def run(item):
    name, (check, options) = item
    try:
        passed, detail = with_temporary_key(check, **options)
    except Exception as exc:
        passed, detail = False, repr(exc)
    return passed, f"{'PASS' if passed else 'FAIL'}  {name}: {detail}"


if __name__ == "__main__":
    with ThreadPoolExecutor(len(CHECKS)) as pool:
        results = list(pool.map(run, CHECKS.items()))
    print("\n".join(line for _, line in results))
    sys.exit(not all(passed for passed, _ in results))
