# omnirank

Open-source SEO, AEO and GEO CLI: sweep a site, preview fixes, generate `llms.txt` [experimental] (not a ranking or citation lever) and `facts.json`.

Full documentation: https://github.com/bemoshiur/OmniRank

PyPI: not published yet. Install from git:

```bash
pip install "git+https://github.com/bemoshiur/OmniRank.git#subdirectory=scripts/py"
omnirank sweep https://example.com
```

Contributor note: `omnirank/schemas/omnirank.config.schema.json` is a packaged copy of the repo-root `schemas/omnirank.config.schema.json`; edit both (a test fails if they differ).
