"""Build dev and holdout evaluation workbooks from approved street IDs.

One parameterized query per approved ID_RUA (the app's own per-street source query);
no broad scans. Without --confirm-query nothing is queried. Prints counts only.
"""

import argparse
import json
from pathlib import Path

import pandas as pd

from door_number_detector.core.capture import _outside_repository
from door_number_detector.core.config import Config
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.sources import query_sqlserver, read_excel_any

MAX_STREETS = 60
MAX_DEV_ROWS = 200
MAX_HOLDOUT_ROWS = 100
_COLUMNS = ["ID_RUA", "NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE", "MANUAL_CATEGORY"]


def _street_ids(value):
    ids = [part.strip() for part in value.split(",") if part.strip()]
    if not ids or len(set(ids)) != len(ids) or not all(part.isdigit() for part in ids):
        raise argparse.ArgumentTypeError("expected unique, comma-separated numeric ID_RUA values")
    return ids


def _single_number(label) -> bool:
    return not pd.isna(label) and len(parse_ocr_text(str(label))) == 1


def _street_rows(streets, *, query, rows_per_street, seed, counts):
    frames = []
    for street in streets:
        try:
            rows = query(street)
        except ValueError:
            counts["streets_without_rows"] += 1
            continue
        usable = rows[rows["NOME_COMPLETO_PORTA"].map(_single_number)]
        counts["rows_without_single_number"] += len(rows) - len(usable)
        sample = usable.sample(n=min(rows_per_street, len(usable)), random_state=seed)
        frames.append(sample.assign(ID_RUA=street, MANUAL_CATEGORY=""))
    if not frames:
        return pd.DataFrame(columns=_COLUMNS)
    return pd.concat(frames, ignore_index=True)[_COLUMNS]


def build_workbooks(
    *,
    base_dev,
    dev_streets,
    holdout_streets,
    query,
    rows_per_street=5,
    seed=0,
):
    if set(dev_streets) & set(holdout_streets):
        raise ValueError("dev and holdout streets must not overlap")
    base = base_dev.copy()
    base["ID_RUA"] = base["ID_RUA"].astype(str)
    if set(base["ID_RUA"]) & set(holdout_streets):
        raise ValueError("holdout streets must not include base dev streets")
    if "MANUAL_CATEGORY" not in base:
        base["MANUAL_CATEGORY"] = ""
    base = base[_COLUMNS]
    counts = {"streets_without_rows": 0, "rows_without_single_number": 0}
    new_dev = _street_rows(
        dev_streets, query=query, rows_per_street=rows_per_street, seed=seed, counts=counts
    )
    keys = ["NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"]
    known = set(map(tuple, base[keys].astype(str).to_numpy()))
    duplicate = new_dev[keys].astype(str).apply(tuple, axis=1).isin(known)
    counts["rows_already_in_base"] = int(duplicate.sum())
    dev = pd.concat([base, new_dev[~duplicate]], ignore_index=True).head(MAX_DEV_ROWS)
    holdout = _street_rows(
        holdout_streets, query=query, rows_per_street=rows_per_street, seed=seed, counts=counts
    ).head(MAX_HOLDOUT_ROWS)
    return dev, holdout, counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-dev", type=Path, required=True)
    parser.add_argument("--dev-streets", type=_street_ids, required=True)
    parser.add_argument("--holdout-streets", type=_street_ids, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--rows-per-street", type=int, default=5)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--confirm-query", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.rows_per_street <= 20:
        parser.error("--rows-per-street must be between 1 and 20")
    if len(args.dev_streets) + len(args.holdout_streets) > MAX_STREETS:
        parser.error(f"at most {MAX_STREETS} streets in total")
    try:
        output_dir = _outside_repository(args.output_dir)
        base = read_excel_any(args.base_dev)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not args.confirm_query:
        print(
            json.dumps(
                {
                    "base_dev_rows": len(base),
                    "dev_streets": len(args.dev_streets),
                    "holdout_streets": len(args.holdout_streets),
                    "queries": len(args.dev_streets) + len(args.holdout_streets),
                    "max_new_rows_per_street": args.rows_per_street,
                    "confirmation_required": True,
                },
                indent=2,
            )
        )
        return 0
    config = Config()
    try:
        dev, holdout, counts = build_workbooks(
            base_dev=base,
            dev_streets=args.dev_streets,
            holdout_streets=args.holdout_streets,
            query=lambda street: query_sqlserver("rua", street, config),
            rows_per_street=args.rows_per_street,
            seed=args.seed,
        )
    except ValueError as exc:
        parser.error(str(exc))
    output_dir.mkdir(parents=True, exist_ok=True)
    dev.to_excel(output_dir / "dev.xlsx", index=False)
    holdout.to_excel(output_dir / "holdout.xlsx", index=False)
    print(
        json.dumps(
            {"dev_rows": len(dev), "base_dev_rows": len(base), "holdout_rows": len(holdout)}
            | counts,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
