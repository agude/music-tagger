from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from music_tagger.cli import main
from music_tagger.config import ConfigError, config_path, navidrome_credentials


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
