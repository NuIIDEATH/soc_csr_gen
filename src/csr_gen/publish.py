"""Publish only requested files, with rollback on an I/O failure."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

_MANIFEST_NAME = ".csr_gen_manifest.json"


def _load_manifest(out: Path) -> dict[str, dict[str, str]]:
    mp = out / _MANIFEST_NAME
    if mp.is_symlink() or not mp.is_file():
        return {}
    try:
        raw = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    # Old list-only manifests don't prove that a file is still ours.
    return {k: v for k, v in raw.items() if isinstance(v, dict)}


def _owned_path(out: Path, group: str, name: str, digest: str) -> Path | None:
    rel = Path(name)
    if not rel.parts or rel.is_absolute() or ".." in rel.parts or "\x00" in name or "\\" in name:
        return None
    if group in ("summary", "hints"):
        suffixes = ("_addr_map.csv", "_addr_map.md") if group == "summary" else ("_integration_hints.txt",)
        if len(rel.parts) != 1 or not name.endswith(suffixes):
            return None
    elif len(rel.parts) < 2 or rel.parts[0] != group:
        return None
    elif group not in ("html", "spec"):
        extensions = {
            "rdl": {".rdl", ".xml", ".json"}, "rtl": {".sv", ".rpt"}, "uvm": {".sv"},
            "ipxact": {".xml"}, "cheader": {".h"},
        }
        if len(rel.parts) != 2 or rel.suffix not in extensions.get(group, set()):
            return None
    dst = out / rel
    if any((out / part).is_symlink() for part in (rel, *rel.parents) if part != Path(".")):
        return None
    if not dst.is_file() or not dst.resolve().is_relative_to(out.resolve()):
        return None
    return rel if hashlib.sha256(dst.read_bytes()).hexdigest() == digest else None


def publish_outputs(
    stage: Path, out: Path, targets: set[str], *, hints: bool = False, spec: bool = False, cache_dir: Path | None = None,
) -> None:
    if out.is_symlink() and not out.is_dir():
        raise NotADirectoryError(str(out))
    out = out.resolve()
    groups = targets | ({"hints"} if hints else set()) | ({"spec"} if spec else set())
    manifest = _load_manifest(out)
    files: set[Path] = set()
    stale: set[Path] = set()
    for group in groups:
        if group == "summary":
            sources = [*stage.glob("*_addr_map.csv"), *stage.glob("*_addr_map.md")]
        elif group == "hints":
            sources = list(stage.glob("*_integration_hints.txt"))
        else:
            sources = [p for p in (stage / group).rglob("*") if p.is_file()]
        current = {p.relative_to(stage).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}
        for name, digest in manifest.get(group, {}).items():
            if name not in current and (rel := _owned_path(out, group, name, digest)) is not None:
                stale.add(rel)
        manifest[group] = current
        files.update(map(Path, current))
    (stage / _MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    files.add(Path(_MANIFEST_NAME))
    # Keep the first transaction's backups until the second filesystem has committed too.
    with ExitStack() as transactions:
        transactions.enter_context(_install_files(stage, out, files, stale))
        cache = stage / ".cache"
        if cache_dir is not None and cache.is_dir():
            changes = set()
            for src in cache.rglob("*"):
                rel = src.relative_to(cache)
                dst = cache_dir / rel
                if src.is_file() and (not dst.is_file() or src.read_bytes() != dst.read_bytes()):
                    changes.add(rel)
            if changes:
                transactions.enter_context(_install_files(cache, cache_dir, changes, set()))


@contextmanager
def _install_files(stage: Path, out: Path, files: set[Path], stale: set[Path]) -> Iterator[None]:
    paths = sorted(files | stale)
    if out.is_symlink() and not out.is_dir():
        raise NotADirectoryError(str(out))
    out = out.resolve()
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
        yield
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
