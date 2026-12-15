# Contributing to source-wikidata

## Overview

Manifest-only connector for the Wikidata Query Service (SPARQL). All behaviour
is in `manifest.yaml`; `components.py` only flattens SPARQL JSON bindings into
flat records. Read the README's "How paging works" section before changing
any query: every organization query must keep the entity-batch subquery, the
`batch_max`/`batch_size` summary row and an inner (not `OPTIONAL`) fact join,
or paging breaks or queries time out. Time a changed query on the largest
type (`Q4830453`) before merging.

## Key files

| Path | Purpose |
| --- | --- |
| `manifest.yaml` | Spec, requester, paginator, streams and SPARQL queries. |
| `components.py` | `SparqlBindingsExtractor`. |
| `metadata.yaml` | Registry metadata, base image, versions. |
| `unit_tests/` | Pytest suite and `responses/` fixtures (own `pyproject.toml`). |
| `integration_tests/` | Sample/invalid configs, catalogs, expected `spec.json`. |
| `erd/source.dbml` | Stream model. |
| `Makefile` | Local build/run/test targets (`make help`). |

## Setup

```bash
uv tool install poetry==1.8.5
uv tool install poethepoet
poe install
make build
make config     # then set "contact" in secrets/config.json
```

## Secrets and test configuration

The source has no credentials. The only personal value is `contact`. Keep real
addresses in `secrets/config.json` (git-ignored); tracked files use
`<your-team-email>@example.com` or `data-team@example.com`.

## Validation sequence

| Step | Command | Expected |
| --- | --- | --- |
| Unit tests | `poe test-unit-tests` | All pass. |
| Spec | `make spec`, then `make gen-spec` if the spec changed | `contact` is the only required field. |
| Check | `make check` / `make check-invalid` | `SUCCEEDED` / `FAILED`. |
| Discover | `make discover` | 6 streams. |
| Read | `make read` | Records for every stream; no duplicate primary keys. |
| Acceptance | `make test` | Passes (calls live WDQS). |

To test a query change by hand, paste it into <https://query-next.wikidata.org/>
with the Jinja placeholders replaced.

## Pull request checklist

- [ ] Version bumped in `metadata.yaml` (`dockerImageTag`, `canonicalImageTag`)
      and in the `User-Agent` header in `manifest.yaml`.
- [ ] `integration_tests/spec.json` regenerated if the spec changed.
- [ ] Unit tests added or updated for any query, paging or schema change.
- [ ] README and `docs/integrations/sources/wikidata.md` updated.
- [ ] `erd/source.dbml` updated if streams or keys changed.
- [ ] No real email addresses or other secrets in tracked files.
- [ ] PR opened against `canonical/airbyte` `master`.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Check fails with "Wikidata rejected the SPARQL query (HTTP 400)" | Invalid ID or language in config, or a query syntax error after an edit. |
| Repeated 504 then failure | A query exceeds the 60 s WDQS limit. Check for `OPTIONAL`/`UNION` against the batch, then lower `page_size` or `num_workers`. |
| 429 responses | Over WDQS rate limits; another client may share the IP/User-Agent. |
| 403 or blocked | Missing or generic User-Agent; set `contact`. |
| A stream reads 0 records | A partition list in config is empty or wrong (the manifest falls back to defaults only when the key is missing or empty). |
| Counts differ slightly between syncs | Live data and WDQS replica lag; expected. |
