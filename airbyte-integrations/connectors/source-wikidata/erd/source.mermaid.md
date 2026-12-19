```mermaid
---
title: source-wikidata streams (destination tables)
---
erDiagram
    universities {
        string wikidata_qid PK "Q-id of the university"
        string label_en "English label"
        string country_qids "country, semicolon-separated Q-ids"
        string country_labels_en "semicolon-separated English labels"
        string websites "official websites, space-separated"
        string enwiki_url "English Wikipedia article"
        string inception_date "earliest inception, ISO 8601"
        string dissolved_date "earliest dissolved/abolished date, ISO 8601"
    }

    university_lifecycle_dates {
        string statement_id PK "Wikidata statement ID"
        string wikidata_qid FK "university"
        string event_type "founded (inception) or defunct (dissolved)"
        string property_id "inception (P571) or dissolved (P576)"
        string event_date "ISO 8601"
        string date_precision "9 year, 10 month, 11 day"
        string rank "PreferredRank or NormalRank"
    }

    organization_websites {
        string airbyte_unique_id PK "md5(wikidata_qid|direct_type_qid|website)"
        string wikidata_qid "Q-id of the organization"
        string direct_type_qid "instance-of type it was read under"
        string website "official website URL"
    }

    organization_names {
        string airbyte_unique_id PK "md5(wikidata_qid|direct_type_qid|name_kind|language|value)"
        string wikidata_qid
        string direct_type_qid
        string name_kind "label, alias, native label (P1705), official name (P1448), short name (P1813)"
        string language "language code"
        string value "the name"
    }

    organization_claims {
        string airbyte_unique_id PK "md5(statement_id|direct_type_qid)"
        string statement_id "Wikidata statement ID"
        string wikidata_qid
        string direct_type_qid
        string property_id "e.g. country (P17), instance of (P31), LEI (P1278)"
        string value "Q-id or literal"
        string value_datatype "XSD type for literals, else null"
        string rank "PreferredRank or NormalRank"
    }

    organization_quantities {
        string airbyte_unique_id PK "md5(statement_id|direct_type_qid)"
        string statement_id "Wikidata statement ID"
        string wikidata_qid
        string direct_type_qid
        string property_id "total revenue (P2139) or employees (P1128)"
        string amount "decimal as text"
        string unit_qid "currency Q-id; Q199 means no unit"
        string point_in_time "earliest point in time, ISO 8601"
        string rank "PreferredRank or NormalRank"
    }

    universities ||--o{ university_lifecycle_dates : "wikidata_qid"
    organization_websites ||--o{ organization_names : "wikidata_qid + direct_type_qid"
    organization_websites ||--o{ organization_claims : "wikidata_qid + direct_type_qid"
    organization_websites ||--o{ organization_quantities : "wikidata_qid + direct_type_qid"
    universities |o..o{ organization_websites : "wikidata_qid (when the direct type is university)"
```

## Tables

| Table | Primary key | Grain |
| --- | --- | --- |
| `universities` | `wikidata_qid` | One row per university (any kind of university). |
| `university_lifecycle_dates` | `statement_id` | One row per inception (founding) or dissolution (closing) statement of a university. |
| `organization_websites` | `airbyte_unique_id` = md5(`wikidata_qid`\|`direct_type_qid`\|`website`) | One row per organization, type and official website. |
| `organization_names` | `airbyte_unique_id` = md5(`wikidata_qid`\|`direct_type_qid`\|`name_kind`\|`language`\|`value`) | One row per name (label, alias, native, official, short). |
| `organization_claims` | `airbyte_unique_id` = md5(`statement_id`\|`direct_type_qid`) | One row per statement of a configured property. |
| `organization_quantities` | `airbyte_unique_id` = md5(`statement_id`\|`direct_type_qid`) | One row per revenue or employee-count statement. |

## Notes

- **No organizations table.** Every organization stream has one row per fact.
  An organization is identified by (`wikidata_qid`, `direct_type_qid`). The
  connector only reads organizations that have a website, so each one has at
  least one row in `organization_websites`. That's why the diagram draws the
  relationships from that table.
- **Multiple types.** An organization with several direct instance-of types is read
  once per type, so it appears under each `direct_type_qid`.
- **Universities vs organizations.** `universities` includes every subclass of
  university (instance of any subclass of university), with or without a website. The
  organization streams include only direct instances of university that
  have a website. The two overlap, but neither contains the other. The dashed
  line marks that optional, non-identifying link.
- **Lifecycle dates.** `university_lifecycle_dates` has every founding and
  closing date per university, while `universities` keeps only the earliest
  of each. Use `date_precision` to tell exact dates from year-only ones
  (shown as 1 January).
- **Other Wikidata items.** Columns such as `value` (for item claims),
  `unit_qid`, `country_qids` and `property_id` hold Q-ids or P-ids of other
  Wikidata items, which aren't synced as tables.
- **Airbyte columns.** Every table also gets the standard Airbyte columns:
  `_airbyte_raw_id`, `_airbyte_extracted_at`, `_airbyte_meta` and
  `_airbyte_generation_id`.
