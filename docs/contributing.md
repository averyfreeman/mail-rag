# Documentation development

The documentation site is an Astro Starlight project in `docs-site/`. The Markdown pages in `docs/` are the source for the guides; the Python API reference is generated from public docstrings in `src/mail_rag/` at build time.

Install the site dependencies and preview the site locally:

```sh
cd docs-site
npm install
npm run dev
```

Build the site:

```sh
cd docs-site
npm run build
```

`npm run build` first runs `scripts/sync-content.mjs`, which copies the guide pages from `docs/` into the Starlight content directory, rewrites internal links for the `/mail-rag/` base path, copies `docs/assets/` into `public/assets/`, and generates `reference/` pages from the Python docstrings. The built site goes to `docs-site/dist/`, which is ignored by Git.

The site uses the `starlight-theme-dracula` plugin. Keep `site` and `base` in `docs-site/astro.config.mjs` aligned with the GitHub Pages URL.

Python API pages use Google-style docstrings from `src/mail_rag/`. Use `$write-better` for prose and docstring edits, and keep examples aligned with current CLI help and implementation.

## Rebuild the terminal demo

The fixture script is deterministic and uses no credentials or network. Record it from the repository root with a fixed terminal size and locale:

```sh
LANG=C TERM=xterm-256color asciinema rec \
  --window-size 88x22 --overwrite --capture-env TERM \
  --command 'python3 demos/mock_sync.py' \
  docs/assets/mock-sync.cast
```

Keep the transcript in `docs/demos.md` aligned with the fixture output. The `.cast` file and PNG poster are checked-in source assets. Set the cast header timestamp to `0` after recording so a regenerated demo does not include the capture time.
