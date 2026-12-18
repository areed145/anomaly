"""Metadata QC: check an AF-style tag mapping against the data before trusting any monitor built on it.

Takes the ESP and gas-lift scenarios, injects the usual mapping problems (swapped tags, wrong units, a tag
on the wrong well, a dead tag, a time-zone offset, a missing attribute), then runs ``qc_mapping`` and
scores what it finds. Safe fixes (swaps, unit rescaling) can be applied automatically; the rest are
suggestions for a person to confirm.
"""

import time

import pandas as pd
from _util import connect, header

from sigint.metadata_qc import apply_fixes, qc_mapping
from sigint.scenarios import corrupt_metadata, esp_wells, gas_lift_field

for make in (esp_wells, gas_lift_field):
    scn = connect(make())
    data, mapping, truth = corrupt_metadata(scn, seed=1)
    required = {t: sorted(set(g["attribute"])) for t, g in scn.hierarchy().groupby("template")}

    header(f"{scn.name}: {mapping['element'].nunique()} elements, {len(mapping)} mapped tags")
    print("Injected problems:")
    print(truth.to_string(index=False))

    t0 = time.time()
    qc = qc_mapping(data, mapping, required=required)
    issues = qc["issues"]
    print(f"\nqc_mapping found {len(issues)} issue(s) in {time.time() - t0:.1f}s:")
    print(issues[["element", "attribute", "check", "severity", "detail", "confidence"]].to_string(index=False))

    # score: an injected problem counts as found if an issue names the same element (and attribute, if given)
    found = []
    for _, tr in truth.iterrows():
        hit = issues[issues["element"] == tr["element"]]
        if isinstance(tr.get("attribute"), str) and tr["attribute"]:
            hit = hit[hit["attribute"].isin(str(tr["attribute"]).split("|")) | hit["check"].eq("order")]
        found.append(len(hit) > 0)
    truth = truth.assign(found=found)
    # a duplicate is reported on both elements that share the tag, so the "wrong element" partner shows up here
    flagged_clean = issues[~issues["element"].isin(truth["element"])]
    print(f"\n-> injected problems found: {sum(found)}/{len(found)}; issues on untouched elements: "
          f"{len(flagged_clean)}")

    print("\nElement quality (share of tags without a high-severity issue), worst first:")
    print(qc["elements"].sort_values("quality").head(6).to_string(index=False))

    auto = issues.index[issues["check"].isin(["order", "units"])].tolist()
    fixed_map, fixed_data = apply_fixes(mapping, data, issues, accept=auto)
    after = qc_mapping(fixed_data, fixed_map, required=required)["issues"]
    print(f"\nAfter applying {len(auto)} automatic fix(es) (swaps / units): {len(after)} issue(s) remain "
          f"({', '.join(sorted(set(after['check']))) or 'none'}) - these need a person.")

pd.set_option("display.width", 200)
