"""Build dev and holdout workbooks using explicit or automatic street selection.

Automatic mode requires an unfiltered leading ID_RUA index, uses bounded key-range
seeks, and fetches at most 100 rows per selected street. Without --confirm-query
nothing is queried. Prints counts only.

--no-number draws the records the application is for instead (docs/agents/
application-plan.md): usable records whose door label holds no digit, taken from random
pages of the table (TABLESAMPLE), so that every row has the same chance; a few per street
at most. It takes no street options. The rows of --base-dev are not copied; they and the
workbooks of --exclude-streets-of only keep their streets out of the draw.
"""

import argparse
import json
import random
import re
from pathlib import Path

import pandas as pd

from door_number_detector.core.capture import _outside_repository
from door_number_detector.core.config import Config
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.sources import query_sqlserver, read_excel_any
from door_number_detector.core.sources.sqlserver import connect_sqlserver

MAX_STREETS = 60
MAX_DEV_ROWS = 200
MAX_HOLDOUT_ROWS = 100
AUTO_DEV_STREETS = 50
AUTO_HOLDOUT_STREETS = 10
AUTO_TARGET_SEEKS = 300
MAX_SOURCE_ROWS_PER_STREET = 100
RANDOM_SAMPLE_ROWS = 2000  # rows asked of one random-page draw
MAX_RANDOM_DRAWS = 6
RANDOM_HOLDOUT_ROWS = 50
TABLESAMPLE_ROWS = 2000
QUERY_TIMEOUT_SECONDS = 30
_COLUMNS = ["ID_RUA", "NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE", "MANUAL_CATEGORY"]


def _street_ids(value):
    ids = [part.strip() for part in value.split(",") if part.strip()]
    if not ids or len(set(ids)) != len(ids) or not all(part.isdigit() for part in ids):
        raise argparse.ArgumentTypeError("expected unique, comma-separated numeric ID_RUA values")
    return ids


def _single_number(label) -> bool:
    return not pd.isna(label) and len(parse_ocr_text(str(label))) == 1


def _no_number(label) -> bool:
    """A record without a door number: an empty label or one with no digit at all. A
    label with digits that the parser reads as no number is left out as unclear."""
    return bool(pd.isna(label) or not re.search(r"\d", str(label)))


def _street_number(value) -> int:
    number = int(value)
    if str(value).strip() not in {str(number), f"{number}.0"}:
        raise ValueError("base workbook contains a non-integer ID_RUA")
    return number


class ExtractError(ValueError):
    """A selection failure whose message contains no data and is safe to print."""


def describe_error(exc: BaseException) -> str:
    """Exception type plus a driver SQLSTATE such as HYT00; never message text or data."""
    state = exc.args[0] if exc.args else None
    if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state):
        return f"{type(exc).__name__} {state}"
    return type(exc).__name__


def _execute(cursor, step, query, params=()):
    try:
        cursor.execute(query, list(params))
    except Exception as exc:
        raise ExtractError(f"{step}: {describe_error(exc)}") from exc


_INTEGER_TYPES = {"int", "bigint", "smallint", "tinyint"}
_EXACT_TYPES = {"numeric", "decimal"}
_STREET_FILTER = """
              AND p.LAT IS NOT NULL AND p.LON IS NOT NULL
              AND p.ESTADO_PORTA NOT IN (N'Sinónimo', N'Apagado')"""


def _histogram_targets(cursor, index_name, randomizer, count):
    """Seek targets spread like the street IDs, from the index statistics histogram.

    Each histogram step is chosen in proportion to the distinct IDs it covers, and a
    target is drawn uniformly inside its key range. Returns None when the
    statistics cannot be read, for example without permission.
    """
    name = index_name.replace("'", "''")
    try:
        cursor.execute(f"DBCC SHOW_STATISTICS (N'SGM.SGM_PORTA', N'{name}') WITH HISTOGRAM")
        rows = cursor.fetchall()
    except Exception:
        return None
    steps, previous = [], None
    for row in rows:
        high, distinct_range = row[0], row[3]
        if high is None:
            continue
        high = int(high)
        low = high if previous is None else previous + 1
        steps.append((low, high, float(distinct_range or 0) + 1))
        previous = high
    if not steps:
        return None
    weights = [weight for _, _, weight in steps]
    chosen = randomizer.choices(steps, weights=weights, k=count)
    return [randomizer.randint(low, high) for low, high, _ in chosen]


def discover_indexed_streets(connection, *, excluded_ids, count, seed=0):
    """Select streets through bounded seeks on a verified leading ID_RUA index."""
    # The query timeout is set on the connection; pyodbc cursors have no timeout.
    cursor = connection.cursor()
    # Street sampling must not wait on, or block, other sessions' locks.
    _execute(
        cursor,
        "session settings",
        "SET LOCK_TIMEOUT 5000; SET DEADLOCK_PRIORITY LOW; "
        "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;",
    )
    _execute(
        cursor,
        "index metadata",
        """
        SELECT TOP (1) t.name, col.scale, ix.name
        FROM sys.indexes AS ix
        JOIN sys.index_columns AS ic
          ON ic.object_id = ix.object_id AND ic.index_id = ix.index_id
        JOIN sys.columns AS col
          ON col.object_id = ic.object_id AND col.column_id = ic.column_id
        JOIN sys.types AS t ON t.user_type_id = col.user_type_id
        WHERE ix.object_id = OBJECT_ID(N'SGM.SGM_PORTA')
          AND ix.is_disabled = 0 AND ix.has_filter = 0
          AND ic.key_ordinal = 1 AND ic.is_included_column = 0
          AND col.name = N'ID_RUA'
        """,
    )
    metadata = cursor.fetchone()
    if metadata is None:
        raise ExtractError("no visible unfiltered index with ID_RUA as its first key")
    type_name, scale = metadata[0], metadata[1]
    if type_name not in _INTEGER_TYPES and not (type_name in _EXACT_TYPES and scale == 0):
        raise ExtractError(f"ID_RUA index key has non-integer type {type_name}")
    _execute(
        cursor,
        "street ID range",
        "SELECT MIN(ID_RUA), MAX(ID_RUA) FROM [GEO_DB].[SGM].[SGM_PORTA] WHERE ID_RUA IS NOT NULL",
    )
    bounds = cursor.fetchone()
    if bounds is None or bounds[0] is None or bounds[1] is None:
        raise ExtractError("no street ID range is available")
    minimum, maximum = int(bounds[0]), int(bounds[1])
    if maximum <= minimum:
        raise ExtractError("street ID range is too small for sampling")

    randomizer = random.Random(seed)
    index_name = metadata[2] if len(metadata) > 2 and metadata[2] else None
    targets = (
        _histogram_targets(cursor, index_name, randomizer, AUTO_TARGET_SEEKS)
        if index_name is not None
        else None
    )
    sampling = "histogram"
    if targets is None:
        sampling = "uniform"
        targets = [randomizer.randint(minimum, maximum) for _ in range(AUTO_TARGET_SEEKS)]
    excluded = {_street_number(value) for value in excluded_ids}
    excluded_parameters = ", ".join("?" for _ in excluded)
    excluded_clause = f"AND p.ID_RUA NOT IN ({excluded_parameters})" if excluded else ""
    # One small index seek per target: the first usable street at or after it.
    seek = f"""
        SELECT TOP (1) p.ID_RUA
        FROM [GEO_DB].[SGM].[SGM_PORTA] AS p
        WHERE p.ID_RUA >= ? AND p.ID_RUA <= ? {excluded_clause}{_STREET_FILTER}
        ORDER BY p.ID_RUA
    """
    found: set[int] = set()
    seek_errors, last_error = 0, ""
    for target in sorted(set(targets)):
        try:
            cursor.execute(seek, [target, maximum, *sorted(excluded)])
            row = cursor.fetchone()
        except Exception as exc:
            seek_errors += 1
            last_error = describe_error(exc)
            if seek_errors >= 5 and not found:
                raise ExtractError(f"street seeks: {last_error}") from exc
            continue
        if row is not None and row[0] is not None:
            found.add(int(row[0]))
    found -= excluded
    if len(found) < count:
        # Sparse ID ranges map many targets to the same street. Add the streets in a
        # random sample of table pages (about TABLESAMPLE_ROWS rows, bounded I/O).
        sampling += "+tablesample"
        try:
            cursor.execute(
                f"""
                SELECT DISTINCT p.ID_RUA
                FROM [GEO_DB].[SGM].[SGM_PORTA] AS p
                    TABLESAMPLE SYSTEM ({TABLESAMPLE_ROWS} ROWS) REPEATABLE ({int(seed)})
                WHERE p.ID_RUA IS NOT NULL {excluded_clause}{_STREET_FILTER}
                """,
                sorted(excluded),
            )
            found |= {int(row[0]) for row in cursor.fetchall()} - excluded
        except Exception:
            sampling += "(unavailable)"
    if len(found) < count:
        # Last resort: the streets that follow found ones, then the lowest IDs; one
        # bounded index seek each.
        sampling += "+following"
        follow = f"""
            SELECT TOP (?) p.ID_RUA
            FROM [GEO_DB].[SGM].[SGM_PORTA] AS p
            WHERE p.ID_RUA > ? {excluded_clause}{_STREET_FILTER}
            GROUP BY p.ID_RUA
            ORDER BY p.ID_RUA
        """
        anchors = sorted(found)
        randomizer.shuffle(anchors)
        anchors.append(minimum - 1)
        for anchor in anchors:
            if len(found) >= count:
                break
            _execute(
                cursor, "following streets", follow, [count - len(found), anchor, *sorted(excluded)]
            )
            found |= {int(row[0]) for row in cursor.fetchall()} - excluded
    # Rows for the chosen streets are read with the default isolation level.
    _execute(cursor, "session settings", "SET TRANSACTION ISOLATION LEVEL READ COMMITTED;")
    streets = sorted(found)
    randomizer.shuffle(streets)
    if len(streets) < count:
        failures = f"; {seek_errors} seeks failed ({last_error})" if seek_errors else ""
        raise ExtractError(
            f"found {len(streets)} distinct streets with {sampling} sampling; "
            f"{count} needed{failures}"
        )
    return [str(street) for street in streets[:count]]


def _street_rows(streets, *, query, rows_per_street, seed, counts):
    frames = []
    for street in streets:
        try:
            rows = query(street)
        except ValueError:
            counts["streets_without_rows"] += 1
            continue
        except Exception:
            counts["streets_failed"] = counts.get("streets_failed", 0) + 1
            continue
        usable = rows[rows["NOME_COMPLETO_PORTA"].map(_single_number)]
        counts["rows_without_single_number"] += len(rows) - len(usable)
        sample = usable.sample(n=min(rows_per_street, len(usable)), random_state=seed)
        frames.append(sample.assign(ID_RUA=street, MANUAL_CATEGORY=""))
    if not frames:
        return pd.DataFrame(columns=_COLUMNS)
    return pd.concat(frames, ignore_index=True)[_COLUMNS]


def sample_no_number_records(
    connection,
    *,
    dev_rows=MAX_DEV_ROWS,
    holdout_rows=RANDOM_HOLDOUT_ROWS,
    rows_per_street=5,
    excluded_streets=frozenset(),
    seed=0,
):
    """(dev, holdout, counts): records without a door number from random pages.

    Each draw reads about RANDOM_SAMPLE_ROWS rows from random pages; the records without
    a number are kept, at most `rows_per_street` of a street, and drawing stops when the
    dev and holdout rows are found. Dev and holdout share no street, and neither holds a
    street of `excluded_streets`. Counts hold no data."""
    cursor = connection.cursor()
    _execute(
        cursor,
        "session settings",
        "SET LOCK_TIMEOUT 5000; SET DEADLOCK_PRIORITY LOW; "
        "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;",
    )
    randomizer = random.Random(seed)
    wanted = dev_rows + holdout_rows
    by_street: dict[str, list[tuple[str, float, float]]] = {}
    seen: set[tuple[str, str, float, float]] = set()
    counts = {"random_draws": 0, "rows_sampled": 0, "rows_with_a_number": 0}
    for draw in range(MAX_RANDOM_DRAWS):
        _execute(
            cursor,
            "random pages",
            f"""
            SELECT p.ID_RUA, p.NOME_COMPLETO_PORTA, p.LAT, p.LON
            FROM [GEO_DB].[SGM].[SGM_PORTA] AS p
                TABLESAMPLE SYSTEM ({RANDOM_SAMPLE_ROWS} ROWS) REPEATABLE ({int(seed) * 1000 + draw})
            WHERE p.ID_RUA IS NOT NULL {_STREET_FILTER}
            """,
        )
        found = cursor.fetchall()
        counts["random_draws"] += 1
        counts["rows_sampled"] += len(found)
        for street, label, latitude, longitude in found:
            if not _no_number(label):
                counts["rows_with_a_number"] += 1
                continue
            street = str(_street_number(street))
            record = (
                street,
                "" if pd.isna(label) else str(label),
                float(latitude),
                float(longitude),
            )
            if street not in excluded_streets and record not in seen:
                seen.add(record)
                by_street.setdefault(street, []).append(record[1:])
        if sum(min(len(rows), rows_per_street) for rows in by_street.values()) >= wanted:
            break
    streets = list(by_street)
    randomizer.shuffle(streets)
    dev: list[dict[str, object]] = []
    holdout: list[dict[str, object]] = []
    for street in streets:
        picked = randomizer.sample(by_street[street], min(rows_per_street, len(by_street[street])))
        target = dev if len(dev) < dev_rows else holdout
        for label, latitude, longitude in picked:
            target.append(
                {
                    "ID_RUA": street,
                    "NOME_COMPLETO_PORTA": label,
                    "LATITUDE": latitude,
                    "LONGITUDE": longitude,
                    "MANUAL_CATEGORY": "",
                }
            )
    counts["streets_with_a_record"] = len(streets)
    return (
        pd.DataFrame(dev[:dev_rows], columns=_COLUMNS),
        pd.DataFrame(holdout[:holdout_rows], columns=_COLUMNS),
        counts,
    )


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
    street_mode = parser.add_mutually_exclusive_group()
    street_mode.add_argument("--dev-streets", type=_street_ids)
    street_mode.add_argument("--auto-streets", action="store_true")
    parser.add_argument("--holdout-streets", type=_street_ids)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--rows-per-street", type=int, default=5)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--confirm-query", action="store_true")
    parser.add_argument(
        "--no-number",
        action="store_true",
        help="draw usable records whose door label holds no digit, from random pages",
    )
    parser.add_argument(
        "--exclude-streets-of",
        type=Path,
        action="append",
        default=[],
        metavar="WORKBOOK",
        help="with --no-number: an earlier workbook whose streets are not drawn again",
    )
    args = parser.parse_args(argv)
    if args.no_number:
        if args.dev_streets is not None or args.auto_streets or args.holdout_streets is not None:
            parser.error("--no-number draws from random pages and takes no street options")
    elif args.exclude_streets_of:
        parser.error("--exclude-streets-of is used with --no-number only")
    elif args.dev_streets is None and not args.auto_streets:
        parser.error("one of --dev-streets, --auto-streets or --no-number is required")
    if not 1 <= args.rows_per_street <= 20:
        parser.error("--rows-per-street must be between 1 and 20")
    if args.auto_streets and args.holdout_streets is not None:
        parser.error("--holdout-streets is not used with --auto-streets")
    if not args.no_number and not args.auto_streets and args.holdout_streets is None:
        parser.error("--holdout-streets is required with --dev-streets")
    if (
        not args.no_number
        and not args.auto_streets
        and len(args.dev_streets) + len(args.holdout_streets) > MAX_STREETS
    ):
        parser.error(f"at most {MAX_STREETS} streets in total")
    try:
        output_dir = _outside_repository(args.output_dir)
        if output_dir == args.base_dev.expanduser().resolve().parent:
            raise ValueError("output directory must differ from the base workbook directory")
        if (output_dir / "dev.xlsx").exists() or (output_dir / "holdout.xlsx").exists():
            raise ValueError("output workbooks already exist")
        base = read_excel_any(args.base_dev)
        earlier = [read_excel_any(path) for path in args.exclude_streets_of]
        if any("ID_RUA" not in frame for frame in earlier):
            raise ValueError("an --exclude-streets-of workbook has no ID_RUA column")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not args.confirm_query and args.no_number:
        print(
            json.dumps(
                {
                    "base_dev_rows": len(base),
                    "street_selection": "random_pages",
                    "records": "without_a_number",
                    "earlier_workbooks": 1 + len(earlier),
                    "rows_per_random_draw": RANDOM_SAMPLE_ROWS,
                    "max_random_draws": MAX_RANDOM_DRAWS,
                    "dev_rows_wanted": MAX_DEV_ROWS,
                    "holdout_rows_wanted": RANDOM_HOLDOUT_ROWS,
                    "max_new_rows_per_street": args.rows_per_street,
                    "confirmation_required": True,
                },
                indent=2,
            )
        )
        return 0
    if not args.confirm_query:
        dev_street_count = AUTO_DEV_STREETS if args.auto_streets else len(args.dev_streets)
        holdout_street_count = (
            AUTO_HOLDOUT_STREETS if args.auto_streets else len(args.holdout_streets)
        )
        print(
            json.dumps(
                {
                    "base_dev_rows": len(base),
                    "street_selection": "indexed_random_range_sample"
                    if args.auto_streets
                    else "provided_allowlist",
                    "dev_streets": dev_street_count,
                    "holdout_streets": holdout_street_count,
                    "max_indexed_seeks": AUTO_TARGET_SEEKS if args.auto_streets else 0,
                    "max_rows_per_selected_street": MAX_SOURCE_ROWS_PER_STREET,
                    "queries": dev_street_count + holdout_street_count,
                    "max_new_rows_per_street": args.rows_per_street,
                    "confirmation_required": True,
                },
                indent=2,
            )
        )
        return 0
    config = Config()
    connection = None
    if args.no_number:
        try:
            connection = connect_sqlserver(config, timeout=QUERY_TIMEOUT_SECONDS)
            dev, holdout, counts = sample_no_number_records(
                connection,
                rows_per_street=args.rows_per_street,
                excluded_streets={
                    str(_street_number(value))
                    for frame in (base, *earlier)
                    for value in frame["ID_RUA"].dropna()
                },
                seed=args.seed,
            )
        except ExtractError as exc:
            parser.error(f"source selection failed: {exc}")
        except Exception as exc:
            parser.error(f"source selection failed ({describe_error(exc)})")
        finally:
            if connection is not None:
                connection.close()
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
    try:
        dev_streets = args.dev_streets
        holdout_streets = args.holdout_streets
        connection = connect_sqlserver(config, timeout=QUERY_TIMEOUT_SECONDS)
        if args.auto_streets:
            base_streets = {str(_street_number(value)) for value in base["ID_RUA"].dropna()}
            selected = discover_indexed_streets(
                connection,
                excluded_ids=base_streets,
                count=AUTO_DEV_STREETS + AUTO_HOLDOUT_STREETS,
                seed=args.seed,
            )
            dev_streets = selected[:AUTO_DEV_STREETS]
            holdout_streets = selected[AUTO_DEV_STREETS:]
        dev, holdout, counts = build_workbooks(
            base_dev=base,
            dev_streets=dev_streets,
            holdout_streets=holdout_streets,
            query=lambda street: query_sqlserver(
                "rua",
                street,
                config,
                row_limit=MAX_SOURCE_ROWS_PER_STREET,
                connection=connection,
            ),
            rows_per_street=args.rows_per_street,
            seed=args.seed,
        )
    except ExtractError as exc:
        parser.error(f"source selection failed: {exc}")
    except Exception as exc:
        parser.error(f"source selection failed ({describe_error(exc)})")
    finally:
        if connection is not None:
            connection.close()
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
