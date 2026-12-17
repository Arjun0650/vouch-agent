"""Live smoke test for a running Vouch agent backend.

Start the server first:
    python -m uvicorn main:app --port 8100

Then run:
    python test_agent.py

This script only talks to the local FastAPI server. It never imports the LLM
module directly, uses no API key of its own, and handles connection/timeouts
gracefully instead of printing a raw traceback.
"""

from __future__ import annotations

from typing import Any, Dict, Optional
from urllib.parse import quote

import httpx

BASE_URL = "http://localhost:8100"
REQUEST_TIMEOUT = 180.0  # LLM inference can be slow; be generous here.
VENDOR = "ABC Traders"


def _url(path: str) -> str:
    return f"{BASE_URL}{path}"


def request(method: str, path: str, *, json_body: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Make an HTTP request and print its status code and body safely."""
    print(f"\n{method} {path}")
    try:
        response = httpx.request(
            method,
            _url(path),
            json=json_body,
            timeout=REQUEST_TIMEOUT,
        )
    except httpx.ConnectError:
        print("STATUS CODE: N/A")
        print(f"ERROR: Could not connect to {BASE_URL}. Is the server running?")
        return None
    except httpx.TimeoutException:
        print("STATUS CODE: N/A")
        print(f"ERROR: Request to {path} timed out after {REQUEST_TIMEOUT:.0f}s.")
        return None
    except httpx.HTTPError as exc:
        print("STATUS CODE: N/A")
        print(f"ERROR: HTTP failure: {type(exc).__name__}: {exc}")
        return None

    print(f"STATUS CODE: {response.status_code}")
    print(f"BODY: {response.text}")
    try:
        return response.json()
    except ValueError:
        return None


def chat(message: str) -> Optional[Dict[str, Any]]:
    print(f"\nUSER: {message}")
    data = request("POST", "/agent/chat", json_body={"message": message})
    if data is not None:
        print(f"INTENT: {data.get('intent')}")
        print(f"FLAGS: {data.get('flags')}")
        print(f"MEMORY_USED: {data.get('memory_used')}")
        print(f"REPLY: {data.get('reply')}")
    return data


def main() -> None:
    print("=" * 70)
    print("Vouch AI agent live smoke test")
    print("=" * 70)

    health = request("GET", "/health")
    if health is None:
        print("\nServer is not reachable. Start it with:")
        print("  python -m uvicorn main:app --port 8100")
        return

    # Clean slate for the demo (does not delete the database).
    encoded_vendor = quote(VENDOR)
    request("POST", f"/memory/reset/{encoded_vendor}")

    # TEST 1: invoice from ABC Traders (no memories yet).
    chat(
        "Check invoice ABC/2026/101 from ABC Traders (GSTIN 27AABCA1234F1Z5): "
        "taxable amount 10000, GST 18%, tax amount 1800, total 11800."
    )

    # TEST 2: teach the agent a correction about ABC Traders.
    chat("Remember for ABC Traders: always double-check freight charges before approving.")

    # TEST 3: another invoice from ABC Traders.
    chat(
        "Check invoice ABC/2026/102 from ABC Traders (GSTIN 27AABCA1234F1Z5): "
        "taxable amount 20000, GST 18%, tax amount 3600, total 23600."
    )

    # TEST 4: verify the correction is recalled.
    request("GET", f"/memory/{encoded_vendor}")

    print("\n" + "=" * 70)
    print("Live smoke test complete.")
    print("=" * 70)


if __name__ == "__main__":
    main()
