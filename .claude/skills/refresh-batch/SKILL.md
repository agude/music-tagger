---
name: refresh-batch
description: >
  Runs a library refresh batch: retags many library albums against the
  MusicBrainz release already on each album, from batch-dry-run diffs, and
  verifies the files and Navidrome afterward. Use when the user asks to
  refresh, re-diff, or batch-retag library albums against their existing
  releases, or to decide Gate: review overwrites in such a batch.
allowed-tools: "Bash Read AskUserQuestion"
---

# Refresh Batch

A refresh batch retags many library albums against the release already on
each album, from `batch-dry-run` diffs. Batch state and evidence live under
`notes/library-refresh-state/` (gitignored). Run each batch in this order:
preview, operator review, Navidrome snapshot, restore-point check, preflight,
write, second pass, rescan, file audit, Navidrome check.

Before building a batch, check that every audio file of each album is
readable and carries the same release ID: `scan` does not report an album
with partly blank release IDs (see `AGENTS.md`, `scan`).

## Rules

- **Restore point.** The NAS snapshots the media share hourly
  (`/mnt/synology/media/#snapshot/GMT-08-YYYY.MM.DD-HH.MM.SS/music/...`);
  that is the restore point, and batches make no backup copies. Start a
  batch only after a snapshot that holds the files' current state: every
  album file must predate the latest snapshot and match its snapshot copy
  by size and mtime.
- **Preflight.** A fresh diff must equal the approved diff. Use
  `--keep-existing-credits` on every preview and write. A known
  `unverified` ISRC warning (MusicBrainz lists no code) may pass only after
  confirming that the diff preserves every existing code. A new warning or
  an ISRC conflict stops the batch.
- **Second pass.** Re-diff each album after writing; it must show zero
  changes. After a write to a redirected (merged) release, `batch-dry-run`
  reports `identity_drift` against the inventory's old ID, so run `read`
  and `diff` against the approved release snapshot instead.
- **File audit.** Read the live library paths, not a backup: a
  backup-against-backup comparison once passed falsely. Audit each format
  explicitly. Whole-file hashes prove only the initial copy; after a
  retag, compare audio payloads, embedded pictures, and unowned metadata
  against the pre-write state, and account for each intended tag change.
  For MP3, separate the encoded audio, ID3 frames, the ID3v1 footer, and any
  APE tag. Compare performers per person and role set, not as raw strings.
- **Navidrome check.** Song and album IDs, ratings, favorites, play counts,
  and timestamps must survive. A redirected release re-keys the album ID;
  album ratings carry over. New listens during a batch are not lost
  statistics.

## Review-gate overwrite decisions

How the user decided `Gate: review` overwrites during the 2026 refresh. These
are worked examples of his judgment, not rules: decide each overwrite from the
evidence for that album (how Navidrome groups it, what the credit should say,
whether the release is right), and ask when the evidence does not point one
way. Protect a kept value with `lock`, so later runs do not propose it again.

1. **Album artist.** Keep the existing value when the MusicBrainz change
   would split the album from the artist's other albums in Navidrome
   (Navidrome groups album artists by exact name, ignoring case), would move
   Various Artists to a named credit, or would add performers to a composer
   credit (`Bach; Kimiko Ishizaka`). Apply it when the album is the only
   one under its artist, and for clear corrections (Bach to Pachelbel on
   *Lifescapes: Pachelbel*).
2. **Track-artist guest credits.** Apply MusicBrainz wording and added
   guests. Keep the existing value when MusicBrainz would drop a named
   guest (`Frank Sinatra and Bono` to `Frank Sinatra`).
3. **Classical and cast track artists.** Apply when the new value names
   performers or a Latin-script composer form. Keep the existing value when
   the new one puts a composer where a performer belongs, is a placeholder
   (`[no artist]`, `[traditional]`, `[theater]`), or is a Cyrillic name.
4. **Apply** release-date-rule dates, release titles that match the files
   (The Killers `(abridged)`), album titles with series prefixes, and
   `&`/`and` or curly-apostrophe changes on single-album artists.

Ask the user about an overwrite the evidence does not settle.
