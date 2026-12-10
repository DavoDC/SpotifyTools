import pytest
from spotify_tools.matcher import score_match, clean_title, clean_artist, normalise, _renamed_artist


def test_clean_title_removes_feat():
    assert clean_title("Song feat. Artist") == "Song"

def test_clean_title_removes_ft():
    assert clean_title("Song ft. Artist") == "Song"

def test_clean_title_removes_feat_parens():
    assert clean_title("Song (feat. Artist)") == "Song"

def test_clean_title_no_change():
    assert clean_title("Lose Yourself") == "Lose Yourself"

def test_clean_title_removes_feat_square_brackets():
    assert clean_title("Song [feat. Artist]") == "Song"

def test_clean_title_removes_feat_no_dot():
    assert clean_title("Song feat Artist") == "Song"

def test_clean_title_only_feat_content():
    # Edge case: title IS just "feat. X" - should return empty string, not crash
    result = clean_title("feat. Someone")
    assert isinstance(result, str)


# ── normalise ─────────────────────────────────────────────────────────────────

def test_normalise_lowercases():
    assert normalise("Eminem") == "eminem"

def test_normalise_strips_the():
    assert normalise("The Eminem Show") == "eminem show"

def test_normalise_strips_a():
    assert normalise("A Kind of Magic") == "kind of magic"

def test_normalise_strips_an():
    assert normalise("An Album") == "album"

def test_normalise_removes_punctuation():
    assert normalise("don't") == "dont"

def test_normalise_collapses_whitespace():
    assert normalise("  too   many   spaces  ") == "too many spaces"

def test_score_match_exact():
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile"}
    result = {"artists": [{"name": "Eminem"}], "name": "Lose Yourself", "album": {"name": "8 Mile"}}
    assert score_match(track, result) == "exact"

def test_score_match_exact_case_insensitive():
    track = {"primary_artist": "eminem", "title": "lose yourself", "album": "8 mile"}
    result = {"artists": [{"name": "Eminem"}], "name": "Lose Yourself", "album": {"name": "8 Mile"}}
    assert score_match(track, result) == "exact"

def test_score_match_high_different_album():
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "Something Else"}
    result = {"artists": [{"name": "Eminem"}], "name": "Lose Yourself", "album": {"name": "8 Mile"}}
    assert score_match(track, result) == "high"

def test_score_match_low_partial():
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": ""}
    result = {"artists": [{"name": "Eminem"}], "name": "Lose Yourself Remix", "album": {"name": ""}}
    assert score_match(track, result) in ("high", "low")

def test_score_match_none():
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": ""}
    result = {"artists": [{"name": "Completely Different"}], "name": "Unrelated Song", "album": {"name": ""}}
    assert score_match(track, result) == "none"

def test_score_match_high_via_normalise():
    # "The Eminem" vs "Eminem" - normalise strips "the", should still match
    track = {"primary_artist": "The Eminem", "title": "Lose Yourself", "album": ""}
    result = {"artists": [{"name": "Eminem"}], "name": "Lose Yourself", "album": {"name": ""}}
    assert score_match(track, result) in ("high", "exact")

def test_score_match_empty_artists_does_not_crash():
    # Spotify can return tracks with empty artists list
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": ""}
    result = {"artists": [], "name": "Lose Yourself", "album": {"name": ""}}
    score = score_match(track, result)
    assert score in ("exact", "high", "low", "none")

def test_score_match_missing_album_does_not_crash():
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile"}
    result = {"artists": [{"name": "Eminem"}], "name": "Lose Yourself", "album": {}}
    score = score_match(track, result)
    assert score in ("exact", "high", "low", "none")


# ── clean_title: metadata tags ──────────────────────────────────────────────

# ── clean_artist ─────────────────────────────────────────────────────────────

def test_clean_artist_no_change():
    assert clean_artist("Eminem") == "Eminem"

def test_clean_artist_strips_feat():
    assert clean_artist("DJ Khaled feat. Drake") == "DJ Khaled"

def test_clean_artist_strips_ft():
    assert clean_artist("Calvin Harris ft. Ellie Goulding") == "Calvin Harris"

def test_clean_artist_preserves_ampersand_band_names():
    assert clean_artist("Simon & Garfunkel") == "Simon & Garfunkel"

def test_clean_artist_preserves_and_in_band_names():
    assert clean_artist("Earth Wind and Fire") == "Earth Wind and Fire"

def test_clean_artist_preserves_internal_dots():
    assert clean_artist("B.o.B") == "B.o.B"


# ── clean_title: metadata tags ──────────────────────────────────────────────

def test_clean_title_removes_album_version_explicit():
    assert clean_title("Never Forget Me (Album Version Explicit)") == "Never Forget Me"

def test_clean_title_removes_edit():
    assert clean_title("Going To Be Alright (Edit)") == "Going To Be Alright"

def test_clean_title_removes_remastered():
    assert clean_title("Song Title (Remastered 2021)") == "Song Title"

def test_clean_title_removes_remastered_no_year():
    assert clean_title("Song Title (Remastered)") == "Song Title"

def test_clean_title_removes_radio_edit():
    assert clean_title("Song Title (Radio Edit)") == "Song Title"

def test_clean_title_removes_with_artist():
    assert clean_title("Song Title (with Snoop Dogg)") == "Song Title"

def test_clean_title_preserves_meaningful_parens():
    # "(Part 2)" is meaningful, not a tag - should be preserved
    assert "Part 2" in clean_title("I Need a Girl (Part 2)")


# ── score_match: clean_title applied to both sides ──────────────────────────

def test_score_match_cleans_spotify_feat():
    """Spotify result has '(feat. ...)' that local title doesn't - should still match."""
    track = {"primary_artist": "Calvin Harris", "title": "Outside", "album": "Motion"}
    result = {"artists": [{"name": "Calvin Harris"}], "name": "Outside (feat. Ellie Goulding)", "album": {"name": "Motion"}}
    assert score_match(track, result) == "exact"

def test_score_match_cleans_spotify_with_artist():
    """Spotify result has '(with ...)' suffix - should match local title without it."""
    track = {"primary_artist": "Eminem", "title": "From The D 2 The LBC", "album": ""}
    result = {"artists": [{"name": "Eminem"}], "name": "From The D 2 The LBC (with Snoop Dogg)", "album": {"name": ""}}
    # Both sides clean to same title, albums both empty → exact
    assert score_match(track, result) == "exact"

def test_score_match_cleans_local_album_version():
    """Local title has '(Album Version Explicit)' - should match Spotify's clean title."""
    track = {"primary_artist": "Bone Thugs-N-Harmony", "title": "Never Forget Me (Album Version Explicit)", "album": ""}
    result = {"artists": [{"name": "Bone Thugs-N-Harmony"}], "name": "Never Forget Me", "album": {"name": ""}}
    assert score_match(track, result) in ("exact", "high")


# ── score_match: duo, featured and symbol artist credits ────────────────────

def test_score_match_duo_credit_macklemore_thrift_shop():
    track = {"primary_artist": "Macklemore", "title": "Thrift Shop", "album": "X"}
    result = {"artists": [{"name": "Macklemore & Ryan Lewis"}], "name": "Thrift Shop (feat. Wanz)", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_duo_credit_selena_gomez_and_the_scene():
    track = {"primary_artist": "Selena Gomez", "title": "Love You Like A Love Song", "album": "X"}
    result = {"artists": [{"name": "Selena Gomez & The Scene"}], "name": "Love You Like a Love Song", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_featured_credit_nate_dogg_regulate():
    track = {"primary_artist": "Nate Dogg", "title": "Regulate", "album": "X"}
    result = {"artists": [{"name": "Warren G"}, {"name": "Nate Dogg"}], "name": "Regulate", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_featured_credit_wiz_khalifa_when_i_grow_up():
    track = {"primary_artist": "Wiz Khalifa", "title": "When I Grow Up", "album": "X"}
    result = {
        "artists": [{"name": "Dimitri Vegas & Like Mike"}, {"name": "Wiz Khalifa"}],
        "name": "When I Grow Up (feat. Wiz Khalifa)",
        "album": {"name": "Y"},
    }
    assert score_match(track, result) == "high"

def test_score_match_dollar_sign_too_short_the_ghetto():
    track = {"primary_artist": "Too Short", "title": "The Ghetto", "album": "X"}
    result = {"artists": [{"name": "Too $hort"}], "name": "The Ghetto", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_duo_credit_does_not_match_other_artist():
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "X"}
    result = {"artists": [{"name": "Rihanna & Friends"}], "name": "Lose Yourself", "album": {"name": "Y"}}
    assert score_match(track, result) == "none"

def test_score_match_duo_credit_does_not_match_other_title():
    track = {"primary_artist": "Macklemore", "title": "Thrift Shop", "album": "X"}
    result = {"artists": [{"name": "Macklemore & Ryan Lewis"}], "name": "Can't Hold Us", "album": {"name": "Y"}}
    assert score_match(track, result) == "none"


# ── normalise: Unicode diacritics ───────────────────────────────────────────

def test_normalise_strips_diacritics_umlaut():
    assert normalise("café") == "cafe"

def test_normalise_strips_diacritics_y_diaeresis():
    # Ÿ (U+0178) → y - the JAY-Z / JAŸ-Z case; hyphen stripped as punctuation → "jayz"
    assert normalise("JAŸ-Z") == "jayz"

def test_normalise_diacritics_match():
    assert normalise("JAY-Z") == normalise("JAŸ-Z")


# ── score_match: diacritic artist names ─────────────────────────────────────

def test_score_match_jayz_diacritic_artist():
    """Spotify returns JAŸ-Z (U+0178) instead of JAY-Z - should still match HIGH or EXACT."""
    track = {"primary_artist": "JAY-Z", "title": "Empire State of Mind", "album": "The Blueprint 3"}
    result = {
        "artists": [{"name": "JAŸ-Z"}],
        "name": "Empire State of Mind",
        "album": {"name": "The Blueprint 3"},
    }
    assert score_match(track, result) in ("exact", "high")

def test_score_match_diacritic_title():
    """Title with diacritic (café) matches plain ASCII (cafe) after normalisation."""
    track = {"primary_artist": "Artist", "title": "cafe racer", "album": ""}
    result = {
        "artists": [{"name": "Artist"}],
        "name": "café racer",
        "album": {"name": ""},
    }
    assert score_match(track, result) in ("exact", "high")


# ── score_match: renamed artists with an identical title ────────────────────

def test_score_match_renamed_artist_young_jeezy_put_on():
    track = {"primary_artist": "Young Jeezy", "title": "Put On", "album": "X"}
    result = {"artists": [{"name": "Jeezy"}], "name": "Put On", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_renamed_artist_s_club_7_bring_it_all_back():
    track = {"primary_artist": "S Club 7", "title": "Bring It All Back", "album": "X"}
    result = {"artists": [{"name": "S Club"}], "name": "Bring It All Back", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_renamed_artist_mgk_rap_devil():
    track = {"primary_artist": "Machine Gun Kelly", "title": "RAP DEVIL", "album": "X"}
    result = {"artists": [{"name": "mgk"}], "name": "RAP DEVIL", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_renamed_artist_dram_broccoli():
    track = {"primary_artist": "Shelley FKA DRAM", "title": "Broccoli", "album": "X"}
    result = {"artists": [{"name": "DRAM"}], "name": "Broccoli (feat. Lil Yachty)", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_renamed_artist_needs_same_title():
    track = {"primary_artist": "Jay", "title": "Hello", "album": "X"}
    result = {"artists": [{"name": "Jay Sean"}], "name": "Goodbye", "album": {"name": "Y"}}
    assert score_match(track, result) == "none"

def test_score_match_short_artist_word_not_renamed():
    # "al" is under 3 letters and is not the acronym "ag" of "Al Green"
    track = {"primary_artist": "Al", "title": "Hello", "album": "X"}
    result = {"artists": [{"name": "Al Green"}], "name": "Hello", "album": {"name": "Y"}}
    assert score_match(track, result) == "none"

def test_score_match_renamed_artist_bliss_n_eso_home():
    track = {"primary_artist": "Bliss", "title": "Home", "album": "X"}
    result = {"artists": [{"name": "Bliss n Eso"}], "name": "Home", "album": {"name": "Y"}}
    assert score_match(track, result) == "high"

def test_score_match_renamed_artist_not_from_split_primary_david():
    # "David" is only the primary artist of "David & The Giants", not a credited name
    track = {"primary_artist": "David Massengill", "title": "Noah", "album": "X"}
    result = {"artists": [{"name": "David & The Giants"}], "name": "Noah", "album": {"name": "Y"}}
    assert score_match(track, result) not in ("high", "exact")

def test_score_match_renamed_artist_article_not_dropped_the_who():
    # "The Who" must not match "The Guess Who" by dropping "the" from both names
    track = {"primary_artist": "The Who", "title": "Touch Me", "album": "X"}
    result = {"artists": [{"name": "The Guess Who"}], "name": "Touch Me", "album": {"name": "Y"}}
    assert score_match(track, result) not in ("high", "exact")

def test_score_match_renamed_artist_lone_the_not_weeknd():
    track = {"primary_artist": "The", "title": "Blinding Lights", "album": "X"}
    result = {"artists": [{"name": "The Weeknd"}], "name": "Blinding Lights", "album": {"name": "Y"}}
    assert score_match(track, result) not in ("high", "exact")


# ── _renamed_artist: folded names, whole words ──────────────────────────────

def test_renamed_artist_acronym():
    assert _renamed_artist("mgk", "machine gun kelly") is True

def test_renamed_artist_last_word():
    assert _renamed_artist("jeezy", "young jeezy") is True

def test_renamed_artist_first_words():
    assert _renamed_artist("s club", "s club 7") is True

def test_renamed_artist_short_word_under_three_letters():
    assert _renamed_artist("al", "al green") is False

def test_renamed_artist_empty_input():
    assert _renamed_artist("", "x") is False

def test_renamed_artist_identical_names():
    assert _renamed_artist("abc", "abc") is False

def test_renamed_artist_lone_article_not_renamed():
    assert _renamed_artist("the", "the weeknd") is False


# --- renamed-artist duration guard ---

def test_renamed_artist_high_rejected_when_durations_differ():
    track = {"primary_artist": "Kyle", "title": "Ice Cream", "album": "", "duration_ms": 180000}
    result = {"artists": [{"name": "Wild Kyle"}], "name": "Ice Cream", "album": {"name": ""}, "duration_ms": 240000}
    assert score_match(track, result) != "high"

def test_renamed_artist_high_kept_when_durations_within_5s():
    track = {"primary_artist": "Kyle", "title": "Ice Cream", "album": "", "duration_ms": 180000}
    result = {"artists": [{"name": "Wild Kyle"}], "name": "Ice Cream", "album": {"name": ""}, "duration_ms": 182000}
    assert score_match(track, result) == "high"

def test_renamed_artist_high_kept_without_duration_keys():
    track = {"primary_artist": "Young Jeezy", "title": "Put On", "album": ""}
    result = {"artists": [{"name": "Jeezy"}], "name": "Put On", "album": {"name": ""}}
    assert score_match(track, result) == "high"

def test_renamed_artist_high_kept_when_track_duration_zero():
    track = {"primary_artist": "Young Jeezy", "title": "Put On", "album": "", "duration_ms": 0}
    result = {"artists": [{"name": "Jeezy"}], "name": "Put On", "album": {"name": ""}, "duration_ms": 200000}
    assert score_match(track, result) == "high"
