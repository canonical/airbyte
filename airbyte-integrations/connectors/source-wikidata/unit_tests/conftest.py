#
# Copyright (c) 2026 Canonical Ltd.
#

import json
import sys
from pathlib import Path
from typing import Any, List, Mapping, Optional
from urllib.parse import parse_qs, urlparse

import pytest

from airbyte_cdk.models import ConfiguredAirbyteCatalogSerializer
from airbyte_cdk.sources.declarative.yaml_declarative_source import YamlDeclarativeSource
from airbyte_cdk.test.entrypoint_wrapper import EntrypointOutput, read


CONNECTOR_DIR = Path(__file__).resolve().parent.parent
RESPONSES_DIR = Path(__file__).resolve().parent / "responses"
ENDPOINT = "https://query-next.wikidata.org/sparql"

# Make `components.py` importable as `components`, as in the runtime image.
sys.path.insert(0, str(CONNECTOR_DIR))


def load_response(name: str) -> Mapping[str, Any]:
    return json.loads((RESPONSES_DIR / f"{name}.json").read_text())


def make_source(config: Mapping[str, Any], streams: Optional[List[str]] = None) -> YamlDeclarativeSource:
    catalog = configured_catalog(streams) if streams else None
    return YamlDeclarativeSource(path_to_yaml=str(CONNECTOR_DIR / "manifest.yaml"), config=config, catalog=catalog)


def configured_catalog(streams: List[str]):
    return ConfiguredAirbyteCatalogSerializer.load(
        {
            "streams": [
                {
                    "stream": {"name": name, "json_schema": {}, "supported_sync_modes": ["full_refresh"]},
                    "sync_mode": "full_refresh",
                    "destination_sync_mode": "overwrite",
                }
                for name in streams
            ]
        }
    )


def read_stream(config: Mapping[str, Any], stream: str, expecting_exception: bool = False) -> EntrypointOutput:
    source = make_source(config, [stream])
    return read(source, config, configured_catalog([stream]), expecting_exception=expecting_exception)


def sent_query(request) -> str:
    # requests_mock lowercases `request.qs`; parse the URL to keep the query as sent.
    return parse_qs(urlparse(request.url).query)["query"][0]


@pytest.fixture
def config() -> Mapping[str, Any]:
    return {
        "contact": "data-team@example.com",
        "page_size": 2,
        "organization_types": ["Q783794"],
        "claim_properties": ["P17"],
        "quantity_properties": ["P2139"],
        "languages": ["en"],
    }
