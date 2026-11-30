# Spotify Web API Reference - SpotifyTools

**Last verified:** 2026-03-10 **Source:** https://developer.spotify.com/documentation/web-api

> **NEVER GUESS DOCS URLs.** Navigate from https://developer.spotify.com/documentation/web-api, fetch that page first to get real link slugs, then fetch the specific page. Guessing slugs wastes time and returns 404s.

> **IMPORTANT:** Spotify has deprecated all `/tracks` endpoints and replaced them with `/items`.
> Always check this file before making any API calls. Never assume old endpoint behaviour.

---

## The developer dashboard

App settings and usage graphs live at https://developer.spotify.com/dashboard (sign in as the app owner, open the app, then Basic Information, User Management or Metrics).

- **Development mode:** the app can serve at most 5 named users (User Management). Spotify publishes no request limit for this mode, and the dashboard shows no quota or block status.
- **Metrics tab:** daily and monthly active users, requests per endpoint over time, and top countries. The Endpoints graph shows how many calls a burst really made.
- **Refresh token lifetime:** 180 days, so the one-time sign-in must be repeated about every six months.
- **Redirect URI** must match the one in `config/config.json` exactly.

---

## Endpoint Index (Correct Docs URLs)

| Operation | Docs URL |
|-----------|----------|
| Get Playlist | `/reference/get-playlist` |
| Get Playlist Items | `/reference/get-playlists-items` |
| Add Items to Playlist | `/reference/add-items-to-playlist` |
| Remove Playlist Items | `/reference/remove-items-playlist` |
| Update/Replace Playlist Items | `/reference/reorder-or-replace-playlists-items` |

Base: `https://developer.spotify.com/documentation/web-api`

---

## GET /playlists/{id}: Get Playlist

Returns the full playlist object.

**Response structure (critical):**
- Tracks are under `playlist["items"]` key (NOT `playlist["tracks"]`)
- Each playlist item uses `item["item"]` for the track (NOT `item["track"]`)
- `"track"` key still exists but is **deprecated**; use `"item"` instead

```json
{
  "id": "...",
  "items": {
    "href": "...",
    "items": [
      {
        "added_at": "...",
        "added_by": {...},
        "is_local": false,
        "item": {
          "id": "4E64eAph6AYI98ucunrGH8",
          "uri": "spotify:track:4E64eAph6AYI98ucunrGH8",
          "name": "...",
          "artists": [...],
          "album": {...}
        }
      }
    ],
    "limit": 100,
    "next": "...",
    "offset": 0,
    "total": 100
  }
}
```

**Pagination:** First page may return `items=[]` with `total > 0`. Must follow `"next"` URL to paginate.

---

## POST /playlists/{id}/items: Add Tracks

**Request body:**
```json
{ "uris": ["spotify:track:abc", "spotify:track:def"] }
```
- `uris`: required, array of Spotify URIs (max 100 per request)
- `position`: optional integer for insertion point
- Bare list not accepted; MUST be `{"uris": [...]}`
- Old `/tracks` endpoint returns 403

---

## DELETE /playlists/{id}/items: Remove Tracks

**Request body:**
```json
{
  "items": [
    { "uri": "spotify:track:abc" },
    { "uri": "spotify:track:def" }
  ],
  "snapshot_id": "optional"
}
```
- Key is `"items"` (NOT `"tracks"`; that was the old format)
- Max 100 items per request
- `"positions"` field NOT supported on new endpoint (old `/tracks` endpoint had it)
- `snapshot_id` optional, recommended for concurrent safety
- Old `/tracks` endpoint returns 403

---

## PUT /playlists/{id}/items: Replace All Tracks

Replaces the ENTIRE playlist contents with a new set of URIs.

**Request body:**
```json
{ "uris": ["spotify:track:abc", "spotify:track:def"] }
```
- Max 100 URIs; to add more, use PUT first 100 then POST remaining
- Omit `uris` to clear the playlist entirely
- `range_start`/`insert_before`/`range_length` for reordering (mutually exclusive with `uris`)

---

## Fields we keep from playlist/liked pages (no extra calls)

`get_playlist_tracks_detailed` and `get_liked_tracks_detailed` keep these keys from the page they already read: `artist`, `title`, `album`, `year`, `duration_ms`, `id`, `uri`, `url`, `isrc`, `popularity`, `explicit`, `album_id`, `artist_ids`, `preview_url`.

`id`, `uri` and `external_urls` arrive in the same page as the rest of the track, so no second lookup is needed. `url` is `external_urls.spotify`, falling back to `https://open.spotify.com/track/<id>` when that field is missing. Every key is defaulted (`""`, `0`, `False`, `[]`) so partial responses still produce the full shape.

---

## Key Lessons (Hard-Won)

1. **`"track"` → `"item"` key change**: Every playlist item now uses `item["item"]` for the track object. `item["track"]` exists but is deprecated. Test with `_get_track_obj()` helper that handles both.

2. **`/tracks` endpoints all deprecated**: GET, POST, DELETE, PUT `/playlists/{id}/tracks` → all return 403. Use `/items` equivalents.

3. **DELETE body key changed**: Old format `{"tracks": [{"uri": "...", "positions": [...]}]}` → New format `{"items": [{"uri": "..."}]}`. No `positions` support in new endpoint.

4. **First page can be empty**: `sp.playlist()` may return `items=[]` with `total > 0`. Always paginate via `"next"` URL.

5. **Safety check**: If `get_playlist_uris()` returns 0 URIs but API reports `total > 0`, something is wrong: ABORT, do not proceed with uploads (spotify_client.py raises on it).

6. **OAuth scopes required**: `playlist-modify-public playlist-modify-private playlist-read-private playlist-read-collaborative user-library-read user-library-modify` (the last two for Liked Songs)

7. **Rate limiting**: 429 → respect `Retry-After` header. The limit is a rolling 30 second window; a long `Retry-After` (minutes to hours) is a block, so stop instead of retrying (see `SyncToolDesign.md`, "Rate-limit design"). Inter-search delay is `main.SEARCH_DELAY_S` (2.0 s), plus a 0.5 s pause inside the client after each query (`spotify_client.SEARCH_DELAY_S`). Run logs show every block came after about 700 searches whatever the pace, so a rolling search budget (150 an hour, 400 a day) sits below it. After the recovery upload, wait 15 s before searching.

8. **spotipy internal methods used**: `sp._post()`, `sp._delete()`, `sp._get_id()`; spotipy's built-in playlist methods use deprecated endpoints.
