# Hiking project

Put GPX files in `walks/`, then run:

```powershell
py -3 walk_stats.py
```

The script writes walk statistics to `data/walks.csv`, caches IGN elevations
in `data/elevation_cache.json`, and builds the GitHub Pages map in `index.html`.
The map has separate **Walks** and **To try** tabs; the latter reads route
metadata from `data/routes.csv` and GPX files from `routes/`. Unchecked routes
are labelled **Not yet checked**, with a reminder to check access, crossings,
mud, and hunting activity before walking. The list shows paved, unpaved, and
unknown surface percentages; route popups and the CSV retain the full breakdown.
An optional `data/names.csv` can override GPX names; use the columns
`filename,name`.

For a planned GPX route without timestamps, print distance, IGN climb, and
straight-line distance from Pau without adding it to the walk CSV or map:

```powershell
py -3 walk_stats.py --planned path\to\planned-route.gpx
```

To generate local hiking-loop suggestions, set `ORS_API_KEY` in PowerShell,
then run:

```powershell
$env:ORS_API_KEY = "your-key"
py -3 find_routes.py 43.28 -0.35 --distance 10 --seeds 10
```

The script retries each out-of-range result up to twice, while accepting only
8-12 km loops. `--max-climb` sets the climb limit (default 180 m). Accepted
suggestions are sorted by least distance on main roads (Road and State road);
Street distance is reported separately.

Suggested GPX files and their preview map are written to `suggestions/`.
That folder is git-ignored; suggestions are drafts and are not published with
the main site.

To copy a suggestion into the route library and record it in
`data/routes.csv`:

```powershell
py -3 find_routes.py promote suggestions\loop_seed_2_hash.gpx --name "River loop" --notes "Check the muddy section"
```

Promotion records distance, climb, surface summary, and
`checked_on_ground=no`. Review the route on the ground before treating it as
verified.
