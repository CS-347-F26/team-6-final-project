"""Try to place a newly added map automatically; if we can't, it waits for the manual tool.

Called when staff upload a map in the admin site. Today the automatic route is a
GeoTIFF that carries its own coordinates (see catalog.geotiff). Sanborn sheets are
placed automatically too, but by the import_mapsnap command, not on upload.
"""

import io
import pathlib

from django.core.files.base import ContentFile
from django.db import transaction
from PIL import Image

from . import geotiff
from .georef import apply_georeference
from .models import ControlPoint

# Browsers can't show TIFF files, so TIFFs are copied to a JPEG this wide (at most)
MAX_WIDTH = 2500


# Saves a browser-friendly JPEG copy of a TIFF as the map's image. Returns the
# factor the image was shrunk by, so control points can be shrunk to match.
def _swap_in_jpeg(hmap, image):
    scale = min(1.0, MAX_WIDTH / image.width)
    size = (round(image.width * scale), round(image.height * scale))
    copy = image.convert("RGB").resize(size, Image.LANCZOS)
    buffer = io.BytesIO()
    copy.save(buffer, "JPEG", quality=85)
    name = pathlib.Path(hmap.image.name).stem + ".jpg"
    hmap.image.save(name, ContentFile(buffer.getvalue()), save=False)
    return size[0] / image.width, size[1] / image.height


# Returns a short message saying what happened:
# - "placed": aligned automatically from the file's own coordinates
# - "converted": a TIFF was turned into a JPEG, but still needs hand placement
# - "manual": nothing automatic applied; use the georeferencing tool
# Maps that already have control points are left alone ("skipped").
def try_auto_place(hmap):
    if hmap.control_points.exists():
        return "skipped"

    with hmap.image.open("rb") as file, Image.open(file) as image:
        if image.format != "TIFF":
            return "manual"
        points = geotiff.corner_points(image)
        image.load()
        scale_x, scale_y = _swap_in_jpeg(hmap, image)

    if points is None:
        hmap.save()
        return "converted"

    with transaction.atomic():
        hmap.save()
        ControlPoint.objects.bulk_create(
            ControlPoint(map=hmap, x=x * scale_x, y=y * scale_y, lat=lat, lng=lng)
            for x, y, lat, lng in points
        )
        apply_georeference(hmap)
    return "placed"
