"""Load a track list from a library directory, a JSON file, or a CSV file.

Every source yields the same track dict shape that xml_parser.parse_library returns.
A JSON or CSV row needs "artist" and "title"; other fields are optional. Bad rows are
skipped with a [WARN] line, never raised.
"""

import csv
import json
import os

from spotify_tools.xml_parser import parse_library


def load_tracks(path: str, problems: list[str] | None = None) -> list[dict]:
    """Directory: parse_library unchanged. .json: a list of objects. .csv: a header row then one track per row.

    Pass a list as problems to learn when the result is partial (a file was skipped or a read stopped early).
    """
    if os.path.isdir(path):
        return parse_library(path, problems)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".json":
        return _load_json(path, problems)
    if ext == ".csv":
        return _load_csv(path, problems)
    if not os.path.exists(path):  # a missing library folder reports no tracks, as before
        return parse_library(path, problems)
    raise ValueError(f"Unsupported track list {os.path.basename(path)}: expected a directory, .json or .csv")


def _load_json(path: str, problems: list[str] | None = None) -> list[dict]:
    name = os.path.basename(path)
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except ValueError as e:  # JSONDecodeError and UnicodeDecodeError are both ValueError
        print(f"  [WARN] Failed to read {name}: {e}")
        if problems is not None:
            problems.append(f"{name} could not be read as JSON, so no tracks were loaded from it")
        return []
    if not isinstance(data, list):
        print(f"  [WARN] {name}: expected a JSON list of track objects")
        if problems is not None:
            problems.append(f"{name} is not a JSON list of track objects, so no tracks were loaded from it")
        return []
    tracks = []
    skipped = False
    for index, raw in enumerate(data, start=1):
        where = f"{name} item {index}"
        if not isinstance(raw, dict):
            print(f"  [WARN] Skipped {where}: not an object")
            skipped = True
            continue
        track = _build_track(raw.get("artist"), raw.get("title"), raw.get("album"),
                             raw.get("year"), raw.get("duration_ms"), name, where)
        if track:
            tracks.append(track)
        else:
            skipped = True
    if skipped and problems is not None:
        problems.append(f"{name} has items that were skipped, so its track list is incomplete")
    return tracks


def _load_csv(path: str, problems: list[str] | None = None) -> list[dict]:
    name = os.path.basename(path)
    tracks = []
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh, strict=True)
            headers = {_key(h) for h in (reader.fieldnames or [])}
            if not {"artist", "title"} <= headers:
                print(f"  [WARN] {name}: header row must include artist and title columns")
                if problems is not None:
                    problems.append(f"{name} has no artist and title headers, so no tracks were loaded from it")
                return []
            skipped = False
            for row in reader:
                fields = {_key(k): v for k, v in row.items()}
                track = _build_track(fields.get("artist"), fields.get("title"), fields.get("album"),
                                     fields.get("year"), fields.get("duration_ms"), name,
                                     f"{name} line {reader.line_num}")
                if track:
                    tracks.append(track)
                else:
                    skipped = True
            if skipped and problems is not None:
                problems.append(f"{name} has rows that were skipped, so its track list is incomplete")
    except (csv.Error, ValueError) as e:
        print(f"  [WARN] Stopped reading {name}: {e}")
        if problems is not None:
            problems.append(f"{name} stopped reading early at an error, so the rest of its tracks are missing")
    return tracks


def _key(name) -> str:
    return (name or "").strip().lower()


def _text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _duration_ms(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = _text(value)
    if text and all(c in "0123456789" for c in text):  # ASCII digits only, as in xml_parser
        return int(text)
    return None


def _build_track(artist, title, album, year, duration, source_file: str, where: str):
    artist_text = _text(artist)
    title_text = _text(title)
    all_artists = [a.strip() for a in artist_text.split(";") if a.strip()]
    if not all_artists or not title_text:
        print(f"  [WARN] Skipped {where}: artist and title are required")
        return None
    return {
        "title": title_text,
        "primary_artist": all_artists[0],
        "all_artists": all_artists,
        "album": _text(album),
        "year": _text(year) or None,
        "duration_ms": _duration_ms(duration),
        "source_file": source_file,
    }
