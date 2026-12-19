# Wikidata source

This is the repository for the Wikidata source connector, a manifest-only
(low-code) connector. It runs SPARQL queries against the
[Wikidata Query Service](https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/API)
(WDQS v2, QLever backend) and emits raw public facts about universities and
organizations. All data is CC0.

The connector extracts raw facts only. Derived values (lifecycle status,
founded/defunct events, hostname normalization, semicolon-separated lists) are
built downstream in dbt.

## Authentication

None. WDQS is anonymous. The connector sends a `User-Agent` of
`canonical-airbyte-source-wikidata/<version> (<contact>)`, as required by the
[Wikimedia User-Agent policy](https://meta.wikimedia.org/wiki/User-Agent_policy).
Clients without a contact can be blocked.

## Configuration

| Field | Required | Default | Description |
| --- | --- | --- | --- |
| `contact` | Yes | | Team email address or URL, sent in the `User-Agent`. |
| `endpoint_url` | No | `https://query-next.wikidata.org/sparql` | SPARQL endpoint. v1 (`query.wikidata.org`) degrades from February 2027 and closes in June 2027. |
| `organization_types` | No | `Q4830453`, `Q783794`, `Q43229`, `Q3918`, `Q327333`, `Q16917`, `Q163740` | Direct `P31` types for the organization streams (business, company, organization, university, government agency, hospital, nonprofit). |
| `claim_properties` | No | `P17`, `P159`, `P31`, `P452`, `P1454`, `P414`, `P571`, `P749`, `P355`, `P127`, `P1278`, `P5531`, `P946`, `P249`, `P2622`, `P1320`, `P4264`, `P6782` | Properties for `organization_claims`. |
| `quantity_properties` | No | `P2139` (revenue), `P1128` (employees) | Properties for `organization_quantities`. |
| `languages` | No | `en` | Languages for labels and aliases in `organization_names`. |
| `page_size` | No | `2500` | Entities per request (1–20000). |
| `num_workers` | No | `2` | Concurrent requests (1–4). More parallel queries make WDQS slower for each one. |

Look up any ID at `https://www.wikidata.org/wiki/Property:<P-id>` or
`https://www.wikidata.org/wiki/<Q-id>`.

## Streams

All streams are **full refresh**. WDQS has no reliable "modified since" filter
for these queries, so incremental sync isn't possible.

| Stream | Primary key | Partitioned by | Content |
| --- | --- | --- | --- |
| `universities` | `wikidata_qid` | | One row per university (`P31/P279*` of `Q3918`): English label, country QIDs and labels (`;`-separated), websites (space-separated), English Wikipedia URL, earliest inception and dissolution dates. |
| `university_lifecycle_dates` | `statement_id` | | One row per founding (`P571`) or dissolution (`P576`) statement of a university, with `event_type` (`founded`/`defunct`), date, Wikidata date precision (9 = year, 10 = month, 11 = day) and rank. Keeps every non-deprecated date, not only the earliest. Use this, not the `universities` dates, for lifecycle events. |
| `organization_websites` | `airbyte_unique_id` = md5(`wikidata_qid`\|`direct_type_qid`\|`website`) | type | Official websites (`P856`). |
| `organization_names` | `airbyte_unique_id` = md5(`wikidata_qid`\|`direct_type_qid`\|`name_kind`\|`language`\|`value`) | type | Labels and aliases in the configured languages; native (`P1705`), official (`P1448`) and short (`P1813`) names in any language. |
| `organization_claims` | `airbyte_unique_id` = md5(`statement_id`\|`direct_type_qid`) | type × property | One row per non-deprecated statement: value (QID or literal), XSD datatype, rank. |
| `organization_quantities` | `airbyte_unique_id` = md5(`statement_id`\|`direct_type_qid`) | type × property | Amount (decimal as text), unit QID (currency for revenue), earliest point in time (`P585`), rank. |

Streams use their natural key when it is a single column (`wikidata_qid`,
`statement_id`). The organization streams' natural keys span several columns,
so they get a surrogate key: `airbyte_unique_id` is the hex md5 of the natural
key parts joined with `|`,
with a missing part as an empty string. It is stable across syncs for the same
fact, so it can be used for joins and deduplicated sync modes. The natural key
columns are kept in every record. A fact whose key values change in Wikidata
(for example a renamed alias) gets a new ID; claims and quantities keep their
ID when only the value changes, because `statement_id` doesn't change.

Organization streams only include organizations that have an official website
(`P856`). An organization with several direct types appears once per type,
which is why `direct_type_qid` is part of the key hash.

Wikidata IRIs are shortened: `Q42`, `P17`, statement IDs without the IRI
prefix, ranks as `PreferredRank`/`NormalRank`, datatypes as `dateTime` etc.
"Unknown value" statements and deprecated statements are excluded. Dates are
returned as WDQS gives them (`1996-01-01T00:00:00Z`); a year-precision date
appears as 1 January.

## How paging works

WDQS serves live data, so `LIMIT`/`OFFSET` paging duplicates or skips rows
when Wikidata changes between two requests (observed while building this
connector). Each request therefore selects the next `page_size` entities whose
IRI sorts after the last one seen, and returns all of their facts. An entity is
always read whole, in one query.

- `universities` groups by entity, so the last row's IRI is the next cursor.
- Organization streams and `university_lifecycle_dates` join facts with an inner join. An `OPTIONAL` or
  `UNION` join against the batch makes WDQS choose a plan that is 10–50 times
  slower (for example `P31` on companies went from 1.3 s to over 60 s). Each
  response therefore also carries one summary row with the batch's highest
  IRI (`batch_max`) and size (`batch_size`), computed by its own subquery. The
  paginator reads it, and record filters drop it.

WDQS runs several replicas, which can be a few minutes apart. Two syncs run
back to back can differ slightly for recently edited entities.

## Errors and limits

| Response | Behaviour |
| --- | --- |
| 400 (`parse_error`) | Fails at once as a config error: usually an invalid ID or language in the config. |
| 429 | Retried; honours `Retry-After`. |
| 500, 502, 503, 504 (incl. query timeout) | Retried with exponential backoff, up to 5 times. |
| Response that isn't SPARQL JSON | Fails as a system error. |

WDQS limits anonymous clients to about 4 queries/s, 240/min and ~18 concurrent
queries, and stops each query after 60 s. With the default page size, pages
measured on 2026-12-14 take 1–2 s for organization streams and about 4 s for
universities. A sync of all streams for hospitals and companies (about 220k
rows) took under 5 minutes in a local Airbyte.

## Local development

### Build the image

```bash
make build                 # airbyte/source-wikidata:dev
```

### Configure

```bash
make config                # creates secrets/config.json (git-ignored)
```

Set `contact` in `secrets/config.json`. The sample config reads only hospitals
(`Q16917`) to keep runs short.

### Run

```bash
make spec
make check
make check-invalid         # expect FAILED
make discover
make read                  # prints record counts per stream
make read CATALOG=/work/integration_tests/universities_catalog.json
```

### Tests

```bash
uv tool install poetry==1.8.5
uv tool install poethepoet
poe install
poe test-unit-tests        # or: make unit-test
make test                  # acceptance tests, against live WDQS
```

Unit tests mock WDQS with `requests_mock` and fixtures in
`unit_tests/responses/`. They cover IRI shortening, paging, partitions, record
filters, config defaults and error handling. CI runs the unit tests only;
acceptance tests call the live service and are run locally.

## Adding data

### Add a property, organization type or language (config only)

No code change is needed. Add the ID to `claim_properties`,
`quantity_properties`, `organization_types` or `languages` in the source
config. Each new type or property becomes a new partition of the existing
streams, with the same columns. Every type × property pair costs
`ceil(organizations / page_size)` extra requests per sync, so check the
sync time after adding a type.

Use `quantity_properties` for properties whose values are amounts with units
(revenue, employees, area). Use `claim_properties` for everything else.

### Add a column to a stream

Columns come straight from the SPARQL query: the extractor emits every
variable in the `SELECT` clause as a column with the same name, so no mapping
code is needed.

1. **Add the variable to the query** in `manifest.yaml`, in both the
   `SELECT` list and the pattern. In organization streams and
   `university_lifecycle_dates`, add it **inside the facts branch** (the block
   after `UNION` that starts with the entity-batch subquery). Leave the
   summary subquery (`batch_max`, `batch_size`) unchanged.
2. **Keep the join inner.** Don't attach an `OPTIONAL` or `UNION` to the
   entity batch. It makes WDQS choose a plan 10–50 times slower and pushes
   queries past the 60-second limit (see "How paging works"). An `OPTIONAL`
   inside the facts branch, joined to a statement rather than to the batch, is
   fine; the `point_in_time` qualifier in `organization_quantities` is an
   example.
3. **Check the grain.** A variable with several values per row (for example a
   second qualifier) multiplies the rows. Either aggregate it (`MIN`,
   `SAMPLE`, `GROUP_CONCAT`, adding a `GROUP BY` as in
   `organization_quantities`) or make it part of the stream's key.
4. **Add it to the stream's schema** (`schema_loader`) as
   `["null", string]`, with a description. Values are always text; cast them
   in dbt.
5. **If it's part of the row's identity**, add it to the stream's
   `unique_id_*` definition, keeping the `|` separator and `value_type: string`.
   Changing a key changes every `airbyte_unique_id` in that stream.
6. **Test the query by hand** on the largest partition: paste it into
   <https://query-next.wikidata.org/> with the Jinja placeholders replaced,
   using type `Q4830453` (businesses, about 147k organizations), and check
   that it takes a few seconds, not tens.
7. **Update the tests and docs:** the fixture in `unit_tests/responses/` and
   the stream test, this README's stream table, `erd/source.dbml` and
   `erd/source.mermaid.md`. Run `poe test-unit-tests`, then `make read` on
   the sample config.
8. **Release:** bump the version (see below). After deploying, refresh the
   connection's schema in Airbyte so the new column is synced.

What the extractor does with values:

- Wikidata IRIs become short IDs (`Q42`, `P17`), statement IRIs become
  statement IDs, ranks become `PreferredRank`/`NormalRank`, and XSD datatypes
  become `dateTime`, `decimal` and so on. Other URLs are kept as they are.
- Empty strings become null, and null fields are left out of the record.
- Language tags on literals are dropped. Select `LANG(?x)` as its own
  variable if you need it, as `organization_names` does.
- "Unknown value" statements come back as `…/.well-known/genid/…` IRIs.
  Filter them out in the query, as the existing streams do.

### Add a stream

Copy the stream that matches the shape you need: `organization_claims` for
statements of an organization, `university_lifecycle_dates` for statements of
a university, or `organization_names` for several patterns joined with
`UNION`. Then add it to the `streams:` list, to
`integration_tests/configured_catalog.json`, and to the unit tests, README and
ERDs.

## Versioning and publishing

Canonical-owned connector. Bump `dockerImageTag` (semver) and keep
`canonicalImageTag` as `<dockerImageTag>-canonical-1.0.0`. The `User-Agent`
version in `manifest.yaml` must match `dockerImageTag`. On merge to `master`,
Canonical CD publishes `ghcr.io/canonical/airbyte/source-wikidata:<canonicalImageTag>`.

## Known limitations

### Paging and timeouts (manifest-only design)

- **No fallback when a query times out.** If a query exceeds WDQS's 60-second
  limit (HTTP 504), the connector retries the same query 5 times (backoff 5,
  10, 20, 40 and 80 s, about 2.5 minutes), then fails the stream. A manifest
  can't shrink the page and try again. Queries currently take 1–2 s, but a
  busy WDQS or a change to its query planner could still cause timeouts.
  The workarounds are a lower `page_size` or `num_workers`, or a custom
  paginator in `components.py`.
- **Failed queries aren't identified.** The error for a failed request
  doesn't say which organization type and property it was for. Reproduce
  the partition's query by hand to find it.
- **No per-request logs.** Airbyte's job log records when each stream starts
  and finishes and how many records it read, but not individual requests,
  pages or query times.
- **Query shape matters.** Paging depends on every organization query using
  the entity-batch subquery, the summary row and an inner fact join. An
  `OPTIONAL` against the batch slows WDQS by 10–50 times. `universities`
  still uses `OPTIONAL` joins; they take about 4 s per page today, but it's
  the same kind of query that timed out for organizations.

### Data consistency

- **Live data, several replicas.** WDQS serves live data from replicas that
  can be a few minutes apart. Consecutive syncs can differ slightly for
  recently edited entities. Each entity is always read whole in one query,
  so no entity is partial or duplicated.
- **Entities created during a sync.** An entity created mid-sync with a QID
  that sorts before the current cursor is missed, and picked up by the next
  sync.
- **Full refresh only.** WDQS has no reliable "modified since" filter, so
  every sync re-reads everything. With default settings a sync makes about
  3,000 requests and took 31.5 minutes for 3.0 million rows (2026-12-15,
  local Airbyte, `page_size` 2,500, 2 queries at a time). Most of the time
  is spent in `organization_claims` and `organization_quantities`.
- **Number-like strings in templates.** The CDK reads the result of every
  `{{ … }}` template as a Python value, so text that looks like a number can
  change type. An md5 hash such as `959580941777894792237417e6650418` became
  `inf`, and the destination stored null. Every hash field sets
  `value_type: string` to prevent this. Keep it on any new computed field.

### Content

- `universities` keeps only the earliest inception and dissolution date and
  one English Wikipedia URL per university. `university_lifecycle_dates` has
  every date.
- Only `wdt:` (best-rank) values are used for websites and the university
  fields. `organization_claims` keeps every non-deprecated statement.
- Year-only dates appear as 1 January (`2026-01-01T00:00:00Z`). Use
  `date_precision` in `university_lifecycle_dates` to tell them apart; the
  other streams don't carry precision.
- The v1 endpoint (`query.wikidata.org`) degrades from February 2027 and
  closes in June 2027. Queries are written for v2 (`query-next.wikidata.org`).
