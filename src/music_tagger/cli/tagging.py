"""Tag commands: read, diff, tag, apply, and locks."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from ..ape import ApeItem, clean_ape, read_ape
from ..coverart import UnsupportedImageError, embeddable_cover, find_cover
from ..musicbrainz import MBRelease, MusicBrainzClient
from ..tagger import (
    ISRC_POLICIES,
    AlbumResult,
    CandidateMatch,
    DuplicateTrackError,
    TrackDiff,
    _check_locks,
    apply_changes,
    build_diff,
    counted_track_count,
    duplicate_track_keys,
    duplicate_track_message,
    resolve_isrc_conflicts,
    score_candidates,
    search_candidates,
)
from ..tags import (
    LOCKABLE_FIELDS,
    MULTI_VALUE_FIELDS,
    AlbumTags,
    TagChange,
    TrackTags,
    audio_files,
    compute_diff,
    disc_number,
    parse_position,
    read_album,
    write_locks,
)
from .common import (
    _add_log_arguments,
    _BatchLog,
    _check_gate,
    _exit_if_unreadable,
    _format_change_lines,
    _format_table,
    _log_path,
    _output_json,
    _print_album_warnings,
    _print_diff,
    _print_gate,
    _print_tag_issues,
    _warn_unreadable,
    _write_lock_log,
)
from .library import _art, _genre, _mark_checklist_done, _rename, _replaygain


def _read(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger read",
        description="Read album tags and durations as JSON evidence.",
    )
    parser.add_argument("path", type=Path, help="Album directory.")
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        help="Output JSON file (prints digest to stdout). Without this, JSON goes to stdout.",
    )
    args = parser.parse_args(argv)

    target: Path = args.path.resolve()
    if not target.is_dir():
        print(f"Error: {target} is not a directory.", file=sys.stderr)
        sys.exit(1)

    album = read_album(target)
    if not album.tracks:
        print(f"Error: no audio files in {target}.", file=sys.stderr)
        sys.exit(1)

    data = album.to_dict()

    fmt = album.tracks[0].format.upper()
    lines = [f"{album.artist} — {album.album} ({_track_count_label(album)}, {fmt})"]
    for track in album.tracks:
        dur = f"{track.duration_secs:.1f}s"
        title = track.tags.get("title", track.path.name)
        num = track.tags.get("tracknumber", "?")
        lines.append(f"  {num:>2s}. {title}  ({dur})")
    _output_json(data, args.out, "\n".join(lines))


def _match(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger match",
        description="Score candidates by duration match against local evidence.",
    )
    parser.add_argument(
        "--evidence",
        type=Path,
        required=True,
        help="Evidence JSON from `read`.",
    )
    parser.add_argument(
        "--candidates",
        type=Path,
        required=True,
        help="Candidates JSON from `mb search`.",
    )
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        help="Output JSON file (prints digest to stdout).",
    )
    args = parser.parse_args(argv)

    album = AlbumTags.from_dict(json.loads(args.evidence.read_text()))
    candidates = [MBRelease.from_dict(c) for c in json.loads(args.candidates.read_text())]

    matches = score_candidates(album, candidates)
    data = [m.to_dict() for m in matches]

    lines = [f"{len(matches)} candidates scored:"]
    for m in matches:
        r = m.release
        s = m.stats
        count_ok = "=" if s.track_count_match else "!"
        lines.append(
            f"  [{r.id}]  {r.title}  {s.tracks_within_2s}/{s.tracks_compared} within 2s  "
            f"max_dev={s.max_deviation_secs:.1f}s  count{count_ok}"
        )
    _output_json(data, args.out, "\n".join(lines))


def _diff(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger diff",
        description="Compute tag diff between local evidence and a MusicBrainz release.",
    )
    parser.add_argument(
        "--evidence",
        type=Path,
        required=True,
        help="Evidence JSON from `read`.",
    )
    parser.add_argument(
        "--release",
        type=Path,
        required=True,
        help="Release JSON from `mb release`.",
    )
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        help="Output JSON file (prints digest to stdout).",
    )
    parser.add_argument(
        "--keep-existing-credits",
        action="store_true",
        help="Keep existing personnel credits that the release omits, after its current credits.",
    )
    args = parser.parse_args(argv)

    album = AlbumTags.from_dict(json.loads(args.evidence.read_text()))
    release = MBRelease.from_dict(json.loads(args.release.read_text()))

    try:
        result = build_diff(album, release, keep_existing_credits=args.keep_existing_credits)
    except DuplicateTrackError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    _print_album_warnings(result)
    data = result.to_dict()
    _print_tag_issues(result)

    changed = [d for d in result.diffs if d.changes]
    lines = [f"Release: {release.title} [{release.id}]"]
    lines.append(f"{len(result.diffs)} tracks, {len(changed)} with changes:")
    for d in changed:
        fields = ", ".join(c.field for c in d.changes)
        lines.append(f"  {d.track.path.name}: {fields}")
    for diff in result.diffs:
        if diff.conflicts:
            lines.append(f"  {diff.track.path.name}: {len(diff.conflicts)} unresolved conflict(s)")
        if diff.locked_changes:
            lines.append(
                f"  {diff.track.path.name}: {len(diff.locked_changes)} locked field(s) kept"
            )
        for warning in diff.warnings:
            lines.append(f"  {diff.track.path.name}: {warning}")
    if not changed:
        lines.append("  (no changes)")
    _output_json(data, args.out, "\n".join(lines))


def _write_tags(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger write-tags",
        description="Apply tag changes from a diff JSON.",
    )
    parser.add_argument(
        "--diff",
        type=Path,
        required=True,
        dest="diff_file",
        help="Diff JSON from `diff` (possibly LLM-edited).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without writing.",
    )
    parser.add_argument(
        "--approve-overwrites",
        action="store_true",
        help="Allow overwrites of non-empty title, artist, album, albumartist, or date.",
    )
    _add_log_arguments(parser)
    args = parser.parse_args(argv)

    result = AlbumResult.from_dict(json.loads(args.diff_file.read_text()))
    _print_tag_issues(result)

    if args.dry_run:
        for d in result.diffs:
            change_lines = _format_change_lines(d)
            if change_lines:
                print(f"  {d.track.path.name}:")
                print("\n".join(change_lines))
        _check_gate(result, approve_overwrites=args.approve_overwrites, dry_run=True)
        return

    _check_gate(result, approve_overwrites=args.approve_overwrites, dry_run=False)
    stale = _stale_changes(result)
    if stale:
        print("Error: a file changed since the diff was made; nothing written:", file=sys.stderr)
        for line in stale:
            print(f"  {line}", file=sys.stderr)
        sys.exit(1)

    count = _apply_and_log(result, args, ignore_locks=False)
    if count:
        print(f"Updated {count} track(s).")
    else:
        print("No tag changes to apply.")


def _edit_tags(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger edit-tags",
        description="Set or clear selected metadata fields on one file or an entire album.",
    )
    parser.add_argument("path", type=Path, help="Album directory.")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--file", type=Path, help="File path within the album.")
    selection.add_argument("--all", action="store_true", help="Edit every readable audio file.")
    parser.add_argument(
        "--set",
        dest="set_values",
        action="append",
        default=[],
        metavar="FIELD=VALUE",
        help="Set one field. Repeat for separate values of a multi-valued field.",
    )
    parser.add_argument(
        "--clear",
        dest="clear_fields",
        action="append",
        default=[],
        metavar="FIELD",
        help="Clear one field.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show changes without writing.")
    parser.add_argument(
        "--approve-overwrites",
        action="store_true",
        help="Allow overwrites of non-empty title, artist, album, albumartist, or date.",
    )
    _add_log_arguments(parser)
    args = parser.parse_args(argv)

    album_dir = args.path.resolve()
    if not album_dir.is_dir():
        print(f"Error: {album_dir} is not a directory.", file=sys.stderr)
        sys.exit(1)

    file_path = None
    if args.file is not None:
        file_path = args.file if args.file.is_absolute() else album_dir / args.file
        file_path = file_path.resolve()
        if not file_path.is_relative_to(album_dir):
            print("Error: --file must resolve inside the album directory.", file=sys.stderr)
            sys.exit(1)
    album = read_album(album_dir)
    tracks = [item for item in album.tracks if args.all or item.path.resolve() == file_path]
    if args.all and album.unreadable:
        print("Error: album contains unreadable audio files; nothing written.", file=sys.stderr)
        sys.exit(1)
    if not tracks:
        print(f"Error: {file_path} is not a readable audio file in the album.", file=sys.stderr)
        sys.exit(1)

    try:
        diffs = []
        for track in tracks:
            changes = _manual_tag_changes(track, args.set_values, args.clear_fields)
            if changes:
                if track.format not in {"flac", "mp3"}:
                    raise ValueError(f"{track.path}: general tag writes are unsupported")
                diffs.append(TrackDiff(track, changes))
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)

    if not diffs:
        print("No tag changes needed.")
        return

    result = AlbumResult(
        album=album,
        release=MBRelease(id="manual", title="Manual tag edit"),
        diffs=diffs,
    )
    for diff in result.diffs:
        if args.all:
            print(f"  {diff.track.path.name}:")
        for line in _format_change_lines(diff):
            print(line)

    try:
        _check_locks(result)
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)

    if args.dry_run:
        _check_gate(result, approve_overwrites=args.approve_overwrites, dry_run=True)
        return

    _check_gate(result, approve_overwrites=args.approve_overwrites, dry_run=False)
    stale = _stale_changes(result)
    if stale:
        print(
            "Error: a file changed since the edit was prepared; nothing written:", file=sys.stderr
        )
        for line in stale:
            print(f"  {line}", file=sys.stderr)
        sys.exit(1)

    log = _BatchLog(_log_path(args), _manual_tag_log_header(album, tracks))
    try:
        count = apply_changes(result, on_written=lambda diff: _log_tag_diff(log, diff))
    except (NotImplementedError, OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    finally:
        log.close()

    if count:
        print(f"Updated {count} track(s)." if args.all else f"Updated {tracks[0].path.name}.")
    else:
        print("No tag changes to apply.")


def _ape(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger ape",
        description="Show the APEv2 tags on an album's MP3 files, or remove the items that "
        "duplicate ID3. Cleaning keeps mp3gain's MP3GAIN_* undo items.",
    )
    parser.add_argument("path", type=Path, help="Album directory.")
    parser.add_argument(
        "--clean", action="store_true", help="Remove every APEv2 item except MP3GAIN_*."
    )
    parser.add_argument("--dry-run", action="store_true", help="With --clean, write nothing.")
    _add_log_arguments(parser)
    args = parser.parse_args(argv)
    if args.dry_run and not args.clean:
        parser.error("--dry-run requires --clean")

    album_dir = args.path.resolve()
    if not album_dir.is_dir():
        print(f"Error: {album_dir} is not a directory.", file=sys.stderr)
        sys.exit(1)
    mp3s = [path for path in audio_files(album_dir) if path.suffix.lower() == ".mp3"]
    tagged: list[tuple[Path, list[ApeItem]]] = []
    for path in mp3s:
        items = read_ape(path)
        if items is not None:
            tagged.append((path, items))
    if not tagged:
        print(f"No APEv2 tags in {len(mp3s)} MP3 file(s).")
        return

    for path, items in tagged:
        print(f"  {path.name}:")
        for item in items:
            mark = "" if not args.clean else ("  (keep)" if item.kept else "  (remove)")
            print(f"    {item.key} = {item.value}{mark}")
    if not args.clean:
        return
    if args.dry_run:
        count = sum(not item.kept for _, items in tagged for item in items)
        print(f"(dry run — would remove {count} item(s); nothing written)")
        return

    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    header = [
        f"## APEv2 cleanup: {album_dir.name}",
        "",
        f"- **Date:** {timestamp}",
        f"- **Directory:** {album_dir}",
        "",
    ]
    log = _BatchLog(_log_path(args), header)
    removed_total = files = 0
    try:
        for path, _ in tagged:
            removed = clean_ape(path)
            if not removed:
                continue
            files += 1
            removed_total += len(removed)
            log.add(f"  {path.name}:")
            for item in removed:
                log.add(f"    removed APEv2 {item.key} = {item.value}")
    except OSError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    finally:
        log.close()
    if removed_total:
        print(f"Removed {removed_total} APEv2 item(s) from {files} file(s).")
    else:
        print("No APEv2 items to remove.")


def _manual_tag_changes(
    track: TrackTags, assignments: list[str], clear_fields: list[str]
) -> list[TagChange]:
    """Build checked changes for direct field edits without flattening multi-values."""
    set_values: dict[str, list[str]] = {}
    for assignment in assignments:
        field, separator, value = assignment.partition("=")
        if not separator or not field or not value:
            raise ValueError(f"invalid --set value {assignment!r}; use FIELD=VALUE")
        set_values.setdefault(field, []).append(value)

    if len(set(clear_fields)) != len(clear_fields):
        raise ValueError("duplicate --clear field")
    overlap = sorted(set(set_values) & set(clear_fields))
    if overlap:
        raise ValueError(f"cannot set and clear the same field: {', '.join(overlap)}")

    requested = set(set_values) | set(clear_fields)
    if unknown := sorted(requested - LOCKABLE_FIELDS):
        raise ValueError(f"unknown or managed field(s): {', '.join(unknown)}")
    special_fields = requested & {"genre", "rating", "fmps_rating", "starred", "starred_at"}
    if special_fields:
        raise ValueError(
            "use the dedicated genre or stats commands for: " + ", ".join(sorted(special_fields))
        )
    repeated_single_fields = sorted(
        field
        for field, values in set_values.items()
        if len(values) > 1 and field not in MULTI_VALUE_FIELDS
    )
    if repeated_single_fields:
        raise ValueError(
            "multiple --set values require multi-valued fields: "
            + ", ".join(repeated_single_fields)
        )

    new_tags: dict[str, str] = {}
    new_multi: dict[str, tuple[str, ...]] = {}
    for field, values in set_values.items():
        if field in MULTI_VALUE_FIELDS:
            new_multi[field] = tuple(values)
            continue
        new_tags[field] = values[0]

    for field in clear_fields:
        if field in MULTI_VALUE_FIELDS:
            new_multi[field] = ()
            continue
        new_tags[field] = ""

    return compute_diff(track, new_tags, new_multi, exact_values=True)


def _manual_tag_log_header(album: AlbumTags, tracks: list[TrackTags]) -> list[str]:
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    return [
        f"## Manual tag edit: {album.album or album.directory.name}",
        "",
        f"- **Date:** {timestamp}",
        f"- **File:** {tracks[0].path}"
        if len(tracks) == 1
        else f"- **Directory:** {album.directory}",
        "",
    ]


def _tag_log_header(result: AlbumResult) -> list[str]:
    timestamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    return [
        f"## {result.release.title} [{result.release.id}]",
        "",
        f"- **Date:** {timestamp}",
        "",
    ]


def _log_tag_diff(log: _BatchLog, diff: TrackDiff) -> None:
    """Append one track's block of the tag log. Writes nothing for a track with no lines."""
    change_lines = _format_change_lines(diff)
    if not change_lines and not diff.conflicts:
        return
    log.add(f"  {diff.track.path.name}:")
    for line in change_lines:
        log.add(line)
    for conflict in diff.conflicts:
        candidates = ", ".join(conflict.candidate_values)
        kept = "; locked" if conflict.resolution == conflict.old_value else ""
        log.add(
            f"    {conflict.field} conflict: file={conflict.old_value}; "
            f"MusicBrainz=[{candidates}]; resolution={conflict.resolution}{kept}"
        )


def _apply_and_log(result: AlbumResult, args: argparse.Namespace, *, ignore_locks: bool) -> int:
    """Write the tags and log each track right after it is written. Returns the count.

    The log is closed on every path, so a failure partway leaves an entry for each
    track that was changed. Exits 1 on an unresolved conflict, a locked field, or a
    write error.
    """
    log = _BatchLog(_log_path(args), _tag_log_header(result))
    try:
        return apply_changes(
            result,
            ignore_locks=ignore_locks,
            on_written=lambda diff: _log_tag_diff(log, diff),
        )
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    except OSError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    finally:
        log.close()


def _print_candidates(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger candidates",
        description="Read album, search MusicBrainz, and score candidates.",
    )
    parser.add_argument("path", type=Path, help="Album directory.")
    parser.add_argument(
        "--artist", default=None, help="Override artist name (for freshly ripped files)."
    )
    parser.add_argument(
        "--album", default=None, help="Override album title (for freshly ripped files)."
    )
    parser.add_argument("--barcode", default=None, help="Filter results by barcode (UPC/EAN).")
    output = parser.add_mutually_exclusive_group()
    output.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        help="Also write the full results as JSON to this file.",
    )
    output.add_argument(
        "--json", action="store_true", help="Print JSON to stdout instead of the table."
    )
    args = parser.parse_args(argv)

    target: Path = args.path.resolve()
    if not target.is_dir():
        print(f"Error: {target} is not a directory.", file=sys.stderr)
        sys.exit(1)

    mb_client = MusicBrainzClient()
    try:
        album, candidates = search_candidates(
            target,
            mb_client,
            artist=args.artist,
            album_title=args.album,
            barcode=args.barcode,
        )
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    finally:
        mb_client.close()

    _warn_unreadable(album)
    matches = score_candidates(album, candidates)
    data = {"album": album.to_dict(), "matches": [m.to_dict() for m in matches]}
    if args.json:
        sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return
    if args.out:
        args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    if duplicates := duplicate_track_keys(album):
        print(f"Warning: duplicate track keys: {duplicate_track_message(duplicates)}")

    searched = f'artist="{args.artist or album.artist}" album="{args.album or album.album}"'
    if args.barcode:
        searched += f' barcode="{args.barcode}"'
    print(f"Local: {album.artist} — {album.album} ({_track_count_label(album)})")
    print(f"Searched: {searched}")
    print()
    if not matches:
        print("No candidates found.")
        return
    print(
        _format_table(
            _CANDIDATE_COLUMNS, [_candidate_row(i, m, album) for i, m in enumerate(matches, 1)]
        )
    )


_CANDIDATE_COLUMNS = [
    "#",
    "Release ID",
    "Tracks",
    "Within 2s",
    "Max dev",
    "Country",
    "Date",
    "Label",
    "Barcode",
    "Flags",
    "Title",
]


def _track_count_label(album: AlbumTags) -> str:
    """Track count for display: "3 tracks", or "3 tracks + hidden track" with a hidden file."""
    hidden = album.track_count - counted_track_count(album)
    label = f"{counted_track_count(album)} tracks"
    if hidden == 1:
        return f"{label} + hidden track"
    return f"{label} + {hidden} hidden tracks" if hidden else label


def _candidate_row(rank: int, match: CandidateMatch, album: AlbumTags) -> list[str]:
    release = match.release
    stats = match.stats
    return [
        str(rank),
        release.id,
        f"{counted_track_count(album)}/{release.track_count}",
        f"{stats.tracks_within_2s}/{stats.tracks_compared}",
        f"{stats.max_deviation_secs:.1f}s",
        release.country or "-",
        release.date or "-",
        release.label or "-",
        release.barcode or "-",
        ",".join(match.flags) or "-",
        release.title,
    ]


def _stale_changes(result: AlbumResult) -> list[str]:
    """Each change whose old_value no longer matches the file, read fresh from disk."""
    stale: list[str] = []
    current_by_dir: dict[Path, dict[Path, TrackTags]] = {}
    for diff in result.diffs:
        if not diff.effective_changes:
            continue
        directory = diff.track.path.parent
        if directory not in current_by_dir:
            current_by_dir[directory] = {t.path: t for t in read_album(directory).tracks}
        current = current_by_dir[directory].get(diff.track.path)
        if current is None:
            stale.append(f"{diff.track.path.name}: file is missing")
            continue
        for change in diff.effective_changes:
            if change.multi:
                now_values = current.multi.get(change.field, ())
                if now_values != change.old_values:
                    stale.append(
                        f"{diff.track.path.name}: {change.field} is "
                        f"{'; '.join(now_values)!r}, the diff expects {change.old_value!r}"
                    )
                continue
            now = current.tags.get(change.field, "")
            if now != change.old_value:
                stale.append(
                    f"{diff.track.path.name}: {change.field} is {now!r}, "
                    f"the diff expects {change.old_value!r}"
                )
    return stale


def _apply(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger apply",
        description="Run tag, art, genre, rename, and replaygain on an album, stopping at the "
        "first failure. Inputs are checked before anything is written.",
    )
    parser.add_argument("path", type=Path, help="Album directory.")
    parser.add_argument("--release-id", required=True, help="MusicBrainz release UUID.")
    parser.add_argument(
        "--keep-existing-credits",
        action="store_true",
        help="Keep existing personnel credits that the release omits, after its current credits.",
    )
    cover = parser.add_mutually_exclusive_group(required=True)
    cover.add_argument("--cover-file", type=Path, help="Install and embed this reviewed image.")
    cover.add_argument(
        "--keep-cover", action="store_true", help="Embed the album's existing cover.* image."
    )
    parser.add_argument(
        "--genre", action="append", required=True, help="Genre to set. Repeat for several."
    )
    parser.add_argument(
        "--force-genre", action="store_true", help="Allow genres not on the canonical list."
    )
    parser.add_argument("--approve-overwrites", action="store_true", help="Passed to `tag`.")
    parser.add_argument("--ignore-locks", action="store_true", help="Passed to `tag`.")
    parser.add_argument("--isrc", choices=ISRC_POLICIES, default=None, help="Passed to `tag`.")
    parser.add_argument(
        "--isrc-code",
        action="append",
        default=[],
        metavar="[DISC-]TRACK=CODE",
        help="Passed to `tag`.",
    )
    _add_log_arguments(parser)
    args = parser.parse_args(argv)

    target: Path = args.path.resolve()
    cover_path = _check_apply_inputs(target, args)

    log_args = ["--no-log"] if args.no_log else ["--log", str(_log_path(args))]
    tag_args = _apply_tag_args(args)
    # The album's own cover only needs embedding; --force would replace it with itself.
    art_args = ["--cover-file", str(cover_path), "--embed"]
    if cover_path != find_cover(target):
        art_args.append("--force")
    genre_args = [*args.genre, *(["--force"] if args.force_genre else [])]

    steps: list[tuple[str, Callable[[list[str] | None], None], list[str]]] = [
        ("tag", _tag, tag_args),
        ("art", _art, art_args),
        ("genre", _genre, genre_args),
        ("rename", _rename, []),
        ("replaygain", _replaygain, []),
    ]
    for name, handler, step_args in steps:
        print(f"\n== {name} ==")
        try:
            handler([str(target), *step_args, *log_args])
        except SystemExit as error:
            if error.code:
                print(f"apply stopped at {name} (exit {error.code}).", file=sys.stderr)
                raise
        except Exception as error:
            # Unexpected step failures still get a named step, not a bare traceback.
            print(f"Error: {type(error).__name__}: {error}", file=sys.stderr)
            print(f"apply stopped at {name} (exit 1).", file=sys.stderr)
            sys.exit(1)
    _mark_checklist_done(target)
    print("\nDone.")


def _apply_tag_args(args: argparse.Namespace) -> list[str]:
    """Rebuild the `tag` arguments that `apply` passes through."""
    tag_args = ["--release-id", args.release_id]
    if args.approve_overwrites:
        tag_args.append("--approve-overwrites")
    if args.ignore_locks:
        tag_args.append("--ignore-locks")
    if args.keep_existing_credits:
        tag_args.append("--keep-existing-credits")
    if args.isrc:
        tag_args += ["--isrc", args.isrc]
    for spec in args.isrc_code:
        tag_args += ["--isrc-code", spec]
    return tag_args


def _check_apply_inputs(target: Path, args: argparse.Namespace) -> Path:
    """Validate `apply` inputs before any step writes. Returns the cover image path."""
    if not target.is_dir():
        print(f"Error: {target} is not a directory.", file=sys.stderr)
        sys.exit(1)

    if args.keep_cover:
        existing = find_cover(target)
        if existing is None:
            print(f"Error: --keep-cover, but {target} has no cover.* image.", file=sys.stderr)
            sys.exit(1)
        cover_path = existing
    else:
        cover_path = args.cover_file.resolve()
        if not cover_path.is_file():
            print(f"Error: cover image not found: {cover_path}", file=sys.stderr)
            sys.exit(1)
    try:
        embeddable_cover(cover_path)
    except UnsupportedImageError as error:
        print(f"Error: cover image cannot be embedded: {error}", file=sys.stderr)
        sys.exit(1)

    from ..genres import GENRE_LIST_PATH, load_canonical

    canonical = load_canonical()
    unknown = [genre for genre in args.genre if canonical and genre not in canonical]
    if unknown and not args.force_genre:
        print(f"Error: not on the canonical list: {', '.join(unknown)}", file=sys.stderr)
        print(f"See {GENRE_LIST_PATH}, or pass --force-genre.", file=sys.stderr)
        sys.exit(1)
    return cover_path


def _parse_isrc_code(spec: str) -> tuple[tuple[int, int], str]:
    """Parse "[DISC-]TRACK=CODE" into ((disc, track), code)."""
    position, _, code = spec.partition("=")
    disc_text, _, track_text = position.rpartition("-")
    try:
        disc = int(disc_text) if disc_text else 1
        track = int(track_text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected [DISC-]TRACK=CODE, got {spec!r}") from None
    if not code:
        raise argparse.ArgumentTypeError(f"missing ISRC after '=' in {spec!r}")
    return (disc, track), code


def _lock(argv: list[str] | None = None) -> None:
    _edit_locks(argv, locking=True)


def _unlock(argv: list[str] | None = None) -> None:
    _edit_locks(argv, locking=False)


def _edit_locks(argv: list[str] | None, *, locking: bool) -> None:
    command = "lock" if locking else "unlock"
    args = _lock_parser(command, locking).parse_args(argv)

    target: Path = args.path.resolve()
    if not target.is_dir():
        print(f"Error: {target} is not a directory.", file=sys.stderr)
        sys.exit(1)

    album = read_album(target)
    if not album.tracks:
        print(f"Error: no audio files in {target}.", file=sys.stderr)
        sys.exit(1)

    if not args.fields:
        for track in album.tracks:
            print(f"  {track.path.name}: {', '.join(track.locked_fields) or '(none)'}")
        return

    fields = set(args.fields)
    tracks = _lock_targets(album, fields, args.track, args.disc)
    field_list = ", ".join(sorted(fields))
    changed: list[TrackTags] = []
    try:
        _rewrite_locks(tracks, fields, locking=locking, dry_run=args.dry_run, changed=changed)
    except OSError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    finally:
        # Logged on failure too: the tracks listed are the ones whose locks were written.
        log_path = _log_path(args)
        if log_path and changed and not args.dry_run:
            _write_lock_log(log_path, album, f"{command.capitalize()}: {field_list}", changed)

    if args.dry_run:
        print(f"\n(dry run — {len(changed)} of {len(tracks)} tracks would change)")
        return
    print(f"{command.capitalize()}ed {field_list} on {len(changed)} track(s).")


def _lock_parser(command: str, locking: bool) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"music-tagger {command}",
        description=(
            "Lock fields so `tag` keeps their current value, or show locks."
            if locking
            else "Unlock fields so `tag` can change them again."
        ),
    )
    parser.add_argument("path", type=Path, help="Album directory.")
    parser.add_argument(
        "fields",
        nargs="*" if locking else "+",
        help="Tag fields, e.g. isrc title." + (" Omit to show current locks." if locking else ""),
    )
    parser.add_argument("--track", type=int, default=None, help="Only this track number.")
    parser.add_argument("--disc", type=int, default=None, help="Only this disc number.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show what would change without writing."
    )
    _add_log_arguments(parser)
    return parser


def _lock_targets(
    album: AlbumTags, fields: set[str], track_number: int | None, disc: int | None
) -> list[TrackTags]:
    """Validate a lock edit and return its tracks, or exit before anything is written."""
    if unknown := sorted(fields - LOCKABLE_FIELDS):
        print(f"Error: unknown field(s): {', '.join(unknown)}", file=sys.stderr)
        sys.exit(1)

    selected = [
        track
        for track in album.tracks
        if (
            track_number is None
            or parse_position(track.tags.get("tracknumber", "")) == track_number
        )
        and (disc is None or disc_number(track) == disc)
    ]
    selector = " ".join(
        f"--{name} {value}"
        for name, value in (("track", track_number), ("disc", disc))
        if value is not None
    )
    if not selected:
        print(f"Error: no track matches {selector}.", file=sys.stderr)
        sys.exit(1)
    if track_number is not None and len(selected) > 1:
        names = ", ".join(track.path.name for track in selected)
        print(f"Error: {selector} matches {names}; add --disc.", file=sys.stderr)
        sys.exit(1)

    # Check every file first so an M4A in the album cannot leave a partial edit.
    if unsupported := [t.path.name for t in selected if t.format not in ("flac", "mp3")]:
        print(f"Error: locks are not supported for: {', '.join(unsupported)}", file=sys.stderr)
        sys.exit(1)
    return selected


def _rewrite_locks(
    tracks: list[TrackTags],
    fields: set[str],
    *,
    locking: bool,
    dry_run: bool,
    changed: list[TrackTags],
) -> None:
    """Add or remove `fields` from each track's locks. Appends each changed track to `changed`.

    A track is appended only after its locks are written, so after a failure
    `changed` lists exactly the tracks that were written.
    """
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for track in tracks:
        old = sorted(track.locked_fields)
        new = sorted(set(old) | fields) if locking else sorted(set(old) - fields)
        if new == old:
            continue
        if dry_run:
            print(f"  {track.path.name}: {old} → {new}")
        else:
            write_locks(track.path, new, timestamp=stamp)
        changed.append(track)


def _tag(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger tag",
        description="Fetch release, compute diff, and apply tags.",
    )
    parser.add_argument("path", type=Path, help="Album directory.")
    parser.add_argument("--release-id", required=True, help="MusicBrainz release UUID.")
    parser.add_argument("--dry-run", action="store_true", help="Show diff without writing.")
    parser.add_argument(
        "--keep-existing-credits",
        action="store_true",
        help="Keep existing personnel credits that the release omits, after its current credits.",
    )
    _add_log_arguments(parser)
    parser.add_argument(
        "--ignore-locks",
        action="store_true",
        help="Overwrite locked fields too. The locks themselves stay in place.",
    )
    parser.add_argument(
        "--approve-overwrites",
        action="store_true",
        help="Write changes that replace a non-empty title, artist, album, albumartist, or date.",
    )
    parser.add_argument(
        "--isrc",
        choices=ISRC_POLICIES,
        default=None,
        help="Resolve ISRC conflicts: keep (and lock) the file codes, or take MusicBrainz's "
        "code where it lists exactly one.",
    )
    parser.add_argument(
        "--isrc-code",
        action="append",
        type=_parse_isrc_code,
        default=[],
        metavar="[DISC-]TRACK=CODE",
        help="Resolve one track's ISRC conflict to CODE. Overrides --isrc for that track.",
    )
    args = parser.parse_args(argv)

    target: Path = args.path.resolve()
    if not target.is_dir():
        print(f"Error: {target} is not a directory.", file=sys.stderr)
        sys.exit(1)

    album = read_album(target)
    _exit_if_unreadable(album)
    if not album.tracks:
        print(f"Error: no audio files in {target}.", file=sys.stderr)
        sys.exit(1)

    mb_client = MusicBrainzClient()
    try:
        release = mb_client.fetch_release(args.release_id)
    finally:
        mb_client.close()
    if not release.discs:
        print("Error: release has no audio media", file=sys.stderr)
        sys.exit(1)

    try:
        result = build_diff(
            album,
            release,
            ignore_locks=args.ignore_locks,
            keep_existing_credits=args.keep_existing_credits,
        )
    except DuplicateTrackError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    _print_album_warnings(result)
    try:
        resolve_isrc_conflicts(result, policy=args.isrc, codes=dict(args.isrc_code))
    except ValueError as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    _print_diff(result)

    if not result.has_changes and not any(diff.conflicts for diff in result.diffs):
        # Printed even with nothing to write, so a scripted caller always reads a verdict.
        _print_gate(result)
        return

    _check_gate(result, approve_overwrites=args.approve_overwrites, dry_run=args.dry_run)
    if args.dry_run:
        return

    count = _apply_and_log(result, args, ignore_locks=args.ignore_locks)
    print(f"Updated {count} track(s).")
