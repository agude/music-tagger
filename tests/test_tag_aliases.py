"""Other spellings of a field that Navidrome reads, and the retired MP3 album-artists frame."""

from __future__ import annotations

from pathlib import Path

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3, TXXX

from music_tagger.cli.common import _format_change_lines
from music_tagger.musicbrainz import MBRelease
from music_tagger.tagger import AlbumResult, TrackDiff
from music_tagger.tags import (
    AlbumTags,
    TagChange,
    TrackTags,
    compute_diff,
    read_album,
    write_tags,
)

ALBUM_ID = "a5eb2a72-0000-4000-8000-000000000001"
STALE_ID = "ae8e5c49-0000-4000-8000-000000000002"
PEOPLE = ["Martin O\u2019Donnell", "Michael Salvatori", "Paul McCartney"]


def _first_flac(album: Path) -> Path:
    return sorted(album.glob("*.flac"))[0]


def _first_mp3(album: Path) -> Path:
    return sorted(album.glob("*.mp3"))[0]


def _txxx(path: Path, desc: str, values: list[str] | None) -> None:
    tags = ID3(path)
    for frame in tags.getall("TXXX"):
        if frame.desc.casefold() == desc.casefold():
            tags.delall(frame.HashKey)
    if values is not None:
        tags.add(TXXX(encoding=3, desc=desc, text=values))
    tags.save(path)


class TestFlacAliases:
    def test_stale_track_key_is_reported_and_synced_once(self, flac_album: Path) -> None:
        path = _first_flac(flac_album)
        audio = FLAC(path)
        audio["TRACKNUMBER"] = ["26"]
        audio["TRACK"] = ["1/32"]
        audio.save()

        track = read_album(flac_album).tracks[0]
        assert track.tags["tracknumber"] == "26"
        assert track.stale_aliases == {"tracknumber": {"TRACK": ("1/32",)}}
        changes = compute_diff(track, {"tracknumber": "26"})
        assert changes == [TagChange("tracknumber", "26", "26")]

        write_tags(track, changes)

        assert FLAC(path)["TRACK"] == ["26"]
        updated = read_album(flac_album).tracks[0]
        assert updated.stale_aliases == {}
        assert compute_diff(updated, {"tracknumber": "26"}) == []

    def test_alias_with_the_same_position_is_not_stale(self, flac_album: Path) -> None:
        path = _first_flac(flac_album)
        audio = FLAC(path)
        audio["TRACKNUMBER"] = ["26"]
        audio["TRACK"] = ["26/145"]
        audio.save()

        track = read_album(flac_album).tracks[0]

        assert track.stale_aliases == {}
        assert compute_diff(track, {"tracknumber": "26"}) == []

    def test_alias_is_read_when_the_own_key_is_absent(self, flac_album: Path) -> None:
        path = _first_flac(flac_album)
        audio = FLAC(path)
        audio.pop("TOTALTRACKS", None)
        audio["TRACKTOTAL"] = ["12"]
        audio.save()

        track = read_album(flac_album).tracks[0]
        assert track.tags["totaltracks"] == "12"
        assert track.stale_aliases == {}

        write_tags(track, [TagChange("totaltracks", "12", "11")])

        audio = FLAC(path)
        assert audio["TOTALTRACKS"] == ["11"]
        assert audio["TRACKTOTAL"] == ["11"]

    def test_write_gives_an_existing_alias_the_new_value(self, flac_album: Path) -> None:
        path = _first_flac(flac_album)
        audio = FLAC(path)
        audio["ALBUMARTIST"] = ["Old"]
        audio["ALBUM ARTIST"] = ["Old"]
        audio.save()
        track = read_album(flac_album).tracks[0]

        write_tags(track, [TagChange("albumartist", "Old", "New")])

        audio = FLAC(path)
        assert audio["ALBUMARTIST"] == ["New"]
        assert audio["ALBUM ARTIST"] == ["New"]

    def test_write_does_not_add_an_absent_alias(self, flac_album: Path) -> None:
        track = read_album(flac_album).tracks[0]

        write_tags(track, [TagChange("tracknumber", track.tags.get("tracknumber", ""), "7")])

        assert "TRACK" not in FLAC(track.path)

    def test_clear_removes_aliases(self, flac_album: Path) -> None:
        path = _first_flac(flac_album)
        audio = FLAC(path)
        audio["MUSICBRAINZ_ALBUMID"] = [ALBUM_ID]
        audio["MUSICBRAINZ ALBUM ID"] = [STALE_ID]
        audio.save()
        track = read_album(flac_album).tracks[0]

        write_tags(track, [TagChange("musicbrainz_albumid", ALBUM_ID, "")])

        audio = FLAC(path)
        assert "MUSICBRAINZ_ALBUMID" not in audio
        assert "MUSICBRAINZ ALBUM ID" not in audio

    def test_multi_value_alias_is_synced(self, flac_album: Path) -> None:
        path = _first_flac(flac_album)
        audio = FLAC(path)
        audio["RELEASETYPE"] = ["album", "soundtrack"]
        audio["MUSICBRAINZ_ALBUMTYPE"] = ["album"]
        audio.save()
        track = read_album(flac_album).tracks[0]
        assert track.stale_aliases == {"releasetype": {"MUSICBRAINZ_ALBUMTYPE": ("album",)}}

        changes = compute_diff(track, {}, {"releasetype": ("album", "soundtrack")})
        write_tags(track, changes)

        assert FLAC(path)["MUSICBRAINZ_ALBUMTYPE"] == ["album", "soundtrack"]
        assert read_album(flac_album).tracks[0].stale_aliases == {}


class TestMp3Aliases:
    def test_stale_underscore_album_id_is_synced(self, mp3_album: Path) -> None:
        path = _first_mp3(mp3_album)
        _txxx(path, "MusicBrainz Album Id", [ALBUM_ID])
        _txxx(path, "musicbrainz_albumid", [STALE_ID])

        track = read_album(mp3_album).tracks[0]
        assert track.tags["musicbrainz_albumid"] == ALBUM_ID
        assert track.stale_aliases == {
            "musicbrainz_albumid": {"TXXX:musicbrainz_albumid": (STALE_ID,)}
        }
        changes = compute_diff(track, {"musicbrainz_albumid": ALBUM_ID})
        write_tags(track, changes)

        tags = ID3(path)
        assert tags["TXXX:MusicBrainz Album Id"].text == [ALBUM_ID]
        assert tags["TXXX:musicbrainz_albumid"].text == [ALBUM_ID]
        updated = read_album(mp3_album).tracks[0]
        assert updated.stale_aliases == {}
        assert compute_diff(updated, {"musicbrainz_albumid": ALBUM_ID}) == []

    def test_alias_is_read_when_the_own_frame_is_absent(self, mp3_album: Path) -> None:
        path = _first_mp3(mp3_album)
        _txxx(path, "MusicBrainz Album Id", None)
        _txxx(path, "musicbrainz_albumid", [STALE_ID])

        track = read_album(mp3_album).tracks[0]

        assert track.tags["musicbrainz_albumid"] == STALE_ID
        assert track.stale_aliases == {}

    def test_retired_album_artists_frame_moves_to_albumartists(self, mp3_album: Path) -> None:
        path = _first_mp3(mp3_album)
        _txxx(path, "ALBUMARTISTS", None)
        _txxx(path, "ALBUM ARTISTS", PEOPLE)

        track = read_album(mp3_album).tracks[0]
        assert track.multi["albumartists"] == tuple(PEOPLE)
        assert track.stale_aliases == {"albumartists": {"TXXX:ALBUM ARTISTS": tuple(PEOPLE)}}
        changes = compute_diff(track, {}, {"albumartists": tuple(PEOPLE)})
        assert [change.field for change in changes] == ["albumartists"]

        write_tags(track, changes)

        tags = ID3(path)
        assert tags["TXXX:ALBUMARTISTS"].text == PEOPLE
        assert "TXXX:ALBUM ARTISTS" not in tags
        updated = read_album(mp3_album).tracks[0]
        assert updated.stale_aliases == {}
        assert compute_diff(updated, {}, {"albumartists": tuple(PEOPLE)}) == []

    def test_new_album_artists_are_written_to_albumartists(self, mp3_album: Path) -> None:
        path = _first_mp3(mp3_album)
        _txxx(path, "ALBUMARTISTS", None)
        _txxx(path, "ALBUM ARTISTS", None)
        track = read_album(mp3_album).tracks[0]

        write_tags(track, compute_diff(track, {}, {"albumartists": tuple(PEOPLE)}))

        tags = ID3(path)
        assert tags["TXXX:ALBUMARTISTS"].text == PEOPLE
        assert "TXXX:ALBUM ARTISTS" not in tags

    def test_clear_removes_own_alias_and_retired_frames(self, mp3_album: Path) -> None:
        path = _first_mp3(mp3_album)
        _txxx(path, "ALBUMARTISTS", PEOPLE)
        _txxx(path, "ALBUM ARTISTS", PEOPLE[:1])
        track = read_album(mp3_album).tracks[0]

        write_tags(
            track,
            [TagChange("albumartists", "", "", tuple(PEOPLE), (), multi=True)],
        )

        tags = ID3(path)
        assert "TXXX:ALBUMARTISTS" not in tags
        assert "TXXX:ALBUM ARTISTS" not in tags


class TestReporting:
    def test_saved_evidence_keeps_stale_aliases(self, flac_album: Path) -> None:
        path = _first_flac(flac_album)
        audio = FLAC(path)
        audio["TRACKNUMBER"] = ["26"]
        audio["TRACK"] = ["1/32"]
        audio.save()

        evidence = AlbumTags.from_dict(read_album(flac_album).to_dict())

        assert evidence.tracks[0].stale_aliases == {"tracknumber": {"TRACK": ("1/32",)}}

    def test_diff_json_keeps_stale_aliases(self) -> None:
        track = TrackTags(
            Path("/music/01.flac"),
            {"tracknumber": "26"},
            format="flac",
            stale_aliases={"tracknumber": {"TRACK": ("1/32",)}},
        )
        result = AlbumResult(
            AlbumTags(Path("/music"), [track]),
            MBRelease(id="release-1", title="Musopen"),
            [TrackDiff(track, [TagChange("tracknumber", "26", "26")])],
        )

        restored = AlbumResult.from_dict(result.to_dict())

        assert restored.diffs[0].track.stale_aliases == {"tracknumber": {"TRACK": ("1/32",)}}

    @pytest.mark.parametrize(
        ("key", "change", "expected"),
        [
            ("TRACK", TagChange("tracknumber", "26", "26"), "      also TRACK: 1/32 → 26"),
            (
                "TXXX:ALBUM ARTISTS",
                TagChange("tracknumber", "26", "26"),
                "      also TXXX:ALBUM ARTISTS: 1/32 → (removed)",
            ),
            ("TRACK", TagChange("tracknumber", "26", ""), "      also TRACK: 1/32 → (removed)"),
        ],
    )
    def test_change_lines_show_each_stale_alias(
        self, key: str, change: TagChange, expected: str
    ) -> None:
        track = TrackTags(
            Path("/music/01.flac"),
            format="flac",
            stale_aliases={"tracknumber": {key: ("1/32",)}},
        )

        lines = _format_change_lines(TrackDiff(track, [change]))

        assert lines[1] == expected
