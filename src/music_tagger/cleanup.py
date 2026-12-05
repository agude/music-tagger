"""Plan and apply library moves based on the tags in each track."""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from .coverart import is_folder_cover, is_readable_cover
from .cue import cue_with_renamed_files
from .fileio import move_files, write_temp_file
from .lyrics import lyric_sidecars
from .placement import (
    FileMapping,
    album_path,
    album_sidecars,
    find_destination_conflicts,
    is_multi_disc,
    track_filename,
)
from .tags import AUDIO_EXTENSIONS, AlbumTags, TrackTags, disc_number, parse_position, read_album

_REQUIRED_TAGS = ("albumartist", "album", "title")
_YEAR_TAGS = ("originaldate", "date", "releasedate")
_NAMING_TAGS = (*_REQUIRED_TAGS, *_YEAR_TAGS, "discnumber", "totaldiscs", "tracknumber")
_YEAR = re.compile(r"[0-9]{4}(?=\D|$)")


@dataclass
class AlbumMoves:
    destination: Path
    sources: list[Path]
    mappings: list[FileMapping] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cue_updates: dict[Path, bytes] = field(default_factory=dict)
    fingerprints: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "destination": str(self.destination),
            "sources": [str(path) for path in self.sources],
            "moves": [mapping.to_dict() for mapping in self.mappings],
            "review": self.blockers,
            "notes": self.notes,
            "rewrite_cues": [str(path) for path in self.cue_updates],
            "fingerprints": {path: list(value) for path, value in self.fingerprints.items()},
        }


@dataclass
class CleanupPlan:
    root: Path
    albums: list[AlbumMoves]
    review: list[str]
    track_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "root": str(self.root),
            "track_count": self.track_count,
            "review": self.review,
            "albums": [album.to_dict() for album in self.albums],
        }


def _year(track: TrackTags) -> str:
    for field_name in _YEAR_TAGS:
        value = track.tags.get(field_name, "").strip()
        if match := _YEAR.match(value):
            return match[0]
    return ""


def _album_identity(track: TrackTags) -> tuple[str, str, str]:
    return track.tags["albumartist"], track.tags["album"], _year(track)


def _invalid_tags(track: TrackTags) -> list[str]:
    problems = [name for name in _REQUIRED_TAGS if not track.tags.get(name, "").strip()]
    number = parse_position(track.tags.get("tracknumber"))
    if number is None or number < 0:
        problems.append("tracknumber")
    disc = track.tags.get("discnumber")
    if disc and ((position := parse_position(disc)) is None or position < 1):
        problems.append("discnumber")
    problems.extend(
        f"conflicting {name} aliases" for name in _NAMING_TAGS if name in track.stale_aliases
    )
    return problems


def _raise_walk_error(error: OSError) -> None:
    raise error


def plan_cleanup(root: Path) -> CleanupPlan:
    sources: dict[Path, AlbumTags] = {}
    paths_by_case: dict[str, list[Path]] = defaultdict(list)
    for directory, subdirectories, files in root.walk(on_error=_raise_walk_error):
        paths_by_case[str(directory).casefold()].append(directory)
        if any(Path(name).suffix.lower() in AUDIO_EXTENSIONS for name in (*files, *subdirectories)):
            sources[directory] = read_album(directory, inspect_artwork=True)

    tracks_by_target: dict[Path, list[TrackTags]] = defaultdict(list)
    targets_by_source: dict[Path, set[Path]] = defaultdict(set)
    targets_by_release: dict[str, set[Path]] = defaultdict(set)
    source_issues: set[Path] = set()
    review: list[str] = []
    for directory, album in sorted(sources.items()):
        for path in album.unreadable:
            review.append(f"{path}: unreadable audio")
            source_issues.add(directory)
        for track in album.tracks:
            problems = _invalid_tags(track)
            if track.path.is_symlink() or problems:
                reason = "symbolic link" if track.path.is_symlink() else ", ".join(problems)
                review.append(f"{track.path}: {reason}")
                source_issues.add(directory)
                continue
            destination = album_path(root, *_album_identity(track))
            tracks_by_target[destination].append(track)
            targets_by_source[directory].add(destination)
            for release_id in _release_ids(track):
                targets_by_release[release_id].add(destination)

    for destination in tracks_by_target:
        paths_by_case[str(destination).casefold()].append(destination)
        paths_by_case[str(destination.parent).casefold()].append(destination.parent)

    albums: list[AlbumMoves] = []
    for destination, tracks in sorted(tracks_by_target.items()):
        directories = sorted({track.path.parent for track in tracks})
        group = AlbumMoves(destination, directories)
        for release_id in sorted({value for track in tracks for value in _release_ids(track)}):
            if len(targets_by_release[release_id]) > 1:
                release_paths = ", ".join(map(str, sorted(targets_by_release[release_id])))
                group.blockers.append(
                    f"release {release_id} has conflicting album paths: {release_paths}"
                )
        for directory in sorted(set(directories) | {destination}):
            targets = targets_by_source.get(directory, set())
            if directory in source_issues or (targets and targets != {destination}):
                group.blockers.append(
                    f"{directory}: audio has incomplete or conflicting album tags"
                )
        for directory in (destination.parent, destination):
            variants = sorted(set(paths_by_case[str(directory).casefold()]) - {directory})
            if variants:
                spellings = ", ".join(map(str, variants))
                group.blockers.append(f"{directory}: directory spelling conflicts with {spellings}")
            if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                group.blockers.append(
                    f"{directory}: target is a symbolic link or is not a directory"
                )

        _plan_album(group, tracks, root)
        if not group.blockers and group.mappings:
            paths = {track.path for track in tracks}
            paths.update(move.source for move in group.mappings)
            paths.update(group.cue_updates)
            group.fingerprints = {str(path): _fingerprint(path) for path in sorted(paths)}
        if group.mappings or group.blockers or group.notes:
            albums.append(group)

    return CleanupPlan(root, albums, review, sum(len(album.tracks) for album in sources.values()))


def _fingerprint(path: Path) -> tuple[int, int, int, int]:
    metadata = path.lstat()
    return metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns


def _release_ids(track: TrackTags) -> set[str]:
    values = (*track.release_id_values, track.tags.get("musicbrainz_albumid", ""))
    return {value.strip().casefold() for value in values if value.strip()}


def _plan_album(group: AlbumMoves, tracks: list[TrackTags], root: Path) -> None:
    release_ids = {value for track in tracks for value in _release_ids(track)}
    missing_id = any(not _release_ids(track) for track in tracks)
    if len(release_ids) > 1 or (release_ids and missing_id):
        group.blockers.append("conflicting or partly missing MusicBrainz release IDs")
    if len(group.sources) > 1 and not release_ids:
        group.blockers.append("joining folders requires a shared MusicBrainz release ID")
    if len({_album_identity(track) for track in tracks}) > 1:
        group.blockers.append("different album tags produce the same directory name")

    multi_disc = is_multi_disc(AlbumTags(group.destination, tracks))
    positions = Counter(
        (disc_number(track), parse_position(track.tags["tracknumber"])) for track in tracks
    )
    for (disc, number), count in sorted(positions.items()):
        if count > 1:
            group.blockers.append(f"duplicate disc {disc}, track {number}")
    if multi_disc and any(not track.tags.get("discnumber") for track in tracks):
        group.blockers.append("missing disc numbers in multi-disc album")

    mappings = _album_mappings(group, tracks, multi_disc, root)
    group.mappings = [mapping for mapping in mappings if mapping.source != mapping.dest]
    _check_covers(group, tracks, mappings)
    if group.mappings:
        _check_destinations(group, mappings)


def _album_mappings(
    group: AlbumMoves, tracks: list[TrackTags], multi_disc: bool, root: Path
) -> list[FileMapping]:
    mappings: list[FileMapping] = []
    renames_by_source: dict[Path, dict[str, str]] = defaultdict(dict)
    for track in tracks:
        target = group.destination / track_filename(track, multi_disc)
        mappings.append(FileMapping(track.path, target))
        renames_by_source[track.path.parent][track.path.name] = target.name
        for sidecar in lyric_sidecars(track.path):
            mappings.append(FileMapping(sidecar, target.with_suffix(sidecar.suffix)))

    claimed = {mapping.source for mapping in mappings}
    for directory in group.sources:
        renames = renames_by_source[directory]
        for sidecar in album_sidecars(directory):
            if sidecar in claimed:
                continue
            if (
                directory == root
                and sidecar.suffix.lower() not in {".cue"}
                and not is_folder_cover(sidecar)
            ):
                continue
            if sidecar.is_symlink():
                group.blockers.append(f"{sidecar}: symbolic link")
                continue
            if directory != group.destination:
                mappings.append(FileMapping(sidecar, group.destination / sidecar.name))
            if sidecar.suffix.lower() == ".cue":
                try:
                    if updated := cue_with_renamed_files(sidecar, renames):
                        group.cue_updates[sidecar] = updated
                except OSError as error:
                    group.blockers.append(f"{sidecar}: unable to read CUE sheet ({error})")
    return mappings


def _check_covers(group: AlbumMoves, tracks: list[TrackTags], mappings: list[FileMapping]) -> None:
    covers = {mapping.source for mapping in mappings if is_folder_cover(mapping.dest)}
    if group.destination.is_dir() and not group.destination.is_symlink():
        covers.update(path for path in group.destination.iterdir() if is_folder_cover(path))
    if len(covers) > 1:
        message = "competing folder covers: " + ", ".join(map(str, sorted(covers)))
        if any(path.parent != group.destination for path in covers):
            group.blockers.append(message)
        else:
            group.notes.append(message)
    readable = False
    for cover in sorted(covers):
        try:
            valid = (
                not cover.is_symlink() and cover.is_file() and is_readable_cover(cover.read_bytes())
            )
        except OSError:
            valid = False
        if not valid:
            group.notes.append(f"unreadable folder cover: {cover}")
        readable |= valid
    for track in tracks:
        if track.embedded_front_art is False:
            group.notes.append(f"unreadable embedded front art: {track.path}")
    if not readable and not any(track.embedded_front_art for track in tracks):
        group.notes.append("missing usable front artwork")


def _check_destinations(group: AlbumMoves, mappings: list[FileMapping]) -> None:
    group.blockers.extend(
        f"destination collision at {target}: {', '.join(map(str, sources))}"
        for target, sources in find_destination_conflicts(mappings)
    )
    sources = {mapping.source for mapping in mappings if mapping.source != mapping.dest}
    occupied: dict[str, list[Path]] = defaultdict(list)
    if group.destination.is_dir() and not group.destination.is_symlink():
        for entry in group.destination.iterdir():
            occupied[entry.name.casefold()].append(entry)
    for move in group.mappings:
        if move.source.is_symlink():
            group.blockers.append(f"{move.source}: symbolic link")
        for entry in occupied[move.dest.name.casefold()]:
            if entry not in sources:
                group.blockers.append(f"{move.dest}: occupied by {entry}")


def apply_cleanup(plan: CleanupPlan, *, log: TextIO | None = None) -> int:
    """Apply eligible album groups, rolling back the current group on a move error."""
    count = 0
    for group in plan.albums:
        if group.blockers or not group.mappings:
            continue
        _apply_album(group, plan.root)
        if log is not None:
            entry = {
                "status": "moved",
                "album": str(group.destination),
                "moves": [move.to_dict() for move in group.mappings],
                "rewritten_cues": [str(path) for path in group.cue_updates],
            }
            log.write(json.dumps(entry) + "\n")
            log.flush()
            os.fsync(log.fileno())
        _remove_empty_sources(group, plan.root)
        count += len(group.mappings)
    return count


def _apply_album(group: AlbumMoves, root: Path) -> None:
    for name, fingerprint in group.fingerprints.items():
        if _fingerprint(Path(name)) != fingerprint:
            raise ValueError(f"{name} changed after planning")
    for directory in (group.destination.parent, group.destination):
        if directory.is_symlink():
            raise ValueError(f"{directory} became a symbolic link after planning")
    group.destination.mkdir(parents=True, exist_ok=True)
    pairs = [(mapping.source, mapping.dest) for mapping in group.mappings]
    replacements: dict[Path, Path] = {}
    try:
        moving = {source for source, _ in pairs}
        for path, data in group.cue_updates.items():
            replacements[path] = write_temp_file(path, data)
            if path not in moving:
                pairs.append((path, path))
        move_files(pairs, replacements=replacements, exclusive=True)
    finally:
        for path in replacements.values():
            path.unlink(missing_ok=True)


def _remove_empty_sources(group: AlbumMoves, root: Path) -> None:
    for directory in group.sources:
        if directory not in {root, group.destination} and not any(directory.iterdir()):
            directory.rmdir()
