"""APEv2 tags on MP3 files: list them, and remove the items that duplicate ID3.

mp3gain and some old players stored metadata in an APEv2 tag at the end of an
MP3. This tool reads and writes only ID3 on MP3, so an APEv2 copy of the artist,
album, or ReplayGain goes stale after a retag. Cleaning keeps mp3gain's own
`MP3GAIN_*` items, which record how it changed the frames' gain (its undo data),
and removes every other item. A tag left with no items is deleted.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mutagen.apev2 import APENoHeaderError, APEv2
from mutagen.apev2 import delete as delete_apev2

MP3GAIN_PREFIX = "MP3GAIN_"


@dataclass(frozen=True)
class ApeItem:
    key: str
    value: str

    @property
    def kept(self) -> bool:
        """True for mp3gain's undo data, which cleaning keeps."""
        return self.key.upper().startswith(MP3GAIN_PREFIX)


def _load(path: Path) -> Any:
    """The file's APEv2 tag (mutagen's untyped APEv2), or None."""
    try:
        return APEv2(path)  # type: ignore[no-untyped-call]
    except APENoHeaderError:
        return None


def _display(value: object) -> str:
    """A text item as its text; a binary or external item by its kind and size."""
    kind = getattr(value, "kind", 0)
    if kind == 0:  # TEXT
        return str(value).replace("\0", "; ")
    size = len(getattr(value, "value", b""))
    return f"<{'binary' if kind == 1 else 'external'} item, {size} bytes>"


def read_ape(path: Path) -> list[ApeItem] | None:
    """The file's APEv2 items in file order, or None when it has no APEv2 tag."""
    tag = _load(path)
    if tag is None:
        return None
    return [ApeItem(key, _display(value)) for key, value in tag.items()]


def clean_ape(path: Path, *, dry_run: bool = False) -> list[ApeItem]:
    """Remove every APEv2 item except mp3gain's; return the removed items.

    Deletes the whole tag when nothing is kept. Writes nothing when no item is
    removed, or with dry_run.
    """
    tag = _load(path)
    if tag is None:
        return []
    removed = [ApeItem(key, _display(value)) for key, value in tag.items()]
    removed = [item for item in removed if not item.kept]
    if not removed or dry_run:
        return removed
    if len(removed) == len(tag):
        delete_apev2(path)
    else:
        for item in removed:
            del tag[item.key]
        tag.save(path)
    return removed
