#
# Copyright (c) 2026 Canonical Ltd.
#

import pytest
import requests

from airbyte_cdk.utils.traced_exception import AirbyteTracedException
from components import SparqlBindingsExtractor, shorten


def make_response(body: str, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body.encode()
    return response


@pytest.mark.parametrize(
    "iri, expected",
    [
        ("http://www.wikidata.org/entity/Q42", "Q42"),
        ("http://www.wikidata.org/entity/P17", "P17"),
        ("http://www.wikidata.org/entity/statement/Q42-ABC-123", "Q42-ABC-123"),
        ("http://wikiba.se/ontology#PreferredRank", "PreferredRank"),
        ("http://www.w3.org/2001/XMLSchema#dateTime", "dateTime"),
        ("https://example.com/", "https://example.com/"),
        ("https://en.wikipedia.org/wiki/Example", "https://en.wikipedia.org/wiki/Example"),
    ],
)
def test_shorten(iri, expected):
    assert shorten(iri) == expected


def test_extractor_flattens_bindings():
    body = """{"head": {"vars": ["q", "label", "site", "n", "empty"]}, "results": {"bindings": [
        {"q": {"type": "uri", "value": "http://www.wikidata.org/entity/Q1"},
         "label": {"type": "literal", "value": "One", "xml:lang": "en"},
         "site": {"type": "uri", "value": "https://one.example/"},
         "n": {"type": "literal", "value": "5", "datatype": "http://www.w3.org/2001/XMLSchema#integer"},
         "empty": {"type": "literal", "value": ""}},
        {"q": {"type": "uri", "value": "http://www.wikidata.org/entity/Q2"}}
    ]}}"""
    records = list(SparqlBindingsExtractor(parameters={}).extract_records(make_response(body)))
    assert records == [
        {"q": "Q1", "label": "One", "site": "https://one.example/", "n": "5", "empty": None},
        {"q": "Q2"},
    ]


def test_extractor_handles_empty_results():
    body = '{"head": {"vars": ["q"]}, "results": {"bindings": []}}'
    assert list(SparqlBindingsExtractor(parameters={}).extract_records(make_response(body))) == []


@pytest.mark.parametrize("body", ["<html>Service unavailable</html>", '{"errorType": "parse_error"}', "[]"])
def test_extractor_rejects_non_sparql_results(body):
    with pytest.raises(AirbyteTracedException) as exc_info:
        list(SparqlBindingsExtractor(parameters={}).extract_records(make_response(body)))
    assert exc_info.value.failure_type.value == "system_error"
