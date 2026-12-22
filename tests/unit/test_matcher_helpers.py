"""Pure artist and title key helpers in spotify_tools.matcher.

Expected values are derived by hand from the reference matching code, step by step:
clean_artist, then mark removal, then the first-artist split; title rewrite, clean_title,
edit-word suffix strip, then normalise.
"""

import os

import pytest

import spotify_tools
from spotify_tools import PUBLIC_API, matcher
from spotify_tools.matcher import (
    clean_artist, clean_title, content_key, normalise, primary_artist, search_query, title_key,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NEW_HELPERS = ("primary_artist", "title_key", "content_key")

PRIMARY_CASES = [
    ("Drake feat. Rihanna", "Drake"),
    ("Drake ft. Rihanna", "Drake"),
    ("Simon & Garfunkel", "Simon"),
    ("Earth, Wind & Fire", "Earth"),
    ("AC/DC;Foo", "AC/DC"),
    ("Artist A ; Artist B", "Artist A"),
    ("Tyler, The Creator", "Tyler"),
    ("BNYX(R)", "BNYX"),
    ("BNYX®", "BNYX"),
    ("Taylor Swift™", "Taylor Swift"),
    ("Band(C)", "Band"),
    ("Drake (R) feat. Future", "Drake"),
    ("Simon & Garfunkel feat. Someone", "Simon"),
    ("Beyoncé & JAY-Z", "Beyoncé"),
    ("  Drake  ", "Drake"),
    ("", ""),
]

TITLE_CASES = [
    ("Hey Jude", "hey jude"),
    ("Hey Jude - Single Version", "hey jude"),
    ("Hey Jude (Single Version)", "hey jude"),
    ("Song (feat. Rihanna)", "song"),
    ("Song - feat. Rihanna", "song"),
    ("Song (Edited)", "song edited"),
    ("Song - Edited", "song edited"),
    ("Song (Remastered 2009)", "song"),
    ("Song - Remastered 2009", "song"),
    ("Song - Explicit", "song"),
    ("Song (Explicit Version)", "song"),
    ("Song (Radio Edit)", "song"),
    ("Song [Clean]", "song"),
    ("Song (Deluxe Edition)", "song"),
    ("Song - Bonus Track", "song"),
    ("Song (with Drake)", "song"),
    ("The Way", "way"),
    ("Café Noir", "cafe noir"),
    ("Don't Stop Me Now", "dont stop me now"),
    ("", ""),
]

CONTENT_CASES = [
    ("Drake feat. Rihanna", "Hey Jude - Single Version", "drake:hey jude single version"),
    ("Simon & Garfunkel", "The Sound of Silence", "simon:sound of silence"),
    ("BNYX(R)", "Song (Edited)", "bnyxr:song edited"),
    ("Earth, Wind & Fire", "September", "earth:september"),
    ("The Beatles", "Hey Jude", "beatles:hey jude"),
    ("Beyoncé & JAY-Z", "Déjà Vu", "beyonce:deja vu"),
    ("Drake (R)", "Don't Stop - Remastered 2009", "drake r:dont stop remastered 2009"),
    ("Tyler, The Creator", "Song (feat. X)", "tyler:song"),
    ("", "", ":"),
]


@pytest.mark.parametrize("artist, expected", PRIMARY_CASES)
def test_primary_artist(artist, expected):
    assert primary_artist(artist) == expected


def test_primary_artist_default_keeps_yen_sign():
    # Default (fold_symbols=False) output is unchanged from before the flag existed.
    assert primary_artist("¥$") == "¥$"


def test_primary_artist_fold_symbols_folds_yen_to_y():
    assert primary_artist("¥$", fold_symbols=True) == "Y$"


def test_primary_artist_default_keeps_slash_in_name():
    assert primary_artist("AC/DC") == "AC/DC"


def test_primary_artist_fold_symbols_splits_on_slash():
    assert primary_artist("Artist A / Artist B", fold_symbols=True) == "Artist A"


def test_primary_artist_fold_symbols_still_splits_on_ampersand():
    assert primary_artist("Artist A & Artist B", fold_symbols=True) == "Artist A"


@pytest.mark.parametrize("title, expected", TITLE_CASES)
def test_title_key(title, expected):
    assert title_key(title) == expected


@pytest.mark.parametrize("artist, title, expected", CONTENT_CASES)
def test_content_key(artist, title, expected):
    assert content_key(artist, title) == expected


def test_content_key_is_stable_persistence_key():
    # Stored keys must not change: no dash-suffix rewrite and no mark stripping in content_key.
    assert content_key("Simon & Garfunkel", "Hey Jude - Single Version") == "simon:hey jude single version"


def test_new_helpers_live_in_matcher():
    for name in NEW_HELPERS:
        assert callable(getattr(matcher, name))


def test_public_api_lists_new_helpers_and_existing_names():
    for name in NEW_HELPERS + ("clean_title", "clean_artist", "normalise", "build_client",
                               "API_VERSION"):
        assert name in PUBLIC_API, name


def test_public_api_names_resolve():
    from spotify_tools import config, history_store, open_playlist, sync_status
    modules = (spotify_tools, matcher, config, open_playlist, history_store, sync_status)
    for name in PUBLIC_API:
        assert any(hasattr(mod, name) for mod in modules), name


def test_search_query_strict_is_field_filtered():
    assert search_query("Daft Punk", "One More Time") == 'artist:"Daft Punk" track:"One More Time"'


def test_search_query_strict_cleans_artist_and_title():
    expected = f'artist:"{clean_artist("Artist feat. Other")}" track:"{clean_title("Song (Remastered 2011)")}"'
    assert search_query("Artist feat. Other", "Song (Remastered 2011)", strict=True) == expected


def test_search_query_strict_drops_quotes_inside_fields():
    assert search_query("Artist", 'Say "Hi"') == 'artist:"Artist" track:"Say Hi"'


def test_search_query_strict_drops_curly_quotes_inside_fields():
    assert search_query("Artist", "Say \u201cHi\u201d") == 'artist:"Artist" track:"Say Hi"'
    assert search_query("Some \u201cName\u201d", "Song") == 'artist:"Some Name" track:"Song"'


def test_search_query_strict_collapses_spaces_after_quote_strip():
    assert search_query("Artist", 'Say  "Hi"   there') == 'artist:"Artist" track:"Say Hi there"'


def test_search_query_broad_keeps_quotes():
    assert search_query("Artist", 'Say "Hi"', strict=False) == 'Artist Say "Hi"'


def test_search_query_broad_fallback_is_plain_text():
    assert search_query("Daft Punk", "One More Time", strict=False) == "Daft Punk One More Time"


def test_search_query_is_public():
    assert "search_query" in PUBLIC_API


@pytest.mark.parametrize("doc", ["README.md", "CLAUDE.md"])
def test_new_helpers_documented(doc):
    with open(os.path.join(REPO_ROOT, doc), encoding="utf-8") as fh:
        text = fh.read()
    for name in NEW_HELPERS:
        assert name in text, f"{name} missing from {doc}"
