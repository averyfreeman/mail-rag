# Terminal demo

This demo uses a synthetic mailbox and a mock Gmail service. It shows quota feedback, an interrupted initial import, and a resume that skips messages already stored. It does not connect to Gmail or PostgreSQL.

![Terminal demo poster showing a mocked rate-limited sync resume](assets/mock-sync.png)

[Download the asciinema recording](assets/mock-sync.cast) or read the transcript:

```text
$ python3 demos/mock_sync.py
Found 5 demo messages.
Starting initial sync and saving a Gmail history checkpoint.
Gmail rate limit reached; reducing this account's sync target to 1,280 quota units/minute.
Imported 3/5 demo messages before the simulated interruption.
Found 5 demo messages.
Resuming with 2 messages not yet stored; skipping 3 already stored.
Imported 2/2 demo messages.
Initial local archive complete: 5 demo messages reconciled.
```

The executable fixture lives in `demos/mock_sync.py`. See [documentation development](contributing.md) to rebuild the recording.
