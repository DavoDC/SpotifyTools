import xml.etree.ElementTree as ET
import os
from typing import Optional


_ASCII_DIGITS = frozenset("0123456789")


def _is_ascii_digits(s: str) -> bool:
    # str.isdigit() also accepts superscripts and other Unicode digits that int() rejects
    return bool(s) and all(c in _ASCII_DIGITS for c in s)


def parse_length_ms(text: Optional[str]) -> Optional[int]:
    """Whole milliseconds from a .NET TimeSpan "HH:MM:SS(.fraction)" string, or None when missing or unparsable."""
    if not text:
        return None
    hms, _, frac = text.strip().partition(".")
    parts = hms.split(":")
    if len(parts) != 3 or not all(_is_ascii_digits(p) for p in parts) or (frac and not _is_ascii_digits(frac)):
        return None
    h, m, s = (int(p) for p in parts)
    ms = int((frac + "000")[:3]) if frac else 0
    return (h * 3600 + m * 60 + s) * 1000 + ms


def parse_track(root: ET.Element) -> dict:
    def get(tag) -> Optional[str]:
        el = root.find(tag)
        return el.text.strip() if el is not None and el.text else None

    artists_raw = get("Artists") or ""
    all_artists = [a.strip() for a in artists_raw.split(";") if a.strip()]
    primary_artist = all_artists[0] if all_artists else ""

    return {
        "title": get("Title") or "",
        "primary_artist": primary_artist,
        "all_artists": all_artists,
        "album": get("Album") or "",
        "year": get("Year"),
        "duration_ms": parse_length_ms(get("Length")),
    }


def parse_library(path: str, problems: list[str] | None = None) -> list[dict]:
    """Parse every .xml under path. Pass a list as problems to learn which files were skipped (partial input)."""
    tracks = []

    def on_walk_error(err: OSError) -> None:
        folder = getattr(err, "filename", None) or "a folder"
        print(f"  [WARN] Could not read folder {folder}: {err}")
        if problems is not None:
            problems.append(f"{folder} could not be read, so its tracks are missing")

    for root_dir, _, files in os.walk(path, onerror=on_walk_error):
        for filename in files:
            if not filename.endswith(".xml"):
                continue
            filepath = os.path.join(root_dir, filename)
            try:
                tree = ET.parse(filepath)
                track = parse_track(tree.getroot())
                if not track["title"]:
                    print(f"  [WARN] Skipped {filename}: title is required")
                    if problems is not None:
                        problems.append(f"{filename} has no title, so it was left out")
                    continue
                track["source_file"] = filename
                tracks.append(track)
            except ET.ParseError as e:
                print(f"  [WARN] Failed to parse {filename}: {e}")
                if problems is not None:
                    problems.append(f"{filename} could not be parsed, so its tracks are missing")
    return tracks
