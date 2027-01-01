# Hiking project

Put GPX files in `walks/`, then run:

```powershell
py -3 walk_stats.py
```

The script writes walk statistics to `data/walks.csv`, caches IGN elevations
in `data/elevation_cache.json`, and builds the GitHub Pages map in `index.html`.
An optional `data/names.csv` can override GPX names; use the columns
`filename,name`.
