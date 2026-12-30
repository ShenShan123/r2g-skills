"""Private worker checkpoint copies and per-design branch accounting.

The caller supplies the full *effective* upstream options, including the kit,
LEFs, profile, environment, seed and thread count. Seal a successful stage
at production time and retain digest(manifest) in the trusted job record.
Only a fresh target directory may consume a checkpoint. The manifest records
artifact identity, never successful signoff or a permission to accept a repair.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import Lock
import time

_STAGES = ("1_synth", "2_1_floorplan", "2_floorplan", "3_place", "4_cts")
_HEX = re.compile("[0-9a-f]{64}")
_ARCHIVE = "1e4072cd9c567d8462e7faab27ff7d3720c6caf4b6c5cf36515b9d551e4ad51e"


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(_encode(data)).hexdigest()


def _options(x):
    if type(x) is dict:
        return all(type(k) is str and k and _options(v) for k, v in x.items())
    if type(x) is list:
        return all(_options(v) for v in x)
    return x is None or type(x) in (str, int, bool) or type(x) is float and math.isfinite(x)


def context(*, top, stage, sources, sdc, tools, options):
    """Identify an upstream experiment. Keep downstream changes out of the key."""
    _require(type(top) is str and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", top), "invalid top")
    _require(stage in _STAGES, "unknown stage")
    _require(type(sdc) is str and _HEX.fullmatch(sdc), "invalid SDC digest")
    for group in (sources, tools):
        _require(type(group) is dict and group and all(
            type(k) is str and k and type(v) is str and _HEX.fullmatch(v)
            for k, v in group.items()), "missing upstream digests")
    _require(type(options) is dict and options and _options(options), "invalid upstream options")
    return json.loads(_encode(dict(top=top, stage=stage, sources=sources, sdc=sdc,
                                   tools=tools, options=options)))


def _names(spec, extra):
    stage = spec["stage"]
    _require(type(extra) in (tuple, list), "expected extra basenames")
    names = (stage + ".odb", stage + ".sdc", *extra)
    _require(all(type(n) is str and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*", n)
                 for n in names) and len(names) == len(set(names)), "invalid artifact names")
    return sorted(names)


@contextmanager
def _open_local(path):
    # ORFS can name a same-directory result using a symlink. Do not follow
    # nested symlinks or an alias to a checkpoint in another experiment.
    _require(path.parent.is_dir() and not path.parent.is_symlink(), "untrusted source directory")
    if path.is_symlink():
        target = Path(os.readlink(path))
        if not target.is_absolute():
            target = path.parent / target
        _require(target.parent.absolute() == path.parent.absolute()
                 and target.name not in (".", ".."), "external checkpoint link")
        path = target
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        _require(stat.S_ISREG(before.st_mode) and before.st_size > 0, "empty or nonregular artifact")
        yield stream
        after = os.fstat(fd)
        _require((before.st_ctime_ns, before.st_size) == (after.st_ctime_ns, after.st_size),
                 "artifact changed in transit")


def _transfer(path, output=None):
    checksum = hashlib.sha256()
    with _open_local(Path(path)) as src:
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            checksum.update(chunk)
            if output is not None:
                output.write(chunk)
    return checksum.hexdigest()


def file_digest(path):
    return _transfer(path)


def seal(folder, spec, *, extra=()):
    """Record only the stage pair and the explicitly required auxiliary files."""
    spec = context(**spec)
    names = _names(spec, extra)
    return {"schema": "r2g-checkpoint-33-v1", "context": spec,
            "files": {name: file_digest(Path(folder)/name) for name in names}}


def restore(folder, dest, spec, manifest, *, expected, extra=()):
    """On a miss the caller must pay for a clean restart or stop the branch.

    This requires a trusted job-owned destination parent. It must remain
    private to the worker until this function returns a successful result.
    """
    start = time.monotonic()
    try:
        folder, dest = Path(folder), Path(dest)
        _require(type(expected) is str and digest(manifest) == expected, "untrusted manifest")
        spec = context(**spec)
        files = dict(manifest["files"])
        frozen = dict(schema="r2g-checkpoint-33-v1", context=spec, files=files)
        _require(digest(frozen) == expected and sorted(files) == _names(spec, extra),
                 "different upstream inputs or artifacts")
        _require(not os.path.lexists(dest) and not dest.parent.is_symlink(), "target occupied or linked")
        _require(not dest.resolve().is_relative_to(folder.resolve()), "target inside source")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".restore-") as tmp:
            for name in sorted(files):
                with (Path(tmp)/name).open("xb") as out:
                    _require(_transfer(folder/name, out) == files[name], "checkpoint digest mismatch")
            # mkdir is exclusive even for two concurrent restores of the same key.
            dest.mkdir(mode=0o700)
            moved = []
            try:
                for name in sorted(files):
                    (Path(tmp)/name).rename(dest/name)
                    moved.append(name)
            except OSError:
                for name in moved:
                    (dest/name).unlink()
                dest.rmdir()
                raise
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, OverflowError) as exc:
        return dict(hit=False, reason=str(exc), seconds=time.monotonic()-start, files={})
    return dict(hit=True, reason="verified", seconds=time.monotonic()-start, files=files)


def _seconds(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


class Budget:
    """Reserve before dispatch. Bill failed, timed out and successful branches once.

    Use one digest per *complete action*, including downstream parameters. Two
    different actions can share an upstream context. An external host deadline
    still has to terminate overruns.
    """

    def __init__(self, seconds):
        _require(_seconds(seconds), "invalid budget")
        self.seconds = seconds
        self._open = {}
        self._paid = {}
        self._lock = Lock()

    def _left(self):
        return max(0., self.seconds - math.fsum((*self._open.values(), *self._paid.values())))

    @property
    def remaining(self):
        with self._lock:
            return self._left()

    def reserve(self, key, limit_s):
        _require(type(key) is str and key and _seconds(limit_s) and limit_s > 0, "invalid reservation")
        with self._lock:
            if key in self._open or key in self._paid or limit_s > self._left():
                return False
            self._open[key] = limit_s
            return True

    def finish(self, key, actual_s):
        _require(type(key) is str and _seconds(actual_s), "invalid charge")
        with self._lock:
            _require(key in self._open, "unknown or already billed action")
            del self._open[key]
            self._paid[key] = actual_s

    def summary(self):
        with self._lock:
            return dict(limit_s=self.seconds, remaining_s=self._left(), charged_s=math.fsum(self._paid.values()),
                        reserved=dict(self._open), paid=dict(self._paid))


def study(root32):
    """Estimate the gross recorded prefix time for seven R32 full implementations.

    No raw 2_1_floorplan checkpoint or trusted upstream seal is in this export.
    Treat an unchanged recipe as a *possible* saving only. The area/speed pairs
    themselves remain paid experiments, even if a baseline existed elsewhere.
    """
    root = Path(root32)
    paths = sorted(p for group in ("full", "real", "factor")
                   for p in (root/group).glob("*/*/result.json"))
    inputs = [root/"early.json"]
    for path in paths:
        inputs.extend((path, path.parent/"flow.log", path.parent/"config.mk"))
    raw = {}
    for p in inputs:
        with _open_local(p) as stream:
            raw[p.relative_to(root).as_posix()] = stream.read()
    _require(len(paths) == 7 and
             digest({k: hashlib.sha256(v).hexdigest() for k, v in raw.items()}) == _ARCHIVE,
             "changed R32 comparison")
    pairs = json.loads(raw["early.json"])
    rows = {}
    for path in paths:
        key = path.parent.relative_to(root).as_posix()
        rec = json.loads(raw[key + "/result.json"])
        arm = rec.get("arm", "speed")
        first = pairs[rec["case"]+"/"+arm]
        _require(rec["ok"] and first["ok"] and all(first[k] == rec[k] for k in
                 ("canonical", "mapped", "sdc", "synth_sdc")), "unmatched prefix")
        # Time the actual duplicate work, rather than the earlier probe.
        log = raw[key+"/flow.log"].decode(errors="replace")
        prefix, cut, _ = log.partition("Running macro_place.tcl, stage 2_2_floorplan_macro")
        times = [60*int(m)+float(s) for m, s in
                 re.findall(r"^Elapsed time: (\d+):(\d+\.\d+)", prefix, re.M)]
        _require(cut and len(times) == 4 and math.fsum(times) <= rec["flow_s"], "invalid stage times")
        matches = rec["config"] == first["config"]
        rows[key] = dict(case=rec["case"], arm=arm, prefix_s=round(math.fsum(times), 2),
                         full_s=rec["seconds"], possible=matches,
                         reason="unsealed_prefix" if matches else "changed_tech_lef")
    possible = [r for r in rows.values() if r["possible"]]
    return dict(rows=rows, possible=len(possible), executions=len(rows),
                prefix_upper_bound_s=round(math.fsum(v["prefix_s"] for v in possible), 2),
                full_s=math.fsum(v["full_s"] for v in rows.values()),
                measured_savings_s=None, replay=True, promotion_authorized=False)
