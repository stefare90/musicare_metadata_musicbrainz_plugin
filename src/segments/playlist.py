"""``IPlaylist``: ListenBrainz playlists, including the synthetic radio playlists.

Two playlist ids are not real ListenBrainz documents but radios the browse sections
produce: ``radio:artist:<name>`` and ``radio:tag:<tag>``. They are materialised here from
the ``lb-radio`` endpoint, so ``get_playlist`` and ``tracks`` treat them like any other.
"""

from typing import Any, Dict, List, Optional

from musicare_metadata_plugin_sdk import (
    AddTracksResult,
    IPlaylist,
    Image,
    NotFoundError,
    PaginatedResult,
    Playlist,
    Track,
    TransportError,
    User,
)

from ..shared import jspf, mapping
from ..net import HttpClient
from ..service import ListenBrainz
from ..shared.providers import (
    LISTENBRAINZ_SITE,
    MOOD_PLAYLISTS,
    MUSICBRAINZ_API,
    cover_url,
    external_uri,
)

_MOOD_TITLES = dict(MOOD_PLAYLISTS)
# Artists per batched MusicBrainz name lookup: one search covers a whole playlist
# page, and the URL stays around 2 KB.
_MBID_LOOKUP_BATCH = 50
LISTENBRAINZ_OWNER = User(
    id="listenbrainz", name="ListenBrainz", external_uri="https://listenbrainz.org"
)


class MusicBrainzPlaylist(IPlaylist):
    def __init__(self, lb: ListenBrainz, client: HttpClient, user: Any) -> None:
        self._lb = lb
        self._client = client
        self._user = user
        self._artist_name_cache: Dict[str, str] = {}
        self._recording_cache: Dict[str, Dict[str, Any]] = {}

    def _raw_playlist(self, id: str) -> Dict[str, Any]:
        if id.startswith("radio:"):
            return self._radio_metadata(id)
        return self._lb.playlist(id)

    def get_playlist(self, id: str) -> Playlist:
        raw = self._raw_playlist(id)
        if not raw:
            raise NotFoundError(f"Playlist not found: {id}")
        creator = str(raw.get("creator") or "Unknown")
        return Playlist(
            id=id,
            name=str(raw.get("title") or "Untitled Playlist"),
            description=str(raw.get("annotation") or ""),
            external_uri=f"{LISTENBRAINZ_SITE}playlist/{id}",
            owner=User(
                id=creator,
                name=creator,
                external_uri=f"{LISTENBRAINZ_SITE}user/{creator}",
            ),
            images=self._cover_art(raw),
            is_public=jspf.playlist_is_public(raw),
        )

    def tracks(self, id: str, offset: int = 0, limit: int = 20) -> PaginatedResult[Track]:
        if id.startswith("radio:"):
            return self._radio_tracks(id, offset, limit)
        raw = self._lb.playlist(id)
        entries = raw.get("track")
        page = entries[offset : offset + limit] if isinstance(entries, list) else []
        names = self._artist_names(page)
        recordings = self._recordings(page)
        items: List[Track] = []
        for entry in page:
            if isinstance(entry, dict):
                track = self._build_track(entry, names, recordings)
                if track is not None:
                    items.append(track)
        total = len(entries) if isinstance(entries, list) else 0
        return PaginatedResult(items=items, total=total, offset=offset, limit=limit)

    def create_playlist(
        self,
        user_id: str,
        name: str,
        description: Optional[str] = None,
        public: Optional[bool] = None,
    ) -> Optional[Playlist]:
        mbid = self._lb.create_playlist(
            name, description or "Created by MusicAre Plugin", bool(public)
        )
        return Playlist(
            id=mbid,
            name=name,
            description=description or "",
            external_uri=f"{LISTENBRAINZ_SITE}playlist/{mbid}",
            owner=User(
                id=user_id,
                name=user_id,
                external_uri=f"{LISTENBRAINZ_SITE}user/{user_id}",
            ),
            images=[],
            is_public=bool(public),
        )

    def update_playlist(
        self,
        playlist_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        public: Optional[bool] = None,
    ) -> None:
        raw = self._raw_playlist(playlist_id)
        if not raw:
            return
        final_name = name if name is not None else str(raw.get("title") or "Untitled Playlist")
        final_description = (
            description if description is not None else str(raw.get("annotation") or "")
        )
        final_public = public if public is not None else jspf.playlist_is_public(raw)
        self._lb.edit_playlist(playlist_id, final_name, final_description, final_public)

    def delete_playlist(self, playlist_id: str) -> None:
        self._lb.require_auth()
        self._lb.delete_playlist(playlist_id)

    def add_tracks(
        self, playlist_id: str, track_ids: List[str], position: Optional[int] = None
    ) -> AddTracksResult:
        """Add the tracks that are not in the playlist yet, and report what changed.

        An id that is already in the playlist (or repeated within the batch) is not added
        again and is listed in ``already_present``, so the host can tell the user instead of
        claiming a false success. ``added`` counts the new ids actually sent to
        ``add_items``; when every id is already present no request is made and the outcome
        says so. The requested ``position`` applies to the new tracks only. Exceptions
        propagate unchanged: a failure is a call-level error, never a partial result.
        """
        present = self._track_ids(playlist_id)
        new_ids: List[str] = []
        already_present: List[str] = []
        for track_id in track_ids:
            if track_id in present:
                already_present.append(track_id)
                continue
            present.add(track_id)
            new_ids.append(track_id)
        if not new_ids:
            return AddTracksResult(added=0, already_present=already_present)
        # ListenBrainz keeps only the recording MBID of an added item and resolves the
        # metadata from its own MusicBrainz replica when the playlist is exported, so
        # asking MusicBrainz here would spend a throttled request per track for nothing.
        entries = [
            {"identifier": external_uri("recording", track_id)} for track_id in new_ids
        ]
        self._lb.add_items(playlist_id, entries, position)
        return AddTracksResult(added=len(entries), already_present=already_present)

    def remove_tracks(self, playlist_id: str, track_ids: List[str]) -> None:
        raw = self._lb.playlist(playlist_id)
        entries = raw.get("track")
        if not isinstance(entries, list):
            return
        indices: List[int] = []
        for index, entry in enumerate(entries):
            identifier = jspf.track_identifier(entry) if isinstance(entry, dict) else None
            if identifier and identifier.rsplit("/", 1)[-1] in track_ids:
                indices.insert(0, index)
        if indices:
            self._lb.delete_items(playlist_id, indices)

    def save(self, playlist_id: str) -> None:
        self._user.save_playlist(playlist_id)

    def unsave(self, playlist_id: str) -> None:
        self._user.unsave_playlist(playlist_id)

    @staticmethod
    def _radio_metadata(id: str) -> Dict[str, Any]:
        title, description = "Radio", "Algorithmic recommendation radio"
        if id.startswith("radio:artist:"):
            artist_name = id[len("radio:artist:") :]
            title = f"{artist_name} Radio"
            description = f"Algorithmic recommendation radio based on {artist_name}"
        elif id.startswith("radio:tag:"):
            tag = id[len("radio:tag:") :]
            title = _MOOD_TITLES.get(tag, "Mood")
            description = f"Algorithmic recommendations generated based on the {tag} mood"
        return {
            "title": title,
            "annotation": description,
            "creator": "listenbrainz",
            "identifier": f"{LISTENBRAINZ_SITE}playlist/{id}",
            "track": [],
            "extension": {jspf.MB_PLAYLIST_EXTENSION: {"public": False}},
        }

    def _radio_tracks(
        self, id: str, offset: int, limit: int
    ) -> PaginatedResult[Track]:
        if id.startswith("radio:artist:"):
            prompt = f"artist:({id[len('radio:artist:'):]})"
        elif id.startswith("radio:tag:"):
            prompt = f"tag:({id[len('radio:tag:'):]})"
        else:
            prompt = ""
        data = self._lb.radio(prompt)
        playlist = ((data.get("payload") or {}).get("jspf") or {}).get("playlist")
        entries = playlist.get("track") if isinstance(playlist, dict) else None
        page = entries[offset : offset + limit] if isinstance(entries, list) else []
        names = self._artist_names(page)
        recordings = self._recordings(page)
        items: List[Track] = []
        for entry in page:
            if isinstance(entry, dict):
                track = self._build_track(entry, names, recordings)
                if track is not None:
                    items.append(track)
        total = len(entries) if isinstance(entries, list) else 0
        return PaginatedResult(items=items, total=total, offset=offset, limit=limit)

    @staticmethod
    def _build_track(
        entry: Dict[str, Any],
        names: Dict[str, str],
        recordings: Dict[str, Dict[str, Any]],
    ) -> Optional[Track]:
        """Build an entry, preferring the recording MusicBrainz returns for a bare one."""
        if not jspf.has_metadata(entry):
            recording = recordings.get(jspf.recording_id(entry))
            if recording is not None:
                # A resolved recording carries its releases too, so the row gets the
                # album and the cover the playlist entry never had.
                return mapping.build_track(recording)
        return jspf.build_track(entry, names)

    def _recordings(self, entries: List[Any]) -> Dict[str, Dict[str, Any]]:
        """Resolve the recordings of entries ListenBrainz left without metadata.

        ListenBrainz stores an added item as the recording MBID alone and fills title and
        creator from its own MusicBrainz replica when the playlist is exported, so a
        recording that replica does not have yet comes back as a bare identifier. One
        batched search covers the whole page; entries that carry their metadata cost no
        request. A recording the provider does not know keeps the entry's placeholder; a
        lookup that fails after the client's own retries is raised, because an outage must
        not read as data the provider never returned. The search answers 200 with zero rows
        for an id it does not have, so any error here is a provider fault, not an unknown id.
        """
        missing: List[str] = []
        for entry in entries:
            if not isinstance(entry, dict) or jspf.has_metadata(entry):
                continue
            mbid = jspf.recording_id(entry)
            if mbid and mbid not in self._recording_cache and mbid not in missing:
                missing.append(mbid)
        if not missing:
            return self._recording_cache
        data = self._client.get_json(
            f"{MUSICBRAINZ_API}recording",
            params={
                "query": " OR ".join(f"rid:{mbid}" for mbid in missing),
                # The provider defaults to 25 rows; a page can be larger.
                "limit": len(missing),
                "inc": "artist-credits+releases+release-groups",
                "fmt": "json",
            },
        )
        recordings = data.get("recordings") if isinstance(data, dict) else None
        if not isinstance(recordings, list):
            raise TransportError(
                "MusicBrainz returned an unexpected recording search response"
            )
        for recording in recordings:
            if not isinstance(recording, dict):
                continue
            mbid = str(recording.get("id") or "")
            if mbid:
                self._recording_cache[mbid] = recording
        return self._recording_cache

    def _artist_names(self, entries: List[Any]) -> Dict[str, str]:
        """Resolve the credited names for a page of JSPF entries, in one batched lookup.

        Only entries with several identifiers need a lookup: a single identifier keeps
        its whole credit string by construction, so resolving it would add a request
        per track for no visible change. Unknown MBIDs are fetched from MusicBrainz in
        a single search per chunk and remembered for the session; a lookup failure
        degrades to the local split, never to an error.
        """
        missing: List[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            mbids = jspf.artist_mbids(entry)
            if len(mbids) < 2:
                continue
            for mbid in mbids:
                if mbid not in self._artist_name_cache and mbid not in missing:
                    missing.append(mbid)
        for start in range(0, len(missing), _MBID_LOOKUP_BATCH):
            chunk = missing[start : start + _MBID_LOOKUP_BATCH]
            try:
                data = self._client.get_json(
                    f"{MUSICBRAINZ_API}artist/",
                    params={
                        "query": " OR ".join(f"arid:{mbid}" for mbid in chunk),
                        "fmt": "json",
                        "limit": len(chunk),
                    },
                )
            except Exception:
                break
            artists = data.get("artists") if isinstance(data, dict) else None
            if not isinstance(artists, list):
                break
            for artist in artists:
                if not isinstance(artist, dict):
                    continue
                mbid = artist.get("id")
                name = artist.get("name")
                if mbid and name:
                    self._artist_name_cache[str(mbid)] = str(name)
        return dict(self._artist_name_cache)

    def _track_ids(self, playlist_id: str) -> set:
        raw = self._lb.playlist(playlist_id)
        entries = raw.get("track")
        if not isinstance(entries, list):
            return set()
        ids = set()
        for entry in entries:
            identifier = jspf.track_identifier(entry) if isinstance(entry, dict) else None
            if identifier:
                ids.add(identifier.rsplit("/", 1)[-1])
        return ids

    @staticmethod
    def _cover_art(raw: Dict[str, Any]) -> List[Image]:
        images: List[Image] = []
        entries = raw.get("track")
        if not isinstance(entries, list):
            return images
        for entry in entries:
            if len(images) >= 4:
                break
            if not isinstance(entry, dict):
                continue
            album_mbid = jspf.extract_album_mbid(entry)
            if not album_mbid:
                continue
            is_release_group = album_mbid.startswith("rg:")
            clean = album_mbid[3:] if is_release_group else album_mbid
            images.append(
                Image(
                    url=cover_url(
                        "release-group" if is_release_group else "release", clean, 250
                    ),
                    width=250,
                    height=250,
                )
            )
        return images
