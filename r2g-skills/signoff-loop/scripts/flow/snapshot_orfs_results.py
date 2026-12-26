"""Freeze one ORFS workspace in a fresh RUN, sharing bytes only inside that RUN."""
from __future__ import annotations

import errno
import os
from pathlib import Path
import shutil
import sys
import tempfile


def _copy_tree(source: Path, target: Path, root: Path) -> None:
    target.mkdir()
    for item in source.iterdir():
        if item.name == ".r2g_restaged":
            continue  # mutable workspace state, never part of the frozen layout
        dest = target / item.name
        if item.is_symlink():
            # An ORFS stage may alias an earlier result. Materialize it locally;
            # neither signoff nor cleanup may depend on the workspace surviving.
            item = item.resolve(strict=True)
            if not item.is_relative_to(root) or not item.is_file():
                raise ValueError(f"unsafe ORFS results link: {source / dest.name}")
        if item.is_dir():
            _copy_tree(item, dest, root)
        elif item.is_file():
            shutil.copy(item, dest)
        else:
            raise ValueError(f"unsupported ORFS result: {item}")


def snapshot_results(source: Path, run: Path, *, recovery: bool = False) -> None:
    """Publish only complete copies, never write through an existing snapshot.

    final/ is a compatibility view of top-level layout files. Stage verification
    requires regular files, and deleting either name must leave the other valid.
    Only the fresh, private results copy can become a link source.
    """
    if source.is_symlink() or run.is_symlink():
        raise ValueError("refusing linked ORFS results or backend RUN")
    source = source.resolve(strict=True)
    if run.resolve().is_relative_to(source):
        raise ValueError("backend RUN inside ORFS results")
    for name in ("results", "final"):
        dest = run / name
        # Legacy failed collectors created an empty final/ before recovery.
        if os.path.lexists(dest) and not (
            recovery and not dest.is_symlink() and dest.is_dir() and not any(dest.iterdir())
        ):
            raise FileExistsError(f"refusing to overwrite backend {run / name}")
    with tempfile.TemporaryDirectory(dir=run, prefix=".snapshot-") as tmp:
        results, final = Path(tmp) / "results", Path(tmp) / "final"
        _copy_tree(source, results, source)
        final.mkdir()
        for item in results.iterdir():
            if not item.is_file():
                continue
            if item.suffix not in {".gds", ".def", ".odb"} and not (
                recovery and item.name.startswith("6_final.")
            ):
                continue
            # Protect both names against accidental in-place writes. Restage
            # creates a separate writable copy, even when reusing a workspace.
            item.chmod(item.stat().st_mode & ~0o222)
            dest = final / item.name
            try:
                os.link(item, dest)
            except OSError as exc:
                if exc.errno not in {errno.EPERM, errno.EXDEV, errno.EOPNOTSUPP, errno.EMLINK}:
                    raise
                shutil.copy(item, dest)
        results.rename(run / "results")
        final.rename(run / "final")


if __name__ == "__main__":
    snapshot_results(Path(sys.argv[1]), Path(sys.argv[2]))
