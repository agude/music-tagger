"""Preview and apply tag-based library moves."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..cleanup import CleanupPlan, apply_cleanup, plan_cleanup
from ..fileio import RenameFailedError, atomic_write_text


def _cleanup(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="music-tagger cleanup",
        description="Preview library moves from track tags and check album artwork.",
    )
    parser.add_argument("root", type=Path, help="Library root directory.")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument(
        "-o", "--output", type=Path, help="Save the preview to JSON outside the library."
    )
    operation.add_argument(
        "--apply", type=Path, metavar="PLAN", help="Apply eligible moves in a saved preview."
    )
    parser.add_argument(
        "--select", type=Path, help="Apply only album destinations in this JSON list."
    )
    parser.add_argument("--log", type=Path, help="Append completed album moves to this JSONL file.")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"not a directory: {root}")
    if args.output and args.output.resolve().is_relative_to(root):
        parser.error("the cleanup plan must be saved outside the library root")
    if (args.select or args.log) and not args.apply:
        parser.error("--select and --log require --apply")
    if args.log and args.log.resolve().is_relative_to(root):
        parser.error("the cleanup log must be outside the library root")

    try:
        reviewed = json.loads(args.apply.read_text()) if args.apply else None
        selection = json.loads(args.select.read_text()) if args.select else None
        plan = plan_cleanup(root)
        if args.apply:
            if args.select:
                _select_albums(plan, reviewed, selection)
            elif reviewed != plan.to_dict():
                parser.error(
                    "the saved preview no longer matches the library. Generate a new preview."
                )
            if args.log:
                with args.log.open("a", encoding="utf-8") as log:
                    moved = apply_cleanup(plan, log=log)
            else:
                moved = apply_cleanup(plan)
            print(f"Moved {moved} files.")
        else:
            _print_plan(plan)
            if args.output:
                atomic_write_text(
                    args.output, json.dumps(plan.to_dict(), indent=2, ensure_ascii=False) + "\n"
                )
                print(f"Saved preview to {args.output}")
    except RenameFailedError as error:
        print(f"Error moving album: {error.cause}", file=sys.stderr)
        for source, location, reason in error.stranded:
            print(f"  {source} is now {location} ({reason})", file=sys.stderr)
            if args.log:
                with args.log.open("a", encoding="utf-8") as log:
                    log.write(
                        json.dumps(
                            {
                                "status": "stranded",
                                "source": str(source),
                                "location": str(location),
                                "reason": reason,
                            }
                        )
                        + "\n"
                    )
        sys.exit(1)
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)


def _select_albums(plan: CleanupPlan, reviewed: Any, selection: Any) -> None:
    if (
        not isinstance(selection, list)
        or not selection
        or not all(isinstance(path, str) for path in selection)
    ):
        raise ValueError("selection must be a nonempty JSON list of album destination paths")
    if not isinstance(reviewed, dict) or reviewed.get("root") != str(plan.root):
        raise ValueError("the saved preview is for a different library")
    saved = {album["destination"]: album for album in reviewed["albums"]}
    current = {str(album.destination): album for album in plan.albums}
    for destination in sorted(set(selection)):
        group = current.get(destination)
        if group is None or group.blockers or not group.mappings:
            raise ValueError(f"{destination}: selected album has no eligible moves")
        if _stable_album(group.to_dict()) != _stable_album(saved.get(destination)):
            raise ValueError(f"{destination}: selected album differs from the saved preview")
    plan.albums = [current[destination] for destination in sorted(set(selection))]


def _stable_album(album: dict[str, Any] | None) -> dict[str, Any] | None:
    if album is None:
        return None
    # SMB can assign new client-side inode numbers between scans. Apply still
    # checks the freshly read device and inode immediately before each move.
    fingerprints = {
        path: [device, size, modified]
        for path, (device, _inode, size, modified) in album["fingerprints"].items()
    }
    return {**album, "fingerprints": fingerprints}


def _print_plan(plan: CleanupPlan) -> None:
    ready = 0
    for problem in plan.review:
        print(f"Review: {problem}")
    for album in plan.albums:
        print(album.destination)
        for problem in album.blockers:
            print(f"  Review: {problem}")
        for note in album.notes:
            print(f"  {note}")
        label = "Held" if album.blockers else "Move"
        for move in album.mappings:
            print(f"  {label}: {move.source} -> {move.dest}")
        for cue in album.cue_updates:
            print(f"  {label} with updated FILE references: {cue}")
        if not album.blockers:
            ready += len(album.mappings)
    print(f"{plan.track_count} readable tracks, {ready} files eligible to move.")
