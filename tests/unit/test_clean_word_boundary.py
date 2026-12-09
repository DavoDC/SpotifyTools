"""clean_title and clean_artist strip feat./ft. only as a whole word, never from inside a word.

Real library titles that the in-word match used to cut (searched as "Thri", "Since I Le", ...), and
the content_key contract: stored consumer keys keep their old value, so no migration is needed.
"""
import pytest

from spotify_tools.matcher import clean_artist, clean_title, content_key, title_key

REAL_TITLES = [
    "No Tears Left To Cry",
    "Thrift Shop",
    "YOU COULDA LEFT ME ALONE",
    "Since I Left You",
    "Soft Life",
    "Give Yourself the Gift of Time",
    "Lift Off",
    "Drift (Remix)",
    "Defeat the Night",
]


@pytest.mark.parametrize("title", REAL_TITLES)
def test_clean_title_keeps_ft_and_feat_inside_words(title):
    assert clean_title(title) == title


@pytest.mark.parametrize("artist", ["Daft Punk", "Taylor Swift", "Crafty Feet", "Swift ft. Someone"])
def test_clean_artist_keeps_ft_inside_words(artist):
    expected = "Swift" if artist == "Swift ft. Someone" else artist
    assert clean_artist(artist) == expected


@pytest.mark.parametrize("title, expected", [
    ("Song ft. X", "Song"),
    ("Song ft X", "Song"),
    ("Song feat. X", "Song"),
    ("Song (feat. X)", "Song"),
    ("Song [ft. X]", "Song"),
    ("Song (Ft. X)", "Song"),
    ("Left (feat. X)", "Left"),
])
def test_clean_title_still_strips_whole_word_features(title, expected):
    assert clean_title(title) == expected


def test_title_key_follows_the_fixed_cleaning():
    assert title_key("Thrift Shop") == "thrift shop"


@pytest.mark.parametrize("artist, title, stored", [
    ("The Avalanches", "Since I Left You", "avalanches:since i le"),
    ("Macklemore", "Thrift Shop", "macklemore:thri"),
    ("Daft Punk", "One More Time", "da:one more time"),
    ("Artist ft. Guest", "Song (feat. X)", "artist:song"),
])
def test_content_key_keeps_stored_keys_valid(artist, title, stored):
    # Persistence key: consumers saved these values, so the word-boundary fix must not move them.
    assert content_key(artist, title) == stored
