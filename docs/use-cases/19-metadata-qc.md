# Metadata QC

Before trusting any monitor built from AF, check the mapping against the data: swapped tags, wrong units, tags on the wrong element, dead tags, time-zone offsets and missing attributes.

!!! abstract "At a glance"
    - **Asset:** ESP pad and gas-lift field AF mappings, 6 problems injected into each
    - **Catches:** swaps, unit errors, wrong element, duplicates, dead tags, time-zone offsets, missing roles
    - **Result:** 12 of 12 found; 2 extra flags
    - **Fixes:** swaps and unit errors can be applied automatically

## The situation

Metadata quality is often poor in practice. `qc_mapping(data, mapping, required)` compares each mapped tag with its role and with its peers on sibling elements, and returns issues with a severity, a suggestion and a confidence.

## What it watches

| Signal | From | Why |
|---|---|---|
| Role vs physics | e.g. intake below discharge | swapped tags |
| Value vs peers | same attribute on sibling elements | unit errors (kPa/psi, °C/°F) |
| Correlation with siblings | per element | a tag on the wrong well |
| Timestamps vs siblings | voted | time-zone offsets |
| Template roles | required list | missing attributes |

## How it works

```mermaid
flowchart LR
  AF[AF mapping:<br/>element, attribute, tag, template] --> QC[qc_mapping]
  D[data] --> QC
  QC --> I[issues with severity,<br/>suggestion, confidence]
  I --> AUTO[auto-fix: swaps, units]
  I --> P[person confirms the rest]
  AUTO --> FIX[fixed mapping + data]
```

## What it found



All twelve injected problems are found (six per scenario). The two extra flags are the duplicate partner of a wrong-element tag: real, and worth a look. After applying the safe fixes, re-running QC leaves only the issues a person has to confirm.

!!! example "What an issue looks like"

    | element | attribute | check | severity | detail | confidence |
    |---|---|---|---|---|---|
    | ESP-01 | intake_p | units | high | median 6809 vs peers 1002; matches kPa→psi | 0.85 |

## On your data

- Run it once per asset group before building monitors, and again when AF changes.
- Fix the problems in AF, not in code, so every consumer benefits.
- Review medium-confidence suggestions with someone who knows the asset.

## Scorecard and full output

??? example "Output of `python examples/19_metadata_qc.py`"

    ```text
    --8<-- "docs/assets/examples/19-metadata-qc/output.txt"
    ```

## Run it

```bash
python examples/19_metadata_qc.py
```
