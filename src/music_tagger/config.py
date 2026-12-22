"""User configuration from environment variables and an XDG config file."""

from __future__ import annotations

import os
import subprocess
import tomllib
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    """A setting is missing or invalid."""


def config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    # The XDG specification says to ignore a relative path.
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "music-tagger" / "config.toml"


def library_root() -> Path:
    """Return the root directory of the music library."""
    setting = _setting(_load_config(), "library", "MUSIC_TAGGER_LIBRARY", "library")
    try:
        root = Path(setting).expanduser()
    except RuntimeError as error:
        raise ConfigError(f"Cannot expand library path {setting}: {error}") from error
    if not root.is_absolute():
        raise ConfigError(f"library must be an absolute path, not {root}.")
    return root


def navidrome_credentials() -> tuple[str, str, str]:
    """Return the Navidrome URL, user, and password.

    May run the configured `password_command`, which can prompt the user.
    """
    settings = _load_config().get("navidrome", {})
    if not isinstance(settings, dict):
        raise ConfigError(f"navidrome must be a table in {config_path()}.")
    url = _setting(settings, "url", "NAVIDROME_URL", "navidrome.url")
    user = _setting(settings, "user", "NAVIDROME_USER", "navidrome.user")
    return url.rstrip("/"), user, _navidrome_password(settings)


def _load_config() -> dict[str, Any]:
    path = config_path()
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"Cannot read {path}: {error}") from error


def _setting(table: dict[str, Any], key: str, variable: str, name: str) -> str:
    """Return a setting from the environment, or else from a config table."""
    if value := os.environ.get(variable):
        return value
    value = table.get(key, "")
    if not isinstance(value, str):
        raise ConfigError(f"{name} must be a string in {config_path()}.")
    if not value:
        raise ConfigError(f"{name} is not set. Set it in {config_path()}, or set {variable}.")
    return value


def _navidrome_password(settings: dict[str, Any]) -> str:
    variable = "NAVIDROME_PASSWORD"
    if password := os.environ.get(variable):
        return password
    has_password = "password" in settings
    has_command = "password_command" in settings
    if has_password and has_command:
        raise ConfigError(
            f"Set navidrome.password or navidrome.password_command in {config_path()}, not both."
        )
    if has_command:
        return _run_password_command(settings["password_command"])
    if has_password:
        return _setting(settings, "password", variable, "navidrome.password")
    raise ConfigError(
        "The Navidrome password is not set. Set navidrome.password_command or "
        f"navidrome.password in {config_path()}, or set {variable}."
    )


def _run_password_command(command: object) -> str:
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(argument, str) for argument in command)
    ):
        raise ConfigError(
            f"navidrome.password_command must be a list of strings in {config_path()}."
        )
    # Errors name only the program, because an argument could hold a secret.
    program = command[0]
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, encoding="utf-8", check=False)
    except OSError as error:
        raise ConfigError(
            f"Cannot run navidrome.password_command ({program}): {error.strerror}"
        ) from error
    except ValueError:
        # A decoding error carries the output, so do not chain it.
        raise ConfigError(
            f"navidrome.password_command ({program}) has an invalid argument "
            "or printed text that is not UTF-8."
        ) from None
    if result.returncode != 0:
        raise ConfigError(
            f"navidrome.password_command ({program}) failed with exit code {result.returncode}."
        )
    password = result.stdout.rstrip("\r\n")
    if not password:
        raise ConfigError(f"navidrome.password_command ({program}) printed no password.")
    if "\n" in password:
        raise ConfigError(
            f"navidrome.password_command ({program}) printed more than one line. "
            "It must print only the password."
        )
    return password
