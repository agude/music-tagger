from __future__ import annotations

from pathlib import Path

import pytest
from mutagen.apev2 import APENoHeaderError, APEv2
from mutagen.id3 import COMM, ID3

from music_tagger.ape import clean_ape, read_ape
from music_tagger.cli.tagging import _ape, _edit_tags
from music_tagger.tags import read_album


def _first_mp3(album: Path) -> Path:
    return sorted(album.glob("*.mp3"))[0]


def _add_ape(path: Path, items: dict[str, str]) -> None:
    tag = APEv2()  # type: ignore[no-untyped-call]
    for key, value in items.items():
        tag[key] = value
    tag.save(path)


STALE_ITEMS = {
    "Artist": "Old Artist Name",
    "REPLAYGAIN_TRACK_GAIN": "+0.245000 dB",
    "MP3GAIN_UNDO": "+005,+005,N",
    "MP3GAIN_MINMAX": "106,182",
}


def test_clean_ape_keeps_mp3gain_items_and_leaves_id3_alone(mp3_album: Path) -> None:
    path = _first_mp3(mp3_album)
    id3_before = ID3(path).pprint()
    _add_ape(path, STALE_ITEMS)

    removed = clean_ape(path)

    assert sorted(item.key for item in removed) == ["Artist", "REPLAYGAIN_TRACK_GAIN"]
    remaining = read_ape(path)
    assert remaining is not None
    assert sorted(item.key for item in remaining) == ["MP3GAIN_MINMAX", "MP3GAIN_UNDO"]
    assert ID3(path).pprint() == id3_before
    assert clean_ape(path) == []


def test_clean_ape_deletes_a_tag_with_nothing_to_keep(mp3_album: Path) -> None:
    path = _first_mp3(mp3_album)
    size_before = path.stat().st_size
    _add_ape(path, {"Artist": "Old Artist Name", "Genre": "Rock Retro Folk"})

    assert len(clean_ape(path)) == 2

    assert read_ape(path) is None
    with pytest.raises(APENoHeaderError):
        APEv2(path)  # type: ignore[no-untyped-call]
    assert path.stat().st_size == size_before


def test_clean_ape_dry_run_writes_nothing(mp3_album: Path) -> None:
    path = _first_mp3(mp3_album)
    _add_ape(path, STALE_ITEMS)
    before = path.read_bytes()

    assert len(clean_ape(path, dry_run=True)) == 2

    assert path.read_bytes() == before


def test_ape_command_lists_cleans_and_logs(
    mp3_album: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _first_mp3(mp3_album)
    _add_ape(path, STALE_ITEMS)
    log_path = tmp_path / "changes.log"

    _ape([str(mp3_album)])
    listing = capsys.readouterr().out
    assert "Artist = Old Artist Name" in listing
    assert read_ape(path) is not None and len(read_ape(path) or []) == 4

    _ape([str(mp3_album), "--clean", "--log", str(log_path)])
    output = capsys.readouterr().out
    assert "Artist = Old Artist Name  (remove)" in output
    assert "MP3GAIN_UNDO = +005,+005,N  (keep)" in output
    assert "Removed 2 APEv2 item(s) from 1 file(s)." in output
    log = log_path.read_text()
    assert "## APEv2 cleanup" in log
    assert "removed APEv2 Artist = Old Artist Name" in log
    assert "MP3GAIN_UNDO" not in log

    log_after = log_path.read_text()
    _ape([str(mp3_album), "--clean", "--log", str(log_path)])
    assert "No APEv2 items to remove." in capsys.readouterr().out
    assert log_path.read_text() == log_after


def test_ape_command_reports_an_album_without_ape(
    mp3_album: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _ape([str(mp3_album), "--clean", "--no-log"])

    assert "No APEv2 tags in" in capsys.readouterr().out


def test_ape_dry_run_requires_clean(mp3_album: Path) -> None:
    with pytest.raises(SystemExit) as raised:
        _ape([str(mp3_album), "--dry-run"])

    assert raised.value.code == 2


def test_edit_tags_sets_comment_and_website_on_mp3(mp3_album: Path) -> None:
    path = _first_mp3(mp3_album)
    tags = ID3(path)
    tags.add(COMM(encoding=3, lang="eng", desc="iTunNORM", text=["00000D83"]))
    tags.add(COMM(encoding=3, lang="ENG", desc="", text=["Old comment"]))
    tags.save(path)
    arguments = [
        str(mp3_album),
        "--file",
        path.name,
        "--set",
        "comment=Downloaded from example.com",
        "--set",
        "website=http://example.com",
        "--no-log",
    ]

    _edit_tags(arguments)

    track = next(t for t in read_album(mp3_album).tracks if t.path == path)
    assert track.tags["comment"] == "Downloaded from example.com"
    assert track.tags["website"] == "http://example.com"
    written = ID3(path)
    assert [frame.desc for frame in written.getall("COMM")].count("") == 1
    assert str(written["COMM:iTunNORM:eng"]) == "00000D83"
    assert written.getall("WOAR")[0].url == "http://example.com"

    after_first = path.read_bytes()
    _edit_tags(arguments)
    assert path.read_bytes() == after_first


def test_edit_tags_clears_comment_and_website_on_mp3(mp3_album: Path) -> None:
    path = _first_mp3(mp3_album)
    _edit_tags(
        [
            str(mp3_album),
            "--file",
            path.name,
            "--set",
            "comment=Note",
            "--set",
            "website=http://example.com",
            "--no-log",
        ]
    )

    _edit_tags(
        [
            str(mp3_album),
            "--file",
            path.name,
            "--clear",
            "comment",
            "--clear",
            "website",
            "--no-log",
        ]
    )

    written = ID3(path)
    assert written.getall("WOAR") == []
    assert [frame for frame in written.getall("COMM") if frame.desc == ""] == []


def test_edit_tags_sets_comment_and_website_on_flac(flac_album: Path) -> None:
    path = sorted(flac_album.glob("*.flac"))[0]

    _edit_tags(
        [
            str(flac_album),
            "--file",
            path.name,
            "--set",
            "comment=Note",
            "--set",
            "website=http://example.com",
            "--no-log",
        ]
    )

    track = next(t for t in read_album(flac_album).tracks if t.path == path)
    assert track.tags["comment"] == "Note"
    assert track.tags["website"] == "http://example.com"
