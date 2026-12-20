"""Publish only requested files, with rollback on an I/O failure."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

_MANIFEST_NAME = ".csr_gen_manifest.json"


def _load_manifest(out: Path) -> dict[str, list[str]]:
    mp = out / _MANIFEST_NAME
    if not mp.is_file():
        return {}
    try:
        raw = json.loads(mp.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): [str(p) for p in v] for k, v in raw.items() if isinstance(v, list)}
    except Exception:
        pass
    return {}


def publish_outputs(stage: Path, out: Path, targets: set[str], *, remove: tuple[str, ...] = ()) -> None:
    # Root-level files are summaries and integration hints. Other staged
    # directories may contain intermediate RDL even when it wasn't requested.
    files = {
        p.relative_to(stage)
        for p in stage.rglob("*")
        if p.is_file() and (p.parent == stage or p.relative_to(stage).parts[0] in targets)
    }
    # Prune ONLY previously csr_gen-owned stale files for the requested targets (preserving user files)
    prev_manifest = _load_manifest(out)
    next_manifest = dict(prev_manifest)
    stale: set[Path] = set()
    for t in targets:
        new_t_files = sorted(str(r) for r in files if len(r.parts) > 1 and r.parts[0] == t)
        old_t_files = set(prev_manifest.get(t, []))
        for old_rel_s in old_t_files:
            old_rel = Path(old_rel_s)
            if old_rel not in files and (out / old_rel).is_file():
                stale.add(old_rel)
        next_manifest[t] = new_t_files
    # Track root-level files published by this run
    new_root_files = sorted(str(r) for r in files if r.parent == Path("."))
    if new_root_files or remove:
        for old_rel_s in prev_manifest.get("__root__", []):
            old_rel = Path(old_rel_s)
            if old_rel not in files and (out / old_rel).is_file():
                stale.add(old_rel)
        next_manifest["__root__"] = new_root_files

    manifest_rel = Path(_MANIFEST_NAME)
    (stage / manifest_rel).write_text(
        json.dumps(next_manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    files.add(manifest_rel)

    paths = sorted(files | stale | {Path(name) for name in remove})
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=out, prefix=".csr-publish-"))
    pending, backup = work / "new", work / "old"
    created: list[Path] = []
    changed: list[Path] = []
    preserve_backup = False
    try:
        # Copy to the destination filesystem before touching previous outputs.
        for rel in paths:
            dst = out / rel
            for parent in reversed(rel.parents):
                folder = out / parent
                if folder == out:
                    continue
                if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
                    raise NotADirectoryError(str(folder))
                if not folder.exists():
                    folder.mkdir()
                    created.append(folder)
            if dst.is_symlink() or (dst.exists() and not dst.is_file()):
                raise FileExistsError(str(dst))
            if rel in files:
                (pending / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(stage / rel, pending / rel)
        for rel in paths:
            if (out / rel).exists():
                (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                os.replace(out / rel, backup / rel)
            changed.append(rel)
            if rel in files:
                os.replace(pending / rel, out / rel)
        # Clean up any directories emptied by pruning stale csr_gen-owned files
        for rel in stale:
            parent = (out / rel).parent
            while parent != out and parent.is_dir():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
    except BaseException:
        failures = []
        for rel in reversed(changed):
            try:
                if (backup / rel).exists():
                    os.replace(backup / rel, out / rel)
                else:
                    (out / rel).unlink(missing_ok=True)
            except OSError as exc:
                failures.append(str(exc))
        for folder in reversed(created):
            try:
                folder.rmdir()
            except OSError:
                pass  # Never remove a directory that now contains other files.
        if failures:
            preserve_backup = True
            raise OSError(f"回滚未完成，备份保留于 {backup}。{failures}") from None
        raise
    finally:
        if not preserve_backup:
            shutil.rmtree(work, ignore_errors=True)
