"""Build a CSV log and Folium map from GPX walks using IGN elevations.

Usage: pip install gpxpy requests folium
       python walk_stats.py
       python walk_stats.py path/to/walk.gpx
       python walk_stats.py --planned path/to/route.gpx

Batch mode writes data/walks.csv, data/elevation_cache.json, and index.html.
Planned-route mode prints statistics without writing the walk CSV or map.
Distances are in kilometres; climb is in metres; Pau distance is measured
straight-line from each walk's starting point.
"""
import argparse
import csv
import colorsys
import hashlib
import html
import json
import os
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from xml.etree.ElementTree import ParseError

import folium
import gpxpy
import requests

ROOT = Path(__file__).resolve().parent
WALKS_DIR = ROOT / "walks"
DATA_DIR = ROOT / "data"
CSV_PATH = DATA_DIR / "walks.csv"
CACHE_PATH = DATA_DIR / "elevation_cache.json"
NAMES_PATH = DATA_DIR / "names.csv"
MAP_PATH = ROOT / "index.html"
PAU = (43.295, -0.371)
URL = "https://data.geopf.fr/altimetrie/1.0/calcul/alti/rest/elevation.json"
CSV_FIELDS = ["date", "filename", "name", "distance", "duration", "climb", "distance_from_pau"]
IGN_REQUEST_INTERVAL = 0.21
_last_ign_request_at = None
MAP_TOLERANCE_METRES = 5
ROUTE_HUE_STEP = 0.618033988749895
IGN_TILES = (
    "https://data.geopf.fr/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
    "&LAYER=GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2&STYLE=normal&FORMAT=image/png"
    "&TILEMATRIXSET=PM&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}"
)


def thin(points, spacing=25):
    """Keep roughly one point every `spacing` metres, plus the last one."""
    if not points:
        raise ValueError("The GPX file contains no track points.")
    kept = [points[0]]
    for point in points[1:]:
        if point.distance_2d(kept[-1]) >= spacing:
            kept.append(point)
    if kept[-1] is not points[-1]:
        kept.append(points[-1])
    return kept


def ign_heights(points, batch=100):
    """Look up IGN elevations, with at least 0.21 seconds between requests."""
    global _last_ign_request_at
    heights = []
    for i in range(0, len(points), batch):
        if _last_ign_request_at is not None:
            time.sleep(
                max(0, IGN_REQUEST_INTERVAL - (time.monotonic() - _last_ign_request_at))
            )
        part = points[i:i + batch]
        _last_ign_request_at = time.monotonic()
        response = requests.post(URL, timeout=30, json={
            "lon": "|".join(str(point.longitude) for point in part),
            "lat": "|".join(str(point.latitude) for point in part),
            "resource": "ign_rge_alti_wld",
            "delimiter": "|",
            "zonly": "true",
        })
        response.raise_for_status()
        heights.extend(response.json()["elevations"])
    return [height for height in heights if height is not None and height > -1000]


def total_climb(heights, threshold=2):
    """Add up the rises, ignoring wobbles smaller than `threshold` metres."""
    if not heights:
        raise ValueError("IGN returned no usable elevations.")
    climb, reference = 0, heights[0]
    for height in heights[1:]:
        if height - reference >= threshold:
            climb, reference = climb + height - reference, height
        elif reference - height >= threshold:
            reference = height
    return climb


def distance_from_pau(latitude, longitude):
    """Return straight-line distance from Pau in kilometres."""
    from math import asin, cos, radians, sin, sqrt

    pau_lat, pau_lon = map(radians, PAU)
    lat, lon = radians(latitude), radians(longitude)
    delta_lat, delta_lon = lat - pau_lat, lon - pau_lon
    haversine = sin(delta_lat / 2) ** 2 + cos(pau_lat) * cos(lat) * sin(delta_lon / 2) ** 2
    return 6371.0088 * 2 * asin(sqrt(haversine))


def load_cache():
    if not CACHE_PATH.exists():
        return {}
    with CACHE_PATH.open(encoding="utf-8") as cache_file:
        cache = json.load(cache_file)
    if not isinstance(cache, dict):
        raise ValueError(f"Invalid elevation cache format in {CACHE_PATH}.")
    return cache


def save_cache(cache):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=DATA_DIR, delete=False
    ) as cache_file:
        json.dump(cache, cache_file)
        temporary_path = Path(cache_file.name)
    os.replace(temporary_path, CACHE_PATH)


def cached_heights(points, content_hash, cache):
    if content_hash in cache:
        return cache[content_hash]
    heights = ign_heights(thin(points))
    if not heights:
        raise ValueError("IGN returned no usable elevations; the result was not cached.")
    cache[content_hash] = heights
    save_cache(cache)
    return heights


def load_names():
    if not NAMES_PATH.exists():
        return {}
    with NAMES_PATH.open(encoding="utf-8-sig", newline="") as names_file:
        reader = csv.DictReader(names_file)
        if not {"filename", "name"}.issubset(reader.fieldnames or []):
            raise ValueError(f"{NAMES_PATH} must have filename and name columns.")
        return {
            row["filename"].strip(): row["name"].strip()
            for row in reader
            if row.get("filename", "").strip() and row.get("name", "").strip()
        }


def route_color(index):
    red, green, blue = colorsys.hsv_to_rgb(
        (index * ROUTE_HUE_STEP) % 1, 0.75, 0.82
    )
    return "#{:02x}{:02x}{:02x}".format(
        round(red * 255), round(green * 255), round(blue * 255)
    )


def gpx_segments(gpx):
    segments = [
        segment.points
        for track in gpx.tracks
        for segment in track.segments
        if segment.points
    ]
    if not segments:
        segments = [route.points for route in gpx.routes if route.points]
    if not segments:
        raise ValueError("The GPX file contains no track or route points.")
    return segments


def process_walk(path, cache, names=None):
    contents = path.read_bytes()
    content_hash = hashlib.sha256(contents).hexdigest()
    gpx = gpxpy.parse(contents.decode("utf-8"))
    segments = gpx_segments(gpx)
    points = [point for segment in segments for point in segment]
    timed_points = [point for point in points if point.time is not None]
    if not timed_points:
        raise ValueError(f"{path.name} has no timestamps.")

    heights = cached_heights(points, content_hash, cache)
    start, finish = timed_points[0].time, timed_points[-1].time
    row = {
        "date": start.date().isoformat(),
        "distance": f"{gpx.length_2d() / 1000:.2f}",
        "duration": str(timedelta(seconds=int((finish - start).total_seconds()))),
        "climb": f"{total_climb(heights):.0f}",
        "distance_from_pau": f"{distance_from_pau(points[0].latitude, points[0].longitude):.2f}",
    }
    name = (names or {}).get(path.name) or gpx.name
    if not name and gpx.tracks:
        name = gpx.tracks[0].name
    if not name and gpx.routes:
        name = gpx.routes[0].name
    return {
        "name": name or path.stem,
        "row": row,
        "segments": segments,
        "heights": heights,
    }


def process_planned_route(path, cache=None):
    contents = path.read_bytes()
    content_hash = hashlib.sha256(contents).hexdigest()
    gpx = gpxpy.parse(contents.decode("utf-8"))
    segments = gpx_segments(gpx)
    points = [point for segment in segments for point in segment]
    heights = cached_heights(
        points, content_hash, load_cache() if cache is None else cache
    )
    distance_metres = sum(
        previous.distance_2d(current)
        for segment in segments
        for previous, current in zip(segment, segment[1:])
    )
    return {
        "distance_km": distance_metres / 1000,
        "climb_metres": total_climb(heights),
        "distance_from_pau_km": distance_from_pau(
            points[0].latitude, points[0].longitude
        ),
    }


def write_csv(walks):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with CSV_PATH.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(walk["row"] for walk in walks)


def write_map(walks):
    map_page = folium.Map(
        location=PAU,
        zoom_start=9,
        control_scale=True,
        tiles=None,
    )
    folium.TileLayer(
        tiles=IGN_TILES,
        attr='&copy; <a href="https://www.ign.fr/">IGN</a> - '
        '<a href="https://cartes.gouv.fr/">Géoplateforme</a>',
        name="IGN Plan",
    ).add_to(map_page)
    min_latitude = min_longitude = float("inf")
    max_latitude = max_longitude = float("-inf")
    ordered_walks = sorted(
        walks,
        key=lambda walk: (
            walk["row"]["date"],
            walk["row"].get("filename", walk["name"]),
        ),
        reverse=True,
    )
    list_items = []
    route_layers = []
    for index, walk in enumerate(ordered_walks):
        row = walk["row"]
        title = html.escape(walk["name"])
        popup = (
            f"<b>{title}</b><br>"
            f"Date: {html.escape(row['date'])}<br>"
            f"Distance: {row['distance']} km<br>"
            f"Duration: {html.escape(row['duration'])}<br>"
            f"Climb: {row['climb']} m<br>"
            f"From Pau (straight line): {row['distance_from_pau']} km"
        )
        list_items.append(
            f'<button class="walk-entry" type="button" data-walk-index="{index}">'
            f'<span class="walk-date">{html.escape(row["date"])}</span>'
            f'<strong class="walk-name">{title}</strong>'
            f'<span class="walk-stats">{row["distance"]} km &middot; {row["climb"]} m climb</span>'
            "</button>"
        )
        layer = folium.FeatureGroup(name=html.escape(walk["name"]))
        for segment in walk["segments"]:
            simplified = gpxpy.geo.simplify_polyline(
                segment, max_distance=MAP_TOLERANCE_METRES
            )
            coordinates = [[point.latitude, point.longitude] for point in simplified]
            if not coordinates:
                continue
            for point in segment:
                min_latitude = min(min_latitude, point.latitude)
                min_longitude = min(min_longitude, point.longitude)
                max_latitude = max(max_latitude, point.latitude)
                max_longitude = max(max_longitude, point.longitude)
            folium.PolyLine(
                coordinates,
                color=route_color(index),
                weight=4,
                opacity=0.85,
                popup=popup,
            ).add_to(layer)
        if walk["segments"]:
            first_point = walk["segments"][0][0]
            folium.Marker(
                [first_point.latitude, first_point.longitude],
                popup=popup,
                tooltip=html.escape(walk["name"]),
            ).add_to(layer)
        layer.add_to(map_page)
        route_layers.append(layer.get_name())
    if min_latitude != float("inf"):
        map_page.fit_bounds(
            [[min_latitude, min_longitude], [max_latitude, max_longitude]]
        )
    folium.LayerControl().add_to(map_page)
    map_page.get_root().html.add_child(folium.Element(
        """
        <style>
            #walk-list {
                position: fixed;
                z-index: 1000;
                top: 12px;
                left: 60px;
                width: 300px;
                max-height: calc(100vh - 24px);
                overflow-y: auto;
                box-sizing: border-box;
                padding: 12px;
                border: 1px solid #d5d9dc;
                border-radius: 12px;
                background: rgba(255, 255, 255, 0.96);
                box-shadow: 0 2px 10px rgba(0, 0, 0, 0.18);
                color: #20252a;
                font: 14px/1.35 system-ui, sans-serif;
            }
            #walk-list h2 { margin: 0 0 8px; font-size: 17px; }
            #walk-list .walk-entry {
                display: grid;
                width: 100%;
                gap: 2px;
                margin: 0;
                padding: 9px 8px;
                border: 0;
                border-top: 1px solid #e4e7e9;
                background: transparent;
                color: inherit;
                text-align: left;
                cursor: pointer;
            }
            #walk-list .walk-entry:hover,
            #walk-list .walk-entry.is-selected { background: #edf4f8; }
            #walk-list .walk-date,
            #walk-list .walk-stats { color: #58636b; font-size: 12px; }
            #walk-list .walk-name { overflow-wrap: anywhere; }
            @media (max-width: 640px) {
                #walk-list {
                    top: auto;
                    right: 8px;
                    bottom: 40px;
                    left: 8px;
                    width: auto;
                    max-height: 25vh;
                    padding: 8px;
                    border-radius: 10px;
                }
                #walk-list h2 { margin-bottom: 4px; font-size: 15px; }
                #walk-list .walk-entry { padding: 6px 8px; }
            }
        </style>
        <aside id="walk-list" aria-label="Walks">
            <h2>Walks</h2>
            """ + "".join(list_items) + """
        </aside>
        """
    ))
    layer_references = ", ".join(route_layers)
    map_page.get_root().script.add_child(folium.Element(
        f"""
        window.addEventListener("DOMContentLoaded", function () {{
            const map = {map_page.get_name()};
            const routeLayers = [{layer_references}];
            const list = document.getElementById("walk-list");
            list.querySelectorAll(".walk-entry").forEach((button) => {{
                button.addEventListener("click", () => {{
                    const route = routeLayers[Number(button.dataset.walkIndex)];
                    const bounds = route.getBounds();
                    if (!bounds.isValid()) return;

                    const mobile = window.matchMedia("(max-width: 640px)").matches;
                    const panel = list.getBoundingClientRect();
                    const paddingTopLeft = mobile
                        ? [12, 12]
                        : [Math.ceil(panel.width) + 72, 12];
                    const paddingBottomRight = mobile
                        ? [12, Math.ceil(panel.height) + 52]
                        : [12, 12];
                    map.fitBounds(bounds, {{
                        paddingTopLeft: paddingTopLeft,
                        paddingBottomRight: paddingBottomRight,
                        maxZoom: 15
                    }});

                    const selected = list.querySelector(".is-selected");
                    if (selected) selected.classList.remove("is-selected");
                    button.classList.add("is-selected");
                }});
            }});
        }});
        """
    ))
    map_page.save(str(MAP_PATH))


def process_folder():
    files = sorted(WALKS_DIR.glob("*.gpx"))
    if not files:
        raise FileNotFoundError(f"No GPX files found in {WALKS_DIR}.")
    cache = load_cache()
    names = load_names()
    walks = []
    for path in files:
        try:
            walk = process_walk(path, cache, names)
        except (
            OSError,
            UnicodeError,
            ParseError,
            ValueError,
            gpxpy.gpx.GPXException,
            requests.RequestException,
            KeyError,
            TypeError,
        ) as error:
            print(f"Skipping {path.name}: {error}")
            continue
        walk["row"]["filename"] = path.name
        walk["row"]["name"] = walk["name"]
        walks.append(walk)
        row = walk["row"]
        print(
            f"{row['filename']}: {row['date']}, {row['distance']} km, "
            f"{row['duration']}, {row['climb']} m climb"
        )
    if not walks:
        raise ValueError("No valid GPX walks were found; existing outputs were left unchanged.")
    walks.sort(key=lambda walk: (walk["row"]["date"], walk["row"]["filename"]))
    write_csv(walks)
    write_map(walks)
    print(f"Wrote {CSV_PATH} and {MAP_PATH}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gpx_file", nargs="?", help="Process one GPX file instead of Walks/")
    parser.add_argument(
        "--planned",
        action="store_true",
        help="Print stats for a planned GPX route without timestamps or walk outputs",
    )
    args = parser.parse_args(argv)
    if args.planned and not args.gpx_file:
        parser.error("--planned requires a GPX file.")
    if args.gpx_file:
        path = Path(args.gpx_file)
        if args.planned:
            stats = process_planned_route(path)
            print(f"Distance: {stats['distance_km']:.2f} km")
            print(f"IGN climb: {stats['climb_metres']:.0f} m")
            print(f"From Pau (straight line): {stats['distance_from_pau_km']:.2f} km")
            return
        cache = load_cache()
        walk = process_walk(path, cache)
        row = walk["row"]
        print(f"Date:     {row['date']}")
        print(f"Distance: {row['distance']} km")
        print(f"Duration: {row['duration']}")
        print(f"Climb:    {row['climb']} m")
        print(f"Lowest / highest: {min(walk['heights']):.0f} / {max(walk['heights']):.0f} m")
        print(f"Distance from Pau: {row['distance_from_pau']} km")
    else:
        process_folder()


if __name__ == "__main__":
    main()
