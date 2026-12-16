# CaptivateIQ

This page contains the setup guide and reference information for the CaptivateIQ source connector.

## Prerequisites

**Required:**
- API Key

## Setup guide

### Step 1: Set up CaptivateIQ

Source CaptivateIQ is designed to interact with the data your permissions give you access to. To do so, you will need to use a CaptivateIQ API key.

## Step 2: Set up the CaptivateIQ connector in Airbyte

1. [Log into your Airbyte Cloud](https://cloud.airbyte.com/workspaces) account.
2. In the left navigation bar, click **Sources**. In the top-right corner, click **+new source**.
3. On the Set up the source page, enter the name for the CaptivateIQ connector and select **CaptivateIQ** from the Source type dropdown.
4. Enter your API key that you obtained from CaptivateIQ.
5. Click **Set up source**.

## Supported sync modes

The CaptivateIQ source connector supports the following [sync modes](https://docs.airbyte.com/cloud/core-concepts#connection-sync-modes):

- [Full Refresh - Overwrite](https://docs.airbyte.com/understanding-airbyte/connections/full-refresh-overwrite/)
- [Full Refresh - Append](https://docs.airbyte.com/understanding-airbyte/connections/full-refresh-append)
- [Full Refresh - Overwrite + Deduped](https://docs.airbyte.com/platform/using-airbyte/core-concepts/sync-modes/full-refresh-overwrite-deduped)

## Supported Streams

This connector outputs the following streams:

- Employees
- Audit Logs (Incremental)
- Attribute Worksheets
- Payouts
- Report Model
- Data Workbooks
- Data Worksheets
- Employee Assumptions
- Hierarchy Groups
- Transformation Worksheets
- Uploads
- Users
- Commission Plans
- Data Worksheet Records Export
- Transformation Worksheet Records Export
- Report Model Worksheet Records Export

The three `*-records-export` streams use CaptivateIQ's asynchronous export endpoints. Exports are generated in full on every sync, so large workspaces can take a long time to sync these streams. Each record holds the exported row's columns in a `data` object. All values arrive as text.

- `data-worksheet-records-export` and `transformation-worksheet-records-export` return every column of each worksheet, including derived and transformed columns, unlike `data-worksheet-records`, which only returns raw values. Each record also has `parent_id`, the worksheet ID. Join it to the `id` of the `data-worksheets-list` or `transformation-worksheets` stream to get the worksheet's name.
- `report-model-worksheet-records-export` exports report model worksheets selected by the report model options below, in two ways. For `report_model_names`, it exports every worksheet of the report models' stored outputs (one output per report model and period date): the stored snapshot of the worksheet for that period, the same as the CSV downloaded from the CaptivateIQ UI. For `report_models`, it exports the configured worksheets' current records with the report model records export endpoint, once per period date of the report model, or once for a visualization report model, which has no periods. This also covers worksheets that are in no stored output. Each record also has `export_type` (`report_output` or `report_model_records`), `report_model_id`, `report_model_name`, `period_date`, `is_locked`, `worksheet_id` and `worksheet_name`; `period_date` is absent for visualization report models, and `is_locked` is absent for `report_model_records`. Syncs never ask CaptivateIQ to reprocess a report model.

Report model outputs can be very large, so the report model stream only exports what these options select:

| Option | Description |
| :----- | :---------- |
| `report_model_names` | Names of the report models to export, exactly as shown in CaptivateIQ. Every worksheet of their stored outputs is exported. A configured name that matches no report model (for example after a rename) is logged as a warning. |
| `report_models` | Worksheets to export, one entry per worksheet, each with a `report_model_uuid` and a `worksheet_uuid`. Both UUIDs are listed by the `report-models` stream: `id`, and `id` under `worksheets`. Each worksheet's current records are exported once per period date of its report model, or once for a visualization report model. A worksheet UUID that isn't in its report model is logged as a warning and skipped. A report model UUID that doesn't exist fails the sync. A report model also selected by `report_model_names` is exported both ways, so a worksheet in its stored outputs is exported twice, once per `export_type`. |
| `report_model_from_period_date` | Only export periods on or after this date (`YYYY-MM-DD`), for both options. If empty, every period is exported. |
| `report_model_unlocked_only` | Only export stored outputs whose period is not locked. Applies to `report_model_names` only. Defaults to `false`. |

If neither `report_model_names` nor `report_models` is set, no report models are exported.

If there are more endpoints you'd like Airbyte to support, please [create an issue.](https://github.com/airbytehq/airbyte/issues/new/choose)

## Changelog

<details>
  <summary>Expand to review</summary>

| Version | Date       | Pull Request                                       | Subject                                              |
| :------ | :--------- | :------------------------------------------------- | :--------------------------------------------------- |
| 0.8.0   | 2026-12-16 | [#TBD](https://github.com/canonical/airbyte/pulls) | Add the `report_models` option to export chosen report model worksheets by report model UUID and worksheet UUID, with the report model records export endpoint, including visualization report models |
| 0.7.0   | 2026-12-08 | [#122](https://github.com/canonical/airbyte/pull/122) | Add report model worksheet records export stream, with options to choose which report models and periods are exported |
| 0.6.0   | 2026-11-24 | [#114](https://github.com/canonical/airbyte/pull/114) | Add export streams for data worksheet and transformation worksheet records |
| 0.1.0   | 2026-02-06 | [#47](https://github.com/airbytehq/airbyte/pull/#) | Initial release of CaptivateIQ connector for Airbyte |

</details>
