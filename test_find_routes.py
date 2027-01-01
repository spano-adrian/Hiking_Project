import contextlib
import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import find_routes


START = (43.28, -0.35)
EAST_LOOP = [
    [-0.35, 43.28],
    [-0.34, 43.28],
    [-0.34, 43.29],
    [-0.35, 43.29],
    [-0.35, 43.28],
]
WEST_LOOP = [
    [-0.35, 43.28],
    [-0.36, 43.28],
    [-0.36, 43.27],
    [-0.35, 43.27],
    [-0.35, 43.28],
]
NORTH_LOOP = [
    [-0.35, 43.28],
    [-0.34, 43.29],
    [-0.33, 43.29],
    [-0.35, 43.30],
    [-0.35, 43.28],
]
TEST_API_KEY = "test-key-not-for-output"


def ors_response(distance, coordinates, waytypes=None):
    return {
        "features": [
            {
                "geometry": {"coordinates": coordinates},
                "properties": {
                    "summary": {"distance": distance},
                    "extras": {
                        "surface": {
                            "summary": [
                                {"value": 0, "distance": 500},
                                {"value": 3, "distance": 9500},
                            ]
                        },
                        "waytype": {
                            "summary": waytypes
                            or [
                                {"value": 1, "distance": 800},
                                {"value": 7, "distance": 9200},
                            ]
                        },
                    },
                },
            }
        ]
    }


class FindRoutesTests(unittest.TestCase):
    def test_defaults_and_missing_key(self):
        args = find_routes.parse_arguments(["43.28", "-0.35"])
        self.assertEqual(args.distance, 10)
        self.assertEqual(args.seeds, 10)
        self.assertEqual(args.max_climb, 180)
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "ORS_API_KEY is not set"):
                find_routes.main(["43.28", "-0.35"])

    def test_requests_filter_routes_summarize_and_write_only_suggestions(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            suggestions = root / "suggestions"
            preview = suggestions / "preview.html"

            def post(url, headers, timeout, **kwargs):
                request_json = kwargs["json"]
                request_lengths.append(request_json["options"]["round_trip"]["length"])
                self.assertEqual(
                    url,
                    "https://api.heigit.org/openrouteservice/v2/directions/foot-hiking/geojson",
                )
                seed = request_json["options"]["round_trip"]["seed"]
                self.assertEqual(headers["Authorization"], TEST_API_KEY)
                self.assertEqual(timeout, 60)
                self.assertEqual(request_json["extra_info"], ["surface", "waytype"])
                if seed == 1:
                    error = find_routes.requests.HTTPError(
                        f"simulated failure containing {TEST_API_KEY}"
                    )
                    error.response = mock.Mock(
                        text=f"Authorization rejected for {TEST_API_KEY}"
                    )
                    raise error
                if seed == 2:
                    attempt = sum(
                        1
                        for call in post_call_json
                        if call["options"]["round_trip"]["seed"] == seed
                    )
                    if attempt == 1:
                        return mock.Mock(
                            status_code=200,
                            json=lambda: ors_response(18890, EAST_LOOP),
                            raise_for_status=lambda: None,
                        )
                    return mock.Mock(
                        status_code=200,
                        json=lambda: ors_response(
                            10000,
                            EAST_LOOP,
                            [
                                {"value": 1, "distance": 400},
                                {"value": 2, "distance": 200},
                                {"value": 3, "distance": 500},
                                {"value": 7, "distance": 8900},
                            ],
                        ),
                        raise_for_status=lambda: None,
                    )
                coordinates = (
                    WEST_LOOP
                    if seed in (4, 5)
                    else NORTH_LOOP if seed == 6 else EAST_LOOP
                )
                waytypes = (
                    [
                        {"value": 2, "distance": 200},
                        {"value": 3, "distance": 1000},
                        {"value": 7, "distance": 8800},
                    ]
                    if seed == 4
                    else [
                        {"value": 1, "distance": 1000},
                        {"value": 7, "distance": 9000},
                    ]
                )
                return mock.Mock(
                    status_code=200,
                    json=lambda: ors_response(10000, coordinates, waytypes),
                    raise_for_status=lambda: None,
                )

            request_lengths = []
            post_call_json = []

            def post_with_capture(*args, **kwargs):
                post_call_json.append(kwargs["json"])
                return post(*args, **kwargs)

            climb_values = iter([100, 190, 100, 100, 100])
            output = io.StringIO()
            with mock.patch.dict(os.environ, {"ORS_API_KEY": TEST_API_KEY}):
                with mock.patch.object(find_routes, "SUGGESTIONS_DIR", suggestions):
                    with mock.patch.object(find_routes, "PREVIEW_PATH", preview):
                        with mock.patch.object(
                            find_routes.walk_stats, "load_cache", return_value={}
                        ):
                            with mock.patch.object(
                                find_routes,
                                "route_climb",
                                side_effect=lambda *_: next(climb_values),
                            ):
                                with mock.patch.object(
                                    find_routes.requests, "post", side_effect=post_with_capture
                                ) as post_mock:
                                    with mock.patch.object(
                                        find_routes,
                                        "_last_ors_request_at",
                                        None,
                                    ), mock.patch.object(
                                        find_routes.time, "monotonic", return_value=100
                                    ), mock.patch.object(
                                        find_routes.time, "sleep"
                                    ) as sleep_mock:
                                        with contextlib.redirect_stdout(output):
                                            accepted = find_routes.main(
                                                [
                                                    "43.28",
                                                    "-0.35",
                                                    "--distance",
                                                    "10",
                                                    "--seeds",
                                                    "6",
                                                ]
                                            )

            report = output.getvalue()
            self.assertNotIn(TEST_API_KEY, report)
            self.assertIn("Seed 1 request failed on attempt 1", report)
            self.assertIn("Authorization rejected for [redacted]", report)
            self.assertIn("Seed 2 attempt 1/3", report)
            self.assertIn("retrying with 5.29 km", report)
            self.assertIn("Seed 3 rejected: climb 190 m", report)
            self.assertIn("Seed 5 rejected: duplicate of seed 4", report)
            self.assertIn("overlap within 100 m", report)
            self.assertIn("main roads: 0.60 km (6%)", report)
            self.assertIn("Street: 0.50 km (5%)", report)
            self.assertIn("unknown surface: 0.50 km (5%)", report)
            self.assertEqual(post_mock.call_count, 7)
            self.assertEqual(sleep_mock.call_count, post_mock.call_count - 1)
            self.assertAlmostEqual(request_lengths[2], 10000 * 10 / 18.89)
            self.assertEqual([route["seed"] for route in accepted], [4, 2, 6])
            self.assertEqual(len(list(suggestions.glob("*.gpx"))), 3)
            self.assertTrue(preview.exists())
            preview_html = preview.read_text(encoding="utf-8")
            self.assertIn("main roads", preview_html)
            self.assertIn("Street:", preview_html)
            self.assertIn("Unknown", preview_html)
            self.assertFalse((root / "index.html").exists())

            for path in suggestions.glob("*.gpx"):
                with path.open(encoding="utf-8") as gpx_file:
                    saved_gpx = find_routes.gpxpy.parse(gpx_file)
                self.assertTrue(saved_gpx.tracks)
                self.assertIn("unknown surface", saved_gpx.description)

    def test_all_request_failures_are_not_reported_as_filter_rejections(self):
        error = find_routes.requests.HTTPError("simulated 403")
        error.response = mock.Mock(text="Access denied")
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"ORS_API_KEY": TEST_API_KEY}):
            with mock.patch.object(
                find_routes.walk_stats, "load_cache", return_value={}
            ):
                with mock.patch.object(
                    find_routes.requests, "post", side_effect=error
                ):
                    with contextlib.redirect_stdout(output):
                        find_routes.main(
                            ["43.28", "-0.35", "--seeds", "1"]
                        )
        report = output.getvalue()
        self.assertIn("Seed 1 request failed", report)
        self.assertIn("Response: Access denied", report)
        self.assertIn(
            "All 1 ORS requests failed; no route candidates were evaluated.",
            report,
        )
        self.assertNotIn(TEST_API_KEY, report)

    def test_out_of_range_distance_is_retried_at_most_twice(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            with mock.patch.dict(os.environ, {"ORS_API_KEY": TEST_API_KEY}):
                with mock.patch.object(find_routes, "SUGGESTIONS_DIR", root / "suggestions"):
                    with mock.patch.object(
                        find_routes, "PREVIEW_PATH", root / "suggestions" / "preview.html"
                    ), mock.patch.object(
                        find_routes.walk_stats, "load_cache", return_value={}
                    ), mock.patch.object(
                        find_routes,
                        "request_route",
                        return_value={"distance_km": 7.5, "points": []},
                    ) as request_mock:
                        with contextlib.redirect_stdout(output):
                            accepted = find_routes.main(
                                ["43.28", "-0.35", "--distance", "10", "--seeds", "1"]
                            )

        self.assertEqual(accepted, [])
        self.assertEqual(request_mock.call_count, 3)
        requested_lengths = [call.args[2] for call in request_mock.call_args_list]
        self.assertAlmostEqual(requested_lengths[0], 10)
        self.assertAlmostEqual(requested_lengths[1], 10 * 10 / 7.5)
        self.assertAlmostEqual(requested_lengths[2], (10 * 10 / 7.5) * 10 / 7.5)
        self.assertIn("Seed 1 rejected after 3 attempts", output.getvalue())
        self.assertIn("allowed 8-12 km", output.getvalue())

    def test_max_climb_override_accepts_and_marks_routes_over_180m(self):
        response = mock.Mock(
            status_code=200,
            json=lambda: ors_response(10000, EAST_LOOP),
            raise_for_status=lambda: None,
        )
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            with mock.patch.dict(os.environ, {"ORS_API_KEY": TEST_API_KEY}):
                with mock.patch.object(find_routes, "SUGGESTIONS_DIR", root / "suggestions"):
                    with mock.patch.object(
                        find_routes, "PREVIEW_PATH", root / "suggestions" / "preview.html"
                    ):
                        with mock.patch.object(
                            find_routes.walk_stats, "load_cache", return_value={}
                        ), mock.patch.object(
                            find_routes, "route_climb", return_value=200
                        ), mock.patch.object(
                            find_routes.requests, "post", return_value=response
                        ), mock.patch.object(
                            find_routes, "_last_ors_request_at", None
                        ), mock.patch.object(find_routes.time, "sleep"):
                            with contextlib.redirect_stdout(output):
                                accepted = find_routes.main(
                                    [
                                        "43.28",
                                        "-0.35",
                                        "--seeds",
                                        "1",
                                        "--max-climb",
                                        "250",
                                    ]
                                )

        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["climb_metres"], 200)
        self.assertIn("climb: 200 m [OVER 180 m]", output.getvalue())

    def test_promote_suggestion_copies_gpx_and_appends_route_csv(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            source_directory = root / "suggestions"
            source_directory.mkdir()
            source = source_directory / "loop_seed_2_hash.gpx"
            route = {
                "seed": 2,
                "name": "Loop seed 2 (9.3 km)",
                "distance_km": 9.3,
                "climb_metres": 85,
                "points": [
                    find_routes.gpxpy.gpx.GPXTrackPoint(latitude, longitude)
                    for longitude, latitude in EAST_LOOP
                ],
                "surface": {0: 500, 3: 8800},
                "waytype": {1: 200, 3: 300, 7: 8800},
            }
            find_routes.write_gpx(route, source)
            routes_directory = root / "routes"
            routes_csv = root / "data" / "routes.csv"
            with mock.patch.object(find_routes, "ROUTES_DIR", routes_directory):
                with mock.patch.object(find_routes, "ROUTES_CSV_PATH", routes_csv):
                    target = find_routes.main(
                        [
                            "promote",
                            str(source),
                            "--name",
                            "River loop",
                            "--notes",
                            "Check the muddy section.",
                        ]
                    )
                    self.assertEqual(target.read_bytes(), source.read_bytes())
                    with routes_csv.open(encoding="utf-8", newline="") as csv_file:
                        rows = list(csv.DictReader(csv_file))
                    self.assertEqual(
                        list(rows[0]),
                        find_routes.ROUTES_CSV_FIELDS,
                    )
                    self.assertEqual(rows[0]["filename"], source.name)
                    self.assertEqual(rows[0]["name"], "River loop")
                    self.assertEqual(rows[0]["distance"], "9.30")
                    self.assertEqual(rows[0]["climb"], "85")
                    self.assertIn("Asphalt", rows[0]["surface_summary"])
                    self.assertEqual(rows[0]["checked_on_ground"], "no")
                    self.assertEqual(rows[0]["notes"], "Check the muddy section.")
                    with self.assertRaises(FileExistsError):
                        find_routes.main(
                            ["promote", str(source), "--name", "Another name"]
                        )

    def test_start_outside_pau_limit_does_not_make_requests(self):
        with mock.patch.object(find_routes.requests, "post") as post:
            with mock.patch.dict(os.environ, {"ORS_API_KEY": TEST_API_KEY}):
                with self.assertRaisesRegex(ValueError, "maximum is 30 km"):
                    find_routes.main(["44.0", "0.5"])
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
