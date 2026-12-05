"""Atomic file writes: a reader sees the old file or the new one, never a partial one."""

from __future__ import annotations

import os
import secrets
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path


def _default_mode() -> int:
    """The permissions a plain file write creates: 0666 less the umask."""
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def write_temp_file(path: Path, data: bytes, *, mode: int | None = None) -> Path:
    """Write data, fsynced, to a unique temporary file beside path, and return its name.

    The caller renames it into place. The mode is `mode` when given; otherwise the
    existing file's mode, so an in-place write keeps the permissions it had, or the
    plain-write default for a new file. A failed write removes the temporary file.
    """
    if mode is None:
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else _default_mode()
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        # mkstemp creates 0600, so set the mode explicitly.
        os.chmod(temp, mode)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return temp


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Replace path with data in one rename. A failed write leaves the old file whole.

    A symlink is followed, so the link keeps pointing at the new content, as an
    in-place write would.
    """
    target = path.resolve()
    temp = write_temp_file(target, data, mode=mode)
    try:
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    errors: str = "strict",
    mode: int | None = None,
) -> None:
    """atomic_write_bytes for text, encoded with the given codec and error handler."""
    atomic_write_bytes(path, text.encode(encoding, errors), mode=mode)


class RenameFailedError(OSError):
    """A rename failed. `stranded` lists each file the revert could not move back.

    Each entry is (original path, path the file has now, the revert's error text).
    An empty list means the revert restored every file.
    """

    def __init__(self, cause: OSError, stranded: list[tuple[Path, Path, str]]) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.stranded = stranded


def move_files(
    pairs: list[tuple[Path, Path]],
    *,
    replacements: Mapping[Path, Path] | None = None,
    exclusive: bool = False,
) -> None:
    """Rename each source to its target, so that sources may trade names.

    Phase 1 moves every source to a unique temporary name in its own directory;
    phase 2 moves each temporary name to its target. If a step fails, the renames
    already made are reverted and RenameFailedError is raised, naming any file the
    revert could not restore.

    When a source has a prepared replacement file, install the replacement at
    the target and keep the staged original until all moves succeed.
    """
    replacements = replacements or {}
    rename = _rename_to_empty_path if exclusive else Path.rename
    staged: list[tuple[Path, Path, Path]] = []  # (source, temporary, target)
    finished: list[tuple[Path, Path, Path]] = []
    try:
        for source, target in pairs:
            temporary = source.with_name(f".music-tagger-{secrets.token_hex(8)}.tmp")
            rename(source, temporary)
            staged.append((source, temporary, target))
        for item in staged:
            source, temporary, target = item
            rename(replacements.get(source, temporary), target)
            finished.append(item)
    except OSError as cause:
        stranded: list[tuple[Path, Path, str]] = []
        at_target: set[Path] = set()
        # The source whose stranded file sits at each occupied path, by path key.
        held: dict[tuple[Path, str], Path] = {}
        for source, temporary, target in reversed(finished):
            try:
                if source in replacements:
                    target.unlink()
                else:
                    rename(target, temporary)
            except OSError as error:
                stranded.append((source, target, str(error)))
                if source not in replacements:
                    at_target.add(source)
                held[(target.parent, target.name.casefold())] = source
        for source, temporary, _ in reversed(staged):
            if source in at_target:
                continue
            holder = held.get((source.parent, source.name.casefold()))
            if holder is not None:
                # Renaming onto this path would replace the stranded file that sits there.
                stranded.append((source, temporary, f"{source.name} is held by {holder.name}"))
                continue
            try:
                rename(temporary, source)
            except OSError as error:
                stranded.append((source, temporary, str(error)))
        raise RenameFailedError(cause, stranded) from cause
    for source, temporary, _ in staged:
        if source in replacements:
            temporary.unlink()


def _rename_to_empty_path(source: Path, target: Path) -> None:
    # Reserve the name so a competing move cannot overwrite a file added after
    # planning, including during rollback.
    with target.open("xb"):
        pass
    try:
        source.rename(target)
    except OSError:
        target.unlink(missing_ok=True)
        raise
