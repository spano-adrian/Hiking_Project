"""Generate local hiking-loop suggestions with OpenRouteService.

Usage: py -3 find_routes.py <latitude> <longitude> [--distance 10] [--seeds 10]
Set ORS_API_KEY in the process environment before running.
"""
import argparse
import csv
import hashlib
import html
import json
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import quote

import folium
import gpxpy
import requests

import walk_stats

ROOT = Path(__file__).resolve().parent
ORS_URL = "https://api.heigit.org/openrouteservice/v2/directions/foot-hiking/geojson"
SUGGESTIONS_DIR = ROOT / "suggestions"
PREVIEW_PATH = SUGGESTIONS_DIR / "preview.html"
ROUTES_DIR = ROOT / "routes"
ROUTES_CSV_PATH = ROOT / "data" / "routes.csv"
MIN_DISTANCE_KM = 8
MAX_DISTANCE_KM = 12
DEFAULT_MAX_CLIMB_METRES = 180
MAX_START_DISTANCE_KM = 30
MAX_DISTANCE_RETRIES = 2
ORS_REQUEST_INTERVAL = 1.0
_last_ors_request_at = None
DUPLICATE_SAMPLE_METRES = 100
DUPLICATE_POINT_TOLERANCE_METRES = 100
DUPLICATE_OVERLAP_RATIO = 0.85
MAIN_ROAD_WAYTYPES = {1, 2}
ROUTES_CSV_FIELDS = [
    "filename",
    "name",
    "distance",
    "climb",
    "surface_summary",
    "checked_on_ground",
    "notes",
]
WAYTYPE_LABELS = {
    0: "Unknown",
    1: "State road",
    2: "Road",
    3: "Street",
    4: "Pedestrian",
    5: "Track",
    6: "Cycleway",
    7: "Path",
    8: "Steps",
    9: "Ferry",
    10: "Construction",
}
SURFACE_LABELS = {
    0: "Unknown",
    1: "Paved",
    2: "Unpaved",
    3: "Asphalt",
    4: "Concrete",
    5: "Cobblestone",
    6: "Metal",
    7: "Wood",
    8: "Compacted gravel",
    9: "Fine gravel",
    10: "Gravel",
    11: "Dirt",
    12: "Ground",
    13: "Ice",
    14: "Paving stones",
    15: "Sand",
    16: "Woodchips",
    17: "Grass",
    18: "Grass paver",
    19: "Tartan",
    20: "Artificial turf",
}


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("latitude", type=float, help="Start latitude")
    parser.add_argument("longitude", type=float, help="Start longitude")
    parser.add_argument(
        "--distance", type=float, default=10, help="Target loop distance in km (default: 10)"
    )
    parser.add_argument(
        "--seeds", type=int, default=10, help="Number of route seeds to try (default: 10)"
    )
    parser.add_argument(
        "--max-climb",
        type=float,
        default=DEFAULT_MAX_CLIMB_METRES,
        help="Maximum accepted climb in metres (default: 180)",
    )
    args = parser.parse_args(argv)
    if not math.isfinite(args.latitude) or not -90 <= args.latitude <= 90:
        parser.error("latitude must be between -90 and 90.")
    if not math.isfinite(args.longitude) or not -180 <= args.longitude <= 180:
        parser.error("longitude must be between -180 and 180.")
    if not math.isfinite(args.distance) or args.distance <= 0:
        parser.error("distance must be greater than zero.")
    if not math.isfinite(args.max_climb) or args.max_climb < 0:
        parser.error("max-climb must be zero or greater.")
    if args.seeds < 1:
        parser.error("seeds must be at least 1.")
    return args


def safe_error(error, api_key):
    message = f"{type(error).__name__}: {error}"
    response = getattr(error, "response", None)
    response_body = getattr(response, "text", "")
    if response_body:
        message += f" Response: {' '.join(response_body.split())[:300]}"
    if api_key:
        for secret in (api_key, quote(api_key, safe="")):
            message = message.replace(secret, "[redacted]")
    return message


def request_route(latitude, longitude, distance_km, seed, api_key):
    global _last_ors_request_at
    if _last_ors_request_at is not None:
        time.sleep(
            max(0, ORS_REQUEST_INTERVAL - (time.monotonic() - _last_ors_request_at))
        )
    _last_ors_request_at = time.monotonic()
    response = requests.post(
        ORS_URL,
        headers={"Authorization": api_key},
        timeout=60,
        json={
            "coordinates": [[longitude, latitude]],
            "options": {
                "round_trip": {
                    "length": distance_km * 1000,
                    "points": 5,
                    "seed": seed,
                }
            },
            "extra_info": ["surface", "waytype"],
        },
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("ORS returned an invalid response.")
    features = payload.get("features", [])
    if not features:
        raise ValueError("ORS response contained no route.")
    feature = features[0]
    if not isinstance(feature, dict):
        raise ValueError("ORS returned an invalid route.")
    properties = feature.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("ORS returned incomplete route data.")
    summary = properties.get("summary", {})
    extras = properties.get("extras", {})
    if not isinstance(summary, dict) or not isinstance(extras, dict):
        raise ValueError("ORS returned incomplete route data.")
    if not all(name in extras for name in ("surface", "waytype")):
        raise ValueError("ORS response did not include surface and waytype summaries.")

    geometry = feature.get("geometry", {})
    if not isinstance(geometry, dict):
        raise ValueError("ORS returned invalid route geometry.")
    coordinates = geometry.get("coordinates", [])
    if not isinstance(coordinates, list):
        raise ValueError("ORS returned invalid route coordinates.")
    points = []
    for coordinate in coordinates:
        if not isinstance(coordinate, (list, tuple)) or len(coordinate) < 2:
            raise ValueError("ORS route contained an invalid coordinate.")
        longitude, latitude = float(coordinate[0]), float(coordinate[1])
        if not math.isfinite(latitude) or not math.isfinite(longitude):
            raise ValueError("ORS route contained invalid coordinates.")
        points.append(gpxpy.gpx.GPXTrackPoint(latitude, longitude))
    if len(points) < 2:
        raise ValueError("ORS route contained fewer than two points.")

    distance_metres = float(summary["distance"])
    if not math.isfinite(distance_metres) or distance_metres <= 0:
        raise ValueError("ORS route contained an invalid distance.")
    return {
        "seed": seed,
        "points": points,
        "distance_km": distance_metres / 1000,
        "surface": summarize_extra(extras["surface"]),
        "waytype": summarize_extra(extras["waytype"]),
    }


def summarize_extra(extra):
    if not isinstance(extra, dict):
        raise ValueError("ORS extra-info summary was invalid.")
    summary = extra.get("summary")
    if not isinstance(summary, list):
        raise ValueError("ORS extra-info summary was missing.")
    totals = {}
    for item in summary:
        value = int(item["value"])
        distance = float(item["distance"])
        if distance < 0 or not math.isfinite(distance):
            raise ValueError("ORS extra-info summary contained an invalid distance.")
        totals[value] = totals.get(value, 0) + distance
    return totals


def route_overlap_ratio(first, second):
    first_sample = walk_stats.thin(first, spacing=DUPLICATE_SAMPLE_METRES)
    second_sample = walk_stats.thin(second, spacing=DUPLICATE_SAMPLE_METRES)

    def matched_ratio(source, target):
        matched = sum(
            any(
                point.distance_2d(other) <= DUPLICATE_POINT_TOLERANCE_METRES
                for other in target
            )
            for point in source
        )
        return matched / len(source)

    return min(
        matched_ratio(first_sample, second_sample),
        matched_ratio(second_sample, first_sample),
    )


def elevation_cache_key(points):
    coordinates = [[point.latitude, point.longitude] for point in points]
    content = json.dumps(coordinates, separators=(",", ":"), allow_nan=False)
    return "ors-route:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def route_climb(points, cache):
    elevations = walk_stats.cached_heights(points, elevation_cache_key(points), cache)
    return walk_stats.total_climb(elevations)


def category_label(category, labels):
    return labels.get(category, f"Category {category}")


def format_categories(summary, labels, total_distance_metres):
    if not summary:
        return "none"
    parts = []
    for category, distance in sorted(summary.items(), key=lambda item: item[1], reverse=True):
        percentage = distance / total_distance_metres * 100
        parts.append(
            f"{category_label(category, labels)} {distance / 1000:.2f} km ({percentage:.0f}%)"
        )
    return "; ".join(parts)


def route_summary(route):
    total_distance_metres = route["distance_km"] * 1000
    main_roads_metres = sum(
        distance
        for category, distance in route["waytype"].items()
        if category in MAIN_ROAD_WAYTYPES
    )
    street_metres = route["waytype"].get(3, 0)
    unknown_surface_metres = route["surface"].get(0, 0)
    return {
        "surface_text": format_categories(
            route["surface"], SURFACE_LABELS, total_distance_metres
        ),
        "waytype_text": format_categories(
            route["waytype"], WAYTYPE_LABELS, total_distance_metres
        ),
        "main_roads_metres": main_roads_metres,
        "street_metres": street_metres,
        "unknown_surface_metres": unknown_surface_metres,
    }


def summary_text(route):
    summary = route_summary(route)
    total = route["distance_km"] * 1000
    main_percent = summary["main_roads_metres"] / total * 100
    street_percent = summary["street_metres"] / total * 100
    unknown_percent = summary["unknown_surface_metres"] / total * 100
    climb_marker = " [OVER 180 m]" if route["climb_metres"] > 180 else ""
    return (
        f"Distance: {route['distance_km']:.2f} km; climb: "
        f"{route['climb_metres']:.0f} m{climb_marker}; main roads: "
        f"{summary['main_roads_metres'] / 1000:.2f} km ({main_percent:.0f}%); "
        f"Street: {summary['street_metres'] / 1000:.2f} km ({street_percent:.0f}%); "
        f"unknown surface: "
        f"{summary['unknown_surface_metres'] / 1000:.2f} km ({unknown_percent:.0f}%). "
        f"Surface: {summary['surface_text']}. Waytype: {summary['waytype_text']}."
    )


def write_gpx(route, path):
    gpx = gpxpy.gpx.GPX()
    gpx.creator = "find_routes.py"
    gpx.name = route["name"]
    gpx.description = summary_text(route)
    track = gpxpy.gpx.GPXTrack(name=route["name"], description=gpx.description)
    segment = gpxpy.gpx.GPXTrackSegment()
    segment.points = route["points"]
    track.segments.append(segment)
    gpx.tracks.append(track)
    path.write_text(gpx.to_xml(), encoding="utf-8")


def write_preview_map(routes, start):
    map_page = folium.Map(location=start, zoom_start=13, control_scale=True, tiles=None)
    folium.TileLayer(
        tiles=walk_stats.IGN_TILES,
        attr='&copy; <a href="https://www.ign.fr/">IGN</a> - '
        '<a href="https://cartes.gouv.fr/">Géoplateforme</a>',
        name="IGN Plan",
    ).add_to(map_page)
    min_latitude = min_longitude = float("inf")
    max_latitude = max_longitude = float("-inf")
    for index, route in enumerate(routes):
        layer = folium.FeatureGroup(name=route["name"])
        points = gpxpy.geo.simplify_polyline(
            route["points"], max_distance=walk_stats.MAP_TOLERANCE_METRES
        )
        coordinates = [[point.latitude, point.longitude] for point in points]
        for point in route["points"]:
            min_latitude = min(min_latitude, point.latitude)
            min_longitude = min(min_longitude, point.longitude)
            max_latitude = max(max_latitude, point.latitude)
            max_longitude = max(max_longitude, point.longitude)
        popup = (
            f"<b>{html.escape(route['name'])}</b><br>"
            f"{html.escape(summary_text(route))}"
        )
        folium.PolyLine(
            coordinates,
            color=walk_stats.route_color(index),
            weight=4,
            opacity=0.85,
            popup=popup,
        ).add_to(layer)
        first = route["points"][0]
        folium.Marker(
            [first.latitude, first.longitude],
            popup=popup,
            tooltip=route["name"],
        ).add_to(layer)
        layer.add_to(map_page)
    if min_latitude != float("inf"):
        map_page.fit_bounds([[min_latitude, min_longitude], [max_latitude, max_longitude]])
    folium.LayerControl().add_to(map_page)
    map_page.save(str(PREVIEW_PATH))


def sort_routes(routes):
    return sorted(
        routes,
        key=lambda route: (
            route_summary(route)["main_roads_metres"],
            route["seed"],
        ),
    )


def suggestion_metadata(path):
    with path.open(encoding="utf-8") as gpx_file:
        gpx = gpxpy.parse(gpx_file)
    description = gpx.description or ""
    distance_match = re.search(
        r"\bDistance:\s*(\d+(?:\.\d+)?)\s*km\b", description
    )
    climb_match = re.search(r"\bclimb:\s*(\d+(?:\.\d+)?)\s*m\b", description)
    surface_match = re.search(
        r"\bSurface:\s*(.*?)(?:\. Waytype:|$)", description
    )
    if not distance_match or not climb_match or not surface_match:
        raise ValueError(
            f"{path.name} is missing the generated distance, climb, or surface summary."
        )
    return {
        "distance": f"{float(distance_match.group(1)):.2f}",
        "climb": f"{float(climb_match.group(1)):.0f}",
        "surface_summary": surface_match.group(1).strip().rstrip("."),
    }


def promote_suggestion(source, name, notes=""):
    source = Path(source)
    if source.suffix.lower() != ".gpx" or not source.is_file():
        raise ValueError(f"Suggestion GPX does not exist: {source}")
    if not name.strip():
        raise ValueError("A non-empty route name is required.")
    metadata = suggestion_metadata(source)
    target = ROUTES_DIR / source.name
    if target.exists():
        raise FileExistsError(f"Route already exists: {target}")

    existing_rows = []
    if ROUTES_CSV_PATH.exists():
        with ROUTES_CSV_PATH.open(encoding="utf-8", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            if reader.fieldnames != ROUTES_CSV_FIELDS:
                raise ValueError(
                    f"{ROUTES_CSV_PATH} must have columns "
                    f"{', '.join(ROUTES_CSV_FIELDS)}."
                )
            existing_rows = list(reader)
    if any(row.get("filename") == source.name for row in existing_rows):
        raise ValueError(f"{source.name} is already recorded in {ROUTES_CSV_PATH}.")

    ROUTES_DIR.mkdir(parents=True, exist_ok=True)
    ROUTES_CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    try:
        write_header = not ROUTES_CSV_PATH.exists()
        with ROUTES_CSV_PATH.open("a", encoding="utf-8", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=ROUTES_CSV_FIELDS)
            if write_header:
                writer.writeheader()
            writer.writerow(
                {
                    "filename": target.name,
                    "name": name.strip(),
                    **metadata,
                    "checked_on_ground": "no",
                    "notes": notes.strip(),
                }
            )
    except OSError:
        target.unlink()
        raise
    return target


def promote_main(argv):
    parser = argparse.ArgumentParser(description="Promote a suggested GPX route.")
    parser.add_argument("gpx_file", help="Suggestion GPX file to copy into routes/")
    parser.add_argument("--name", required=True, help="Name to record for the route")
    parser.add_argument("--notes", default="", help="Optional route notes")
    args = parser.parse_args(argv)
    target = promote_suggestion(args.gpx_file, args.name, args.notes)
    print(f"Copied {target} and recorded it in {ROUTES_CSV_PATH}.")
    return target


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "promote":
        return promote_main(argv[1:])
    args = parse_arguments(argv)
    start_distance = walk_stats.distance_from_pau(args.latitude, args.longitude)
    if start_distance > MAX_START_DISTANCE_KM:
        raise ValueError(
            f"Start is {start_distance:.2f} km from Pau; maximum is "
            f"{MAX_START_DISTANCE_KM} km."
        )
    api_key = os.environ.get("ORS_API_KEY")
    if not api_key:
        raise ValueError("ORS_API_KEY is not set in the environment.")

    cache = walk_stats.load_cache()
    accepted = []
    request_failures = 0
    requests_made = 0
    elevation_failures = 0
    rejected = 0
    for seed in range(1, args.seeds + 1):
        route = None
        requested_distance = args.distance
        for attempt in range(MAX_DISTANCE_RETRIES + 1):
            print(
                f"Seed {seed} attempt {attempt + 1}/{MAX_DISTANCE_RETRIES + 1}: "
                f"requested {requested_distance:.2f} km."
            )
            requests_made += 1
            try:
                candidate = request_route(
                    args.latitude,
                    args.longitude,
                    requested_distance,
                    seed,
                    api_key,
                )
            except (requests.RequestException, ValueError, KeyError, TypeError) as error:
                print(
                    f"Seed {seed} request failed on attempt {attempt + 1}: "
                    f"{safe_error(error, api_key)}"
                )
                request_failures += 1
                break

            distance = candidate["distance_km"]
            if MIN_DISTANCE_KM <= distance <= MAX_DISTANCE_KM:
                route = candidate
                break
            if attempt < MAX_DISTANCE_RETRIES:
                requested_distance *= args.distance / distance
                print(
                    f"Seed {seed} attempt {attempt + 1} returned {distance:.2f} km "
                    f"(allowed {MIN_DISTANCE_KM}-{MAX_DISTANCE_KM} km); retrying "
                    f"with {requested_distance:.2f} km."
                )
                continue
            print(
                f"Seed {seed} rejected after {attempt + 1} attempts: distance "
                f"{distance:.2f} km (allowed {MIN_DISTANCE_KM}-{MAX_DISTANCE_KM} km)."
            )
            rejected += 1

        if route is None:
            continue
        distance = route["distance_km"]
        try:
            climb = route_climb(route["points"], cache)
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            print(f"Seed {seed} elevation lookup failed: {safe_error(error, '')}")
            elevation_failures += 1
            continue
        route["climb_metres"] = climb
        if climb > args.max_climb:
            print(
                f"Seed {seed} rejected: climb {climb:.0f} m "
                f"(maximum {args.max_climb:.0f} m), distance {distance:.2f} km."
            )
            rejected += 1
            continue

        duplicate = None
        for other in accepted:
            overlap = route_overlap_ratio(route["points"], other["points"])
            if overlap >= DUPLICATE_OVERLAP_RATIO:
                duplicate = (other, overlap)
                break
        if duplicate:
            other, overlap = duplicate
            print(
                f"Seed {seed} rejected: duplicate of seed {other['seed']} "
                f"({overlap:.0%} overlap within {DUPLICATE_POINT_TOLERANCE_METRES} m), "
                f"distance {distance:.2f} km, climb {climb:.0f} m."
            )
            rejected += 1
            continue

        route["start_distance_km"] = start_distance
        route["name"] = f"Loop seed {seed} ({distance:.1f} km)"
        accepted.append(route)

    if not accepted:
        if requests_made and request_failures == requests_made:
            print(
                f"All {request_failures} ORS requests failed; no route candidates "
                "were evaluated."
            )
        else:
            print(
                f"No loops accepted ({rejected} rejected by filters, "
                f"{request_failures} ORS request(s) failed, "
                f"{elevation_failures} elevation lookup(s) failed); "
                "no suggestion files were written."
            )
        return []

    accepted = sort_routes(accepted)
    for route in accepted:
        print(f"Seed {route['seed']} accepted; {summary_text(route)}")
    SUGGESTIONS_DIR.mkdir(parents=True, exist_ok=True)
    for route in accepted:
        coordinate_text = json.dumps(
            [[point.latitude, point.longitude] for point in route["points"]],
            separators=(",", ":"),
        )
        route_hash = hashlib.sha256(coordinate_text.encode("utf-8")).hexdigest()[:8]
        route_path = SUGGESTIONS_DIR / f"loop_seed_{route['seed']}_{route_hash}.gpx"
        write_gpx(route, route_path)
        route["filename"] = route_path.name
    write_preview_map(accepted, (args.latitude, args.longitude))
    print(f"Wrote {len(accepted)} loops and preview map {PREVIEW_PATH}.")
    return accepted


if __name__ == "__main__":
    main()
