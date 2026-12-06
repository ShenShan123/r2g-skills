"""Verify the extracted 20-design bundle and elaborate its declared RTL tops."""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path


def check_hash(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="extracted rtl-designs-20 directory")
    root = parser.parse_args().dataset.resolve()
    records = json.loads((root / "manifest.json").read_text())["designs"]
    if len(records) != 20 or len({row["design"] for row in records}) != 20:
        raise ValueError("expected 20 distinct course designs")
    for row in records:
        directory = root / row["design"]
        check_hash(root / row["license_file"], row["license_sha256"])
        for source in row["sources"]:
            check_hash(directory / source["path"], source["sha256"])
        subprocess.run(["iverilog", "-g2012", "-I", ".", "-tnull", "-s", row["top"],
                        *row["compile_units"]], cwd=directory, check=True, timeout=20)
        print(f"{row['design']}: PASS")


if __name__ == "__main__":
    main()
