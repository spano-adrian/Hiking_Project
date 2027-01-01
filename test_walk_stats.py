import csv
import tempfile
import unittest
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


class WalkStatsTests(unittest.TestCase):
    def test_batch_writes_csv_and_map_and_reuses_cached_elevations(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            walks_directory = root / "Walks"
            data_directory = root / "data"
            walks_directory.mkdir()
            (walks_directory / "walk.gpx").write_text(GPX, encoding="utf-8")
            csv_path = data_directory / "walks.csv"
            cache_path = data_directory / "elevation_cache.json"
            map_path = root / "index.html"
            elevation_response = mock.Mock()
            elevation_response.json.return_value = {"elevations": [100, 105, 90]}

            with mock.patch.multiple(
                walk_stats,
                WALKS_DIR=walks_directory,
                DATA_DIR=data_directory,
                CSV_PATH=csv_path,
                CACHE_PATH=cache_path,
                MAP_PATH=map_path,
            ), mock.patch.object(
                walk_stats.requests, "post", return_value=elevation_response
            ) as post:
                walk_stats.process_folder()
                walk_stats.process_folder()

            self.assertEqual(post.call_count, 1)
            with csv_path.open(encoding="utf-8", newline="") as csv_file:
                rows = list(csv.DictReader(csv_file))
            self.assertEqual(
                list(rows[0]),
                ["date", "distance", "duration", "climb", "distance_from_pau"],
            )
            self.assertEqual(rows[0]["date"], "2026-12-14")
            self.assertEqual(rows[0]["duration"], "1:00:00")
            self.assertEqual(rows[0]["climb"], "5")
            self.assertTrue(map_path.exists())
            map_html = map_path.read_text(encoding="utf-8")
            self.assertIn("Test loop", map_html)
            self.assertIn("data.geopf.fr/wmts", map_html)
            self.assertIn("GEOGRAPHICALGRIDSYSTEMS.PLANIGNV2", map_html)
            self.assertIn("cartes.gouv.fr", map_html)
            self.assertTrue(cache_path.exists())


if __name__ == "__main__":
    unittest.main()
