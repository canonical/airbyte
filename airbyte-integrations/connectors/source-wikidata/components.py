#
# Copyright (c) 2026 Canonical Ltd.
#

from dataclasses import InitVar, dataclass
from typing import Any, Iterable, Mapping, MutableMapping

import requests

from airbyte_cdk.models import FailureType
from airbyte_cdk.sources.declarative.extractors.record_extractor import RecordExtractor
from airbyte_cdk.utils.traced_exception import AirbyteTracedException


# Longest prefix first: statement IRIs also start with the entity prefix.
IRI_PREFIXES = (
    "http://www.wikidata.org/entity/statement/",
    "http://www.wikidata.org/entity/",
    "http://wikiba.se/ontology#",
    "http://www.w3.org/2001/XMLSchema#",
)


def shorten(value: str) -> str:
    """Turn well-known Wikidata/XSD IRIs into their short IDs (Q42, P17, NormalRank, dateTime)."""
    for prefix in IRI_PREFIXES:
        if value.startswith(prefix):
            return value[len(prefix) :]
    return value


@dataclass
class SparqlBindingsExtractor(RecordExtractor):
    """Flatten SPARQL 1.1 JSON results into one flat record per binding.

    `{"q": {"type": "uri", "value": "http://www.wikidata.org/entity/Q42"}}` becomes
    `{"q": "Q42"}`. Wikidata and XSD IRIs are shortened; other IRIs (websites,
    Wikipedia URLs) and literals are kept as text. Empty strings become null, so
    empty GROUP_CONCAT results are null rather than "".
    """

    parameters: InitVar[Mapping[str, Any]]

    def extract_records(self, response: requests.Response) -> Iterable[MutableMapping[Any, Any]]:
        try:
            bindings = response.json()["results"]["bindings"]
        except (ValueError, KeyError, TypeError) as exc:
            raise AirbyteTracedException(
                message="Wikidata returned a response that is not SPARQL JSON results.",
                internal_message=f"Unparseable WDQS response (HTTP {response.status_code}): {exc}",
                failure_type=FailureType.system_error,
            ) from exc

        for binding in bindings:
            record: MutableMapping[str, Any] = {}
            for name, term in binding.items():
                value = term.get("value")
                if value is None or value == "":
                    record[name] = None
                elif term.get("type") == "uri":
                    record[name] = shorten(value)
                else:
                    record[name] = value
            yield record
