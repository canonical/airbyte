#
# Copyright (c) 2026 Airbyte, Inc., all rights reserved.
#

import logging
from dataclasses import dataclass
from typing import Any, Dict, Iterable, MutableMapping, Optional

import requests

from airbyte_cdk.sources.declarative.extractors.record_extractor import RecordExtractor
from airbyte_cdk.sources.declarative.transformations import RecordTransformation
from airbyte_cdk.sources.types import Config, StreamSlice, StreamState


logger = logging.getLogger("airbyte")


@dataclass
class ReportModelOutputWorksheetsExtractor(RecordExtractor):
    """Turns each report model output into one record per worksheet to export.

    Skips outputs excluded by the report model options in the config. The
    fields the export needs are kept in one `partition` field, because only
    one field is passed on to the export request and the exported rows.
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
            if not names:
                logger.warning("No report model names are configured, so no report models are exported.")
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
                        "report_model_id": output["report_model_id"],
                        "report_model_name": output.get("report_model_name"),
                        "period_date": output["period_date"],
                        "is_locked": output.get("is_locked"),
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
