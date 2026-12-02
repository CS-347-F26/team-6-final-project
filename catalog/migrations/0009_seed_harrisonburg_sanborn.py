import json
import pathlib

from django.db import migrations

# Adds the 8 Harrisonburg Sanborn fire insurance volumes (1886-1924, 68 sheets),
# so every copy of the project has them after `migrate`, without downloading.
# - The sheet images are committed in media/historical_maps/ (*.webp).
# - The records come from seed_data/harrisonburg_sanborn.json, exported from a
#   run of `manage.py import_mapsnap harrisonburg` (2026-12-01): each sheet's
#   control points plus the fit apply_georeference() computed from them, stored
#   here so the migration doesn't depend on app code (like 0006).
# Sheets that are already in the database (for example from running the import
# command) are skipped, so nothing is duplicated.
SEED_FILE = (
    pathlib.Path(__file__).resolve().parent.parent
    / "seed_data"
    / "harrisonburg_sanborn.json"
)


def _load():
    with open(SEED_FILE, encoding="utf-8") as file:
        return json.load(file)["volumes"]


def seed_sanborn(apps, schema_editor):
    # Always fetch models via apps.get_model() so they are history-aware
    MapVolume = apps.get_model("catalog", "MapVolume")
    HistoricalMap = apps.get_model("catalog", "HistoricalMap")
    ControlPoint = apps.get_model("catalog", "ControlPoint")

    for data in _load():
        volume, _ = MapVolume.objects.get_or_create(
            external_id=data["external_id"],
            defaults={
                "title": data["title"],
                "year": data["year"],
                "source": data["source"],
                "credit": data["credit"],
            },
        )
        for sheet in data["sheets"]:
            if HistoricalMap.objects.filter(external_id=sheet["external_id"]).exists():
                continue
            north, south, east, west = sheet["bounds"]
            hmap = HistoricalMap.objects.create(
                external_id=sheet["external_id"],
                title=sheet["title"],
                year=data["year"],
                source=data["source"],
                volume=volume,
                image=sheet["image"],
                confidence=sheet["confidence"],
                corners=sheet["corners"],
                rms_error=sheet["rms_error"],
                north=north,
                south=south,
                east=east,
                west=west,
                is_georeferenced=True,
            )
            ControlPoint.objects.bulk_create(
                ControlPoint(map=hmap, x=x, y=y, lat=lat, lng=lng)
                for x, y, lat, lng in sheet["points"]
            )


# Undo: remove these volumes and their sheets (the image files stay on disk)
def unseed_sanborn(apps, schema_editor):
    MapVolume = apps.get_model("catalog", "MapVolume")
    HistoricalMap = apps.get_model("catalog", "HistoricalMap")
    volumes = _load()
    sheet_ids = [s["external_id"] for v in volumes for s in v["sheets"]]
    HistoricalMap.objects.filter(external_id__in=sheet_ids).delete()
    MapVolume.objects.filter(
        external_id__in=[v["external_id"] for v in volumes], sheets__isnull=True
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_bounds_filled_by_fit"),
    ]

    operations = [
        migrations.RunPython(seed_sanborn, unseed_sanborn),
    ]
