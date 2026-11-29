# State of GEO

An open benchmark of how ready websites are for search and answer engines (backlog item B14).
**Dataset not yet collected.** This folder holds the method, the dataset schema and the
scripts that turn sweep reports into published tables. It holds no data, and nothing here is
a claim about the web.

- [methodology.md](methodology.md): sampling frame, opt-in, selection bias, licence, how
  collection and publication work.
- [dataset-schema.md](dataset-schema.md): every column of the CSV and JSON dataset and the
  summary tables.
- `scripts/state-of-geo/aggregate.py`: sweep reports in, dataset and summary tables out.
  Deterministic; tested against a hand-computed fixture.
- `scripts/state-of-geo/cost_comparison.py`: fills the
  [cost comparison page](../site/cost-comparison.html) from measured `omnirank track ai`
  run records. With no records every cell says "not measured yet".

```bash
python scripts/state-of-geo/aggregate.py --in collected/ --out publish/
python scripts/state-of-geo/cost_comparison.py --runs .omnirank/ai-runs/<run id>/
python scripts/state-of-geo/cost_comparison.py --check     # exit 1 if the page is stale
```
