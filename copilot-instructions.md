# Hiking group project

## Goal
A simple website for a walking group of 20–30 people near Pau, France (64000).
It starts with the owner's own walk data and grows from there.

## The walks
- Once a week, about 8–12 km
- Maximum total climb about 180 m
- Within 30 km of Pau (about 43.295, -0.371)
- Village paths, farm roads, gravel tracks and forest

## Stages (build only the one asked for)
1. Walk log: read GPX files, calculate statistics, map past walks
2. Route library: filter by distance, climb, distance from Pau, surface, last walked
3. Route suggestions: loops of about 10 km (openrouteservice)

## Tech
- Python, with gpxpy, requests and folium
- Static website published with GitHub Pages; no server, database or logins
- Data in CSV or JSON files
- `walk_stats.py` already reads a GPX file and gets heights from IGN. Reuse it.

## Data
- GPX files go in `walks/`
- They come from an Amazfit watch: position, time, heart rate, cadence, **no elevation**
- IGN altimetry service: no more than 5 requests per second. Cache results so each walk is looked up once.
- Do not show heart rate or cadence on the website
- Each route has a `checked_on_ground` field (yes/no) and a notes field for private land or hunting-season concerns
- For routes from other sites, store the name and link only; do not copy their tracks
- Never put API keys in the code or the repository

## How to work
- The owner is building this with Python and Copilot: keep code short and readable
- Explain the plan before changing several files
- Make one small, testable change at a time and say how to run it
- Do not add new libraries or frameworks without asking
