from __future__ import annotations

import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def flac_album(tmp_path: Path) -> Path:
    """Copy the FLAC fixture album to a temp dir so tests can mutate it."""
    dest = tmp_path / "album_flac"
    shutil.copytree(FIXTURES / "album_flac", dest)
    return dest


@pytest.fixture()
def mp3_album(tmp_path: Path) -> Path:
    """Copy the MP3 fixture album to a temp dir so tests can mutate it."""
    dest = tmp_path / "album_mp3"
    shutil.copytree(FIXTURES / "album_mp3", dest)
    return dest


@pytest.fixture()
def m4a_album(tmp_path: Path) -> Path:
    """Copy the M4A fixture album to a temp dir so tests can mutate it."""
    dest = tmp_path / "album_m4a"
    shutil.copytree(FIXTURES / "album_m4a", dest)
    return dest


@pytest.fixture(autouse=True)
def default_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the default change log at a temp file so no test writes the real one."""
    path = tmp_path / "default-changes.log"
    monkeypatch.setenv("MUSIC_TAGGER_LOG", str(path))
    return path


@pytest.fixture(autouse=True)
def default_checklist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the default checklist at a temp file so no test edits the real one."""
    path = tmp_path / "default-checklist.md"
    monkeypatch.setenv("MUSIC_TAGGER_CHECKLIST", str(path))
    return path


@pytest.fixture(autouse=True)
def default_lyric_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the default lyric pending and decisions files at temp files."""
    monkeypatch.setenv("MUSIC_TAGGER_LYRICS_PENDING", str(tmp_path / "lyrics-pending.json"))
    monkeypatch.setenv("MUSIC_TAGGER_LYRICS_DECISIONS", str(tmp_path / "lyrics-decisions.json"))


@pytest.fixture(autouse=True)
def config_file(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the path of an absent config file, and hide the user's own settings."""
    for variable in (
        "MUSIC_TAGGER_LIBRARY",
        "NAVIDROME_URL",
        "NAVIDROME_USER",
        "NAVIDROME_PASSWORD",
    ):
        monkeypatch.delenv(variable, raising=False)
    config_home = tmp_path_factory.mktemp("xdg-config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    path = config_home / "music-tagger" / "config.toml"
    path.parent.mkdir()
    return path
