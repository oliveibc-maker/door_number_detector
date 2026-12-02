"""Local address points with door numbers, for lookup by coordinates.

`build_address_db` converts an INSPIRE Addresses GeoPackage (such as INE's Base
Nacional de Moradas, or the EU GISCO copy `ADR_PT.gpkg`) into a small SQLite
file indexed by grid cell. `AddressPoints` reads that file without network access.
Only points whose locator parses as a door number are kept.
"""

import argparse
import json
import math
import sqlite3
import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from door_number_detector.core.parsing import parse_ocr_text

SCHEMA_VERSION = "1"
CELL_DEGREES = 0.0005
MAX_RADIUS_M = 200.0
_METRES_PER_DEGREE_LATITUDE = 110_540.0
_METRES_PER_DEGREE_LONGITUDE = 111_320.0
_ENVELOPE_BYTES = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
_ACCEPTED_SRS = {4258, 4326}  # ETRS89 and WGS84 agree to well under a metre here.


@dataclass(frozen=True)
class AddressPoint:
    numbers: tuple[str, ...]
    distance_m: float
    latitude: float
    longitude: float
    street: str
    postcode: str


def door_numbers(locator: str | None) -> tuple[str, ...]:
    """Door numbers in an address locator, normalised like OCR readings ("12 a" -> "12A")."""
    if not locator or not locator.strip():
        return ()
    return tuple(dict.fromkeys(parse_ocr_text(locator)))


def gpkg_point(blob: bytes) -> tuple[float, float] | None:
    """(x, y) of a GeoPackage POINT or single-point MULTIPOINT geometry, else None."""
    if len(blob) < 8 or blob[:2] != b"GP":
        raise ValueError("not a GeoPackage geometry")
    flags = blob[3]
    if flags & 0b10000:
        return None
    envelope = _ENVELOPE_BYTES.get((flags >> 1) & 0b111)
    if envelope is None:
        raise ValueError("invalid GeoPackage envelope")
    offset = 8 + envelope

    def read_header(position):
        order = "<" if blob[position] == 1 else ">"
        (kind,) = struct.unpack_from(order + "I", blob, position + 1)
        return order, kind % 1000, position + 5

    order, kind, offset = read_header(offset)
    if kind == 4:
        (count,) = struct.unpack_from(order + "I", blob, offset)
        if count != 1:
            return None
        order, kind, offset = read_header(offset + 4)
    if kind != 1:
        return None
    x, y = struct.unpack_from(order + "dd", blob, offset)
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return x, y


def _cell(latitude: float, longitude: float) -> tuple[int, int]:
    return math.floor(latitude / CELL_DEGREES), math.floor(longitude / CELL_DEGREES)


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _address_table(connection: sqlite3.Connection) -> tuple[str, str]:
    rows = connection.execute(
        "SELECT table_name, column_name, srs_id FROM gpkg_geometry_columns "
        "WHERE upper(geometry_type_name) IN ('POINT', 'MULTIPOINT')"
    ).fetchall()
    for table, column, srs in rows:
        names = {row[1] for row in connection.execute(f"PRAGMA table_info({_quoted(table)})")}
        if "locatordesignator" in names:
            if srs not in _ACCEPTED_SRS:
                raise ValueError("address table must use EPSG:4258 or EPSG:4326")
            return table, column
    raise ValueError("no point table with a locatordesignator column")


def _source_rows(path: Path) -> Iterator[tuple[object, ...]]:
    connection = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        table, column = _address_table(connection)
        names = {row[1] for row in connection.execute(f"PRAGMA table_info({_quoted(table)})")}
        street = "thoroughfare" if "thoroughfare" in names else "''"
        postcode = "postcode" if "postcode" in names else "''"
        query = (
            f"SELECT {_quoted(column)}, locatordesignator, {street}, {postcode} "
            f"FROM {_quoted(table)}"
        )
        yield from connection.execute(query)
    finally:
        connection.close()


def build_address_db(source: Path, output: Path) -> dict[str, int]:
    """Write numbered address points from an INSPIRE GeoPackage to a new SQLite file."""
    if output.exists():
        raise ValueError("output already exists")
    counts = {"source_points": 0, "numbered_points": 0, "skipped_geometry": 0}
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.unlink(missing_ok=True)
    connection = sqlite3.connect(temporary)
    try:
        connection.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE points (
                cy INTEGER NOT NULL, cx INTEGER NOT NULL,
                latitude REAL NOT NULL, longitude REAL NOT NULL,
                numbers TEXT NOT NULL, street TEXT NOT NULL, postcode TEXT NOT NULL
            );
            """
        )
        batch: list[tuple[object, ...]] = []
        for blob, locator, street, postcode in _source_rows(source):
            counts["source_points"] += 1
            numbers = door_numbers(locator if isinstance(locator, str) else None)
            if not numbers:
                continue
            point = gpkg_point(blob) if isinstance(blob, bytes) else None
            if point is None or not (-180 <= point[0] <= 180 and -90 <= point[1] <= 90):
                counts["skipped_geometry"] += 1
                continue
            longitude, latitude = point
            batch.append(
                (
                    *_cell(latitude, longitude),
                    latitude,
                    longitude,
                    " ".join(numbers),
                    str(street or "").strip(),
                    str(postcode or "").strip(),
                )
            )
            counts["numbered_points"] += 1
            if len(batch) >= 50_000:
                connection.executemany("INSERT INTO points VALUES (?, ?, ?, ?, ?, ?, ?)", batch)
                batch.clear()
        connection.executemany("INSERT INTO points VALUES (?, ?, ?, ?, ?, ?, ?)", batch)
        connection.execute("CREATE INDEX points_cell ON points (cy, cx)")
        connection.executemany(
            "INSERT INTO meta VALUES (?, ?)",
            [("schema_version", SCHEMA_VERSION), ("source_name", source.name)]
            + [(key, str(value)) for key, value in counts.items()],
        )
        connection.commit()
    finally:
        connection.close()
    temporary.replace(output)
    return counts


def _distance_m(latitude: float, longitude: float, other_lat: float, other_lon: float) -> float:
    dy = (other_lat - latitude) * _METRES_PER_DEGREE_LATITUDE
    dx = (
        (other_lon - longitude)
        * _METRES_PER_DEGREE_LONGITUDE
        * math.cos(math.radians((latitude + other_lat) / 2))
    )
    return math.hypot(dx, dy)


class AddressPoints:
    """Read-only access to a file written by `build_address_db`."""

    def __init__(self, path: Path):
        if not Path(path).is_file():
            raise ValueError("address database does not exist")
        self._connection = sqlite3.connect(
            f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True
        )
        try:
            version = self._connection.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            self._connection.close()
            raise ValueError("not an address database") from exc
        if version is None or version[0] != SCHEMA_VERSION:
            self._connection.close()
            raise ValueError("unsupported address database version")

    def close(self) -> None:
        self._connection.close()

    def near(self, latitude: float, longitude: float, radius_m: float) -> list[AddressPoint]:
        """Numbered points within `radius_m`, nearest first."""
        if not math.isfinite(radius_m) or not 0 < radius_m <= MAX_RADIUS_M:
            raise ValueError(f"radius must be in (0, {MAX_RADIUS_M:g}] metres")
        if not (math.isfinite(latitude) and math.isfinite(longitude)):
            raise ValueError("coordinates must be finite")
        delta_lat = radius_m / _METRES_PER_DEGREE_LATITUDE
        delta_lon = radius_m / (
            _METRES_PER_DEGREE_LONGITUDE * max(math.cos(math.radians(latitude)), 0.01)
        )
        low = _cell(latitude - delta_lat, longitude - delta_lon)
        high = _cell(latitude + delta_lat, longitude + delta_lon)
        rows = self._connection.execute(
            "SELECT latitude, longitude, numbers, street, postcode FROM points "
            "WHERE cy BETWEEN ? AND ? AND cx BETWEEN ? AND ?",
            (low[0], high[0], low[1], high[1]),
        )
        points = []
        for point_lat, point_lon, numbers, street, postcode in rows:
            distance = _distance_m(latitude, longitude, point_lat, point_lon)
            if distance <= radius_m:
                points.append(
                    AddressPoint(
                        tuple(numbers.split()), distance, point_lat, point_lon, street, postcode
                    )
                )
        points.sort(key=lambda point: point.distance_m)
        return points


def lookup_number(
    points: Sequence[AddressPoint], *, max_distance_m: float, margin_m: float
) -> str | None:
    """The nearest point's number, or None when it is too far or a rival is too close.

    A rival is a point with a different number less than `margin_m` farther than the
    nearest point. Points with several numbers are never answered.
    """
    if not points:
        return None
    nearest = points[0]
    if nearest.distance_m > max_distance_m or len(nearest.numbers) != 1:
        return None
    number = nearest.numbers[0]
    for other in points[1:]:
        if other.numbers == nearest.numbers:
            continue
        if other.distance_m < nearest.distance_m + margin_m:
            return None
        break
    return number


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="INSPIRE Addresses GeoPackage")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    from door_number_detector.core.capture import _outside_repository

    try:
        counts = build_address_db(args.source, _outside_repository(args.output))
    except (OSError, ValueError, sqlite3.DatabaseError) as exc:
        parser.error(str(exc))
    print(json.dumps(counts, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
