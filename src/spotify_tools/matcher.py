import re
import unicodedata


# Common music metadata tags that appear in parentheses/brackets.
# These pollute search queries and title comparisons.
_TAGS_PATTERN = re.compile(
    r'\s*[\(\[]\s*(?:'
    r'album version\s*(?:explicit|clean)?|album ver\.?\s*(?:explicit|clean)?|'
    r'explicit version|explicit|clean version|clean|edit|'
    r'remaster(?:ed)?(?:\s+\d{4})?|'
    r'deluxe(?:\s+edition)?|bonus track|'
    r'radio edit|radio mix|radio version|'
    r'original mix|extended mix|'
    r'single version|live|acoustic|'
    r'from\s+"[^"]*"|from\s+the\s+\w+'
    r')\s*[\)\]]',
    re.IGNORECASE,
)


def clean_title(title: str) -> str:
    """Remove feat./ft. sections and common metadata tags from a title."""
    # Remove feat./ft. and everything after it (with or without parens), as a whole word only:
    # "Thrift Shop" and "Since I Left You" keep their "ft".
    title = re.sub(r'\s*[\(\[]?\bfeat\.?\s+[^\)\]]*[\)\]]?', '', title, flags=re.IGNORECASE)
    title = re.sub(r'\s*[\(\[]?\bft\.?\s+[^\)\]]*[\)\]]?', '', title, flags=re.IGNORECASE)
    # Remove common metadata tags in parentheses/brackets
    title = _TAGS_PATTERN.sub('', title)
    # Remove "with <artist>" suffixes (Spotify format)
    title = re.sub(r'\s*[\(\[]\s*with\s+[^\)\]]+[\)\]]', '', title, flags=re.IGNORECASE)
    return title.strip()


def clean_artist(artist: str) -> str:
    """Clean artist name for search queries - strip feat/ft suffixes.

    Only removes feat./ft. patterns. Does NOT strip "&" or "and" because
    those are often part of legitimate band names (Simon & Garfunkel,
    Earth Wind & Fire). The XML parser already splits multi-artist on ";".
    """
    artist = re.sub(r'\s*\bfeat\.?\s+.*', '', artist, flags=re.IGNORECASE)
    artist = re.sub(r'\s*\bft\.?\s+.*', '', artist, flags=re.IGNORECASE)
    return artist.strip()


def _legacy_clean_artist(artist: str) -> str:
    """clean_artist as it was before the word-boundary fix (an "ft" inside a word also cut).
    Only content_key uses it, so keys consumers already stored keep their value."""
    artist = re.sub(r'\s*feat\.?\s+.*', '', artist, flags=re.IGNORECASE)
    artist = re.sub(r'\s*ft\.?\s+.*', '', artist, flags=re.IGNORECASE)
    return artist.strip()


def _legacy_clean_title(title: str) -> str:
    """clean_title as it was before the word-boundary fix. Only content_key uses it (stored keys stay valid)."""
    title = re.sub(r'\s*[\(\[]?feat\.?\s+[^\)\]]*[\)\]]?', '', title, flags=re.IGNORECASE)
    title = re.sub(r'\s*[\(\[]?ft\.?\s+[^\)\]]*[\)\]]?', '', title, flags=re.IGNORECASE)
    title = _TAGS_PATTERN.sub('', title)
    title = re.sub(r'\s*[\(\[]\s*with\s+[^\)\]]+[\)\]]', '', title, flags=re.IGNORECASE)
    return title.strip()


def normalise(s: str) -> str:
    # Strip diacritics first (e.g. JAŸ-Z → JAY-Z, café → cafe)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = re.sub(r'\bthe\b|\ba\b|\ban\b', '', s)
    s = re.sub(r'[^\w\s]', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


# Registered and copyright marks, which sources spell differently ("BNYX(R)" vs "BNYX®").
_MARKS_RE = re.compile(r"\(R\)|\(C\)|[®™©]")
_ARTIST_SPLIT_RE = re.compile(r"\s*&\s*|\s*;\s*|\s*,\s*")
_DASH_SUFFIX_RE = re.compile(r"\s+-\s+([^-]+)$")


def primary_artist(artist: str, fold_symbols: bool = False) -> str:
    """First artist of a multi-artist field: feat./ft. dropped, (R)/(C)/trademark marks removed,
    then the text before " & ", ";" or ",". fold_symbols=True folds the yen sign to Y and also splits on "/", for matching filename-style artist names."""
    if fold_symbols:
        artist = artist.replace("¥", "Y")
    name = _MARKS_RE.sub("", clean_artist(artist))
    first = _ARTIST_SPLIT_RE.split(name)[0]
    if fold_symbols:
        first = re.split(r"\s*/\s*", first)[0]
    return first.strip()


def title_key(title: str) -> str:
    """Normalised title for matching. A trailing " - Single Version" becomes "(Single Version)",
    then clean_title, then normalise."""
    text = _DASH_SUFFIX_RE.sub(r" (\1)", title or "")
    return normalise(clean_title(text))


_QUOTES_RE = re.compile(r'["\u201c\u201d\u201e\u201f]')


def _strip_quotes(s: str) -> str:
    """Replace straight and curly double quotes with a space, then collapse runs of spaces. An unbalanced quote
    inside artist:"..." or track:"..." makes Spotify find nothing."""
    return re.sub(r"\s+", " ", _QUOTES_RE.sub(" ", s)).strip()


def search_query(artist: str, title: str, strict: bool = True) -> str:
    """Spotify search string for a track: strict is the field-filtered form, else the broad fallback. Both clean the artist and title first.
    Strict fields also lose any double quotes, which would unbalance the quoted field."""
    a, t = clean_artist(artist), clean_title(title)
    if not strict:
        return f"{a} {t}"
    return f'artist:"{_strip_quotes(a)}" track:"{_strip_quotes(t)}"'


def content_key(artist: str, title: str) -> str:
    """Normalised "primary artist:title" pair, content only (no fetch-order index). Stable
    persistence key: text before the first " & ", ";" or "," of clean_artist, and clean_title,
    each normalised. Marks and dash suffixes are deliberately not rewritten, and the cleaning is the
    pre-word-boundary one (an in-word "ft" still cuts), so stored keys stay valid."""
    first = _ARTIST_SPLIT_RE.split(_legacy_clean_artist(artist))[0]
    return f"{normalise(first)}:{normalise(_legacy_clean_title(title))}"


_CONFIDENCE_ORDER = {"exact": 0, "high": 1, "low": 2, "none": 3}


def order_candidates(track: dict, scored: list[dict]) -> list[dict]:
    """Best candidate first. A track with several library versions (track["versioned"], set by main.assign_keys)
    ranks a usable (exact/high) candidate that credits exactly the file's artists above one that does not, so a
    remix takes the remix and the original takes the original; every other track keeps the plain confidence order.
    Candidates carry "artists", the credited names."""
    if not track.get("versioned"):
        return sorted(scored, key=lambda c: _CONFIDENCE_ORDER[c["confidence"]])
    wanted = {normalise(a) for a in (track.get("all_artists") or [track["primary_artist"]])}

    def rank(c: dict):
        usable = c["confidence"] in ("exact", "high")
        same_version = {normalise(a) for a in c.get("artists") or []} == wanted
        return (0 if usable else 1, 0 if same_version else 1, _CONFIDENCE_ORDER[c["confidence"]])

    return sorted(scored, key=rank)


def _artist_names(result: dict) -> list[str]:
    """Every credited artist name of a result, each as the full name and as its primary artist
    (so "Macklemore & Ryan Lewis" also yields "Macklemore"). Empty names are skipped."""
    names = []
    for a in result.get("artists") or []:
        name = a.get("name") or ""
        if name:
            names.append(name)
            names.append(primary_artist(name))
    return [n for n in names if n]


_ARTICLES = {"the", "a", "an"}


def _renamed_artist(a: str, b: str) -> bool:
    """True when two folded artist names look like one artist under two names: the shorter one is a
    whole-word prefix or suffix of the longer (with a 3+ letter word, "young jeezy" / "jeezy"), or a
    single 2-5 letter word that is the acronym of the longer ("mgk" / "machine gun kelly").
    Articles (the, a, an) do not count as the 3+ letter word."""
    a_words, b_words = a.split(), b.split()
    if not a_words or not b_words:
        return False
    short, long_ = (a_words, b_words) if len(a_words) <= len(b_words) else (b_words, a_words)
    n = len(short)
    if any(len(w) >= 3 and w not in _ARTICLES for w in short) and short != long_ and short in (long_[:n], long_[-n:]):
        return True
    if n == 1 and 2 <= len(short[0]) <= 5 and len(long_) >= 2 and short[0] == "".join(w[0] for w in long_):
        return True
    return False


def _word_fold(s: str) -> str:
    """Normalise like normalise() but keep articles, so "The Who" and "The Guess Who" stay distinct."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower().replace("$", "s")
    s = re.sub(r'[^\w\s]', '', s)
    return re.sub(r'\s+', ' ', s).strip()


def _fold_artist(s: str) -> str:
    """Normalised artist name with "$" read as "s", so "Too $hort" matches "Too Short"."""
    return normalise(s.replace("$", "s"))


RENAMED_ARTIST_MAX_DURATION_DIFF_MS = 5000


def _durations_agree(track: dict, result: dict) -> bool:
    """True unless both sides carry a duration and they differ by more than the renamed-artist limit.
    A missing or zero duration on either side never blocks a match."""
    a, b = track.get("duration_ms"), result.get("duration_ms")
    if not a or not b:
        return True
    return abs(a - b) <= RENAMED_ARTIST_MAX_DURATION_DIFF_MS


def score_match(track: dict, result: dict) -> str:
    track_artist = track["primary_artist"].lower()
    track_title = clean_title(track["title"]).lower()
    track_album = track["album"].lower()

    result_artist = result["artists"][0]["name"].lower() if result.get("artists") else ""
    result_title = clean_title(result.get("name", "")).lower()
    result_album = (result.get("album") or {}).get("name", "").lower()

    artist_match = track_artist == result_artist
    title_match = track_title == result_title
    album_match = track_album == result_album

    if artist_match and title_match and album_match:
        return "exact"

    if artist_match and title_match:
        return "high"

    wanted_artist = _fold_artist(track_artist)
    norm_artist_match = any(_fold_artist(n) == wanted_artist for n in _artist_names(result))
    norm_title_match = normalise(track_title) == normalise(result_title)

    if norm_artist_match and norm_title_match:
        return "high"

    if norm_title_match and _durations_agree(track, result) and any(_renamed_artist(_word_fold(track_artist), _word_fold(a.get("name") or "")) for a in result.get("artists") or []):
        return "high"

    # Partial word overlap on title
    track_words = set(normalise(track_title).split())
    result_words = set(normalise(result_title).split())
    if track_words and result_words:
        overlap = len(track_words & result_words) / max(len(track_words), len(result_words))
        if norm_artist_match and overlap >= 0.5:
            return "low"

    return "none"
