"""A vision-language model works one record the way a person does: step H2 of
docs/agents/human-method-plan.md. It gets top-down maps with the record's pin and the
nearby Street View panoramas, chooses its own views, and answers with a door number,
"none" or "?".

    python -m door_number_detector.core.street_agent probe TARGETS --output DIR
    python -m door_number_detector.core.street_agent run TARGETS --output DIR
    python -m door_number_detector.core.street_agent compare PERSON_SHEET MODEL_SHEET

TARGETS is a blind-test sheet (only its ID and MAP columns are read) or a workbook with
LATITUDE and LONGITUDE. The model is never given a registry number or a person's answer,
and no coordinate as text; the maps show where the pin is. `probe` and `run` request
nothing without --confirm-spend. The output must be outside the repository: it holds
coordinates, imagery and numbers read from the street. Only counts are printed.

`run` writes DIR/answers.xlsx in the blind-test sheet's layout, so
`scripts/blind_test.py score` compares it with the registry.
"""

import argparse
import hashlib
import json
import math
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import requests
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from PIL import Image, ImageDraw, ImageFont, ImageStat
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from door_number_detector.core.address_points import AddressPoint, AddressPoints
from door_number_detector.core.capture import IMAGE_COST_EUR, _outside_repository, _valid_rows
from door_number_detector.core.config import Config
from door_number_detector.core.google_street_view import (
    CameraPosition,
    NoImageryAvailable,
    StreetViewFetcher,
)
from door_number_detector.core.panoramas import MAX_DISTANCE_M, discover_panoramas
from door_number_detector.core.parsing import parse_ocr_text
from door_number_detector.core.sources import read_excel_any
from door_number_detector.core.street_model import number_key
from door_number_detector.core.vlm_reader import DEFAULT_GATEWAY_MODEL, GatewayError, GatewayReader

# Settings of a run. They may change after trials on the hand-checked rows only, never
# after the scored rows have been run.
MAX_VIEWS = 25
MAX_PANORAMAS = 12
RING_RADII_M = (20, 35)
RING_STEP_DEGREES = 45
# The maps shown, in order: a wide and a close aerial photograph, then Google's road map
# of the close frame. Google serves no satellite images to accounts in the EEA.
MAPS = (("aerial", 19), ("aerial", 20), ("road", 20))
CLOSE_ZOOM = 20
AERIAL_URL = "https://ortos.dgterritorio.gov.pt/wms/ortosat2023"
AERIAL_LAYER = "ortoSat2023-CorVerdadeira"
AERIAL_SOURCE = "DGT OrtoSat 2023, 30 cm"
BLANK_STD = 12.0  # outside the photograph's coverage the service returns a plain image
MAP_SIZE = 640
MAP_SCALE = 2
ADDRESS_RADIUS_M = 40.0
REGISTER_AGREE_M = 15.0  # a register point this near the pin is a second source
# The rule of `_weigh`. 2, decided by the user on 2026-12-06 (step H3): a number read with
# doubt no longer counts by itself. In runs B and C such answers were wrong more often than
# right, while those read as sure were right 20 times in 22.
WEIGH_RULE = 2
DEFAULT_FOV = 60
# View pictures are shown at this size, so that a pixel is one unit of the 0 to 1000 scale
# of view_x and view_y: in run A the model gave pixels of a 640 pixel picture.
VIEW_SIDE = 1000
FOV_RANGE = (15, 90)
PITCH_RANGE = (-45, 45)
REASONING_EFFORT = "medium"
MAX_INVALID = 3
# An answer without a read number and with fewer close views than this is sent back once.
CLOSE_FOV = 25
MIN_CLOSE_VIEWS = 3
MAX_EXTRA_TURNS = 6
MAX_INPUT_TOKENS = 25_000_000
GATEWAY_TIMEOUT_S = 300

# List prices, for the preview only.
MAP_COST_USD = 0.002
GEOCODE_COST_USD = 0.005

SHEET_COLUMNS = (
    "ID",
    "MAP",
    "NUMBER",
    "SURE",
    "DECIDED_BY",
    "PIN_MISPLACED",
    "NOTES",
    "EVIDENCE",
)
SURE = ("sure", "fairly", "guess")
CONFIDENT = ("sure", "fairly")
# What a number rests on, as `_weigh` decides it.
EVIDENCE = (
    "read",
    "read_confirmed",
    "read_doubtful",
    "label_confirmed",
    "label",
    "register",
    "neighbours",
    "nothing",
)
DECIDED_BY = ("pin on the building", "numbers of the neighbours", "other")
AIMS = ("pin", "map_point", "view_point", "heading", "none")
LETTERS = "ABCDEFGHIJKL"
_STATUS = re.compile(r"[A-Z_]{1,40}")

INSTRUCTION = """\
You find the door number of one record in a database. The record is one door: a house door, a \
gate, a shop door or a garage door. It has only a coordinate, shown as the red ring on three \
top-down maps: two aerial photographs and Google's road map, which prints house numbers where \
Google has them. Maps are north-up: up is compass heading 0, right is 90.

Work as a careful person would:
1. Look at the maps first, from above. Find the exact centre of the red ring and decide which \
building or plot the record belongs to, and on which side of which street. The ring is often not \
on the roof but on the road or pavement just in front of the door it stands for: then the \
record's door is on the side of the street the ring is nearest to. Only when the ring is in the \
middle of the road do the maps not settle the side: look at the doors on both sides.
2. Then use Street View. The lettered blue dots are the places where photographs exist. Start at \
the panorama nearest the ring with aim "pin". A panorama often stands on a back or parallel \
street or does not show the building at all, so choose the panorama and the direction yourself. \
A door hidden from one panorama is often plain from the next one along the street: try the \
panoramas on both sides of the nearest one.
3. Find the door nearest the ring and look at it closely. A door number is small: in a wide view \
you usually cannot see it, so a wide view never shows that there is no number. Point at the door \
with aim "view_point" and a field of view of 15 to 25. The number can be above the door, beside \
it, on the door, or on the gate post, wall or letter box at the street. If a close view misses \
the door, point again. A number is read only when every digit and letter is clear: when two \
digits could be confused, look again from a nearer panorama.
4. The answer is the number of the door nearest the ring, not of the building's main entrance. A \
garage or side door with its own number, such as 3A beside 3, is a record of its own: when the \
ring is at that door, its number is the answer. Do not answer with the number of another door \
because it is easier to read. When the door nearest the ring has no number of its own, give the \
number of the entrance of the same property and mark it "fairly".
5. The numbers of the neighbouring doors, their order and the odd and even sides help to settle \
which door it is. Read them in Street View where you can.
6. House numbers printed on the maps and address-register points are clues, not answers: they \
often belong to a neighbouring building. Use them to know what to look for, then read the number \
on the building itself.

Every reply is one JSON object. To look, use action "view" with one of these aims:
- "pin": from panorama (its letter), face the red ring.
- "view_point": look at a point of a view you already have. Give view (its number) and view_x, \
view_y: the point's position in that picture, each from 0 to 1000 measured from its top left \
corner. Every view picture is 1000 by 1000 pixels, so these are pixel positions in it. The \
panorama and the direction are worked out for you. Use this to zoom in on a door, a plaque or a \
gate post.
- "map_point": from panorama, face the point map_x, map_y on MAP 2 or MAP 3 (they show the same \
area), each from 0 to 1000 measured from its top left corner.
- "heading": from panorama, face the compass heading you give.
Set fov (15 to 90; smaller is closer). For the aims other than "view_point", set pitch: the \
camera is about 2.5 m above the road, so doors are at or just below the horizon. Use pitch 0, or \
-5 to -10 for a door nearer than about 8 m. Look up only for a number high on a wall.

To finish, use action "answer" with these fields:
- number: as written at the door, including a letter suffix. "none" only if you looked closely \
(fov 25 or less) at the door nearest the ring and around it and there is no number, or if the \
maps and Street View show no building or entrance at the ring. If you could not read the number \
at the door, but Google's road map or a register point gives one for the building or plot the \
ring is on, give that number with read_in_view 0. "?" if nothing gives a number, or you cannot \
tell which door is the record's. Never invent a number, and never work one out from the \
neighbours' sequence alone.
- read_in_view: the number of the view in which you read this number at the record's door or its \
gate; 0 if you did not read it there.
- map_label: "yes" if Google's road map prints this number on the building or plot the ring is \
on, otherwise "no".
- neighbours_read: "yes" if you read in Street View the numbers of the doors on both sides of \
the record's door and this number fits between them, otherwise "no".
- sure: "sure" if you read it on the right door; "fairly" if you read it with some doubt about \
the door or a digit; "guess" if you did not read it.
- decided_by: what settled which door it is.
- pin_misplaced: "yes" only if the ring is not on or beside the building or plot of the door you \
chose.
Fill the fields you do not need with "none", "" or 0. In reasoning, say briefly what you see and \
why you do the next thing.
"""

PUSHBACK = """\
You have not read a number, and {left} views are left. Before you answer, look closely \
(aim view_point, fov 15 to 25) at the door nearest the red ring from the nearest panorama and \
from the next one along the street: above and beside the door, and the gate post or wall at \
the street. Then answer. If there is no building or entrance at the ring, answer again as \
before."""

_PROPERTIES: dict[str, object] = {
    "reasoning": {"type": "string"},
    "action": {"type": "string", "enum": ["view", "answer"]},
    "panorama": {"type": "string"},
    "aim": {"type": "string", "enum": list(AIMS)},
    "map_x": {"type": "integer"},
    "map_y": {"type": "integer"},
    "view": {"type": "integer"},
    "view_x": {"type": "integer"},
    "view_y": {"type": "integer"},
    "heading": {"type": "number"},
    "pitch": {"type": "number"},
    "fov": {"type": "number"},
    "number": {"type": "string"},
    "read_in_view": {"type": "integer"},
    "map_label": {"type": "string", "enum": ["yes", "no", "none"]},
    "neighbours_read": {"type": "string", "enum": ["yes", "no", "none"]},
    "sure": {"type": "string", "enum": [*SURE, "none"]},
    "decided_by": {"type": "string", "enum": [*DECIDED_BY, "none"]},
    "pin_misplaced": {"type": "string", "enum": ["no", "yes", "none"]},
}
STEP_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": _PROPERTIES,
    "required": list(_PROPERTIES),
    "additionalProperties": False,
}


class AgentError(RuntimeError):
    """A failure that stops the run, described without keys, URLs or coordinates."""


@dataclass(frozen=True)
class Target:
    case: str
    latitude: float
    longitude: float


# -- targets ---------------------------------------------------------------------------


def read_targets(path: Path) -> list[Target]:
    """The rows to work on: of a blind-test sheet only ID and the MAP link are read."""
    if path.suffix.lower() == ".xlsx":
        workbook = load_workbook(path)
        if "rows" in workbook.sheetnames:
            return _sheet_targets(workbook["rows"])
    dataframe = read_excel_any(path)
    rows = _valid_rows(dataframe, max(1, len(dataframe)))
    return [
        Target(f"c{number:04d}", float(str(row["LATITUDE"])), float(str(row["LONGITUDE"])))
        for number, row in enumerate(rows, start=1)
    ]


def _sheet_targets(sheet) -> list[Target]:
    header = [str(cell.value or "").strip().upper() for cell in sheet[1]]
    if "ID" not in header or "MAP" not in header:
        raise ValueError("the sheet needs the columns ID and MAP")
    targets = []
    for row in sheet.iter_rows(min_row=2):
        case = str(row[header.index("ID")].value or "").strip()
        if not case:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", case):
            raise ValueError("a row id is not a plain identifier")
        hyperlink = row[header.index("MAP")].hyperlink
        try:
            query = parse_qs(urlsplit(hyperlink.target).query)["query"][0]
            latitude, longitude = (float(part) for part in query.split(","))
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ValueError("a row has no map link with a coordinate") from None
        if not (-85 <= latitude <= 85 and -180 <= longitude <= 180):
            raise ValueError("a row's map link has no valid coordinate")
        targets.append(Target(case, latitude, longitude))
    if len({target.case for target in targets}) != len(targets):
        raise ValueError("row ids repeat")
    return targets


# -- maps ------------------------------------------------------------------------------


def _world(latitude: float, longitude: float, zoom: int) -> tuple[float, float]:
    """Web Mercator position in logical map pixels at `zoom`."""
    side = 256 * 2**zoom
    sine = math.sin(math.radians(latitude))
    x = (longitude + 180) / 360 * side
    y = (0.5 - math.log((1 + sine) / (1 - sine)) / (4 * math.pi)) * side
    return x, y


def to_pixel(
    latitude: float, longitude: float, centre: tuple[float, float], zoom: int
) -> tuple[float, float]:
    x, y = _world(latitude, longitude, zoom)
    centre_x, centre_y = _world(*centre, zoom)
    return (
        (x - centre_x + MAP_SIZE / 2) * MAP_SCALE,
        (y - centre_y + MAP_SIZE / 2) * MAP_SCALE,
    )


def from_pixel(x: float, y: float, centre: tuple[float, float], zoom: int) -> tuple[float, float]:
    side = 256 * 2**zoom
    centre_x, centre_y = _world(*centre, zoom)
    world_x = x / MAP_SCALE - MAP_SIZE / 2 + centre_x
    world_y = y / MAP_SCALE - MAP_SIZE / 2 + centre_y
    longitude = world_x / side * 360 - 180
    latitude = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * world_y / side))))
    return latitude, longitude


def metres_across(latitude: float, zoom: int) -> float:
    return MAP_SIZE * 156_543.03392 * math.cos(math.radians(latitude)) / 2**zoom


def draw_overlay(
    image: Image.Image,
    centre: tuple[float, float],
    zoom: int,
    panoramas: Sequence[CameraPosition],
    points: Sequence[AddressPoint] = (),
) -> Image.Image:
    """The map with the register points, the panoramas and, on top, the pin."""
    side = MAP_SIZE * MAP_SCALE
    canvas = image.convert("RGB").resize((side, side), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=22)
    for point in points:
        x, y = to_pixel(point.latitude, point.longitude, centre, zoom)
        draw.rectangle((x - 5, y - 5, x + 5, y + 5), fill=(255, 140, 0), outline=(0, 0, 0))
        draw.text(
            (x + 8, y - 12),
            "/".join(point.numbers[:3]),
            font=font,
            fill=(255, 170, 40),
            stroke_width=3,
            stroke_fill=(0, 0, 0),
        )
    for letter, camera in zip(LETTERS, panoramas):
        x, y = to_pixel(camera.latitude, camera.longitude, centre, zoom)
        draw.ellipse((x - 14, y - 14, x + 14, y + 14), fill=(20, 90, 220), outline=(255, 255, 255))
        draw.text((x, y), letter, font=font, fill=(255, 255, 255), anchor="mm")
    x, y = to_pixel(*centre, centre, zoom)
    draw.ellipse((x - 18, y - 18, x + 18, y + 18), outline=(255, 255, 255), width=7)
    draw.ellipse((x - 17, y - 17, x + 17, y + 17), outline=(230, 0, 0), width=4)
    draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(230, 0, 0))
    return canvas


_monotonic = time.monotonic  # a name of its own, so that a test can set the clock
STOP_FILE = "STOP"  # in an output folder: finish the record under way, then end the run
MAP_RETRY_BACKOFF_S = 2  # a retry waits this long times 1, 2, 4, ... (urllib3)


def _retrying(session: requests.Session) -> requests.Session:
    """A map request that dropped in transit, or came back 408, 429 or 5xx, is tried again
    up to five times, so one lost connection does not stop a run of days. An answer that is
    still bad after that reaches the caller, which turns it into an AgentError."""
    retry = Retry(
        total=5,
        connect=2,
        backoff_factor=MAP_RETRY_BACKOFF_S,
        status_forcelist=(408, 429, 500, 502, 503, 504),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class GoogleMaps:
    """The two Google requests the Street View client does not make."""

    STATIC_URL = "https://maps.googleapis.com/maps/api/staticmap"
    GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"

    def __init__(self, api_key: str, https_proxy: str = "", *, session=None):
        self._key = api_key
        if session is None:
            session = _retrying(requests.Session())
            if https_proxy:
                session.proxies.update({"http": https_proxy, "https": https_proxy})
        self._session = session

    def _get(self, name: str, url: str, params: dict[str, object]):
        try:
            response = self._session.get(url, params={**params, "key": self._key}, timeout=30)
        except (requests.RequestException, OSError) as exc:
            # The original message holds the URL, and so the key and the coordinate.
            raise AgentError(f"{name}: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise AgentError(f"{name}: HTTP {response.status_code}")
        return response

    def road_map(self, latitude: float, longitude: float, zoom: int) -> Image.Image:
        """Google's road map, with its house numbers, centred on the point."""
        response = self._get(
            "Static Maps",
            self.STATIC_URL,
            {
                "center": f"{latitude},{longitude}",
                "zoom": zoom,
                "size": f"{MAP_SIZE}x{MAP_SIZE}",
                "scale": MAP_SCALE,
                "maptype": "roadmap",
                "format": "png",
            },
        )
        if not response.headers.get("content-type", "").startswith("image"):
            raise AgentError("Static Maps: the answer is not an image")
        return Image.open(BytesIO(response.content)).convert("RGB")

    def street_address(self, latitude: float, longitude: float) -> str:
        """Google's street and number at a point, or "" when it gives no number."""
        response = self._get(
            "Geocoding",
            self.GEOCODE_URL,
            {"latlng": f"{latitude},{longitude}", "language": "pt-PT"},
        )
        try:
            data = response.json()
            status = str(data.get("status"))
            results = data.get("results") or []
        except (ValueError, AttributeError):
            raise AgentError("Geocoding: the answer is not JSON") from None
        if status not in ("OK", "ZERO_RESULTS"):
            raise AgentError(
                f"Geocoding: {status if _STATUS.fullmatch(status) else 'invalid status'}"
            )
        for result in results:
            parts = {
                kind: str(component.get("long_name", ""))
                for component in result.get("address_components", [])
                for kind in component.get("types", [])
            }
            if parts.get("street_number"):
                return f"{parts.get('route', '')} {parts['street_number']}".strip()[:120]
        return ""


class AerialPhotos:
    """Aerial photographs of mainland Portugal from DGT's public WMS, in the same Web
    Mercator frame as Google's maps. No key; DGT states no fees or constraints."""

    def __init__(self, *, session=None):
        if session is None:
            session = _retrying(requests.Session())
            session.trust_env = False  # HTTPS_PROXY on 402 is for Google only
        self._session = session

    def photo(self, latitude: float, longitude: float, zoom: int) -> Image.Image | None:
        """The photograph of the frame centred on the point, or None outside coverage."""
        x, y = _world(latitude, longitude, zoom)
        side = 256 * 2**zoom
        metres = 2 * math.pi * 6_378_137 / side  # Web Mercator metres per map pixel
        half = MAP_SIZE / 2 * metres
        east = (x / side - 0.5) * 2 * math.pi * 6_378_137
        north = (0.5 - y / side) * 2 * math.pi * 6_378_137
        params = {
            "service": "WMS",
            "request": "GetMap",
            "version": "1.3.0",
            "layers": AERIAL_LAYER,
            "styles": "",
            "crs": "EPSG:3857",
            "bbox": f"{east - half},{north - half},{east + half},{north + half}",
            "width": MAP_SIZE * MAP_SCALE,
            "height": MAP_SIZE * MAP_SCALE,
            "format": "image/jpeg",
        }
        try:
            response = self._session.get(AERIAL_URL, params=params, timeout=90)
        except (requests.RequestException, OSError) as exc:
            raise AgentError(f"aerial photographs: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise AgentError(f"aerial photographs: HTTP {response.status_code}")
        if not response.headers.get("content-type", "").startswith("image"):
            raise AgentError("aerial photographs: the answer is not an image")
        image = Image.open(BytesIO(response.content)).convert("RGB")
        spread = max(ImageStat.Stat(image).stddev)
        return None if spread < BLANK_STD else image


# -- what a run has fetched ------------------------------------------------------------


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


class Store:
    """The output folder: fetched images and addresses are kept so that a restarted run
    does not pay for them again, and every paid request is counted."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.ledger: Counter[str] = Counter(_read_json(folder / "ledger.json"))
        self.addresses = _read_json(folder / "geocode.json")

    def add(self, **counts: int) -> None:
        self.ledger.update(counts)
        _write_json(self.folder / "ledger.json", dict(self.ledger))

    def image(
        self, case: str, key: str, counter: str, fetch: Callable[[], Image.Image | None]
    ) -> Image.Image | None:
        path = (
            self.folder / "images" / case / f"{hashlib.sha256(key.encode()).hexdigest()[:20]}.png"
        )
        if path.is_file():
            with Image.open(path) as held:
                return held.convert("RGB")
        self.add(**{counter: 1})
        started = _monotonic()
        try:
            image = fetch()
        finally:
            # A request that fails or is retried for a minute is the signal of a service
            # that is refusing, so its wait counts too.
            self.add(**{f"{counter}_wait_ms": round((_monotonic() - started) * 1000)})
        if image is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            image.convert("RGB").save(path)
        return image

    def address(self, maps: GoogleMaps, latitude: float, longitude: float) -> str:
        key = hashlib.sha256(f"{latitude},{longitude}".encode()).hexdigest()[:20]
        if key not in self.addresses:
            self.add(geocodes=1)
            self.addresses[key] = maps.street_address(latitude, longitude)
            _write_json(self.folder / "geocode.json", self.addresses)
        return self.addresses[key]


# -- one record ------------------------------------------------------------------------


def nearby_panoramas(street_view, latitude: float, longitude: float) -> list[CameraPosition]:
    """Panoramas within 45 m, nearest first: along the road as in `core.panoramas`, and
    on two rings around the pin, which find side and parallel streets. Free requests."""
    target = CameraPosition(latitude, longitude, None, False)
    try:
        if street_view.resolve_camera(latitude, longitude).fallback:
            raise AgentError("Street View metadata request failed; check the key")
    except NoImageryAvailable:
        pass
    found = {
        item.camera.pano_id: item.camera
        for item in discover_panoramas(street_view, latitude, longitude, max_panoramas=100)
    }
    for radius in RING_RADII_M:
        for bearing in range(0, 360, RING_STEP_DEGREES):
            point = StreetViewFetcher._offset_coordinate(latitude, longitude, bearing, radius)
            try:
                camera = street_view.resolve_camera(*point)
            except NoImageryAvailable:
                continue
            if camera.fallback or camera.pano_id is None:
                continue
            if StreetViewFetcher.distance_m(camera, target) <= MAX_DISTANCE_M:
                found.setdefault(camera.pano_id, camera)
    return sorted(
        found.values(),
        key=lambda camera: (StreetViewFetcher.distance_m(camera, target), camera.pano_id),
    )[:MAX_PANORAMAS]


def marked_map(
    target: Target,
    kind: str,
    zoom: int,
    *,
    maps: GoogleMaps,
    aerial: AerialPhotos,
    store: Store,
    cameras: Sequence[CameraPosition],
    points: Sequence[AddressPoint],
) -> Image.Image | None:
    """One of `MAPS` with the pin and the panoramas drawn on it, and on an aerial
    photograph the register points; None where there is no aerial photograph."""
    centre = (target.latitude, target.longitude)
    if kind == "road":
        plain = store.image(
            target.case, f"road|{zoom}", "google_road_maps", partial(maps.road_map, *centre, zoom)
        )
        if plain is None:
            raise AgentError("Static Maps: no image")
        return draw_overlay(plain, centre, zoom, cameras)
    plain = store.image(
        target.case, f"aerial|{zoom}", "aerial_maps", partial(aerial.photo, *centre, zoom)
    )
    return None if plain is None else draw_overlay(plain, centre, zoom, cameras, points)


def _map_caption(number: int, kind: str, zoom: int, latitude: float, shown: bool) -> str:
    across = f"{metres_across(latitude, zoom):.0f} m across"
    if kind == "road":
        return f"MAP {number}: Google road map, the same area as MAP 2, {across}:"
    if not shown:
        return f"MAP {number}: there is no aerial photograph of this place."
    return f"MAP {number}: aerial photograph ({AERIAL_SOURCE}), {across}:"


def _user(*content) -> dict[str, object]:
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": part} if isinstance(part, str) else part for part in content
        ],
    }


def _valid_step(payload: object) -> dict | None:
    if not isinstance(payload, dict) or payload.get("action") not in ("view", "answer"):
        return None
    step = {name: payload.get(name) for name in _PROPERTIES}
    texts = (
        "reasoning",
        "panorama",
        "aim",
        "number",
        "map_label",
        "neighbours_read",
        "sure",
        "decided_by",
        "pin_misplaced",
    )
    for name in texts:
        step[name] = str(step[name] or "")
    numbers = ("map_x", "map_y", "view", "view_x", "view_y", "heading", "pitch", "fov")
    for name in (*numbers, "read_in_view"):
        value = step[name]
        if isinstance(value, bool) or not isinstance(value, int | float):
            value = 0
        step[name] = value if math.isfinite(value) else 0
    return step


def direction_of_point(
    heading: float, pitch: float, fov: float, x: float, y: float
) -> tuple[float, float]:
    """Compass heading and pitch of the point (x, y) of a square Street View image
    taken at `heading`, `pitch` and horizontal field of view `fov`. x and y run from
    0 to 1000 from the top left corner. The image is a rectilinear projection."""
    half = math.tan(math.radians(fov) / 2)
    right = (x / 1000 * 2 - 1) * half
    up = (1 - y / 1000 * 2) * half
    h, p = math.radians(heading), math.radians(pitch)
    east = math.sin(h) * math.cos(p) + right * math.cos(h) - up * math.sin(h) * math.sin(p)
    north = math.cos(h) * math.cos(p) - right * math.sin(h) - up * math.cos(h) * math.sin(p)
    above = math.sin(p) + up * math.cos(p)
    return (
        math.degrees(math.atan2(east, north)) % 360,
        math.degrees(math.atan2(above, math.hypot(east, north))),
    )


def _view_number(value: float, taken: int) -> int | None:
    """`value` as the number of one of the `taken` views, or None."""
    return int(value) if value == int(value) and 1 <= value <= taken else None


def _heading(step: dict, camera: CameraPosition, target: Target) -> float | None:
    if step["aim"] == "pin":
        return StreetViewFetcher.heading_to_target(camera, target.latitude, target.longitude)
    if step["aim"] == "heading":
        return step["heading"] % 360
    if step["aim"] == "map_point":
        if not (0 <= step["map_x"] <= 1000 and 0 <= step["map_y"] <= 1000):
            return None
        side = MAP_SIZE * MAP_SCALE
        point = from_pixel(
            step["map_x"] / 1000 * side,
            step["map_y"] / 1000 * side,
            (target.latitude, target.longitude),
            CLOSE_ZOOM,
        )
        return StreetViewFetcher.heading_to_target(camera, *point)
    return None


def _view(
    step: dict, cameras: dict[str, CameraPosition], target: Target, views: Sequence[dict]
) -> tuple[str, CameraPosition, int, int, int] | str:
    """(panorama letter, camera, heading, pitch, fov) of a view step, or what is wrong."""
    heading: float | None
    if step["aim"] == "view_point":
        number = _view_number(step["view"], len(views))
        if number is None:
            return "There is no view with that number."
        if not (0 <= step["view_x"] <= 1000 and 0 <= step["view_y"] <= 1000):
            return "Give view_x and view_y from 0 to 1000."
        earlier = views[number - 1]
        letter = earlier["panorama"]
        camera = cameras[letter]
        heading, pitch = direction_of_point(
            earlier["heading"], earlier["pitch"], earlier["fov"], step["view_x"], step["view_y"]
        )
    else:
        letter = step["panorama"].strip().upper()
        if letter not in cameras:
            return "There is no panorama with that letter."
        camera = cameras[letter]
        heading = _heading(step, camera, target)
        if heading is None:
            return (
                "Give aim pin, view_point (view, view_x, view_y), "
                "map_point (map_x, map_y from 0 to 1000) or heading."
            )
        pitch = step["pitch"]
    pitch = min(max(pitch, PITCH_RANGE[0]), PITCH_RANGE[1])
    fov = min(max(step["fov"] or DEFAULT_FOV, FOV_RANGE[0]), FOV_RANGE[1])
    return letter, camera, round(heading) % 360, round(pitch), round(fov)


def _register_agrees(number: str, points: Sequence[AddressPoint]) -> bool:
    values = parse_ocr_text(number)
    return len(values) == 1 and any(
        values[0] in point.numbers and point.distance_m <= REGISTER_AGREE_M for point in points
    )


def _weigh(
    step: dict, number: str, views: Sequence[dict], points: Sequence[AddressPoint]
) -> tuple[str, str]:
    """(what a number rests on, how sure it is written). The model reports what it saw. A
    number counts as confident when the model read it and is sure, or when it did not
    claim a reading and the road map prints the number and a second independent source
    agrees. A number read with doubt never counts: with a label and a second source behind
    it (`read_confirmed`) it was right 2 times in 7 in runs B and C."""
    cited = _view_number(step["read_in_view"], len(views))
    read = cited is not None and views[cited - 1]["shown"]
    if read and step["sure"] == "sure":
        return "read", "sure"
    label = step["map_label"] == "yes"
    register = _register_agrees(number, points)
    neighbours = step["neighbours_read"] == "yes"
    confirmed = label and (register or neighbours)
    if read:
        return ("read_confirmed" if confirmed else "read_doubtful"), "guess"
    if confirmed:
        return "label_confirmed", "fairly"
    for evidence, held in (("label", label), ("register", register), ("neighbours", neighbours)):
        if held:
            return evidence, "guess"
    return "nothing", "guess"


def _answer(step: dict, views: Sequence[dict], points: Sequence[AddressPoint]) -> dict[str, str]:
    text = ILLEGAL_CHARACTERS_RE.sub("", step["number"]).strip()[:20]
    if text.lower() in ("", "?"):
        number = "?"
    elif text.lower() in ("none", "sn", "s/n"):
        number = "none"
    else:
        number = text
    given = number not in ("?", "none")
    evidence, sure = _weigh(step, number, views, points) if given else ("", "")
    return {
        "number": number,
        "sure": sure,
        "evidence": evidence,
        "model_sure": step["sure"] if given else "",
        "decided_by": step["decided_by"] if given and step["decided_by"] in DECIDED_BY else "",
        "pin_misplaced": step["pin_misplaced"]
        if given and step["pin_misplaced"] in ("no", "yes")
        else "",
        "note": ILLEGAL_CHARACTERS_RE.sub(" ", step["reasoning"])[:500],
    }


def _unanswered(reason: str) -> dict[str, str]:
    return {
        "number": "?",
        "sure": "",
        "evidence": "",
        "model_sure": "",
        "decided_by": "",
        "pin_misplaced": "",
        "note": reason,
    }


def _gave_up_early(
    answer: dict[str, str],
    cameras: Sequence[CameraPosition],
    views: Sequence[dict],
    max_views: int,
) -> bool:
    """Whether the model answers without a read number after hardly looking closely,
    although it still could."""
    close = sum(view["shown"] and view["fov"] <= CLOSE_FOV for view in views)
    return (
        bool(cameras)
        and not answer["evidence"].startswith("read")
        and close < MIN_CLOSE_VIEWS
        and len(views) < max_views
    )


def _offered(target: Target, cameras: Sequence[CameraPosition]) -> list[dict[str, object]]:
    """The panoramas offered to the model, as the record keeps them: no position, no id."""
    pin = CameraPosition(target.latitude, target.longitude, None, False)
    return [
        {
            "letter": letter,
            "distance_m": round(StreetViewFetcher.distance_m(camera, pin)),
            "heading_to_pin": round(
                StreetViewFetcher.heading_to_target(camera, pin.latitude, pin.longitude)
            )
            % 360,
            "date": camera.date,
        }
        for letter, camera in zip(LETTERS, cameras)
    ]


def _opening(
    target: Target,
    cameras: Sequence[CameraPosition],
    maps_shown: Sequence[tuple[str, int, dict[str, object] | None]],
    clues: Sequence[str],
    max_views: int,
) -> list[object]:
    pin = CameraPosition(target.latitude, target.longitude, None, False)
    content: list[object] = []
    for number, (kind, zoom, part) in enumerate(maps_shown, start=1):
        content.append(_map_caption(number, kind, zoom, target.latitude, part is not None))
        if part is not None:
            content.append(part)
    if cameras:
        lines = ["Panoramas (blue dots):"]
        for letter, camera in zip(LETTERS, cameras):
            heading = StreetViewFetcher.heading_to_target(camera, pin.latitude, pin.longitude)
            lines.append(
                f"{letter}: {StreetViewFetcher.distance_m(camera, pin):.0f} m from the pin; "
                f"the pin is at heading {heading:.0f} from here"
                + (f"; photographed {camera.date}" if camera.date else "")
            )
        content.append("\n".join(lines))
        content.append(f"You may request up to {max_views} views.")
    else:
        content.append(
            "There are no Street View photographs within 45 m. Answer from the maps and clues."
        )
    return content + list(clues)


def work_record(
    target: Target,
    *,
    reader,
    street_view,
    maps: GoogleMaps,
    aerial: AerialPhotos,
    store: Store,
    address_points=None,
    geocode: bool = False,
    max_views: int = MAX_VIEWS,
    max_input_tokens: int = MAX_INPUT_TOKENS,
) -> tuple[dict[str, object], list[dict[str, object]]]:
    """Let the model work one record; returns its answer, which also keeps the panoramas
    offered and every step the model gave, and the views it took."""
    centre = (target.latitude, target.longitude)
    cameras = nearby_panoramas(street_view, *centre)
    by_letter = dict(zip(LETTERS, cameras))
    points = address_points.near(*centre, ADDRESS_RADIUS_M) if address_points else []
    shown = []
    for kind, zoom in MAPS:
        image = marked_map(
            target,
            kind,
            zoom,
            maps=maps,
            aerial=aerial,
            store=store,
            cameras=cameras,
            points=points,
        )
        part = None if image is None else reader.image_part(image, max_side=MAP_SIZE * MAP_SCALE)
        shown.append((kind, zoom, part))
    clues = []
    if points:
        clues.append(
            "Orange squares on the aerial photographs: points of the national address "
            "register (2023) with their numbers. Clues only: often several metres off or out "
            "of date."
        )
    if geocode:
        address = store.address(maps, *centre)
        clues.append(
            f"Google's address at the pin (a clue only): {address}"
            if address
            else "Google gives no street number at the pin."
        )
    messages: list[dict[str, object]] = [
        {"role": "system", "content": INSTRUCTION},
        _user(*_opening(target, cameras, shown, clues, max_views)),
    ]
    views: list[dict[str, object]] = []
    steps: list[dict[str, object]] = []  # every valid step, with what came of it
    final = _unanswered("no valid answer within the limits")
    invalid = 0
    pushed_back = False
    shown_view = ""  # the caption of the view image in the last message, if one is
    for _ in range(max_views + MAX_EXTRA_TURNS):
        if store.ledger["gateway_input_tokens"] >= max_input_tokens:
            raise AgentError("the input token cap is reached")
        usage = reader.usage
        before = (
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_tokens,
            usage.cache_written_tokens,
        )
        started = _monotonic()
        try:
            payload, refused = reader.chat(messages, "step", STEP_SCHEMA)
        except GatewayError as exc:
            # The gateway now and then refuses one image outright; go on without it.
            if not (shown_view and str(exc).startswith("HTTP 400")):
                raise
            messages[-1] = _user(shown_view + " This image could not be shown.")
            views[-1]["shown"] = False
            shown_view = ""
            store.add(images_refused_by_gateway=1)
            continue
        shown_view = ""
        # Gross input tokens, which the cap counts, then the same tokens by cache use.
        gross = usage.input_tokens - before[0]
        read = usage.cache_read_tokens - before[2]
        written = usage.cache_written_tokens - before[3]
        store.add(
            gateway_calls=1,
            gateway_wait_ms=round((_monotonic() - started) * 1000),
            gateway_input_tokens=gross,
            gateway_output_tokens=usage.output_tokens - before[1],
            gateway_cache_read_tokens=read,
            gateway_cache_written_tokens=written,
            gateway_uncached_input_tokens=max(0, gross - read - written),
        )
        if refused:
            final = _unanswered("the model declined")
            break
        step = _valid_step(payload)
        view: tuple[str, CameraPosition, int, int, int] | str
        if step is None:
            view = "That was not a valid step. Reply with the JSON object only."
        else:
            messages.append({"role": "assistant", "content": json.dumps(step)})
            if step["action"] == "answer":
                answer = _answer(step, views, points)
                if pushed_back or not _gave_up_early(answer, cameras, views, max_views):
                    steps.append({**step, "outcome": "answer"})
                    final = answer
                    break
                pushed_back = True
                steps.append({**step, "outcome": "pushback"})
                store.add(pushbacks=1)
                messages.append(_user(PUSHBACK.format(left=max_views - len(views))))
                continue
            if len(views) >= max_views:
                view = "No views are left. Reply with action answer."
            else:
                view = _view(step, by_letter, target, views)
        if step is None or isinstance(view, str):
            if step is not None:
                steps.append({**step, "outcome": view})
            invalid += 1
            store.add(invalid_steps=1)
            if invalid > MAX_INVALID:
                break
            messages.append(_user(view))
            continue
        letter, camera, heading, pitch, fov = view
        image = store.image(
            target.case,
            f"view|{camera.pano_id}|{heading}|{pitch}|{fov}",
            "street_view_images",
            partial(street_view.get_image, camera, heading, pitch, fov),
        )
        views.append(
            {
                "panorama": letter,
                "heading": heading,
                "pitch": pitch,
                "fov": fov,
                "aim": step["aim"],
                "from_view": int(step["view"]) if step["aim"] == "view_point" else 0,
                "shown": image is not None,  # False too if the gateway then refuses it
            }
        )
        steps.append({**step, "outcome": f"view {len(views)}"})
        store.add(views_taken=1)
        caption = (
            f"View {len(views)} of at most {max_views}: panorama {letter}, heading {heading}, "
            f"pitch {pitch}, fov {fov}. Views left: {max_views - len(views)}."
        )
        if geocode:
            address = store.address(maps, camera.latitude, camera.longitude)
            if address:
                caption += f" Google's address at this panorama (a clue only): {address}."
        if image is None:
            messages.append(_user(caption + " There is no image for this view."))
        else:
            hint = (
                f" The picture is {VIEW_SIDE} by {VIEW_SIDE} pixels. To look closer at something "
                f"in this picture, use aim view_point with view {len(views)}."
            )
            picture = image.resize((VIEW_SIDE, VIEW_SIDE), Image.Resampling.LANCZOS)
            messages.append(_user(caption + hint, reader.image_part(picture, max_side=VIEW_SIDE)))
            shown_view = caption
    return {**final, "panoramas": _offered(target, cameras), "steps": steps}, views


# -- a run -----------------------------------------------------------------------------


def write_answers(path: Path, targets: Sequence[Target], answers: dict[str, dict]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "rows"
    sheet.append(SHEET_COLUMNS)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for target in targets:
        answer = answers.get(target.case)
        if answer is None:
            continue
        sheet.append(
            [
                target.case,
                "open map",
                answer["number"],
                answer["sure"],
                answer["decided_by"],
                answer["pin_misplaced"],
                answer["note"],
                answer.get("evidence", ""),
            ]
        )
        link = sheet.cell(row=sheet.max_row, column=2)
        link.hyperlink = (
            f"https://www.google.com/maps/search/?api=1&query={target.latitude},{target.longitude}"
        )
        link.style = "Hyperlink"
        for column in (3, 7):
            cell = sheet.cell(row=sheet.max_row, column=column)
            cell.data_type = "s"  # a model's text must never become a formula
    temporary = path.with_name(path.stem + ".tmp.xlsx")
    workbook.save(temporary)
    temporary.replace(path)


def _answers(folder: Path, targets: Sequence[Target]) -> dict[str, dict]:
    held = {}
    for target in targets:
        path = folder / "cases" / f"{target.case}.json"
        if path.is_file():
            held[target.case] = _read_json(path)
    return held


def _check_settings(folder: Path, settings: dict[str, object]) -> None:
    """One output folder holds one run: other settings would mix two experiments."""
    path = folder / "settings.json"
    if path.is_file():
        if _read_json(path) != settings:
            raise ValueError("this output folder holds a run with other settings")
    else:
        _write_json(path, settings)


def run_summary(
    targets: Sequence[Target], answers: dict[str, dict], store: Store
) -> dict[str, object]:
    kinds = Counter(
        "cannot_tell" if a["number"] == "?" else "no_number" if a["number"] == "none" else "number"
        for a in answers.values()
    )
    sure = Counter(a["sure"] for a in answers.values() if a["sure"])
    # Case files of earlier runs lack the evidence of a number and the aim of a view.
    evidence = Counter(
        a.get("evidence") or "not_recorded"
        for a in answers.values()
        if a.get("number") not in (None, "?", "none")
    )
    views = [view for a in answers.values() for view in a.get("views", [])]
    aims = Counter(view.get("aim") or "not_recorded" for view in views)
    summary: dict[str, object] = {
        "records": len(targets),
        "records_done": len(answers),
        "answers": dict(sorted(kinds.items())),
        "numbers_by_how_sure": dict(sorted(sure.items())),
        "numbers_by_evidence": dict(sorted(evidence.items())),
        "views_by_aim": dict(sorted(aims.items())),
        "close_views": sum(view.get("fov", FOV_RANGE[1]) <= CLOSE_FOV for view in views),
        "paid_requests": dict(sorted(store.ledger.items())),
        "street_view_cost_eur": round(store.ledger["street_view_images"] * IMAGE_COST_EUR, 4),
    }
    by_cache = _input_tokens_by_cache(store.ledger)
    if by_cache:
        summary["input_tokens_by_cache"] = by_cache
    waits = mean_wait_ms(store.ledger)
    if waits:
        summary["mean_wait_ms_per_request"] = waits
    return summary


# The requests a ledger counts, and the key under which the time spent waiting for them
# is kept (a request that failed is counted and timed too, except a gateway call).
_TIMED_REQUESTS = (
    ("gateway", "gateway_calls", "gateway_wait_ms"),
    ("street_view", "street_view_images", "street_view_images_wait_ms"),
    ("road_map", "google_road_maps", "google_road_maps_wait_ms"),
    ("aerial", "aerial_maps", "aerial_maps_wait_ms"),
)


def mean_wait_ms(ledger: Counter[str]) -> dict[str, int]:
    """The mean wait per request, in milliseconds, of each service whose wait the ledger
    kept. A folder of an earlier run has none; one resumed with this code counts the
    earlier requests too, which understates the mean, so a trial uses a new folder."""
    return {
        name: round(ledger[waited] / ledger[counted])
        for name, counted, waited in _TIMED_REQUESTS
        if waited in ledger and ledger[counted]
    }


def _input_tokens_by_cache(ledger: Counter[str]) -> dict[str, object]:
    """The gateway's input tokens split by cache use; empty for a folder whose runs did not
    keep the split. Calls made before the split was kept are counted as `not_split`."""
    if "gateway_uncached_input_tokens" not in ledger:
        return {}
    read = ledger["gateway_cache_read_tokens"]
    written = ledger["gateway_cache_written_tokens"]
    uncached = ledger["gateway_uncached_input_tokens"]
    split = read + written + uncached
    return {
        "gross": ledger["gateway_input_tokens"],
        "read_from_cache": read,
        "written_to_cache": written,
        "uncached": uncached,
        "not_split": ledger["gateway_input_tokens"] - split,
        "read_share": round(read / split, 4) if split else 0.0,
    }


def preview(targets, folder: Path, *, max_views: int, geocode: bool) -> dict[str, object]:
    pending = len(targets) - len(_answers(folder, targets))
    return {
        "records": len(targets),
        "records_still_to_do": pending,
        "max_street_view_images": pending * max_views,
        "max_street_view_cost_eur": round(pending * max_views * IMAGE_COST_EUR, 2),
        "google_road_maps": pending,
        "aerial_photographs_free": pending * (len(MAPS) - 1),
        "max_address_requests": pending * (1 + MAX_PANORAMAS) if geocode else 0,
        "max_maps_and_address_cost_usd": round(
            pending * MAP_COST_USD
            + (pending * (1 + MAX_PANORAMAS) * GEOCODE_COST_USD if geocode else 0),
            2,
        ),
        "max_gateway_calls": pending * (max_views + MAX_EXTRA_TURNS),
        "confirmation_required": True,
    }


# -- comparison with a person ----------------------------------------------------------


def _confident_numbers(path: Path) -> dict[str, str | None]:
    """Per row id the single number marked sure or fairly, else None."""
    sheet = load_workbook(path, data_only=True)["rows"]
    rows = sheet.iter_rows(values_only=True)
    header = [str(value or "").strip().upper() for value in next(rows, ())]
    numbers = {}
    for values in rows:
        row = dict(zip(header, ("" if v is None else str(v).strip() for v in values)))
        if not row.get("ID"):
            continue
        found = parse_ocr_text(row.get("NUMBER", ""))
        confident = row.get("SURE", "").lower() in CONFIDENT and len(found) == 1
        numbers[row["ID"]] = found[0] if confident else None
    return numbers


def compare(person: Path, model: Path) -> dict[str, int]:
    """How the model's confident numbers relate to a person's on the same rows."""
    first, second = _confident_numbers(person), _confident_numbers(model)
    counts: Counter[str] = Counter(
        dict.fromkeys(
            (
                "rows_in_both",
                "both_same",
                "both_differ_in_suffix_only",
                "both_differ",
                "person_only",
                "model_only",
                "neither",
            ),
            0,
        )
    )
    for case in first.keys() & second.keys():
        counts["rows_in_both"] += 1
        a, b = first[case], second[case]
        if a is None or b is None:
            counts["neither" if a is b else "person_only" if b is None else "model_only"] += 1
        elif a == b:
            counts["both_same"] += 1
        elif number_key(a) is not None and number_key(a) == number_key(b):
            counts["both_differ_in_suffix_only"] += 1
        else:
            counts["both_differ"] += 1
    return dict(counts)


# -- command line ----------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("probe", "fetch one record's maps to look at"),
        ("run", "let the model work the records"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("targets", type=Path)
        command.add_argument("--output", type=Path, required=True)
        command.add_argument("--address-db", type=Path, help="draw register points on the maps")
        command.add_argument(
            "--geocode", action="store_true", help="give Google's address at the pin and views"
        )
        command.add_argument("--confirm-spend", action="store_true")
    probe = commands.choices["probe"]
    probe.add_argument("--id", dest="case", help="row id; default the first row")
    running = commands.choices["run"]
    running.add_argument("--limit", type=int, help="only the first N rows")
    running.add_argument("--max-views", type=int, default=MAX_VIEWS)
    running.add_argument("--max-input-tokens", type=int, default=MAX_INPUT_TOKENS)
    running.add_argument("--model", help="gateway model name; default AI_GATEWAY_MODEL")
    running.add_argument("--reasoning-effort", default=REASONING_EFFORT)
    comparing = commands.add_parser("compare", help="compare two sheets of the same rows")
    comparing.add_argument("person", type=Path)
    comparing.add_argument("model", type=Path)
    return parser


def _google(config: Config) -> tuple[StreetViewFetcher, GoogleMaps, AerialPhotos]:
    return (
        StreetViewFetcher(
            config.google_api_key,
            size=config.street_view_size,
            https_proxy=config.https_proxy,
        ),
        GoogleMaps(config.google_api_key, config.https_proxy),
        AerialPhotos(),
    )


def _probe(args, targets: Sequence[Target], folder: Path) -> dict[str, object]:
    chosen = [target for target in targets if args.case in (None, target.case)][:1]
    if not chosen:
        raise ValueError("no row has that id")
    if not args.confirm_spend:
        return {
            "google_road_maps": 1,
            "aerial_photographs_free": len(MAPS) - 1,
            "address_requests": int(args.geocode),
            "confirmation_required": True,
        }
    target = chosen[0]
    centre = (target.latitude, target.longitude)
    street_view, maps, aerial = _google(Config())
    store = Store(folder)
    cameras = nearby_panoramas(street_view, *centre)
    points: list[AddressPoint] = []
    if args.address_db:
        points = AddressPoints(args.address_db).near(*centre, ADDRESS_RADIUS_M)
    saved = 0
    for number, (kind, zoom) in enumerate(MAPS, start=1):
        image = marked_map(
            target,
            kind,
            zoom,
            maps=maps,
            aerial=aerial,
            store=store,
            cameras=cameras,
            points=points,
        )
        if image is not None:
            path = folder / "probe" / f"{target.case}-map{number}-{kind}-zoom{zoom}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            image.save(path)
            saved += 1
    result: dict[str, object] = {
        "panoramas_found": len(cameras),
        "register_points_drawn": len(points),
        "maps_saved_in_the_probe_folder": saved,
    }
    if args.geocode:
        result["google_gave_a_street_number"] = bool(store.address(maps, *centre))
    return result


def _run(args, targets: Sequence[Target], folder: Path) -> tuple[dict[str, object], int]:
    if not args.confirm_spend:
        return preview(targets, folder, max_views=args.max_views, geocode=args.geocode), 0
    config = Config()
    reader = GatewayReader(
        config.ai_gateway_base_url,
        config.ai_gateway_api_key,
        args.model or config.ai_gateway_model or DEFAULT_GATEWAY_MODEL,
        ca_file=config.ai_gateway_ca_file,
        reasoning_effort=args.reasoning_effort,
        timeout=GATEWAY_TIMEOUT_S,
    )
    street_view, maps, aerial = _google(config)
    address_points = AddressPoints(args.address_db) if args.address_db else None
    _check_settings(
        folder,
        {
            "model": reader.model,
            "reasoning_effort": args.reasoning_effort,
            "max_views": args.max_views,
            "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
            "pushback_sha256": hashlib.sha256(PUSHBACK.encode()).hexdigest(),
            "view_side": VIEW_SIDE,
            "close_fov": CLOSE_FOV,
            "min_close_views": MIN_CLOSE_VIEWS,
            "register_agree_m": REGISTER_AGREE_M,
            "weigh_rule": WEIGH_RULE,
            "register_points": address_points is not None,
            "geocode": args.geocode,
            "maps": [f"{kind}|{zoom}" for kind, zoom in MAPS] + [AERIAL_LAYER],
        },
    )
    store = Store(folder)
    stopped = ""
    stop_requested = False
    for target in targets:
        path = folder / "cases" / f"{target.case}.json"
        if path.is_file():
            continue
        if (folder / STOP_FILE).exists():
            stop_requested = True
            break
        try:
            answer, views = work_record(
                target,
                reader=reader,
                street_view=street_view,
                maps=maps,
                aerial=aerial,
                store=store,
                address_points=address_points,
                geocode=args.geocode,
                max_views=args.max_views,
                max_input_tokens=args.max_input_tokens,
            )
        except (AgentError, GatewayError) as exc:
            stopped = f"{type(exc).__name__}: {exc}"
            break
        _write_json(path, {**answer, "views": views})
        answers = _answers(folder, targets)
        write_answers(folder / "answers.xlsx", targets, answers)
        print(f"records done: {len(answers)} of {len(targets)}", flush=True)
    result = run_summary(targets, _answers(folder, targets), store)
    if stopped:
        result["stopped"] = stopped
    if stop_requested:
        result["stopped_on_request"] = True  # not a failure: the exit code stays 0
    return result, 1 if stopped else 0


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    code = 0
    try:
        if args.command == "compare":
            result: dict[str, object] = dict(compare(args.person, args.model))
        else:
            folder = _outside_repository(args.output)
            targets = read_targets(args.targets)
            if args.command == "run" and args.limit is not None:
                if args.limit < 1:
                    parser.error("--limit must be positive")
                targets = targets[: args.limit]
            if args.command == "run" and not 1 <= args.max_views <= MAX_VIEWS:
                parser.error(f"--max-views must be 1 to {MAX_VIEWS}")
            if not targets:
                parser.error("no rows to work on")
            if args.command == "probe":
                result = _probe(args, targets, folder)
            else:
                result, code = _run(args, targets, folder)
    except (AgentError, GatewayError) as exc:
        parser.error(f"{type(exc).__name__}: {exc}")
    except OSError as exc:
        parser.error(type(exc).__name__)
    except (KeyError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
