import csv
import re
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import walk_stats


GPX = """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
  <trk><name>Test loop</name><trkseg>
    <trkpt lat="43.100" lon="-0.200"><time>2026-12-14T09:00:00Z</time></trkpt>
    <trkpt lat="43.101" lon="-0.200"><time>2026-12-14T09:30:00Z</time></trkpt>
    <trkpt lat="43.102" lon="-0.200"><time>2026-12-14T10:00:00Z</time></trkpt>
  </trkseg></trk>
</gpx>
"""
GPX_WITHOUT_TIMES = (
    GPX.replace("<time>2026-12-14T09:00:00Z</time>", "")
    .replace("<time>2026-12-14T09:30:00Z</time>", "")
    .replace("<time>2026-12-14T10:00:00Z</time>", "")
)


@contextmanager
def temporary_workspace(root):
    walks_directory = root / "walks"
    data_directory = root / "data"
    walks_directory.mkdir()
    paths = {
        "WALKS_DIR": walks_directory,
        "DATA_DIR": data_directory,
        "CSV_PATH": data_directory / "walks.csv",
        "CACHE_PATH": data_directory / "elevation_cache.json",
        "NAMES_PATH": data_directory / "names.csv",
        "MAP_PATH": root / "index.html",
    }
    with mock.patch.multiple(walk_stats, **paths):
        yield walks_directory, paths


class WalkStatsTests(unittest.TestCase):
    def test_planned_route_without_timestamps_prints_stats_only(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with temporary_workspace(Path(temporary_directory)) as (walks_directory, paths):
                planned_path = walks_directory / "planned.gpx"
                planned_path.write_text(GPX_WITHOUT_TIMES, encoding="utf-8")
                output = mock.patch("builtins.print")

                with mock.patch.object(
                    walk_stats, "cached_heights", return_value=[100, 120, 110]
                ), mock.patch.object(walk_stats, "load_cache", return_value={}):
                    with output as print_mock:
                        walk_stats.main(["--planned", str(planned_path)])

                printed = "\n".join(
                    " ".join(str(part) for part in call.args)
                    for call in print_mock.call_args_list
                )
                self.assertIn("Distance:", printed)
                self.assertIn("IGN climb: 20 m", printed)
                self.assertIn("From Pau (straight line):", printed)
                self.assertFalse(paths["CSV_PATH"].exists())
                self.assertFalse(paths["MAP_PATH"].exists())

    def test_batch_skips_bad_gpx_and_continues(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with temporary_workspace(Path(temporary_directory)) as (walks_directory, paths):
                (walks_directory / "00_bad_no_time.gpx").write_text(
                    GPX_WITHOUT_TIMES, encoding="utf-8"
                )
                (walks_directory / "01_valid.gpx").write_text(GPX, encoding="utf-8")
                output = mock.patch("builtins.print")

                with mock.patch.object(
                    walk_stats, "ign_heights", return_value=[100, 105, 90]
                ), output as print_mock:
                    walk_stats.process_folder()

                print_mock.assert_any_call(
                    "Skipping 00_bad_no_time.gpx: "
                    "00_bad_no_time.gpx has no timestamps."
                )
                with paths["CSV_PATH"].open(encoding="utf-8", newline="") as csv_file:
                    rows = list(csv.DictReader(csv_file))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["filename"], "01_valid.gpx")
                self.assertTrue(paths["MAP_PATH"].exists())

    def test_csv_has_filename_and_name_and_sorts_by_date(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with temporary_workspace(Path(temporary_directory)) as (walks_directory, paths):
                (walks_directory / "late.gpx").write_text(GPX, encoding="utf-8")
                (walks_directory / "early.gpx").write_text(
                    GPX.replace("2026-12-14", "2026-12-10"),
                    encoding="utf-8",
                )
                paths["NAMES_PATH"].parent.mkdir(parents=True, exist_ok=True)
                with paths["NAMES_PATH"].open("w", encoding="utf-8", newline="") as names_file:
                    writer = csv.writer(names_file)
                    writer.writerow(["filename", "name"])
                    writer.writerow(["late.gpx", "A later walk"])
                    writer.writerow(["early.gpx", "An earlier walk"])

                with mock.patch.object(
                    walk_stats, "ign_heights", return_value=[100, 105, 90]
                ):
                    walk_stats.process_folder()

                with paths["CSV_PATH"].open(encoding="utf-8", newline="") as csv_file:
                    rows = list(csv.DictReader(csv_file))
                self.assertEqual(
                    list(rows[0]),
                    [
                        "date",
                        "filename",
                        "name",
                        "distance",
                        "duration",
                        "climb",
                        "distance_from_pau",
                    ],
                )
                self.assertEqual(
                    [(row["date"], row["filename"], row["name"]) for row in rows],
                    [
                        ("2026-12-10", "early.gpx", "An earlier walk"),
                        ("2026-12-14", "late.gpx", "A later walk"),
                    ],
                )

    def test_map_simplifies_geometry_and_keeps_bounds_compact(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            gpx_path = root / "straight.gpx"
            gpx_path.write_text(GPX, encoding="utf-8")
            with mock.patch.object(walk_stats, "cached_heights", return_value=[100, 100, 100]):
                walk = walk_stats.process_walk(gpx_path, {})
            map_path = root / "index.html"
            with mock.patch.object(walk_stats, "MAP_PATH", map_path):
                walk_stats.write_map([walk])

            map_html = map_path.read_text(encoding="utf-8")
            self.assertEqual(len(walk["segments"][0]), 3)
            self.assertEqual(walk["row"]["distance"], "0.22")
            self.assertIn("IGN Plan", map_html)
            self.assertIn("From Pau (straight line)", map_html)
            self.assertIn("[[43.1, -0.2], [43.102, -0.2]]", map_html)
            self.assertNotIn("[43.101, -0.2]", map_html)

    def test_batch_writes_map_and_reuses_cached_elevations(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            with temporary_workspace(Path(temporary_directory)) as (walks_directory, paths):
                (walks_directory / "walk.gpx").write_text(GPX, encoding="utf-8")
                elevation_response = mock.Mock()
                elevation_response.json.return_value = {"elevations": [100, 105, 90]}

                with mock.patch.object(
                    walk_stats.requests, "post", return_value=elevation_response
                ) as post:
                    walk_stats.process_folder()
                    walk_stats.process_folder()

                self.assertEqual(post.call_count, 1)
                with paths["CSV_PATH"].open(encoding="utf-8", newline="") as csv_file:
                    rows = list(csv.DictReader(csv_file))
                self.assertEqual(rows[0]["date"], "2026-12-14")
                self.assertEqual(rows[0]["filename"], "walk.gpx")
                self.assertEqual(rows[0]["name"], "Test loop")
                self.assertEqual(rows[0]["duration"], "1:00:00")
                self.assertEqual(rows[0]["climb"], "5")
                map_html = paths["MAP_PATH"].read_text(encoding="utf-8")
                self.assertIn("data.geopf.fr/wmts", map_html)
                self.assertIn("cartes.gouv.fr", map_html)
                self.assertTrue(paths["CACHE_PATH"].exists())

    def test_map_walk_list_is_newest_first_colored_and_zoomable(self):
        points = walk_stats.gpxpy.parse(GPX).tracks[0].segments[0].points
        older_walk = {
            "name": "Older walk",
            "row": {
                "date": "2026-11-16",
                "filename": "older.gpx",
                "distance": "6.64",
                "duration": "1:41:12",
                "climb": "77",
                "distance_from_pau": "2.36",
            },
            "segments": [points],
        }
        newer_walk = {
            "name": "Newer walk",
            "row": {
                "date": "2026-12-14",
                "filename": "newer.gpx",
                "distance": "7.98",
                "duration": "2:11:07",
                "climb": "177",
                "distance_from_pau": "23.39",
            },
            "segments": [points],
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            map_path = Path(temporary_directory) / "index.html"
            with mock.patch.object(walk_stats, "MAP_PATH", map_path):
                walk_stats.write_map([older_walk, newer_walk])

            map_html = map_path.read_text(encoding="utf-8")
            list_html = map_html.split('<aside id="walk-list"', 1)[1].split(
                "</aside>", 1
            )[0]
            self.assertLess(list_html.index("Newer walk"), list_html.index("Older walk"))
            self.assertIn("2026-12-14", list_html)
            self.assertIn("7.98 km", list_html)
            self.assertIn("177 m climb", list_html)
            colors = re.findall(r'"color": "#([0-9a-f]{6})"', map_html)
            self.assertEqual(len(set(colors)), 2)
            self.assertIn("data-walk-index", list_html)
            self.assertIn('window.addEventListener("DOMContentLoaded"', map_html)
            self.assertIn("map.fitBounds(bounds", map_html)
            self.assertIn("paddingBottomRight", map_html)
            self.assertIn("panel.height", map_html)
            self.assertIn("max-height: 25vh", map_html)
            self.assertIn('bottom: 40px', map_html)
            self.assertIn("bindPopup", map_html)


if __name__ == "__main__":
    unittest.main()
