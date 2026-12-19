#
# Copyright (c) 2026 Canonical Ltd.
#

import hashlib
import logging
import re

import requests_mock

from airbyte_cdk.models import FailureType, Status

from conftest import ENDPOINT, load_response, make_source, read_stream, sent_query


def records_of(output, stream):
    return [r.record.data for r in output.records if r.record.stream == stream]


def md5_key(*parts):
    return hashlib.md5("|".join(parts).encode()).hexdigest()


def without_id(records):
    return [{k: v for k, v in r.items() if k != "airbyte_unique_id"} for r in records]


def test_check_succeeds(config):
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("universities_page_1"))
        status = make_source(config).check(logger=logging.getLogger("test"), config=config)
    assert status.status == Status.SUCCEEDED


def test_universities_pages_by_entity_cursor(config):
    with requests_mock.Mocker() as m:
        m.get(
            ENDPOINT,
            [{"json": load_response("universities_page_1")}, {"json": load_response("universities_page_2")}],
        )
        output = read_stream(config, "universities")
        history = m.request_history

    # page_size=2: the first page has 2 entities, the second only 1, so paging stops.
    assert len(history) == 2
    first, second = sent_query(history[0]), sent_query(history[1])
    assert "FILTER(STR(?wikidata_qid) >" not in first
    assert 'FILTER(STR(?wikidata_qid) > "http://www.wikidata.org/entity/Q2")' in second
    assert "LIMIT 2" in first and "OFFSET" not in first
    assert history[0].qs["timeout"] == ["60s"]
    assert history[0].headers["User-Agent"] == "canonical-airbyte-source-wikidata/0.1.0 (data-team@example.com)"
    assert history[0].headers["Accept"] == "application/sparql-results+json"

    records = records_of(output, "universities")
    assert [r["wikidata_qid"] for r in records] == ["Q1", "Q2", "Q3"]
    assert records[0] == {
        "wikidata_qid": "Q1",
        "label_en": "Alpha University",
        "country_qids": "Q39",
        "country_labels_en": "Switzerland",
        "websites": "https://alpha.example",
        "enwiki_url": "https://en.wikipedia.org/wiki/Alpha_University",
        "inception_date": "1996-01-01T00:00:00Z",
    }
    # Empty GROUP_CONCAT results become null.
    assert records[1].get("country_qids") is None and records[1].get("websites") is None


def test_single_short_page_makes_one_request(config):
    config = {**config, "page_size": 10}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("universities_page_1"))
        output = read_stream(config, "universities")
        assert m.call_count == 1
    assert len(records_of(output, "universities")) == 2


def test_empty_result_stops(config):
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("empty"))
        output = read_stream(config, "universities")
        assert m.call_count == 1
    assert records_of(output, "universities") == []


def test_claims_partition_by_type_and_property(config):
    config = {**config, "page_size": 10, "organization_types": ["Q783794", "Q43229"], "claim_properties": ["P17", "P571"]}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("claims"))
        output = read_stream(config, "organization_claims")
        queries = [sent_query(r) for r in m.request_history]

    partitions = sorted(
        (re.search(r"wdt:P31 wd:(Q\d+)", q).group(1), re.search(r" p:(P\d+) \?statement_id", q).group(1)) for q in queries
    )
    assert partitions == [("Q43229", "P17"), ("Q43229", "P571"), ("Q783794", "P17"), ("Q783794", "P571")]
    assert all("FILTER EXISTS { ?wikidata_qid wdt:P856 ?site }" in q for q in queries)

    records = records_of(output, "organization_claims")
    # Each partition returns 2 statements plus the batch summary row, which is dropped.
    assert len(records) == 8
    assert all(r["statement_id"] for r in records)
    assert not any("batch_max" in r or "batch_size" in r for r in records)
    assert {
        "airbyte_unique_id": md5_key("Q10-BBBB", "Q783794"),
        "wikidata_qid": "Q10",
        "statement_id": "Q10-BBBB",
        "value": "2001-01-01T00:00:00Z",
        "value_datatype": "dateTime",
        "rank": "PreferredRank",
        "direct_type_qid": "Q783794",
        "property_id": "P571",
    } in records
    item_claim = next(r for r in records if r["statement_id"] == "Q10-AAAA")
    assert item_claim["value"] == "Q30" and "value_datatype" not in item_claim


def test_quantities(config):
    config = {**config, "page_size": 10}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("quantities"))
        output = read_stream(config, "organization_quantities")
        query = sent_query(m.request_history[0])
    assert "psv:P2139 ?value_node" in query
    assert without_id(records_of(output, "organization_quantities")) == [
        {
            "wikidata_qid": "Q10",
            "statement_id": "Q10-CCCC",
            "amount": "2611891000.0",
            "unit_qid": "Q4917",
            "point_in_time": "2016-01-01T00:00:00Z",
            "rank": "NormalRank",
            "direct_type_qid": "Q783794",
            "property_id": "P2139",
        }
    ]


def test_names_render_languages_and_drop_empty_rows(config):
    config = {**config, "page_size": 10, "languages": ["en", "pt-br"]}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("names"))
        output = read_stream(config, "organization_names")
        query = sent_query(m.request_history[0])
    assert query.count('FILTER(LANG(?value) IN ("en", "pt-br"))') == 2
    records = records_of(output, "organization_names")
    assert [(r["name_kind"], r["language"], r["value"]) for r in records] == [
        ("label", "en", "Example Corp"),
        ("P1448", "cs", "Example Corporation s.r.o."),
    ]


def test_websites(config):
    config = {**config, "page_size": 10}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("websites"))
        output = read_stream(config, "organization_websites")
    assert without_id(records_of(output, "organization_websites")) == [
        {"wikidata_qid": "Q10", "website": "https://example.com/", "direct_type_qid": "Q783794"}
    ]


def test_list_defaults_apply_when_config_omits_them():
    config = {"contact": "data-team@example.com", "page_size": 10}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("websites"))
        read_stream(config, "organization_websites")
        types = sorted(re.search(r"wdt:P31 wd:(Q\d+)", sent_query(r)).group(1) for r in m.request_history)
    assert types == sorted(["Q4830453", "Q783794", "Q43229", "Q3918", "Q327333", "Q16917", "Q163740"])


def test_endpoint_url_override(config):
    config = {**config, "page_size": 10, "endpoint_url": "https://query.wikidata.org/sparql"}
    with requests_mock.Mocker() as m:
        m.get("https://query.wikidata.org/sparql", json=load_response("empty"))
        read_stream(config, "universities")
        assert m.call_count == 1


def test_bad_query_is_config_error_without_retry(config):
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, status_code=400, json={"errorType": "parse_error", "message": "Query parse error"})
        output = read_stream(config, "universities", expecting_exception=True)
        assert m.call_count == 1
    errors = [e.trace.error for e in output.errors]
    assert errors and errors[0].failure_type == FailureType.config_error
    assert "Wikidata rejected the SPARQL query" in errors[0].message


def test_rate_limit_is_retried(config):
    config = {**config, "page_size": 10}
    with requests_mock.Mocker() as m:
        m.get(
            ENDPOINT,
            [
                {"status_code": 429, "headers": {"Retry-After": "1"}, "json": {}},
                {"json": load_response("universities_page_1")},
            ],
        )
        output = read_stream(config, "universities")
        assert m.call_count == 2
    assert len(records_of(output, "universities")) == 2


def test_gateway_timeout_is_retried(config, mocker):
    mocker.patch("time.sleep")
    config = {**config, "page_size": 10}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, [{"status_code": 504, "json": {"errorType": "gateway_timeout"}}, {"json": load_response("empty")}])
        read_stream(config, "universities")
        assert m.call_count == 2


def test_organization_streams_page_by_batch_summary(config):
    # page_size=2: the first batch is full (batch_size 2), so a second request is
    # made from the batch's highest IRI; the second batch is empty, so paging stops.
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, [{"json": load_response("claims")}, {"json": load_response("claims_empty_batch")}])
        output = read_stream(config, "organization_claims")
        queries = [sent_query(r) for r in m.request_history]

    assert len(queries) == 2
    assert "FILTER(STR(?wikidata_qid) >" not in queries[0]
    # The cursor filter appears in both the summary and the facts subqueries.
    assert queries[1].count('FILTER(STR(?wikidata_qid) > "http://www.wikidata.org/entity/Q11")') == 2
    for query in queries:
        assert "(MAX(STR(?wikidata_qid)) AS ?batch_max)" in query
        assert "OPTIONAL" not in query
        assert "LIMIT 2" in query
    assert [r["statement_id"] for r in records_of(output, "organization_claims")] == ["Q10-AAAA", "Q10-BBBB"]


def test_batch_shorter_than_page_size_stops(config):
    config = {**config, "page_size": 3}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("websites"))
        read_stream(config, "organization_websites")
        assert m.call_count == 1


def test_unique_ids_follow_natural_keys(config):
    config = {**config, "page_size": 10}
    expected = {
        "organization_websites": lambda r: md5_key(r["wikidata_qid"], r["direct_type_qid"], r["website"]),
        "organization_names": lambda r: md5_key(
            r["wikidata_qid"], r["direct_type_qid"], r["name_kind"], r.get("language") or "", r["value"]
        ),
        "organization_claims": lambda r: md5_key(r["statement_id"], r["direct_type_qid"]),
        "organization_quantities": lambda r: md5_key(r["statement_id"], r["direct_type_qid"]),
    }
    fixtures = {
        "organization_websites": "websites",
        "organization_names": "names",
        "organization_claims": "claims",
        "organization_quantities": "quantities",
    }
    for stream, key in expected.items():
        with requests_mock.Mocker() as m:
            m.get(ENDPOINT, json=load_response(fixtures[stream]))
            records = records_of(read_stream(config, stream), stream)
        assert records, stream
        assert all(r["airbyte_unique_id"] == key(r) for r in records), stream
        assert len({r["airbyte_unique_id"] for r in records}) == len(records), stream


def test_same_statement_under_two_types_gets_two_ids(config):
    config = {**config, "page_size": 10, "organization_types": ["Q783794", "Q4830453"]}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("claims"))
        records = records_of(read_stream(config, "organization_claims"), "organization_claims")
    ids = {r["airbyte_unique_id"] for r in records if r["statement_id"] == "Q10-AAAA"}
    assert ids == {md5_key("Q10-AAAA", "Q783794"), md5_key("Q10-AAAA", "Q4830453")}


def test_primary_keys_in_catalog(config):
    catalog = make_source(config).discover(logger=logging.getLogger("test"), config=config)
    keys = {s.name: s.source_defined_primary_key for s in catalog.streams}
    assert keys == {
        "universities": [["wikidata_qid"]],
        "university_lifecycle_dates": [["statement_id"]],
        "organization_websites": [["airbyte_unique_id"]],
        "organization_names": [["airbyte_unique_id"]],
        "organization_claims": [["airbyte_unique_id"]],
        "organization_quantities": [["airbyte_unique_id"]],
    }


def test_university_lifecycle_dates_keep_every_date(config):
    config = {**config, "page_size": 10}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=load_response("lifecycle_dates"))
        output = read_stream(config, "university_lifecycle_dates")
        query = sent_query(m.request_history[0])
        assert m.call_count == 1

    assert "wdt:P31/wdt:P279* wd:Q3918" in query
    assert "p:P571 ?statement_id" in query and "p:P576 ?statement_id" in query
    assert "OPTIONAL" not in query
    records = records_of(output, "university_lifecycle_dates")
    # Both founding dates of Q1 are kept (not only the earliest); the summary row is dropped.
    assert [(r["wikidata_qid"], r["event_type"], r["event_date"][:10], r["date_precision"]) for r in records] == [
        ("Q1", "founded", "1905-01-01", "9"),
        ("Q1", "founded", "2026-03-15", "11"),
        ("Q3", "defunct", "2027-03-01", "11"),
    ]
    assert records[1]["rank"] == "PreferredRank" and records[1]["property_id"] == "P571"
    assert [r["statement_id"] for r in records] == ["Q1-F1", "Q1-F2", "Q3-D1"]
    assert not any("airbyte_unique_id" in r for r in records)


def test_numeric_looking_hash_stays_a_string(config):
    # md5("Q5985935-1426197D-0B2E-4408-AFAB-55682C8F0F72|Q4830453") is
    # 959580941777894792237417e6650418, which Jinja would otherwise turn into inf.
    response = {
        "head": {"vars": ["batch_max", "batch_size", "wikidata_qid", "statement_id", "value", "rank"]},
        "results": {
            "bindings": [
                {"batch_max": {"type": "literal", "value": "http://www.wikidata.org/entity/Q5985935"},
                 "batch_size": {"type": "literal", "value": "1"}},
                {"wikidata_qid": {"type": "uri", "value": "http://www.wikidata.org/entity/Q5985935"},
                 "statement_id": {"type": "uri",
                                  "value": "http://www.wikidata.org/entity/statement/Q5985935-1426197D-0B2E-4408-AFAB-55682C8F0F72"},
                 "value": {"type": "uri", "value": "http://www.wikidata.org/entity/Q35"},
                 "rank": {"type": "uri", "value": "http://wikiba.se/ontology#NormalRank"}},
            ]
        },
    }
    config = {**config, "page_size": 10, "organization_types": ["Q4830453"], "claim_properties": ["P159"]}
    with requests_mock.Mocker() as m:
        m.get(ENDPOINT, json=response)
        records = records_of(read_stream(config, "organization_claims"), "organization_claims")
    assert records[0]["airbyte_unique_id"] == "959580941777894792237417e6650418"
