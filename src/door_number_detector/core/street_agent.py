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
DEFAULT_FOV = 60
FOV_RANGE = (15, 90)
PITCH_RANGE = (-30, 30)
REASONING_EFFORT = "medium"
MAX_INVALID = 3
MAX_EXTRA_TURNS = 5
MAX_INPUT_TOKENS = 25_000_000
GATEWAY_TIMEOUT_S = 300

# List prices, for the preview only.
MAP_COST_USD = 0.002
GEOCODE_COST_USD = 0.005

SHEET_COLUMNS = ("ID", "MAP", "NUMBER", "SURE", "DECIDED_BY", "PIN_MISPLACED", "NOTES")
SURE = ("sure", "fairly", "guess")
CONFIDENT = ("sure", "fairly")
DECIDED_BY = ("pin on the building", "numbers of the neighbours", "other")
AIMS = ("pin", "map_point", "heading", "none")
LETTERS = "ABCDEFGHIJKL"
_STATUS = re.compile(r"[A-Z_]{1,40}")

INSTRUCTION = """\
You find the door number of one record in a database. The record has only a coordinate, \
shown as the red ring on three top-down maps: two aerial photographs and Google's road \
map, which shows house numbers where Google has them. Maps are north-up: up is compass \
heading 0, right is 90.

Work as a careful person would:
1. Look at the maps first, from above. Find the exact centre of the red ring and decide \
which building or plot the record belongs to, and on which side of which street. The pin \
can be a few metres off, for example on the road.
2. Then use Street View to look at that building. The lettered blue dots are the places \
where photographs exist. A panorama often faces the wrong way, stands on a back or \
parallel street, or does not show the building at all, so choose the panorama and the \
direction yourself.
3. Move between panoramas, turn, and zoom in (a smaller field of view) until you can read \
the number on the entrance that belongs to the record. A large building can have several \
entrances. The numbers of the neighbours, their order and the odd and even sides help to \
settle which door it is.
4. House numbers printed on the maps, Google's addresses and address-register points are \
clues, not answers: they often belong to a neighbouring building. Prefer a number you can \
read on the building itself.

Answer with the number as written on the door, including a letter suffix. Answer "none" \
if the entrance has no number or there is no building, and "?" if you cannot tell. Never \
invent a number. "sure": you read it on the right entrance. "fairly": good but indirect \
or slightly doubtful evidence, such as only a map label. "guess": little to go on.

Every reply is one JSON object. To look, use action "view" with panorama (its letter) and \
aim: "pin" faces the red ring; "map_point" faces the point map_x, map_y on MAP 2 or MAP 3 \
(they show the same area), each from 0 to 1000 measured from its top left corner; "heading" uses the compass heading you \
give. Set pitch (-30 to 30, usually 0 to 10) and fov (15 to 90; smaller is closer). To \
finish, use action "answer" with number, sure, decided_by and pin_misplaced. Fill the \
fields you do not need with "none", "" or 0. In reasoning, say briefly what you see and \
why you do the next thing.
"""

_PROPERTIES: dict[str, object] = {
    "reasoning": {"type": "string"},
    "action": {"type": "string", "enum": ["view", "answer"]},
    "panorama": {"type": "string"},
    "aim": {"type": "string", "enum": list(AIMS)},
    "map_x": {"type": "integer"},
    "map_y": {"type": "integer"},
    "heading": {"type": "number"},
    "pitch": {"type": "number"},
    "fov": {"type": "number"},
    "number": {"type": "string"},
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


class GoogleMaps:
    """The two Google requests the Street View client does not make."""

    STATIC_URL = "https://maps.googleapis.com/maps/api/staticmap"
    GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"

    def __init__(self, api_key: str, https_proxy: str = "", *, session=None):
        self._key = api_key
        if session is None:
            session = requests.Session()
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
            session = requests.Session()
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
        image = fetch()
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
    texts = ("reasoning", "panorama", "aim", "number", "sure", "decided_by", "pin_misplaced")
    for name in texts:
        step[name] = str(step[name] or "")
    for name in ("map_x", "map_y", "heading", "pitch", "fov"):
        value = step[name]
        if isinstance(value, bool) or not isinstance(value, int | float):
            value = 0
        step[name] = value if math.isfinite(value) else 0
    return step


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
    step: dict, cameras: dict[str, CameraPosition], target: Target
) -> tuple[str, CameraPosition, int, int, int] | str:
    """(panorama letter, camera, heading, pitch, fov) of a view step, or what is wrong."""
    letter = step["panorama"].strip().upper()
    camera = cameras.get(letter)
    if camera is None:
        return "There is no panorama with that letter."
    heading = _heading(step, camera, target)
    if heading is None:
        return "Give aim pin, map_point (map_x, map_y from 0 to 1000) or heading."
    pitch = min(max(step["pitch"], PITCH_RANGE[0]), PITCH_RANGE[1])
    fov = min(max(step["fov"] or DEFAULT_FOV, FOV_RANGE[0]), FOV_RANGE[1])
    return letter, camera, round(heading) % 360, round(pitch), round(fov)


def _answer(step: dict) -> dict[str, str]:
    text = ILLEGAL_CHARACTERS_RE.sub("", step["number"]).strip()[:20]
    if text.lower() in ("", "?"):
        number = "?"
    elif text.lower() in ("none", "sn", "s/n"):
        number = "none"
    else:
        number = text
    given = number not in ("?", "none")
    return {
        "number": number,
        # A number without a stated certainty counts as the weakest.
        "sure": (step["sure"] if step["sure"] in SURE else "guess") if given else "",
        "decided_by": step["decided_by"] if given and step["decided_by"] in DECIDED_BY else "",
        "pin_misplaced": step["pin_misplaced"]
        if given and step["pin_misplaced"] in ("no", "yes")
        else "",
        "note": ILLEGAL_CHARACTERS_RE.sub(" ", step["reasoning"])[:500],
    }


def _unanswered(reason: str) -> dict[str, str]:
    return {"number": "?", "sure": "", "decided_by": "", "pin_misplaced": "", "note": reason}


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
) -> tuple[dict[str, str], list[dict[str, object]]]:
    """Let the model work one record; returns its answer and the views it took."""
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
    invalid = 0
    shown_view = ""  # the caption of the view image in the last message, if one is
    for _ in range(max_views + MAX_EXTRA_TURNS):
        if store.ledger["gateway_input_tokens"] >= max_input_tokens:
            raise AgentError("the input token cap is reached")
        before = (reader.usage.input_tokens, reader.usage.output_tokens)
        try:
            payload, refused = reader.chat(messages, "step", STEP_SCHEMA)
        except GatewayError as exc:
            # The gateway now and then refuses one image outright; go on without it.
            if not (shown_view and str(exc).startswith("HTTP 400")):
                raise
            messages[-1] = _user(shown_view + " This image could not be shown.")
            shown_view = ""
            store.add(images_refused_by_gateway=1)
            continue
        shown_view = ""
        store.add(
            gateway_calls=1,
            gateway_input_tokens=reader.usage.input_tokens - before[0],
            gateway_output_tokens=reader.usage.output_tokens - before[1],
        )
        if refused:
            return _unanswered("the model declined"), views
        step = _valid_step(payload)
        view: tuple[str, CameraPosition, int, int, int] | str
        if step is None:
            view = "That was not a valid step. Reply with the JSON object only."
        else:
            messages.append({"role": "assistant", "content": json.dumps(step)})
            if step["action"] == "answer":
                return _answer(step), views
            if len(views) >= max_views:
                view = "No views are left. Reply with action answer."
            else:
                view = _view(step, by_letter, target)
        if isinstance(view, str):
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
        views.append({"panorama": letter, "heading": heading, "pitch": pitch, "fov": fov})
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
            messages.append(_user(caption, reader.image_part(image)))
            shown_view = caption
    return _unanswered("no valid answer within the limits"), views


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
    return {
        "records": len(targets),
        "records_done": len(answers),
        "answers": dict(sorted(kinds.items())),
        "numbers_by_how_sure": dict(sorted(sure.items())),
        "paid_requests": dict(sorted(store.ledger.items())),
        "street_view_cost_eur": round(store.ledger["street_view_images"] * IMAGE_COST_EUR, 4),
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
            "register_points": address_points is not None,
            "geocode": args.geocode,
            "maps": [f"{kind}|{zoom}" for kind, zoom in MAPS] + [AERIAL_LAYER],
        },
    )
    store = Store(folder)
    stopped = ""
    for target in targets:
        path = folder / "cases" / f"{target.case}.json"
        if path.is_file():
            continue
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
