"""Import automatically placed historical maps.

    python manage.py import_mapsnap harrisonburg
    python manage.py import_mapsnap sanborn09029_005 sanborn09029_006
    python manage.py import_mapsnap https://annotations.allmaps.org/maps/<id> --year 1885

Each source becomes one MapVolume; each placed sheet becomes a HistoricalMap with
its control points, aligned by catalog.georef.apply_georeference(). Sheets that
were imported before are skipped (use --replace to download them again).
Sheets the source isn't confident about are skipped too; they can be imported
with --min-confidence 0 and then fixed by hand in the georeferencing tool.
"""

import json
import re

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalog import iiif_import
from catalog.georef import apply_georeference
from catalog.models import ControlPoint, HistoricalMap, MapVolume

# Imported sheets ship with the project (committed and seeded by migrations)
IMPORT_DIR = "historical_maps/"

MAPSNAP_ID = re.compile(r"^sanborn\d+_\d+$")


class Command(BaseCommand):
    help = "Import automatically placed maps from mapsnap (Sanborn sheets) or Allmaps."

    def add_arguments(self, parser):
        parser.add_argument(
            "sources",
            nargs="+",
            help="'harrisonburg', a mapsnap volume id like sanborn09029_005, or an annotation URL",
        )
        parser.add_argument(
            "--min-confidence",
            type=float,
            default=0.5,
            help="skip sheets the source is less sure about than this (0 to 1; default 0.5)",
        )
        parser.add_argument(
            "--scale",
            type=float,
            default=0.25,
            help="download images at this fraction of full size (default 0.25)",
        )
        parser.add_argument("--year", type=int, help="year, if the source doesn't say")
        parser.add_argument("--title", help="volume title, if the source doesn't say")
        parser.add_argument(
            "--replace", action="store_true", help="re-download sheets imported before"
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="show what would happen; change nothing",
        )

    def handle(self, *args, **options):
        if not 0 < options["scale"] <= 1:
            raise CommandError("--scale must be between 0 and 1.")
        totals = {"imported": 0, "skipped": 0, "failed": 0}
        for source in self.expand(options["sources"]):
            for key, count in self.import_source(source, options).items():
                totals[key] += count
        self.stdout.write(
            self.style.SUCCESS(
                "Done: {imported} imported, {skipped} skipped, {failed} failed.".format(
                    **totals
                )
            )
        )

    # Turns the arguments into (address, mapsnap id or None) pairs
    def expand(self, sources):
        for source in sources:
            if source.lower() in iiif_import.PRESETS:
                for volume_id in iiif_import.PRESETS[source.lower()]:
                    yield iiif_import.MAPSNAP_URL.format(volume_id), volume_id
            elif MAPSNAP_ID.match(source):
                yield iiif_import.MAPSNAP_URL.format(source), source
            elif source.startswith(("https://", "http://")):
                yield source, None
            else:
                raise CommandError(f"Don't know how to import {source!r}.")

    def import_source(self, source, options):
        url, mapsnap_id = source
        counts = {"imported": 0, "skipped": 0, "failed": 0}
        self.stdout.write(f"\n{mapsnap_id or url}")
        try:
            data = json.loads(iiif_import.fetch(url))
        except (OSError, ValueError) as error:
            self.stderr.write(f"  Couldn't download or read it: {error}")
            counts["failed"] += 1
            return counts

        info, sheets, problems = iiif_import.parse_page(data)
        for problem in problems:
            self.stderr.write(f"  skipped (unusable): {problem}")
        counts["skipped"] += len(problems)
        if not sheets:
            self.stderr.write("  No placed maps in it.")
            return counts

        year = options["year"] or iiif_import.find_year(info["label"], sheets[0].label)
        if year is None:
            raise CommandError(f"No year found for {url}; pass --year.")
        title = options["title"] or self.volume_title(info, sheets, mapsnap_id)
        if mapsnap_id:
            source_text = (
                "Sanborn Map Company, Library of Congress; placed by mapsnap.org"
            )
            credit = iiif_import.MAPSNAP_CREDIT
        else:
            source_text = f"Placement from {url}"
            credit = f"Placement: {info['creator'] or 'Allmaps'}"

        if options["dry_run"]:
            volume = None
        else:
            volume, _ = MapVolume.objects.update_or_create(
                external_id=mapsnap_id or url,
                defaults={
                    "title": title,
                    "year": year,
                    "source": source_text,
                    "credit": credit,
                },
            )
        self.stdout.write(f"  {title} ({year}): {len(sheets)} placed maps")

        for sheet in sheets:
            name = f"{title}, {iiif_import.sheet_name(sheet.label)}"
            result = self.import_sheet(sheet, name, volume, year, source_text, options)
            counts[result] += 1
        return counts

    # A short volume title for the map page's buttons, e.g. "Harrisonburg Sanborn map"
    # (the button already shows the year)
    def volume_title(self, info, sheets, mapsnap_id):
        place = (info["label"] or sheets[0].label).split("|")[0].strip()
        if mapsnap_id:
            town = place.split(",")[0].strip()
            return f"{town} Sanborn map" if town else "Sanborn map"
        return place or "Imported map"

    def import_sheet(self, sheet, name, volume, year, source_text, options):
        if (
            sheet.confidence is not None
            and sheet.confidence < options["min_confidence"]
        ):
            self.stdout.write(f"  skipped (confidence {sheet.confidence:.2f}): {name}")
            return "skipped"
        existing = HistoricalMap.objects.filter(external_id=sheet.external_id).first()
        if existing and not options["replace"]:
            self.stdout.write(f"  already imported: {name}")
            return "skipped"
        if options["dry_run"]:
            self.stdout.write(f"  would import: {name}")
            return "imported"

        try:
            # Some files leave out the image size; the image service knows it
            if not (sheet.width and sheet.height):
                service_info = json.loads(
                    iiif_import.fetch(sheet.service + "/info.json")
                )
                sheet.width, sheet.height = (
                    service_info["width"],
                    service_info["height"],
                )
            jpeg = iiif_import.fetch(iiif_import.image_url(sheet, options["scale"]))
            webp, points = iiif_import.prepare_image(jpeg, sheet)
        except (OSError, ValueError, KeyError) as error:
            self.stderr.write(f"  failed: {name}: {error}")
            return "failed"

        try:
            with transaction.atomic():
                hmap = existing or HistoricalMap(external_id=sheet.external_id)
                old_image = hmap.image.name if existing else None
                hmap.title = name[:200]
                hmap.year = year
                hmap.source = source_text
                hmap.volume = volume
                hmap.confidence = sheet.confidence
                safe = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").lower()[:80]
                # Saved in media/historical_maps/ (committed with the project),
                # not the uploads folder the model uses for user uploads
                hmap.image.name = hmap.image.storage.save(
                    f"{IMPORT_DIR}{safe}.webp", ContentFile(webp)
                )
                hmap.save()
                hmap.control_points.all().delete()
                ControlPoint.objects.bulk_create(
                    ControlPoint(map=hmap, x=x, y=y, lat=lat, lng=lng)
                    for x, y, lat, lng in points
                )
                apply_georeference(hmap)
        except ValueError as error:
            self.stderr.write(f"  failed: {name}: {error}")
            return "failed"

        # Only now that the new image is in place, remove the replaced one
        if old_image and old_image != hmap.image.name:
            hmap.image.storage.delete(old_image)
        self.stdout.write(f"  imported: {name}")
        return "imported"
