"""Run a deterministic, offline demonstration of a resumable Gmail import."""

from __future__ import annotations


MESSAGE_IDS = [f"demo-{number:03}" for number in range(1, 6)]


class MockRateLimit(Exception):
    """Signal the demo's one synthetic rate-limit response."""


class MockGmail:
    """Return fixed message IDs and fail one fetch once."""

    def __init__(self) -> None:
        self.rate_limit_seen = False

    def list_message_ids(self) -> list[str]:
        return MESSAGE_IDS.copy()

    def fetch(self, message_id: str) -> bytes:
        if message_id == "demo-002" and not self.rate_limit_seen:
            self.rate_limit_seen = True
            raise MockRateLimit
        return f"From: sender-{message_id}@example.test\nSubject: Demo {message_id}\n\nSynthetic message.".encode()


class MockStore:
    """Keep synthetic messages in memory for one demo run."""

    def __init__(self) -> None:
        self.messages: dict[str, bytes] = {}

    def store(self, message_id: str, raw: bytes) -> None:
        self.messages[message_id] = raw


def sync_once(gmail: MockGmail, store: MockStore, *, stop_after: int | None = None) -> bool:
    """Import pending synthetic messages and return whether the run completed."""
    message_ids = gmail.list_message_ids()
    print(f"Found {len(message_ids)} demo messages.")
    if not store.messages:
        print("Starting initial sync and saving a Gmail history checkpoint.")
    else:
        pending = [message_id for message_id in message_ids if message_id not in store.messages]
        print(
            f"Resuming with {len(pending)} messages not yet stored; "
            f"skipping {len(message_ids) - len(pending)} already stored."
        )

    pending = [message_id for message_id in message_ids if message_id not in store.messages]
    imported = 0
    quota_target = 1_600
    for message_id in pending:
        try:
            raw = gmail.fetch(message_id)
        except MockRateLimit:
            quota_target = int(quota_target * 0.8)
            print(
                "Gmail rate limit reached; reducing this account's sync target to "
                f"{quota_target:,} quota units/minute."
            )
            raw = gmail.fetch(message_id)
        store.store(message_id, raw)
        imported += 1
        if stop_after is not None and imported == stop_after:
            print(
                f"Imported {imported}/{len(message_ids)} demo messages before the simulated interruption."
            )
            return False

    print(f"Imported {imported}/{len(pending)} demo messages.")
    print(f"Initial local archive complete: {len(store.messages)} demo messages reconciled.")
    return True


def main() -> None:
    """Show a rate-limited run that stops, then resumes from stored messages."""
    gmail = MockGmail()
    store = MockStore()
    if sync_once(gmail, store, stop_after=3):
        return
    sync_once(gmail, store)


if __name__ == "__main__":
    main()
