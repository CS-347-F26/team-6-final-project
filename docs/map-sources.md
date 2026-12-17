# Where the historical maps come from, and how they get lined up

Every map on the map page has to be **georeferenced**: tied to real-world
coordinates so it can be laid over today's map. The app does this automatically
whenever it can, and falls back on the manual tool when it can't.

| Kind of map | How it gets placed | Where in the code |
|---|---|---|
| Sanborn fire insurance maps (Library of Congress) | **Automatic**: imported from [mapsnap](https://mapsnap.org) | `import_mapsnap` command |
| Maps someone already placed in [Allmaps](https://allmaps.org) | **Automatic**: same import command, given the annotation URL | `import_mapsnap` command |
| GeoTIFF files (e.g. USGS historical topo maps) | **Automatic** on upload in the admin site, from the coordinates stored in the file | `catalog/autoplace.py`, `catalog/geotiff.py` |
| Any other scan | **Manual**: staff click 3 or more matching spots | `/maps/<id>/georeference/` |

All of them end the same way: control points are saved and
`catalog.georef.apply_georeference()` fits the map. Two points get a Helmert fit
(shift, rotate, scale); three or more get an affine fit (which can also skew).

## Importing Sanborn maps

These are already in the project, so `python manage.py migrate` adds them with
no download needed (the images are committed in `media/historical_maps/`):

| Town | Volumes | Migration | Records |
|---|---|---|---|
| Harrisonburg | 8 (1886-1924, 68 sheets) | `0009_seed_harrisonburg_sanborn` | `catalog/seed_data/harrisonburg_sanborn.json` |
| Charlottesville | 5 (1891-1920, 87 sheets) | `0016_seed_charlottesville_and_city_streets` | `catalog/seed_data/charlottesville_sanborn.json` |

Migration `0016` also adds maps that were placed by hand in the app and should
ship with the project (`catalog/seed_data/standalone_maps.json`, currently the
1984 Harrisonburg city street map). Maps already in a database are skipped, so
running `migrate` never makes duplicates.

To add more, run the import command:

```
python manage.py import_mapsnap harrisonburg
python manage.py import_mapsnap charlottesville
```

For these two towns this just reports the sheets as already imported (nothing is
downloaded twice). Each year becomes one **MapVolume**, and the map page shows
it as a single button that lays all its sheets down together. A new town takes
a few minutes to import, and it retries if the connection drops.

Useful options:

- `--dry-run`: list what would be imported without changing anything
- `--min-confidence 0`: also import the sheets mapsnap isn't sure about (the
  default skips anything under 0.5). Check these, and fix any bad ones with the
  manual tool.
- `--replace`: download sheets that were already imported again
- other towns: pass mapsnap volume ids, e.g. `sanborn08987_001` (Bridgewater 1917).
  Find ids on <https://mapsnap.org/runs/v2.0/states/va>.
- Allmaps: pass the annotation URL plus `--year`, e.g.
  `python manage.py import_mapsnap https://annotations.allmaps.org/maps/<id> --year 1885`

Each sheet is cut to its map outline, so neighbouring sheets don't cover each
other, and saved as a WebP in `media/historical_maps/` (about 115 KB each,
roughly 8 MB for all of Harrisonburg).

## Required credit (license)

mapsnap's placements are published under the **Open Database License (ODbL)**,
because its control points come from OpenStreetMap. Whenever a mapsnap volume is
on screen, the map shows "© OpenStreetMap contributors and mapsnap (ODbL)" (this
comes from `MapVolume.credit`). If we publish a database built from these
placements, it has to be shared under the same license. The sheet images
themselves are from the Library of Congress Sanborn Maps collection.

## Uploading a GeoTIFF

Upload it in the admin site like any other map (the bounding box can be rough;
it gets overwritten). If the file has coordinates the app understands
(latitude/longitude, UTM, Web Mercator, or the custom Polyconic/Transverse
Mercator that USGS used for its old quads), the map is placed right away and
converted to a JPEG that browsers can show. Otherwise the admin site links to
the manual tool.
