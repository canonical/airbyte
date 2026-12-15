# Copyright (c) 2026 Airbyte, Inc., all rights reserved.

"""Offline tests for the worksheet bulk-export streams.

They run the real manifest against mocked HTTP responses for the whole
asynchronous flow: create the export job, poll it, download the CSV file.
"""

from pathlib import Path
from typing import Any, Dict, List

import pytest
import requests_mock
import yaml
from components import NestRecordUnderData

from airbyte_cdk.models import ConfiguredAirbyteCatalog, SyncMode
from airbyte_cdk.sources.declarative.concurrent_declarative_source import ConcurrentDeclarativeSource
from airbyte_cdk.test.catalog_builder import CatalogBuilder
from airbyte_cdk.test.entrypoint_wrapper import read


MANIFEST = yaml.safe_load((Path(__file__).resolve().parent.parent / "manifest.yaml").read_text())
CONFIG = {"api_token": "test-token", "start_date": "2024-01-01"}
API = "https://api.captivateiq.com/ciq/v1"
DOWNLOAD_URL = "https://ciq-captivateiq-prd-app-downloads.s3.amazonaws.com/downloads/v1/abc/export.csv?Signature=sig&Expires=1"
CSV_BODY = "Unique ID,Amount,Renewal/Growth\nu-1,10.5,Growth\nu-2,,Renewal\n"


def _catalog(stream: str) -> ConfiguredAirbyteCatalog:
    return CatalogBuilder().with_stream(stream, SyncMode.full_refresh).build()


def _read(stream: str, config: Dict[str, Any] = CONFIG):
    catalog = _catalog(stream)
    source = ConcurrentDeclarativeSource(catalog=catalog, config=config, state=None, source_config=MANIFEST)
    return read(source, config, catalog)


def _mock_export(m: requests_mock.Mocker, list_path: str, export_path: str, final_status: str = "SUCCESS") -> None:
    m.get(f"{API}/{list_path}", json={"object": "list", "data": [{"id": "ws-1", "name": "Total Bookings"}]})
    m.post(
        f"{API}/{export_path}",
        status_code=202,
        json={"object": "job", "id": "job-1", "url": "/ciq/v1/jobs/job-1/", "status": "PENDING", "details": {}},
    )
    details: Dict[str, Any] = {"download_id": "d-1", "download_url": DOWNLOAD_URL} if final_status == "SUCCESS" else {}
    m.get(f"{API}/jobs/job-1/", json={"object": "job", "id": "job-1", "status": final_status, "details": details})
    m.get(DOWNLOAD_URL, text=CSV_BODY)


EXPECTED_RECORDS: List[Dict[str, Any]] = [
    {
        "data": {"Unique ID": "u-1", "Amount": "10.5", "Renewal/Growth": "Growth"},
        "parent_id": "ws-1",
    },
    {
        "data": {"Unique ID": "u-2", "Amount": "", "Renewal/Growth": "Renewal"},
        "parent_id": "ws-1",
    },
]


@pytest.mark.parametrize(
    "stream, list_path, export_path",
    [
        ("data-worksheet-records-export", "data-worksheets", "data-worksheets/ws-1/records/export/"),
        (
            "transformation-worksheet-records-export",
            "transformation-worksheets",
            "transformation-worksheets/ws-1/records/export/",
        ),
    ],
)
def test_export_stream_reads_all_columns(stream: str, list_path: str, export_path: str) -> None:
    with requests_mock.Mocker() as m:
        _mock_export(m, list_path, export_path)
        output = _read(stream)

        assert not output.errors, output.errors
        assert [r.record.data for r in output.records] == EXPECTED_RECORDS

        export_request = next(r for r in m.request_history if r.method == "POST")
        assert export_request.qs == {"export_format": ["csv"]}
        assert export_request.headers["Authorization"] == "Token test-token"

        # The download link is a pre-signed S3 URL: sending the API token with it
        # would leak the token to S3 and can make S3 reject the request.
        download_request = next(r for r in m.request_history if r.url == DOWNLOAD_URL)
        assert "Authorization" not in download_request.headers


def test_download_uses_link_fetched_right_before_download() -> None:
    """Links expire ~10 minutes after they are issued, and jobs can finish well
    before they are downloaded, so the link seen while polling must not be used."""
    expired_url = "https://ciq-captivateiq-prd-app-downloads.s3.amazonaws.com/downloads/v1/abc/export.csv?Signature=old&Expires=0"
    with requests_mock.Mocker() as m:
        _mock_export(m, "data-worksheets", "data-worksheets/ws-1/records/export/")
        m.get(
            f"{API}/jobs/job-1/",
            [
                {"json": {"id": "job-1", "status": "SUCCESS", "details": {"download_url": expired_url}}},
                {"json": {"id": "job-1", "status": "SUCCESS", "details": {"download_url": DOWNLOAD_URL}}},
            ],
        )
        m.get(expired_url, status_code=403, text="<Error><Code>AccessDenied</Code></Error>")
        output = _read("data-worksheet-records-export")

        assert not output.errors, output.errors
        assert [r.record.data for r in output.records] == EXPECTED_RECORDS
        assert not any(r.url == expired_url for r in m.request_history)


@pytest.mark.parametrize("status", ["FAILURE", "REVOKED", "REJECTED", "IGNORED"])
def test_failed_export_job_is_reported(status: str) -> None:
    with requests_mock.Mocker() as m:
        _mock_export(m, "data-worksheets", "data-worksheets/ws-1/records/export/", final_status=status)
        output = _read("data-worksheet-records-export")

        assert not output.records
        assert output.errors


def test_report_model_export_exports_each_worksheet_of_each_output() -> None:
    outputs = {
        "object": "list",
        "data": {
            "object": "list",
            "total_count": 1,
            "data": [
                {
                    "id": "out-1",
                    "report_model_id": "rm-1",
                    "report_model_name": "IFRS",
                    "period_date": "2025-12-31",
                    "is_locked": True,
                    "worksheets": [{"id": "ws-a", "name": "Cost Listing"}, {"id": "ws-b", "name": "JE Split"}],
                }
            ],
        },
    }
    with requests_mock.Mocker() as m:
        m.get(f"{API}/report-models/exports", json=outputs)

        def create_job(request, context):
            context.status_code = 202
            worksheet = request.json()["worksheet_uuid"]
            return {"object": "job", "id": f"job-{worksheet}", "status": "PENDING", "details": {}}

        m.post(f"{API}/report-models/export-worksheet/", json=create_job)
        for worksheet in ("ws-a", "ws-b"):
            url = f"https://ciq-captivateiq-prd-app-downloads.s3.amazonaws.com/{worksheet}.csv?Signature=sig"
            m.get(
                f"{API}/jobs/job-{worksheet}/",
                json={"id": f"job-{worksheet}", "status": "SUCCESS", "details": {"download_url": url}},
            )
            m.get(url, text=f"Plan Name,Amount\nplan-{worksheet},1\n")

        output = _read("report-model-worksheet-records-export", {**CONFIG, "report_model_names": ["IFRS"]})

        assert not output.errors, output.errors
        bodies = sorted((r.json() for r in m.request_history if r.method == "POST"), key=lambda b: b["worksheet_uuid"])
        # `reprocess` is not sent, so CaptivateIQ uses its default (false) and never recalculates.
        assert bodies == [
            {"report_model_uuid": "rm-1", "worksheet_uuid": "ws-a", "period_date": "2025-12-31"},
            {"report_model_uuid": "rm-1", "worksheet_uuid": "ws-b", "period_date": "2025-12-31"},
        ]
        records = sorted((r.record.data for r in output.records), key=lambda r: r["worksheet_id"])
        assert records == [
            {
                "data": {"Plan Name": "plan-ws-a", "Amount": "1"},
                "report_model_id": "rm-1",
                "report_model_name": "IFRS",
                "period_date": "2025-12-31",
                "is_locked": True,
                "worksheet_id": "ws-a",
                "worksheet_name": "Cost Listing",
            },
            {
                "data": {"Plan Name": "plan-ws-b", "Amount": "1"},
                "report_model_id": "rm-1",
                "report_model_name": "IFRS",
                "period_date": "2025-12-31",
                "is_locked": True,
                "worksheet_id": "ws-b",
                "worksheet_name": "JE Split",
            },
        ]


def test_nest_record_under_data_moves_every_column() -> None:
    record = {"Unique ID": "u-1", "data": "a column literally named data", "Amount": None}
    NestRecordUnderData().transform(record)
    assert record == {"data": {"Unique ID": "u-1", "data": "a column literally named data", "Amount": None}}


def _output(output_id: str, name: str, period_date: str, is_locked: bool) -> Dict[str, Any]:
    return {
        "id": output_id,
        "report_model_id": f"rm-{name}",
        "report_model_name": name,
        "period_date": period_date,
        "is_locked": is_locked,
        "worksheets": [{"id": f"ws-{output_id}", "name": "Sheet"}],
    }


FILTER_OUTPUTS = [
    _output("ifrs-2024", "IFRS", "2024-12-31", True),
    _output("ifrs-2025", "IFRS", "2025-12-31", True),
    _output("ifrs-2026", "IFRS", "2026-06-30", False),
    _output("mbo-2025", "MBO Performance", "2025-03-31", False),
    _output("sdr-2022", "SDR", "2022-03-31", False),
]


def _exported_worksheets(config: Dict[str, Any]):
    """Runs the report model stream and returns the worksheets an export was requested for."""
    with requests_mock.Mocker() as m:
        m.get(f"{API}/report-models/exports", json={"object": "list", "data": {"object": "list", "data": FILTER_OUTPUTS}})

        def create_job(request, context):
            context.status_code = 202
            return {"object": "job", "id": f"job-{request.json()['worksheet_uuid']}", "status": "PENDING", "details": {}}

        m.post(f"{API}/report-models/export-worksheet/", json=create_job)
        for output in FILTER_OUTPUTS:
            worksheet = output["worksheets"][0]["id"]
            url = f"https://ciq-captivateiq-prd-app-downloads.s3.amazonaws.com/{worksheet}.csv?Signature=sig"
            m.get(f"{API}/jobs/job-{worksheet}/", json={"id": f"job-{worksheet}", "status": "SUCCESS", "details": {"download_url": url}})
            m.get(url, text="Amount\n1\n")

        output = _read("report-model-worksheet-records-export", {**CONFIG, **config})
        assert not output.errors, output.errors
        exported = sorted(r.json()["worksheet_uuid"] for r in m.request_history if r.method == "POST")
        return exported, output


@pytest.mark.parametrize(
    "config, expected",
    [
        pytest.param({}, [], id="no names configured: nothing exported"),
        pytest.param({"report_model_names": ["IFRS"]}, ["ws-ifrs-2024", "ws-ifrs-2025", "ws-ifrs-2026"], id="names"),
        pytest.param(
            {"report_model_names": ["IFRS", "MBO Performance"], "report_model_from_period_date": "2025-03-31"},
            ["ws-ifrs-2025", "ws-ifrs-2026", "ws-mbo-2025"],
            id="from period date is inclusive",
        ),
        pytest.param({"report_model_names": ["IFRS"], "report_model_unlocked_only": True}, ["ws-ifrs-2026"], id="unlocked only"),
        pytest.param(
            {"report_model_names": ["IFRS", "SDR"], "report_model_from_period_date": "2025-01-01", "report_model_unlocked_only": True},
            ["ws-ifrs-2026"],
            id="all filters combined",
        ),
    ],
)
def test_report_model_filters(config: Dict[str, Any], expected: List[str]) -> None:
    exported, _ = _exported_worksheets(config)
    assert exported == expected


def test_unknown_report_model_name_is_logged() -> None:
    exported, output = _exported_worksheets({"report_model_names": ["IFRS", "Renamed Model"]})
    assert exported == ["ws-ifrs-2024", "ws-ifrs-2025", "ws-ifrs-2026"]
    assert any("Renamed Model" in log.log.message for log in output.logs)


def test_report_model_outputs_are_read_across_pages() -> None:
    """Outputs on every page are exported, and configured names are only reported
    as missing once the last page is read, so a name found on a later page isn't."""
    first_page = [_output("ifrs-2025", "IFRS", "2025-12-31", True)]
    second_page = [_output("mbo-2025", "MBO Performance", "2025-03-31", False)]
    next_url = f"{API}/report-models/exports?offset=100"
    with requests_mock.Mocker() as m:

        def list_outputs(request, context):
            if request.qs.get("offset") == ["100"]:
                return {"object": "list", "data": {"object": "list", "data": second_page}}
            return {"object": "list", "next": next_url, "data": {"object": "list", "data": first_page}}

        m.get(f"{API}/report-models/exports", json=list_outputs)

        def create_job(request, context):
            context.status_code = 202
            return {"object": "job", "id": f"job-{request.json()['worksheet_uuid']}", "status": "PENDING", "details": {}}

        m.post(f"{API}/report-models/export-worksheet/", json=create_job)
        for output in first_page + second_page:
            worksheet = output["worksheets"][0]["id"]
            url = f"https://ciq-captivateiq-prd-app-downloads.s3.amazonaws.com/{worksheet}.csv?Signature=sig"
            m.get(f"{API}/jobs/job-{worksheet}/", json={"id": f"job-{worksheet}", "status": "SUCCESS", "details": {"download_url": url}})
            m.get(url, text="Amount\n1\n")

        output = _read(
            "report-model-worksheet-records-export",
            {**CONFIG, "report_model_names": ["IFRS", "MBO Performance", "Renamed Model"]},
        )

        assert not output.errors, output.errors
        list_requests = [r for r in m.request_history if r.path.endswith("/report-models/exports")]
        assert len(list_requests) == 2
        exported = sorted(r.json()["worksheet_uuid"] for r in m.request_history if r.method == "POST")
        assert exported == ["ws-ifrs-2025", "ws-mbo-2025"]
        warnings = [log.log.message for log in output.logs if "No report model output matches" in log.log.message]
        assert warnings == ["No report model output matches these configured names: ['Renamed Model']"]
