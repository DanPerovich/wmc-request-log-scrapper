#!/usr/bin/env python3
"""
WireMock Cloud request log scraper.

Fetches request journal entries from a WireMock Cloud mock API and writes
them to date-partitioned JSONL files on disk. Designed to run on a schedule
(e.g. cron). Handles API pagination and deduplicates previously downloaded
requests using a local state file.
"""

import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

API_BASE = "https://api.wiremock.cloud"

API_KEY = os.environ.get("WMC_API_KEY", "")
MOCK_API_ID = os.environ.get("WMC_MOCK_API_ID", "")
OUTPUT_DIR = Path(os.environ.get("WMC_OUTPUT_DIR", "./logs"))
STATE_FILE = Path(os.environ.get("WMC_STATE_FILE", "./state.json"))
BATCH_SIZE = int(os.environ.get("WMC_BATCH_SIZE", "1000"))
DEDUP_WINDOW = int(os.environ.get("WMC_DEDUP_WINDOW", "2000"))
INITIAL_SINCE = os.environ.get("WMC_INITIAL_SINCE", "")


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------

def load_state() -> dict:
    """Load scraper state from disk, returning defaults when absent."""
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("Could not read state file, starting fresh: %s", exc)
    return {"since": INITIAL_SINCE or None, "seen_ids": []}


def save_state(state: dict) -> None:
    """Persist scraper state to disk atomically."""
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_FILE)


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------

def _session() -> requests.Session:
    if not API_KEY:
        log.error("WMC_API_KEY is not set")
        sys.exit(1)
    if not MOCK_API_ID:
        log.error("WMC_MOCK_API_ID is not set")
        sys.exit(1)

    session = requests.Session()
    session.headers.update({"Authorization": f"Token {API_KEY}"})
    return session


def fetch_page(session: requests.Session, since: str | None, limit: int) -> dict:
    """
    Fetch one page of request journal entries.

    The API sorts results newest-first and supports two query parameters:
      - limit:  maximum number of entries to return
      - since:  ISO 8601 datetime; only entries logged after this are returned

    https://docs.wiremock.io/api-reference/requests/get-all-requests-in-journal
    """
    url = f"{API_BASE}/v1/mock-apis/{MOCK_API_ID}/requests"
    params: dict[str, str] = {"limit": str(limit)}
    if since:
        params["since"] = since

    response = session.get(url, params=params, timeout=30)
    response.raise_for_status()
    return response.json()


# ---------------------------------------------------------------------------
# Pagination logic
# ---------------------------------------------------------------------------

def collect_new_requests(
    session: requests.Session,
    since: str | None,
    seen_ids: set[str],
) -> list[dict]:
    """
    Page through the request journal and return entries not yet downloaded.

    Pagination strategy
    -------------------
    The API has no offset/cursor parameter; it only supports a `since`
    timestamp.  Entries are returned newest-first.

    On each call we request up to BATCH_SIZE entries.  If we receive a full
    page (len == BATCH_SIZE) there may be more entries.  We advance `since`
    to the timestamp of the *oldest* entry in the batch (the last element,
    because the list is newest-first) so that the next call returns the next
    older window.

    Because advancing `since` to the exact timestamp of the boundary entry
    would *exclude* that entry from the next page (the parameter is
    exclusive), we keep track of seen IDs to deduplicate any overlap that
    might arise from entries sharing the same millisecond timestamp.

    On subsequent cron runs, `since` is set to the timestamp of the newest
    entry seen in the previous run, so only incremental records are fetched.
    We still deduplicate by ID to handle entries logged at the exact boundary
    timestamp.
    """
    all_new: list[dict] = []
    current_since = since
    page = 0

    while True:
        page += 1
        log.info(
            "Fetching page %d (since=%s, limit=%d)", page, current_since or "beginning", BATCH_SIZE
        )

        data = fetch_page(session, current_since, BATCH_SIZE)
        batch: list[dict] = data.get("requests", [])
        total_reported: int = data.get("meta", {}).get("total", 0)

        log.info("  API reports %d total; received %d in this page", total_reported, len(batch))

        if not batch:
            break

        new_in_page = 0
        for entry in batch:
            entry_id: str = entry["id"]
            if entry_id not in seen_ids:
                seen_ids.add(entry_id)
                all_new.append(entry)
                new_in_page += 1

        log.info("  %d new (not previously seen) entries in this page", new_in_page)

        # If we received fewer entries than the batch size, this is the last page.
        if len(batch) < BATCH_SIZE:
            break

        # Advance the window: the oldest entry in a newest-first list is last.
        # We set `since` to its loggedDateString so the next fetch skips
        # everything we have already received.  Entries at the exact boundary
        # timestamp will surface again and be filtered by seen_ids.
        oldest_in_batch = batch[-1]
        next_since: str = oldest_in_batch["request"]["loggedDateString"]

        if next_since == current_since:
            # All entries on this page share the same timestamp; we cannot
            # advance further without an offset parameter.  Warn and stop to
            # avoid an infinite loop.
            log.warning(
                "All entries on page %d share timestamp %s and the API offers "
                "no offset parameter.  Some entries at this exact timestamp "
                "may be unreachable.  Increase WMC_BATCH_SIZE to reduce the "
                "chance of this occurring.",
                page,
                current_since,
            )
            break

        current_since = next_since

    return all_new


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def write_entries(entries: list[dict]) -> None:
    """Append entries to a date-partitioned JSONL file under OUTPUT_DIR."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    output_file = OUTPUT_DIR / f"requests-{date_str}.jsonl"

    with output_file.open("a", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry) + "\n")

    log.info("Wrote %d entries to %s", len(entries), output_file)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    log.info("Starting WireMock Cloud request log scraper (mock API: %s)", MOCK_API_ID)

    state = load_state()
    seen_ids: set[str] = set(state.get("seen_ids", []))
    since: str | None = state.get("since") or None

    log.info("State: since=%s, %d previously seen IDs", since or "beginning", len(seen_ids))

    session = _session()

    new_entries = collect_new_requests(session, since, seen_ids)

    if not new_entries:
        log.info("No new entries found – nothing to write")
    else:
        write_entries(new_entries)

        # Advance `since` to the newest entry we received.
        # Entries are returned newest-first by the API, so new_entries[0] is
        # the most recent (we preserve that order in collect_new_requests).
        newest_entry = max(new_entries, key=lambda e: e["request"]["loggedDate"])
        state["since"] = newest_entry["request"]["loggedDateString"]
        log.info("Advancing since to %s", state["since"])

    # Trim the dedup window to avoid unbounded state growth.
    trimmed_ids = list(seen_ids)
    if len(trimmed_ids) > DEDUP_WINDOW:
        # Keep the most recently added IDs.  Because Python sets are unordered
        # we cannot truly track insertion order here; the trim is a best-effort
        # bound on state file size.  The `since` timestamp is the primary
        # mechanism for avoiding re-download.
        trimmed_ids = trimmed_ids[-DEDUP_WINDOW:]

    state["seen_ids"] = trimmed_ids
    save_state(state)
    log.info("State saved to %s", STATE_FILE)


if __name__ == "__main__":
    main()
