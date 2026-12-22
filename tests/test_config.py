from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from music_tagger.cli import main, ratings, services
from music_tagger.config import ConfigError, config_path, library_root, navidrome_credentials
from music_tagger.navidrome import SongRating
from music_tagger.stats import SongStats


def write_navidrome_config(path: Path, *password_lines: str) -> None:
    lines = ["[navidrome]", 'url = "http://music.example:4533/"', 'user = "listener"']
    path.write_text("\n".join([*lines, *password_lines]))


def password_command(script: str) -> str:
    """Return a password_command setting that runs a Python script."""
    return f"password_command = {json.dumps([sys.executable, '-c', script])}"


class TestConfigPath:
    def test_uses_xdg_config_home(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", "/settings")
        assert config_path() == Path("/settings/music-tagger/config.toml")

    @pytest.mark.parametrize("value", [None, "", "relative/path"])
    def test_falls_back_to_dot_config(
        self, value: str | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HOME", "/home/listener")
        if value is None:
            monkeypatch.delenv("XDG_CONFIG_HOME")
        else:
            monkeypatch.setenv("XDG_CONFIG_HOME", value)
        assert config_path() == Path("/home/listener/.config/music-tagger/config.toml")


class TestLibraryRoot:
    def test_reads_config_file_and_expands_home(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HOME", "/home/listener")
        config_file.write_text('library = "~/Music"')
        assert library_root() == Path("/home/listener/Music")

    def test_environment_overrides_config_file(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_file.write_text('library = "/from-file"')
        monkeypatch.setenv("MUSIC_TAGGER_LIBRARY", "/from-environment")
        assert library_root() == Path("/from-environment")

    def test_relative_path_is_refused(self, config_file: Path) -> None:
        config_file.write_text('library = "Music"')
        with pytest.raises(ConfigError, match="absolute"):
            library_root()

    def test_unknown_home_directory_is_refused(self, config_file: Path) -> None:
        config_file.write_text('library = "~no-such-user/Music"')
        with pytest.raises(ConfigError, match="no-such-user"):
            library_root()


class TestNavidromeCredentials:
    def test_reads_config_file(self, config_file: Path) -> None:
        write_navidrome_config(config_file, 'password = "from-file"')
        assert navidrome_credentials() == ("http://music.example:4533", "listener", "from-file")

    def test_runs_password_command_and_strips_only_the_newline(self, config_file: Path) -> None:
        write_navidrome_config(config_file, password_command("print(' from command ')"))
        assert navidrome_credentials()[2] == " from command "

    def test_environment_overrides_each_setting(
        self, config_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_navidrome_config(config_file, 'password = "from-file"')
        monkeypatch.setenv("NAVIDROME_URL", "http://environment.example")
        monkeypatch.setenv("NAVIDROME_USER", "from-environment")
        assert navidrome_credentials() == (
            "http://environment.example",
            "from-environment",
            "from-file",
        )

    def test_environment_password_skips_the_command(
        self, config_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        marker = tmp_path / "command-ran"
        script = f"open({str(marker)!r}, 'w'); print('from-command')"
        write_navidrome_config(config_file, password_command(script))
        monkeypatch.setenv("NAVIDROME_PASSWORD", "from-environment")
        assert navidrome_credentials()[2] == "from-environment"
        assert not marker.exists()

    def test_missing_setting_names_variable_and_file(self, config_file: Path) -> None:
        with pytest.raises(ConfigError) as raised:
            navidrome_credentials()
        assert "NAVIDROME_URL" in str(raised.value)
        assert str(config_file) in str(raised.value)

    def test_missing_password_names_every_way_to_set_it(self, config_file: Path) -> None:
        write_navidrome_config(config_file)
        with pytest.raises(ConfigError) as raised:
            navidrome_credentials()
        for name in ("navidrome.password_command", "navidrome.password ", "NAVIDROME_PASSWORD"):
            assert name in str(raised.value)

    def test_password_and_command_together_are_refused(self, config_file: Path) -> None:
        write_navidrome_config(config_file, 'password = "a"', password_command("print('b')"))
        with pytest.raises(ConfigError, match="not both"):
            navidrome_credentials()

    @pytest.mark.parametrize(
        ("script", "message"),
        [
            ("print('partial'); raise SystemExit(7)", "exit code 7"),
            ("", "printed no password"),
            ("print('secret'); print('user: listener')", "more than one line"),
            ("import sys; sys.stdout.buffer.write(b'\\xff')", "not UTF-8"),
        ],
    )
    def test_failed_command_is_an_error(self, script: str, message: str, config_file: Path) -> None:
        write_navidrome_config(config_file, password_command(script))
        with pytest.raises(ConfigError, match=message):
            navidrome_credentials()

    @pytest.mark.parametrize(
        "command",
        [
            ["/no/such/program", "TOPSECRET"],
            ["echo", "TOPSECRET\0"],
            [sys.executable, "-c", "print('TOPSECRET'); raise SystemExit(7)"],
            [sys.executable, "-c", "print('TOPSECRET'); print('user: listener')"],
            [sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'TOPSECRET\xff')"],
        ],
    )
    def test_command_errors_hide_arguments_and_output(
        self, command: list[str], config_file: Path
    ) -> None:
        write_navidrome_config(config_file, f"password_command = {json.dumps(command)}")
        with pytest.raises(ConfigError) as raised:
            navidrome_credentials()
        assert command[0] in str(raised.value)
        assert "TOPSECRET" not in str(raised.value)

    @pytest.mark.parametrize(
        ("setting", "message"),
        [
            ('password_command = ["/no/such/program"]', "Cannot run"),
            ('password_command = "op read secret"', "list of strings"),
            ("password_command = []", "list of strings"),
            (r'password_command = ["echo", "a\u0000b"]', "invalid argument"),
            ("password = 1234", "must be a string"),
        ],
    )
    def test_invalid_password_setting_is_an_error(
        self, setting: str, message: str, config_file: Path
    ) -> None:
        write_navidrome_config(config_file, setting)
        with pytest.raises(ConfigError, match=message):
            navidrome_credentials()

    @pytest.mark.parametrize("content", [b"not toml", b"\xff", b"navidrome = 1"])
    def test_invalid_file_is_an_error(self, content: bytes, config_file: Path) -> None:
        config_file.write_bytes(content)
        with pytest.raises(ConfigError, match=re.escape(str(config_file))):
            navidrome_credentials()


def test_cli_reports_config_error_without_a_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as raised:
        main(["nd", "rescan"])
    assert raised.value.code == 1
    assert capsys.readouterr().err.startswith("Error: navidrome.url is not set.")


class TestPlaceUsesConfiguredLibrary:
    def test_destination_is_under_the_configured_library(
        self,
        flac_album: Path,
        config_file: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        library = tmp_path / "configured"
        library.mkdir()
        config_file.write_text(f'library = "{library}"')
        main(["place", str(flac_album), "--dry-run"])
        assert f"Destination: {library}/" in capsys.readouterr().out

    def test_root_option_needs_no_configuration(
        self, flac_album: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        library = tmp_path / "option"
        library.mkdir()
        main(["place", str(flac_album), "--root", str(library), "--dry-run"])
        assert f"Destination: {library}/" in capsys.readouterr().out

    @pytest.mark.parametrize("options", [[], ["--dry-run"]])
    def test_library_that_does_not_exist_is_refused(
        self,
        options: list[str],
        flac_album: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        library = tmp_path / "unmounted"
        with pytest.raises(SystemExit) as raised:
            main(["place", str(flac_album), "--root", str(library), "--no-log", *options])
        assert raised.value.code == 1
        assert "does not exist" in capsys.readouterr().err
        assert not library.exists()
        assert list(flac_album.glob("*.flac"))

    def test_missing_library_stops_before_copying(
        self, flac_album: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit) as raised:
            main(["place", str(flac_album)])
        assert raised.value.code == 1
        assert "MUSIC_TAGGER_LIBRARY" in capsys.readouterr().err


class FakeNavidromeClient:
    user = "listener"

    def __init__(self) -> None:
        self.ratings_set: list[tuple[str, int]] = []

    def get_all_stats(self) -> list[SongStats]:
        return [SongStats(id="s1", path="a.flac", rating=5, play_count=3, starred=False)]

    def get_all_ratings(self) -> list[SongRating]:
        return [SongRating("s1", "a.flac", "Title", "Artist", "Album", rating=5)]

    def set_rating(self, song_id: str, rating: int) -> None:
        self.ratings_set.append((song_id, rating))

    def close(self) -> None:
        pass


class TestCommandsUseConfiguredLibrary:
    @pytest.fixture()
    def library(self, flac_album: Path, config_file: Path) -> Path:
        """Configure a library that holds one album, at Artist/Album."""
        library = flac_album.parent / "library"
        (library / "Artist").mkdir(parents=True)
        flac_album.rename(library / "Artist" / "Album")
        config_file.write_text(f'library = "{library}"')
        return library

    @pytest.fixture()
    def client(self, monkeypatch: pytest.MonkeyPatch) -> FakeNavidromeClient:
        client = FakeNavidromeClient()
        for module in (ratings, services):
            monkeypatch.setattr(module, "NavidromeClient", lambda: client)
        return client

    @pytest.mark.parametrize("command", ["stats", "ratings"])
    def test_export_is_written_to_the_library(
        self, command: str, library: Path, client: FakeNavidromeClient
    ) -> None:
        main(["nd", command])
        assert '"a.flac"' in (library / f"{command}.json").read_text()

    def test_set_rating_reads_ratings_from_the_library(
        self, library: Path, client: FakeNavidromeClient
    ) -> None:
        main(["nd", "ratings"])
        main(["nd", "set-rating"])
        assert client.ratings_set == [("s1", 5)]

    @pytest.mark.parametrize(
        ("command", "options"),
        [("ratings", []), ("stats", ["--library", "all"])],
    )
    def test_write_reads_the_export_and_finds_songs_in_the_library(
        self,
        command: str,
        options: list[str],
        library: Path,
        client: FakeNavidromeClient,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        song = next(library.rglob("*.flac"))
        relative = str(song.relative_to(library))
        main(["nd", command])
        export = library / f"{command}.json"
        export.write_text(export.read_text().replace("a.flac", relative))
        capsys.readouterr()

        main([f"write-{command}", *options, "--dry-run"])

        assert relative in capsys.readouterr().out

    def test_genre_scans_the_library(
        self, library: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        album = library / "Artist" / "Album"
        main(["genre", str(album), "Test Genre", "--force", "--no-log"])
        capsys.readouterr()

        main(["genre", "--list"])
        assert "Test Genre" in capsys.readouterr().out
        main(["genre", "--artist", "Artist"])
        assert "Album: Test Genre" in capsys.readouterr().out

    def test_path_for_plans_into_the_library(
        self, library: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        evidence = tmp_path / "evidence.json"
        main(["read", str(library / "Artist" / "Album"), "-o", str(evidence)])
        capsys.readouterr()
        main(["path-for", "--evidence", str(evidence)])
        assert str(library) in capsys.readouterr().out
