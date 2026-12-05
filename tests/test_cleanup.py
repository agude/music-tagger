from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from mutagen.flac import FLAC, Picture, VCFLACDict
from PIL import Image

from music_tagger.cleanup import apply_cleanup, plan_cleanup
from music_tagger.cli import main
from music_tagger.fileio import RenameFailedError

from .conftest import FIXTURES

_AUDIO = FIXTURES / "album_flac" / "01 - Track 1.flac"
_RELEASE_ID = "fca77453-75cb-4efb-a8d7-034da130a051"


def _track(path: Path, **overrides: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_AUDIO, path)
    audio = FLAC(path)
    audio.clear_pictures()
    assert isinstance(audio.tags, VCFLACDict)
    audio.tags.clear()
    tags = {
        "albumartist": "Various Artists",
        "artist": "Track Artist",
        "album": "An: Album",
        "title": "A Song",
        "date": "1987",
        "releasedate": "1999-01-01",
        "tracknumber": "1",
        "musicbrainz_albumid": _RELEASE_ID,
    }
    audio.update(tags | overrides)
    audio.save()
    return path


def test_saved_plan_moves_split_discs_and_sidecars(tmp_path, capsys):
    root = tmp_path / "library"
    first = _track(root / "Old" / "CD1" / "a.flac", discnumber="1/2", originaldate="1971-01")
    second = _track(
        root / "Old" / "CD2" / "b.flac", discnumber="2/2", title="Second", originaldate="1971"
    )
    first.with_suffix(".lrc").write_text("Lyrics")
    cue = first.with_suffix(".cue")
    cue.write_bytes(b'FILE "a.flac" WAVE\r\n')
    cover = second.with_name("cover.png")
    Image.new("RGB", (8, 8)).save(cover)
    plan = tmp_path / "plan.json"
    contents = [path.read_bytes() for path in (first, second)]

    main(["cleanup", str(root), "-o", str(plan)])
    assert "5 files eligible to move" in capsys.readouterr().out
    assert all(path.exists() for path in (first, second, cover, cue))
    main(["cleanup", str(root), "--apply", str(plan)])
    assert "Moved 5 files" in capsys.readouterr().out

    destination = root / "Various Artists" / "An- Album (1971)"
    names = ["1-01. A Song.flac", "2-01. Second.flac"]
    assert [(destination / name).read_bytes() for name in names] == contents
    assert (destination / "1-01. A Song.lrc").read_text() == "Lyrics"
    assert (destination / "a.cue").read_bytes() == b'FILE "1-01. A Song.flac" WAVE\r\n'
    assert (destination / "cover.png").is_file()
    assert not first.parent.exists() and not second.parent.exists()
    assert not plan_cleanup(root).albums


@pytest.mark.parametrize(("date", "year"), [("1987", "1987"), ("", "1999")])
def test_preview_falls_back_to_date_then_release_date(tmp_path, date, year):
    _track(tmp_path / "Old" / "a.flac", date=date)
    plan = plan_cleanup(tmp_path)
    assert plan.albums[0].destination.name == f"An- Album ({year})"


def test_preview_reports_missing_art_and_holds_bad_groups(tmp_path):
    root = tmp_path / "library"
    solo = _track(root / "Solo" / "a.flac", date="", releasedate="", album="Solo Album")
    missing = _track(root / "No album artist" / "b.flac", albumartist="")
    split = _track(root / "Split A" / "a.flac", album="Split album", musicbrainz_albumid="split")
    _track(root / "Split B" / "b.flac", album="Other album", musicbrainz_albumid="split")
    duplicate = _track(root / "Duplicate" / "a.flac", album="Dupes", musicbrainz_albumid="dupes")
    _track(root / "Duplicate" / "b.flac", album="Dupes", musicbrainz_albumid="dupes")

    plan = plan_cleanup(root)
    notes = [note for group in plan.albums for note in group.notes]
    blockers = [reason for group in plan.albums for reason in group.blockers]
    assert any(str(missing) in reason and "albumartist" in reason for reason in plan.review)
    assert "missing usable front artwork" in notes
    assert any("conflicting album paths" in reason for reason in blockers)
    assert "duplicate disc 1, track 1" in blockers
    assert apply_cleanup(plan) == 1
    assert (root / "Various Artists" / "Solo Album" / "01. A Song.flac").is_file()
    assert not solo.exists()
    assert all(path.exists() for path in (missing, split, duplicate))


def test_changed_source_invalidates_saved_plan(tmp_path, capsys):
    root = tmp_path / "library"
    track = _track(root / "Old" / "a.flac")
    preview = tmp_path / "plan.json"
    main(["cleanup", str(root), "-o", str(preview)])
    audio = FLAC(track)
    audio["title"] = "Edited"
    audio.save()

    with pytest.raises(SystemExit) as error:
        main(["cleanup", str(root), "--apply", str(preview)])
    assert error.value.code == 2
    assert "no longer matches" in capsys.readouterr().err
    assert track.is_file()


def test_embedded_art_and_corrupt_folder_cover(tmp_path):
    track = _track(tmp_path / "Old" / "a.flac")
    image = tmp_path / "valid.png"
    Image.new("RGB", (1, 1)).save(image)
    cover = track.with_name("cover.png")
    cover.write_bytes(b"broken cover")
    audio = FLAC(track)
    picture = Picture()
    picture.type = 3
    picture.mime = "image/png"
    picture.data = image.read_bytes()
    audio.add_picture(picture)
    audio.save()

    assert plan_cleanup(tmp_path).albums[0].notes == [f"unreadable folder cover: {cover}"]


def test_competing_folder_covers_hold_a_join(tmp_path):
    first = _track(tmp_path / "Old A" / "a.flac")
    second = _track(tmp_path / "Old B" / "b.flac", tracknumber="2")
    Image.new("RGB", (1, 1)).save(first.with_name("cover.png"))
    Image.new("RGB", (1, 1)).save(second.with_name("cover.jpg"))

    plan = plan_cleanup(tmp_path)
    assert "competing folder covers" in plan.albums[0].blockers[0]
    assert apply_cleanup(plan) == 0


def test_move_failure_restores_audio_and_original_cue(tmp_path, monkeypatch):
    track = _track(tmp_path / "Old" / "a.flac")
    cue = track.with_suffix(".cue")
    original = b'FILE "a.flac" WAVE\n'
    cue.write_bytes(original)
    Image.new("RGB", (8, 8)).save(track.with_name("cover.png"))
    plan = plan_cleanup(tmp_path)
    rename = Path.rename

    def fail_cover(source, target):
        if Path(target).name == "cover.png" and Path(target).parent != track.parent:
            raise OSError("move failed")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", fail_cover)
    with pytest.raises(RenameFailedError, match="move failed"):
        apply_cleanup(plan)
    assert track.is_file()
    assert cue.read_bytes() == original
    assert sorted(p.name for p in track.parent.iterdir()) == ["a.cue", "a.flac", "cover.png"]
    assert not list(plan.albums[0].destination.iterdir())


def test_new_destination_file_survives_failed_move(tmp_path):
    track = _track(tmp_path / "Old" / "a.flac")
    plan = plan_cleanup(tmp_path)
    destination = plan.albums[0].mappings[0].dest
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"new file")

    with pytest.raises(RenameFailedError):
        apply_cleanup(plan)
    assert track.is_file()
    assert destination.read_bytes() == b"new file"


def test_selected_apply_logs_only_the_completed_album(tmp_path):
    root = tmp_path / "library"
    first = _track(root / "Old A" / "a.flac")
    second = _track(root / "Old B" / "b.flac", album="Other", musicbrainz_albumid="second")
    plan_path = tmp_path / "plan.json"
    selection_path = tmp_path / "selection.json"
    log_path = tmp_path / "changes.jsonl"
    main(["cleanup", str(root), "-o", str(plan_path)])
    group = next(album for album in plan_cleanup(root).albums if first.parent in album.sources)
    selection_path.write_text(json.dumps([str(group.destination)]))
    reviewed = json.loads(plan_path.read_text())
    selected = next(
        album for album in reviewed["albums"] if album["destination"] == str(group.destination)
    )
    selected["fingerprints"][str(first)][1] += 1
    plan_path.write_text(json.dumps(reviewed))

    main(
        [
            "cleanup",
            str(root),
            "--apply",
            str(plan_path),
            "--select",
            str(selection_path),
            "--log",
            str(log_path),
        ]
    )

    entry = json.loads(log_path.read_text())
    assert entry["moves"] == [group.mappings[0].to_dict()]
    assert group.mappings[0].dest.is_file()
    assert second.is_file()
