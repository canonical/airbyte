# Copyright (c) 2026 Airbyte, Inc., all rights reserved.

"""Offline tests for the worksheet bulk-export streams.

They run the real manifest against mocked HTTP responses for the whole
asynchronous flow: create the export job, poll it, download the CSV file.
"""

import json
import re
from pathlib import Path
from typing import Any, Dict, List

import jsonschema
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
                "export_type": "report_output",
                "report_model_id": "rm-1",
                "report_model_name": "IFRS",
                "period_date": "2025-12-31",
                "is_locked": True,
                "worksheet_id": "ws-a",
                "worksheet_name": "Cost Listing",
            },
            {
                "data": {"Plan Name": "plan-ws-b", "Amount": "1"},
                "export_type": "report_output",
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


# Report models configured by report model UUID and worksheet UUID (`report_models`),
# exported with the report model records export endpoint.
# Config values are checked against the spec before a read, so these are real UUIDs.
RM_IFRS = "aaaaaaaa-0000-4000-8000-000000000001"
RM_ROLLUP = "bbbbbbbb-0000-4000-8000-000000000002"
WS_COST = "aaaaaaaa-1111-4000-8000-000000000001"
WS_COST_Y1 = "aaaaaaaa-1111-4000-8000-000000000002"
WS_PAYOUT = "bbbbbbbb-1111-4000-8000-000000000001"
UNKNOWN_UUID = "cccccccc-0000-4000-8000-000000000003"

REPORT_MODELS = {
    RM_IFRS: {
        "object": "report_model",
        "id": RM_IFRS,
        "name": "IFRS",
        "type": "time_series",
        "worksheets": [
            {"object": "worksheet", "id": WS_COST, "name": "1. Cost Listing", "type": "x", "is_hidden": False, "columns": []},
            {"object": "worksheet", "id": WS_COST_Y1, "name": "Cost Listing Y-1", "type": "x", "is_hidden": False, "columns": []},
        ],
        # Not in date order, to check that periods are exported in order.
        "period_dates": [
            {"object": "period_date", "id": "p-3", "date": "2026-03-31"},
            {"object": "period_date", "id": "p-1", "date": "2025-06-30"},
            {"object": "period_date", "id": "p-2", "date": "2025-12-31"},
        ],
    },
    RM_ROLLUP: {
        "object": "report_model",
        "id": RM_ROLLUP,
        "name": "Opp-Level Roll-up of Payouts",
        "type": "visualization",
        "worksheets": [
            {"object": "worksheet", "id": WS_PAYOUT, "name": "Incremental Payout - Total", "type": "x", "is_hidden": False, "columns": []}
        ],
        "period_dates": [],
    },
}

# Stored outputs, listed for `report_model_names`. The IFRS output doesn't have
# "Cost Listing Y-1", like a worksheet added after the output was generated.
STORED_OUTPUTS = [
    {
        "id": "out-ifrs-2025-12",
        "report_model_id": RM_IFRS,
        "report_model_name": "IFRS",
        "period_date": "2025-12-31",
        "is_locked": True,
        "worksheets": [{"id": WS_COST, "name": "1. Cost Listing"}],
    }
]


def _export_report_models(config: Dict[str, Any]):
    """Runs the report model stream and returns the sorted (export path, body) of
    every export requested, the report models read, and the output."""
    with requests_mock.Mocker() as m:
        m.get(f"{API}/report-models/exports", json={"object": "list", "data": {"object": "list", "data": STORED_OUTPUTS}})

        def report_model(request, context):
            report_model_id = request.path.rstrip("/").split("/")[-1]
            if report_model_id not in REPORT_MODELS:
                context.status_code = 404
                return {"detail": "Not found."}
            return REPORT_MODELS[report_model_id]

        def create_job(request, context):
            context.status_code = 202
            body = request.json()
            job_id = f"job-{body['worksheet_uuid']}-{body.get('period_date', 'none')}"
            return {"object": "job", "id": job_id, "status": "PENDING", "details": {}}

        def job(request, context):
            job_id = request.path.rstrip("/").split("/")[-1]
            url = f"https://ciq-captivateiq-prd-app-downloads.s3.amazonaws.com/{job_id}.csv?Signature=sig"
            return {"id": job_id, "status": "SUCCESS", "details": {"download_url": url}}

        m.get(re.compile(rf"{API}/report-models/[0-9a-f-]{{36}}/$"), json=report_model)
        m.post(re.compile(rf"{API}/report-models/"), json=create_job)
        m.get(re.compile(f"{API}/jobs/"), json=job)
        m.get(re.compile(r"https://ciq-captivateiq-prd-app-downloads\.s3\.amazonaws\.com/"), text="Amount\n1\n")

        output = _read("report-model-worksheet-records-export", {**CONFIG, **config})
        exports = sorted(
            ((r.path + ("?" + r.query if r.query else ""), r.json()) for r in m.request_history if r.method == "POST"),
            key=lambda e: (e[0], json.dumps(e[1], sort_keys=True)),
        )
        models_read = sorted(
            r.path.rstrip("/").split("/")[-1] for r in m.request_history if re.search(r"/report-models/[0-9a-f-]{36}/$", r.path)
        )
        return exports, models_read, output


def _records_export(report_model_id: str) -> str:
    return f"/ciq/v1/report-models/{report_model_id}/records/export/?export_format=csv"


def _warnings(output) -> List[str]:
    return [log.log.message for log in output.logs if log.log.level.name == "WARN"]


def test_time_series_report_model_worksheet_is_exported_for_every_period() -> None:
    exports, models_read, output = _export_report_models(
        # A worksheet that is in no stored output is exported too.
        {"report_models": [{"report_model_uuid": RM_IFRS, "worksheet_uuid": WS_COST_Y1}]}
    )
    assert not output.errors, output.errors
    assert models_read == [RM_IFRS]
    assert exports == [
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST_Y1, "period_date": "2025-06-30"}),
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST_Y1, "period_date": "2025-12-31"}),
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST_Y1, "period_date": "2026-03-31"}),
    ]
    assert sorted((r.record.data["period_date"] for r in output.records)) == ["2025-06-30", "2025-12-31", "2026-03-31"]


def test_visualization_report_model_worksheet_is_exported_once_without_period() -> None:
    exports, _, output = _export_report_models({"report_models": [{"report_model_uuid": RM_ROLLUP, "worksheet_uuid": WS_PAYOUT}]})
    assert not output.errors, output.errors
    assert exports == [(_records_export(RM_ROLLUP), {"worksheet_uuid": WS_PAYOUT})]
    assert [r.record.data for r in output.records] == [
        {
            "data": {"Amount": "1"},
            "export_type": "report_model_records",
            "report_model_id": RM_ROLLUP,
            "report_model_name": "Opp-Level Roll-up of Payouts",
            # No period and no lock state: AddFields leaves out fields whose value is None.
            "worksheet_id": WS_PAYOUT,
            "worksheet_name": "Incremental Payout - Total",
        }
    ]


def test_from_period_date_applies_and_unlocked_only_does_not() -> None:
    exports, _, output = _export_report_models(
        {
            "report_models": [{"report_model_uuid": RM_IFRS, "worksheet_uuid": WS_COST}],
            "report_model_from_period_date": "2025-12-31",
            "report_model_unlocked_only": True,
        }
    )
    assert not output.errors, output.errors
    assert [body["period_date"] for _, body in exports] == ["2025-12-31", "2026-03-31"]


def test_each_report_model_is_read_once() -> None:
    exports, models_read, output = _export_report_models(
        {
            "report_models": [
                {"report_model_uuid": RM_IFRS, "worksheet_uuid": WS_COST},
                # Same report model and worksheet in another case and with spaces: one export.
                {"report_model_uuid": f" {RM_IFRS.upper()} ", "worksheet_uuid": WS_COST.upper()},
                {"report_model_uuid": RM_IFRS, "worksheet_uuid": WS_COST_Y1},
                {"report_model_uuid": RM_ROLLUP, "worksheet_uuid": WS_PAYOUT},
            ],
            "report_model_from_period_date": "2026-01-01",
        }
    )
    assert not output.errors, output.errors
    assert models_read == [RM_IFRS, RM_ROLLUP]
    assert exports == [
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST, "period_date": "2026-03-31"}),
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST_Y1, "period_date": "2026-03-31"}),
        (_records_export(RM_ROLLUP), {"worksheet_uuid": WS_PAYOUT}),
    ]


def test_worksheet_not_in_report_model_is_logged_and_skipped() -> None:
    exports, _, output = _export_report_models(
        {
            "report_models": [
                {"report_model_uuid": RM_ROLLUP, "worksheet_uuid": WS_PAYOUT},
                {"report_model_uuid": RM_ROLLUP, "worksheet_uuid": WS_COST},
            ]
        }
    )
    assert not output.errors, output.errors
    assert exports == [(_records_export(RM_ROLLUP), {"worksheet_uuid": WS_PAYOUT})]
    assert _warnings(output) == [
        f"Report model Opp-Level Roll-up of Payouts ({RM_ROLLUP}) has no worksheet {WS_COST}, so it is not exported."
    ]


def test_unknown_report_model_fails_the_sync() -> None:
    _, _, output = _export_report_models({"report_models": [{"report_model_uuid": UNKNOWN_UUID, "worksheet_uuid": WS_COST}]})
    assert output.errors
    assert not output.records


def test_report_model_selected_both_ways_is_exported_both_ways() -> None:
    exports, _, output = _export_report_models(
        {
            "report_model_names": ["IFRS"],
            "report_models": [
                {"report_model_uuid": RM_IFRS, "worksheet_uuid": WS_COST_Y1},
                {"report_model_uuid": RM_ROLLUP, "worksheet_uuid": WS_PAYOUT},
            ],
        }
    )
    assert not output.errors, output.errors
    # The configured worksheet is exported even though it is in no stored output.
    assert exports == [
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST_Y1, "period_date": "2025-06-30"}),
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST_Y1, "period_date": "2025-12-31"}),
        (_records_export(RM_IFRS), {"worksheet_uuid": WS_COST_Y1, "period_date": "2026-03-31"}),
        (_records_export(RM_ROLLUP), {"worksheet_uuid": WS_PAYOUT}),
        ("/ciq/v1/report-models/export-worksheet/", {"report_model_uuid": RM_IFRS, "worksheet_uuid": WS_COST, "period_date": "2025-12-31"}),
    ]
    assert sorted(r.record.data["export_type"] for r in output.records) == ["report_model_records"] * 4 + ["report_output"]


def test_nothing_configured_is_logged() -> None:
    exports, models_read, output = _export_report_models({})
    assert exports == [] and models_read == []
    assert _warnings(output) == ["No report model names or report models are configured, so no report models are exported."]


@pytest.mark.parametrize(
    "entry, valid",
    [
        pytest.param({"report_model_uuid": RM_IFRS, "worksheet_uuid": WS_COST}, True, id="uuids"),
        pytest.param({"report_model_uuid": RM_IFRS.upper(), "worksheet_uuid": f" {WS_COST} "}, True, id="upper case and spaces"),
        pytest.param({"report_model_uuid": "IFRS", "worksheet_uuid": WS_COST}, False, id="a name instead of a uuid"),
        pytest.param({"report_model_uuid": RM_IFRS}, False, id="worksheet missing"),
    ],
)
def test_report_models_spec_validation(entry: Dict[str, Any], valid: bool) -> None:
    schema = MANIFEST["spec"]["connection_specification"]
    config = {**CONFIG, "report_models": [entry]}
    if valid:
        jsonschema.validate(config, schema)
    else:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(config, schema)
