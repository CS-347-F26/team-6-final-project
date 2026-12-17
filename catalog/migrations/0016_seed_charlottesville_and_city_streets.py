import json
import pathlib

from django.db import migrations

# Adds, so every copy of the project has them after `migrate` (no downloading):
# 1. 5 Charlottesville Sanborn fire insurance volumes (1891-1920, 87 sheets), from
#    seed_data/charlottesville_sanborn.json, exported from a run of
#    `manage.py import_mapsnap charlottesville` (2026-12-17). Same format and
#    rules as 0009 (Harrisonburg). mapsnap also has 1886 and 1896, but their only
#    placed sheet was below the import's 0.5 confidence cutoff.
# 2. Standalone maps placed by hand in the app, from seed_data/standalone_maps.json
#    (the 1984 Harrisonburg city street map).
# The images are committed in media/historical_maps/. The fits are stored here
# so the migration doesn't depend on app code (like 0006 and 0009).
# Maps already in the database are skipped, so nothing is duplicated: Sanborn
# sheets are matched by their mapsnap id, standalone maps by their image file.
SEED_DIR = pathlib.Path(__file__).resolve().parent.parent / "seed_data"


def _load(name, key):
    with open(SEED_DIR / name, encoding="utf-8") as file:
        return json.load(file)[key]


def _create_map(HistoricalMap, ControlPoint, data, **fields):
    north, south, east, west = data["bounds"]
    hmap = HistoricalMap.objects.create(
        title=data["title"],
        image=data["image"],
        corners=data["corners"],
        rms_error=data["rms_error"],
        north=north,
        south=south,
        east=east,
        west=west,
        is_georeferenced=True,
        **fields,
    )
    ControlPoint.objects.bulk_create(
        ControlPoint(map=hmap, x=x, y=y, lat=lat, lng=lng)
        for x, y, lat, lng in data["points"]
    )


def seed(apps, schema_editor):
    # Always fetch models via apps.get_model() so they are history-aware
    MapVolume = apps.get_model("catalog", "MapVolume")
    HistoricalMap = apps.get_model("catalog", "HistoricalMap")
    ControlPoint = apps.get_model("catalog", "ControlPoint")

    for data in _load("charlottesville_sanborn.json", "volumes"):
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
            _create_map(
                HistoricalMap,
                ControlPoint,
                sheet,
                external_id=sheet["external_id"],
                year=data["year"],
                source=data["source"],
                volume=volume,
                confidence=sheet["confidence"],
            )

    # Hand-placed maps have no owner here: the account that placed them only
    # exists on one computer, so only admins can re-place them elsewhere
    for data in _load("standalone_maps.json", "maps"):
        if HistoricalMap.objects.filter(image=data["image"]).exists():
            continue
        _create_map(
            HistoricalMap,
            ControlPoint,
            data,
            year=data["year"],
            source=data["source"],
        )


# Undo: remove the Charlottesville volumes and sheets (the image files stay on
# disk). Standalone maps are left alone, since a copy might be someone's own upload.
def unseed(apps, schema_editor):
    MapVolume = apps.get_model("catalog", "MapVolume")
    HistoricalMap = apps.get_model("catalog", "HistoricalMap")
    volumes = _load("charlottesville_sanborn.json", "volumes")
    sheet_ids = [s["external_id"] for v in volumes for s in v["sheets"]]
    HistoricalMap.objects.filter(external_id__in=sheet_ids).delete()
    MapVolume.objects.filter(
        external_id__in=[v["external_id"] for v in volumes], sheets__isnull=True
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0015_historicalmap_added_by"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
