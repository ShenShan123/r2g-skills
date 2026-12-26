"""Exercise shipped files after extracting and installing each ZIP in isolation."""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("package_skills", ROOT / "tools/package_skills.py")
pkg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pkg)


class Packages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory(prefix="r2g package ")
        cls.addClassCleanup(work.cleanup)
        cls.workspace = Path(work.name)
        cls.output = cls.workspace / "zips"
        pkg.build(ROOT, cls.output, list(pkg.SKILLS))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.workspace)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(HOME=tmp.name, PATH="/usr/bin:/bin", USER="fixture", R2G_IGNORE_ENV_LOCAL="1",
                        R2G_ACQUIRE_ROOT=str(self.home / "corpus"))

    def command(self, *args, expected=0):
        proc = subprocess.run(args, env=self.env, cwd=self.home, text=True, capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)
        return proc.stdout

    def install(self, name):
        path = self.output / f"r2g-{name}.zip"
        self.command("unzip", "-q", path)
        installer = self.home / f"r2g-{name}/install.sh"
        self.assertEqual(self.command("bash", installer, "--list").strip(), name)
        self.command("bash", installer, "--codex", "--user")
        dest = self.home / ".codex/skills"
        self.assertEqual([p.name for p in dest.iterdir()], [name])
        # The installed copy must work even after deleting the extracted ZIP.
        shutil.rmtree(installer.parent)
        return dest / name

    def test_only_requested_runtime_and_reproducible_archives(self):
        for name in pkg.SKILLS:
            with self.subTest(name=name):
                file = self.output / f"r2g-{name}.zip"
                self.assertEqual(file.with_suffix(".zip.sha256").read_text(),
                                 f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.name}\n")
                with zipfile.ZipFile(file) as z:
                    self.assertIsNone(z.testzip())
                    prefix = f"r2g-{name}/"
                    self.assertEqual(z.read(prefix + "BUNDLED_SKILLS"), (name+"\n").encode())
                    self.assertEqual(z.read(prefix + "LICENSE"), (ROOT/"LICENSE").read_bytes())
                    self.assertTrue(z.getinfo(prefix + "install.sh").external_attr >> 16 & 0o111)
                    self.assertIn(prefix + name + "/SKILL.md", z.namelist())
                    for n in z.namelist():
                        self.assertTrue(n.startswith(prefix))
                        parts = Path(n).parts
                        if len(parts) > 2:
                            self.assertEqual(parts[1], name)
                        self.assertFalse(set(parts) & {"..", "env.local.sh", ".git", "tests", "__pycache__"})
                        if n.endswith(".sqlite"):
                            self.assertEqual(n, "r2g-signoff-loop/signoff-loop/knowledge/knowledge.sqlite")
                            seed = subprocess.check_output(["git", "show", "HEAD:r2g-skills/signoff-loop/knowledge/knowledge.sqlite"], cwd=ROOT)
                            self.assertEqual(z.read(n), seed)
                out = self.home / name
                pkg.build(ROOT, out, [name])
                self.assertEqual(file.read_bytes(), (out / file.name).read_bytes())
                self.assertEqual(len(list(out.iterdir())), 2)

    def test_commit_mode_ignores_worktree_and_private_data(self):
        # Build an isolated snapshot with git write-tree. No commits or user config.
        for f in ("LICENSE", "r2g-skills/install.sh"):
            path = self.home / f
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT/f, path)
        skill = self.home / "r2g-skills/rtl-acquire"
        skill.mkdir()
        (skill/"SKILL.md").write_text("published")
        self.command("git", "init", "-q")
        self.command("git", "add", "LICENSE", "r2g-skills")
        tree = self.command("git", "write-tree").strip()
        (skill/"SKILL.md").write_text("changed")
        (skill/"env.local.sh").write_text("private")
        files = pkg.read_sources(self.home, ["rtl-acquire"], True, tree)
        self.assertEqual(files["r2g-skills/rtl-acquire/SKILL.md"][0], b"published")
        self.assertNotIn("r2g-skills/rtl-acquire/env.local.sh", files)
        (skill/"SKILL.md").unlink()
        (skill/"SKILL.md").symlink_to(skill/"env.local.sh")
        with self.assertRaises(ValueError):
            pkg.read_sources(self.home, ["rtl-acquire"], False, tree)

    def test_bad_selection_does_not_replace_existing_packages(self):
        existing = self.home / "r2g-rtl-acquire.zip"
        existing.write_bytes(b"old")
        with self.assertRaises(ValueError):
            pkg.build(ROOT, self.home, ["rtl-acquire", "../other"])
        self.assertEqual(existing.read_bytes(), b"old")

    def test_rtl_search_and_testbench_filter_without_other_skills(self):
        scripts = self.install("rtl-acquire") / "scripts/acquire"
        self.command(sys.executable, "-ISB", scripts/"discover_repo_manifest_candidates.py", "--help")
        repo = self.home / "downloads/fixture"
        (repo/"rtl").mkdir(parents=True)
        (repo/"tb").mkdir()
        for name in ("alpha_controller", "beta_controller"):
            body = "\n".join(f" wire pin_{i};" for i in range(60))
            (repo/f"rtl/{name}.v").write_text(f"module {name}(input clk, output q);\n{body}\nassign q = clk;\nendmodule\n")
        (repo/"tb/alpha_controller_tb.v").write_text(
            "module alpha_controller_tb; reg clk; wire q;\n alpha_controller dut(.clk(clk), .q(q));\n initial $finish;\nendmodule\n")
        self.command(sys.executable, "-ISB", scripts/"discover_download_candidates.py",
                     "--downloads-root", repo.parent, "--no-sync-upstream", "--min-rtl-loc", "50",
                     "--macros", "none", "--testbench", "required", "--out-csv", self.home/"matches.csv",
                     "--scan-state-json", self.home/"scan.json")
        with (self.home/"matches.csv").open() as f:
            row, = csv.DictReader(f)
        self.assertEqual((row["expected_top"], row["has_testbench"]), ("alpha_controller", "yes"))
        with (self.home/"matches_filtered.csv").open() as f:
            rejected, = csv.DictReader(f)
        self.assertEqual(rejected["expected_top"], "beta_controller")
        self.assertIn("testbench", rejected["filter_reason"])

    def test_eda_install_packaged_helpers(self):
        skill = self.install("eda-install")
        self.command("bash", skill/"bootstrap.sh", "--help")
        helpers = (skill/"references/standalone-support.txt").read_text().splitlines()
        self.assertTrue(helpers)
        for helper in helpers:
            self.assertEqual((skill/"_support"/helper).read_bytes(), (ROOT/helper).read_bytes())
        self.assertFalse(list((skill/"_support").rglob("SKILL.md")))

    def test_signoff_recipe_without_agent(self):
        skill = self.install("signoff-loop")
        result = self.command(sys.executable, "-ISB", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
import diagnose_signoff_fix as d
r = d.build_plan(dict(status="fail", total_violations=1, categories={"M5.S.4": {"count": 1}}),
                 {}, {"PLATFORM": "asap7"}, check="drc")
print(r["strategies"][0]["id"])
""", skill/"scripts/reports")
        self.assertEqual(result.strip(), "asap7_upper_metal_skip")

    def test_def_graph_gate_refuses_unsigned_project(self):
        skill = self.install("def-graph")
        project = self.home/"unsigned"
        project.mkdir()
        self.command(sys.executable, "-ISB", skill/"scripts/flow/signoff_gate.py",
                     project, "--mode", "enforce", expected=3)
        gate = json.loads((project/"reports/signoff_gate.json").read_text())
        self.assertTrue(gate["blockers"])


if __name__ == "__main__":
    unittest.main()
