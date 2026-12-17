"""Read published georeferences (IIIF Georeference annotations) and prepare their images.

mapsnap (https://mapsnap.org) has automatically placed most Library of Congress
Sanborn fire insurance sheets and publishes the result in this format. Allmaps
(https://allmaps.org), where people place other old maps by hand, uses the same
format, so both can be imported the same way.

Each annotation says: which image (a IIIF image service), which part of it is
map (an outline polygon), and pins tying image pixels to longitude/latitude.
The import command (management/commands/import_mapsnap.py) does the database work.
"""

import io
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from PIL import Image, ImageDraw

# Where mapsnap publishes a volume's placements (one file per volume)
MAPSNAP_URL = "https://data.mapsnap.org/runs/v2.0/iiif/loc/{}.main.iiif.json"
MAPSNAP_CREDIT = "© OpenStreetMap contributors and mapsnap (ODbL)"

# Shortcuts the import command accepts in place of volume ids
PRESETS = {
    # Harrisonburg, VA Sanborn volumes, 1886-1924 (from mapsnap.org/runs/v2.0/states/va)
    "harrisonburg": [f"sanborn09029_{n:03d}" for n in range(1, 9)],
    # Charlottesville, 1886-1920 (7 volumes)
    "charlottesville": [f"sanborn08995_{n:03d}" for n in range(1, 8)],
}

# Sent with every download. Generic on purpose: no personal details.
USER_AGENT = "ThenAndThere-map-importer/1.0 (student project)"


# One placed map (or one panel of a sheet that was cut into panels)
@dataclass
class Sheet:
    external_id: str
    label: str
    service: str  # IIIF image service address (without /info.json)
    width: int  # full-size image, in pixels
    height: int
    points: list  # [(x, y, lat, lng)] in full-size pixels
    outline: list | None = None  # [(x, y)] polygon of the map part, or None for all
    transformation: str = ""
    confidence: float | None = None
    extra: dict = field(default_factory=dict)


# Labels can be plain text or a IIIF language map like {"en": ["..."]}
def _text(value):
    if isinstance(value, dict):
        for texts in value.values():
            if texts:
                return str(texts[0])
        return ""
    return str(value or "")


# Turns an SVG polygon like <svg><polygon points="1,2 3,4 ..."/></svg> into points
def _parse_outline(svg):
    match = re.search(r'points="([^"]+)"', svg or "")
    if not match:
        return None
    numbers = [float(n) for n in re.split(r"[\s,]+", match.group(1).strip()) if n]
    points = list(zip(numbers[0::2], numbers[1::2]))
    return points if len(points) >= 3 else None


# One annotation -> a Sheet. Raises ValueError if it isn't a usable georeference.
def parse_annotation(item):
    target = item.get("target") or {}
    source = target.get("source") if isinstance(target, dict) else None
    if isinstance(source, str):
        source = {"id": source}
    if not source or not source.get("id"):
        raise ValueError("The annotation doesn't say which image it places.")
    service = re.sub(r"/info\.json$", "", source["id"]).rstrip("/")

    body = item.get("body") or {}
    points = []
    for feature in body.get("features", []):
        pixel = (feature.get("properties") or {}).get("resourceCoords")
        coords = (feature.get("geometry") or {}).get("coordinates")
        if pixel and coords and len(pixel) >= 2 and len(coords) >= 2:
            # GeoJSON lists longitude first
            points.append(
                (float(pixel[0]), float(pixel[1]), float(coords[1]), float(coords[0]))
            )
    if len(points) < 2:
        raise ValueError("The annotation has fewer than 2 control points.")

    metadata = {
        _text(m.get("label")): _text(m.get("value")) for m in item.get("metadata", [])
    }
    try:
        confidence = float(metadata["confidence"])
    except KeyError, ValueError:
        confidence = None

    selector = target.get("selector") or {}
    return Sheet(
        external_id=item.get("id") or service,
        label=_text(item.get("label")),
        service=service,
        width=int(source.get("width") or 0),
        height=int(source.get("height") or 0),
        points=points,
        outline=_parse_outline(selector.get("value")),
        transformation=(body.get("transformation") or {}).get("type", ""),
        confidence=confidence,
    )


# A whole file (an AnnotationPage, or a single Annotation) -> (page info, sheets, problems)
def parse_page(data):
    items = data.get("items") if data.get("type") == "AnnotationPage" else [data]
    sheets, problems = [], []
    for item in items or []:
        try:
            sheets.append(parse_annotation(item))
        except (ValueError, TypeError, KeyError) as error:
            problems.append(f"{_text(item.get('label')) or item.get('id')}: {error}")
    info = {
        "id": data.get("id", ""),
        "label": _text(data.get("label")),
        "creator": _text((data.get("creator") or {}).get("name")),
    }
    return info, sheets, problems


# Pulls a 4-digit year out of a label like "Harrisonburg, Virginia | 1907 | ..."
def find_year(*texts):
    for text in texts:
        match = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", text or "")
        if match:
            return int(match.group(1))
    return None


# A friendly sheet title: "... p12 [1]" -> "sheet 12, part 1"
def sheet_name(label):
    match = re.search(r"\bp(\d+)(?:\s*\[(\d+)\])?\s*$", label or "")
    if not match:
        return label
    page, part = match.groups()
    return f"sheet {page}, part {part}" if part else f"sheet {page}"


# === DOWNLOADING ===
# Fetches a URL, trying again if the connection drops or the server is busy.
# Waits 2 s, then 4 s, then 8 s between tries. Raises the last error if all fail.
def fetch(
    url, *, attempts=4, wait=2.0, opener=urllib.request.urlopen, sleep=time.sleep
):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, attempts + 1):
        try:
            with opener(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            # 4xx (other than "too many requests") won't fix itself by retrying
            if error.code < 500 and error.code != 429 or attempt == attempts:
                raise
        except urllib.error.URLError, TimeoutError, ConnectionError:
            if attempt == attempts:
                raise
        sleep(wait * 2 ** (attempt - 1))
    raise RuntimeError("unreachable")


# The address of a scaled-down JPEG of the sheet, from its IIIF image service
def image_url(sheet, scale):
    width = max(1, round(sheet.width * scale))
    return f"{sheet.service}/full/{width},/0/default.jpg"


# === IMAGE ===
# Takes the downloaded JPEG and the sheet, and returns (WebP bytes, control points)
# for the part of the image inside the sheet's outline. Everything outside the
# outline (margins, neighbouring panels) becomes transparent and the picture is
# cropped to the outline, so sheets laid side by side don't cover each other.
def prepare_image(jpeg_bytes, sheet):
    with Image.open(io.BytesIO(jpeg_bytes)) as downloaded:
        image = downloaded.convert("RGB")
    # The server may round the size; scale by what actually arrived
    sx = image.width / sheet.width if sheet.width else 1.0
    sy = image.height / sheet.height if sheet.height else 1.0

    outline = [(x * sx, y * sy) for x, y in sheet.outline] if sheet.outline else None
    if outline:
        left = max(0, int(min(x for x, _ in outline)))
        top = max(0, int(min(y for _, y in outline)))
        right = min(image.width, int(max(x for x, _ in outline)) + 1)
        bottom = min(image.height, int(max(y for _, y in outline)) + 1)
        mask = Image.new("L", image.size, 0)
        ImageDraw.Draw(mask).polygon(outline, fill=255)
        image.putalpha(mask)
        image = image.crop((left, top, right, bottom))
    else:
        left = top = 0

    points = [
        (x * sx - left, y * sy - top, lat, lng) for x, y, lat, lng in sheet.points
    ]
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=75)
    return buffer.getvalue(), points
