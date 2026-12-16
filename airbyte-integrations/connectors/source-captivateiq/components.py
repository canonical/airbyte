#
# Copyright (c) 2026 Airbyte, Inc., all rights reserved.
#

import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, MutableMapping, Optional

import requests

from airbyte_cdk.sources.declarative.extractors.record_extractor import RecordExtractor
from airbyte_cdk.sources.declarative.transformations import RecordTransformation
from airbyte_cdk.sources.types import Config, StreamSlice, StreamState


logger = logging.getLogger("airbyte")


API = "https://api.captivateiq.com/ciq/v1"


def configured_worksheets(config: Config) -> Dict[str, List[str]]:
    """Returns the worksheets of `report_models` by report model, UUIDs lowercased
    and without duplicates, so the case they were pasted in doesn't matter."""
    worksheets: Dict[str, List[str]] = {}
    for entry in config.get("report_models") or []:
        report_model = entry["report_model_uuid"].strip().lower()
        worksheet = entry["worksheet_uuid"].strip().lower()
        if worksheet not in worksheets.setdefault(report_model, []):
            worksheets[report_model].append(worksheet)
    return worksheets


@dataclass
class ReportModelOutputWorksheetsExtractor(RecordExtractor):
    """Turns each stored report model output selected by `report_model_names`
    into one partition per worksheet, exported with the export-worksheet endpoint.

    Skips outputs excluded by the period options. The fields the export needs
    are kept in one `partition` field, because only one field is passed on to
    the export request and the exported rows.
    """

    config: Config

    def __post_init__(self) -> None:
        self._seen_names: set = set()

    def extract_records(self, response: requests.Response) -> Iterable[MutableMapping[Any, Any]]:
        names = set(self.config.get("report_model_names") or [])
        from_period_date = self.config.get("report_model_from_period_date")
        unlocked_only = self.config.get("report_model_unlocked_only", False)

        body = response.json()
        outputs = body["data"]["data"]
        # The list can span several pages, so names are checked once the last page is read.
        self._seen_names.update(output.get("report_model_name") for output in outputs)
        if not body.get("next"):
            if not names and not configured_worksheets(self.config):
                logger.warning("No report model names or report models are configured, so no report models are exported.")
            missing = names - self._seen_names
            if missing:
                logger.warning(f"No report model output matches these configured names: {sorted(missing)}")

        for output in outputs:
            if output.get("report_model_name") not in names:
                continue
            # Period dates are YYYY-MM-DD strings, so comparing the strings compares the dates.
            if from_period_date and output["period_date"] < from_period_date:
                continue
            if unlocked_only and output.get("is_locked"):
                continue
            for worksheet in output.get("worksheets") or []:
                yield {
                    "partition": {
                        "export_type": "report_output",
                        "export_url": f"{API}/report-models/export-worksheet/",
                        # `reprocess` is not sent, so CaptivateIQ never recalculates the report model.
                        "export_body": {
                            "report_model_uuid": output["report_model_id"],
                            "worksheet_uuid": worksheet["id"],
                            "period_date": output["period_date"],
                        },
                        "report_model_id": output["report_model_id"],
                        "report_model_name": output.get("report_model_name"),
                        "period_date": output["period_date"],
                        "is_locked": output.get("is_locked"),
                        "worksheet_id": worksheet["id"],
                        "worksheet_name": worksheet.get("name"),
                    }
                }


@dataclass
class ReportModelRecordsExportPartitionsExtractor(RecordExtractor):
    """Turns one report model, as returned by GET /report-models/{id}/, into one
    partition per worksheet of `report_models` and period, exported with the
    report model records export endpoint.

    That endpoint exports the report model's current records, so it works for
    worksheets that are in no stored output, and for visualization report
    models, which have no periods: they get one partition with no period date.
    Time series report models get one partition per period date, from
    `report_model_from_period_date` on if it is set. Lock state isn't known
    here, so `report_model_unlocked_only` doesn't apply.

    A report model also selected by `report_model_names` is skipped, because
    every worksheet of it is already exported from its stored outputs.
    """

    config: Config

    def extract_records(self, response: requests.Response) -> Iterable[MutableMapping[Any, Any]]:
        report_model = response.json()
        report_model_id = report_model["id"]
        name = report_model.get("name")
        if name in set(self.config.get("report_model_names") or []):
            logger.info(
                f"Report model {name} ({report_model_id}) is selected by name, so its configured worksheets "
                "are exported from its stored outputs with every other worksheet."
            )
            return

        worksheets = {worksheet["id"].lower(): worksheet for worksheet in report_model.get("worksheets") or []}
        if report_model.get("type") == "visualization":
            periods: List[Optional[str]] = [None]
        else:
            from_period_date = self.config.get("report_model_from_period_date")
            dates = sorted(period["date"] for period in report_model.get("period_dates") or [] if period.get("date"))
            periods = [date for date in dates if not from_period_date or date >= from_period_date]

        for worksheet_id in configured_worksheets(self.config).get(report_model_id.lower(), []):
            worksheet = worksheets.get(worksheet_id)
            if worksheet is None:
                logger.warning(f"Report model {name} ({report_model_id}) has no worksheet {worksheet_id}, so it is not exported.")
                continue
            for period_date in periods:
                export_body = {"worksheet_uuid": worksheet["id"]}
                if period_date:
                    export_body["period_date"] = period_date
                yield {
                    "partition": {
                        "export_type": "report_model_records",
                        "export_url": f"{API}/report-models/{report_model_id}/records/export/?export_format=csv",
                        "export_body": export_body,
                        "report_model_id": report_model_id,
                        "report_model_name": name,
                        "period_date": period_date,
                        "is_locked": None,
                        "worksheet_id": worksheet["id"],
                        "worksheet_name": worksheet.get("name"),
                    }
                }


@dataclass
class NestRecordUnderData(RecordTransformation):
    """Moves every column of an exported row under one `data` key.

    Each worksheet has different columns, so they can't be listed in the
    stream schema, and destinations drop columns the schema doesn't list.
    `data` is listed, so the whole row is kept inside it.
    """

    def transform(
        self,
        record: Dict[str, Any],
        config: Optional[Config] = None,
        stream_state: Optional[StreamState] = None,
        stream_slice: Optional[StreamSlice] = None,
    ) -> None:
        row = dict(record)
        record.clear()
        record["data"] = row
