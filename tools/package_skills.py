#!/usr/bin/env python3
"""Build reproducible single-skill ZIPs from the R2G Git checkout. Python 3.10+."""
from __future__ import annotations

import argparse
from hashlib import sha256
import io
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ("rtl-acquire", "eda-install", "signoff-loop", "def-graph")
SUPPORT = "r2g-skills/eda-install/references/standalone-support.txt"
QUICKSTART = {
    "rtl-acquire": """Search public RTL repositories with Python 3.10+ and Bash. This writes a
candidate list. Review the repositories and their licenses before cloning.

```bash
export R2G_ACQUIRE_ROOT="$HOME/.r2g/rtl-acquire"
python3 rtl-acquire/scripts/acquire/discover_repo_manifest_candidates.py \\
  --keyword uart --backend github --min-stars 1 --per-query-limit 5 \\
  --out-csv "$PWD/uart.csv" --out-md "$PWD/uart.md"
```

Omit `--keyword uart` to discover Verilog and SystemVerilog repositories.
Use filters such as `--min-rtl-loc 100 --testbench required` with either mode.
Discovery lists candidates and does not clone or synthesize them.

For a local scan, put each repository in its own folder under ./downloads.

```bash
python3 rtl-acquire/scripts/acquire/discover_download_candidates.py \\
  --downloads-root "$PWD/downloads" --no-sync-upstream --testbench required \\
  --out-csv "$PWD/designs.csv" --scan-state-json "$PWD/scan.json"
```

Check backend failures in the Markdown report before interpreting an empty
search. Search and local checks run independently. Exact synthesized cell and
macro counts require ORFS and signoff-loop. Graph export also needs def-graph
and its Python environment. See rtl-acquire/SKILL.md for filtering options.""",
    "eda-install": """Preview the toolchain installation on Linux with
`bash eda-install/bootstrap.sh --dry-run`. The archive includes the platform
check helpers. The EDA tools and PDKs are installed separately.""",
    "signoff-loop": """Inspect the signoff environment on Linux with
`bash signoff-loop/scripts/flow/check_env.sh`. Physical runs need ORFS and
the platform's checkers. The bundled knowledge database is a read-only seed.""",
    "def-graph": """Inspect the input gate with
`python3 def-graph/scripts/flow/signoff_gate.py --help`. Bring signed design
artifacts, OpenROAD and the Python packages listed in def-graph/SKILL.md.""",
}


def guide(name: str) -> bytes:
    return f"""# {name}

From this extracted directory, choose one installation target and start a new
agent session. You can also run the scripts directly from this directory.

```bash
bash install.sh --codex --user       # Codex
bash install.sh --user               # Claude Code
```

Use `--project /path/to/project` in place of `--user` for a single project.
To uninstall this skill, repeat the chosen command with `--uninstall`.
The ZIP contains only this skill and its supporting files. Keep the directory
if using `--link`. Read {name}/SKILL.md for the full workflow.

## Quick start

{QUICKSTART[name]}
""".encode()


def read_sources(root: Path, names: list[str], committed: bool, revision: str = "HEAD") -> dict[str, tuple[bytes, int]]:
    # The Git tree is the allowlist. Do not traverse an installation that may
    # contain credentials, runs, caches, a writable knowledge DB or local pins.
    paths = ["LICENSE", "r2g-skills/install.sh", *("r2g-skills/" + name for name in names)]
    if "eda-install" in names:
        manifest = (subprocess.check_output(["git", "show", f"{revision}:{SUPPORT}"], cwd=root)
                    if committed else (root/SUPPORT).read_bytes())
        helpers = manifest.decode().splitlines()
        for helper in helpers:
            if (not helper.startswith(("tools/", "r2g-skills/signoff-loop/"))
                    or not helper.endswith((".py", ".sh", ".json", ".lef", ".cdl", ".lydrc", ".lylvs", ".tcl"))
                    or ".." in helper or not all(c.isalnum() or c in "-_./" for c in helper)):
                raise ValueError(f"Invalid platform support file {helper}")
        paths += helpers
    raw = subprocess.check_output(["git", "archive", "--format=tar", revision, "--", *paths], cwd=root)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for entry in archive:
            path = PurePosixPath(entry.name)
            if entry.isdir() or "tests" in path.parts or any(x.startswith(".") for x in path.parts):
                continue
            if (not entry.isfile() or path.is_absolute() or ".." in path.parts or "\\" in entry.name
                    or path.name == "env.local.sh" or "__pycache__" in path.parts):
                raise ValueError(f"Unexpected archive member {path}")
            files[entry.name] = (archive.extractfile(entry).read(), 0o755 if entry.mode & 0o111 else 0o644)

    if "eda-install" in names:
        files[SUPPORT] = (manifest, 0o644)
    if not committed:
        # Local preview builds may pick up tracked code changes. Keep the
        # published seed and other data from Git even in a preview.
        for name, (_, mode) in files.items():
            p = root / name
            if p.suffix not in (".sh", ".py", ".tcl", ".md"):
                continue
            if p.resolve() != p or not p.is_file():
                raise ValueError(f"Missing or linked source {name}")
            files[name] = (p.read_bytes(), mode)
    if b"BUNDLED_SKILLS" not in files["r2g-skills/install.sh"][0]:
        raise ValueError("The selected revision predates the standalone installer")
    return files


def bundle(files: dict[str, tuple[bytes, int]], name: str) -> bytes:
    prefix = f"r2g-skills/{name}/"
    selected = {k.removeprefix("r2g-skills/"): v for k, v in files.items() if k.startswith(prefix)}
    if name + "/SKILL.md" not in selected:
        raise ValueError(f"Missing {name}/SKILL.md")
    if name == "eda-install":
        helpers = files[SUPPORT][0].decode().splitlines()
        if not helpers:
            raise ValueError("Empty platform support manifest")
        for helper in helpers:
            if (not helper.startswith(("tools/", "r2g-skills/signoff-loop/"))
                    or helper not in files or helper.endswith(("/SKILL.md", ".sqlite"))):
                raise ValueError(f"Invalid platform support file {helper}")
            selected[f"{name}/_support/{helper}"] = files[helper]
    selected["BUNDLED_SKILLS"] = ((name+"\n").encode(), 0o644)
    selected["install.sh"] = files["r2g-skills/install.sh"]
    selected["LICENSE"] = files["LICENSE"]
    selected["README.md"] = (guide(name), 0o644)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for path, (data, mode) in sorted(selected.items()):
            entry = zipfile.ZipInfo(f"r2g-{name}/{path}")  # fixed timestamp
            entry.create_system = 3
            entry.external_attr = (0o100000 | mode) << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    return output.getvalue()


def build(root: Path, output: Path, names: list[str], committed: bool = False) -> None:
    if not names or not set(names) <= set(SKILLS):
        raise ValueError("Select at least one known skill")
    sources = read_sources(root.resolve(), names, committed)
    output.mkdir(parents=True, exist_ok=True)
    # Stage all requested ZIPs before replacing any previous build. A single
    # skill rebuild must not change its siblings or their checksums.
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        for name in dict.fromkeys(names):
            data = bundle(sources, name)
            path = Path(tmp) / f"r2g-{name}.zip"
            path.write_bytes(data)
            path.with_suffix(".zip.sha256").write_text(f"{sha256(data).hexdigest()}  {path.name}\n")
        for path in sorted(Path(tmp).iterdir()):
            path.replace(output / path.name)
            print(output / path.name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill", action="append", choices=SKILLS, help="Repeat to make several ZIPs. Default all four.")
    parser.add_argument("--output-dir", type=Path, default=ROOT/"dist/skills")
    parser.add_argument("--committed", action="store_true", help="Use only HEAD, including for scripts and documentation.")
    args = parser.parse_args()
    try:
        build(ROOT, args.output_dir, args.skill or list(SKILLS), args.committed)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        print(f"Cannot package skills from this Git checkout: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
