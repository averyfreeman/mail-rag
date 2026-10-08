# Documentation development

Install the documentation dependencies and preview the site with `uv`:

```sh
uv sync --group docs --group test
uv run mkdocs serve
```

Build the static site with strict warnings before changing or publishing docs:

```sh
uv run mkdocs build --strict
```

The generated site goes to `site/`, which is ignored by Git. Python API pages use Google-style docstrings from `src/mail_rag/`. Use `$write-better` for prose and docstring edits, and keep examples aligned with current CLI help and implementation.

## Rebuild the terminal demo

The fixture script is deterministic and uses no credentials or network. Record it from the repository root with a fixed terminal size and locale:

```sh
LANG=C TERM=xterm-256color asciinema rec \
  --window-size 88x22 --overwrite --capture-env TERM \
  --command 'python3 demos/mock_sync.py' \
  docs/assets/mock-sync.cast
```

Keep the transcript in `docs/demos.md` aligned with the fixture output. The `.cast` file and PNG poster are checked-in source assets. Set the cast header timestamp to `0` after recording so a regenerated demo does not include the capture time.
