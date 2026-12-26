"""Exercise the Bash installer inside a disposable checkout and HOME."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "r2g-skills/install.sh"
CATALOG = ("signoff-loop", "def-graph", "eda-install", "rtl-acquire")
RTL = "rtl-acquire"


class SkillInstaller(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.src = self.work / "checkout with spaces/r2g-skills"
        self.project = self.work / "my project"
        self.home = self.work / "home"
        self.codex = self.work / "codex home"
        self.target = self.codex / "skills"
        self.env = {"HOME": str(self.home), "CODEX_HOME": str(self.codex),
                    "PATH": os.environ["PATH"]}
        self.project.mkdir()
        self.home.mkdir()
        for name in CATALOG:
            (self.src / name).mkdir(parents=True)
            (self.src / name / "SKILL.md").write_text(name)
        self.installer = self.src / "install.sh"
        shutil.copy2(SOURCE, self.installer)

    def cli(self, *args, expect=0):
        result = subprocess.run(["bash", self.installer, *args], cwd=self.work, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, expect, f"{args}\n{result.stdout}\n{result.stderr}")
        return result.stdout

    def names(self, path):
        return sorted(file.name for file in path.iterdir())

    def test_list_and_help_do_not_install(self):
        self.assertEqual(self.cli("--list").splitlines(), list(CATALOG))
        self.assertIn("--skill", self.cli("--help"))
        self.assertFalse(self.codex.exists())
        self.assertFalse(self.names(self.home))

    def test_full_default_install_and_selective_uninstall(self):
        self.cli("--user")
        root = self.home / ".claude/skills"
        self.assertEqual(self.names(root), sorted(CATALOG))
        self.cli("--user", "--uninstall", "--skill", RTL)
        self.assertEqual(self.names(root), sorted(set(CATALOG) - {RTL}))
        self.cli("--user", "--uninstall")
        self.assertEqual(self.names(root), [])

    def test_repeat_and_comma_selection_deduplicate(self):
        self.cli("--codex", "--user", "--skill", "rtl-acquire,def-graph", "--skill=rtl-acquire")
        self.assertEqual(self.names(self.target), ["def-graph", RTL])
        self.assertFalse((self.target / RTL).is_symlink())
        (self.src / RTL / "SKILL.md").write_text("v2")
        self.assertEqual((self.target / RTL / "SKILL.md").read_text(), RTL)
        self.cli("--codex", "--user", "--skill", RTL, "--force")
        self.assertEqual((self.target / RTL / "SKILL.md").read_text(), "v2")
        self.assertEqual((self.target / "def-graph/SKILL.md").read_text(), "def-graph")

    def test_project_scopes_and_relative_source_link(self):
        for flag, subdir in ((["--codex"], ".agents"), ([], ".claude")):
            params = [*flag, "--project", self.project, "--src", self.src.relative_to(self.work), "--skill", RTL]
            self.cli(*params, "--link")
            link = self.project / subdir / "skills" / RTL
            self.assertTrue(link.is_symlink())
            self.assertTrue(link.samefile(self.src / RTL))
            self.cli(*params, "--uninstall")
            self.assertFalse(link.is_symlink())
            self.assertTrue((self.src / RTL / "SKILL.md").is_file())
        self.assertFalse(self.target.exists())

    def test_codex_fallback_home(self):
        del self.env["CODEX_HOME"]
        self.cli("--codex", "--skill", RTL)
        self.assertEqual(self.names(self.home / ".codex/skills"), [RTL])

    def test_package_default_and_uninstall_are_scoped(self):
        self.cli("--codex", "--user", "--skill", "def-graph")
        (self.src / "BUNDLED_SKILLS").write_text(RTL + "\n")
        self.assertEqual(self.cli("--list").splitlines(), [RTL])
        self.assertNotIn("eda-install", self.cli("--codex", "--user"))
        self.cli("--codex", "--user", "--uninstall", "--skill", "def-graph", expect=2)
        self.cli("--codex", "--user", "--uninstall")
        self.assertEqual(self.names(self.target), ["def-graph"])

    def test_partial_tree_requires_explicit_selection_or_manifest(self):
        for name in CATALOG:
            if name != RTL:
                shutil.rmtree(self.src / name)
        self.cli("--codex", "--user", expect=2)
        self.assertFalse(self.target.exists())
        self.cli("--codex", "--skill", RTL)
        self.cli("--codex", "--uninstall", expect=2)
        self.assertEqual(self.names(self.target), [RTL])
        (self.src / "BUNDLED_SKILLS").write_text(RTL)  # no trailing newline
        self.cli("--codex", "--uninstall")
        self.cli("--codex")
        self.assertEqual(self.names(self.target), [RTL])

    def test_bad_selection_never_reaches_the_filesystem(self):
        for value in ("", ",", ",rtl-acquire", "rtl-acquire,", "rtl-acquire,,def-graph",
                      "../rtl-acquire", "*", "rtl-acquire,bogus", "rtl-acquire\nother"):
            with self.subTest(value=value):
                self.cli("--codex", "--skill", value, expect=2)
        for option in ("--project", "--src", "--skill"):
            self.cli("--codex", option, expect=2)
        self.assertFalse(self.target.exists())

    def test_malformed_package_cannot_broaden_uninstall(self):
        self.cli("--codex")
        for text in ("", "\n", "rtl-acquire,def-graph", "../home", "rtl-acquire\ninvalid", RTL + "\n" + RTL):
            with self.subTest(text=text):
                (self.src / "BUNDLED_SKILLS").write_text(text)
                self.cli("--uninstall", "--codex", expect=2)
                self.assertEqual(self.names(self.target), sorted(CATALOG))

    def test_conflict_on_second_skill_leaves_first_untouched(self):
        self.cli("--codex", "--skill", "def-graph")
        self.cli("--codex", "--skill", "rtl-acquire,def-graph", expect=1)
        self.assertEqual(self.names(self.target), ["def-graph"])

    def test_source_cannot_be_removed_via_destination_alias(self):
        self.codex.mkdir()
        self.target.symlink_to(self.src, target_is_directory=True)
        for option in ("--uninstall", "--force"):
            self.cli("--codex", "--skill", RTL, option, expect=2)
            self.assertTrue((self.src / RTL / "SKILL.md").is_file())

    def test_failed_second_rename_restores_prior_install_and_link(self):
        self.cli("--codex", "--skill", RTL)
        self.cli("--codex", "--skill", "def-graph", "--link")
        (self.src / RTL / "SKILL.md").write_text("v2")
        # Fail only when publishing def-graph, after the old link was moved aside.
        fake_mv = self.work / "mv"
        fake_mv.write_text(
            '#!/bin/bash\n'
            'if [[ "$2" == */.r2g-install.*/def-graph ]]; then exit 42; fi\n'
            f'exec "{shutil.which("mv")}" "$@"\n'
        )
        fake_mv.chmod(0o755)
        self.env["PATH"] = str(self.work) + os.pathsep + self.env["PATH"]
        self.cli("--codex", "--skill", "rtl-acquire,def-graph", "--force", expect=42)
        self.assertEqual(self.names(self.target), ["def-graph", RTL])
        self.assertEqual((self.target / RTL / "SKILL.md").read_text(), RTL)
        self.assertTrue((self.target / "def-graph").is_symlink())

    def support(self, paths):
        manifest = self.src / "eda-install/references/standalone-support.txt"
        manifest.parent.mkdir(exist_ok=True)
        manifest.write_text("\n".join(paths) + "\n")

    def test_local_eda_support_copies_only_declared_helpers(self):
        declared = ("tools/installer.sh", "r2g-skills/signoff-loop/scripts/flow/check.py")
        self.support(declared)
        for name in (*declared, "tools/private.txt"):
            file = self.src.parent / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(name)
        self.cli("--codex", "--skill", "eda-install")
        self.assertEqual(self.names(self.target), ["eda-install"])
        support = self.target / "eda-install/_support"
        for name in declared:
            self.assertEqual((support / name).read_text(), name)
        self.assertFalse((support / "tools/private.txt").exists())

    def test_eda_link_and_prebundled_copy_need_no_external_files(self):
        self.support(["tools/installer.sh"])
        self.cli("--codex", "--skill", "eda-install", "--link")
        self.assertFalse((self.src / "eda-install/_support").exists())
        path = Path("eda-install/_support/tools/installer.sh")
        (self.src / path.parent).mkdir(parents=True)
        (self.src / path).write_text("packaged")
        self.cli("--codex", "--skill", "eda-install", "--force")
        self.assertEqual((self.target / path).read_text(), "packaged")

    def test_broken_support_does_not_destroy_prior_install(self):
        self.cli("--codex", "--skill", RTL)
        (self.src / RTL / "SKILL.md").write_text("v2")
        (self.src.parent / "tools").mkdir()
        (self.src.parent / "tools/link.sh").symlink_to(self.installer)
        for path in ("tools/missing.sh", "tools/link.sh", "tools/../r2g-skills/install.sh", "r2g-skills/install.sh"):
            with self.subTest(path=path):
                self.support([path])
                self.cli("--codex", "--skill", "rtl-acquire,eda-install", "--force", expect=2)
                self.assertEqual(self.names(self.target), [RTL])
                self.assertEqual((self.target / RTL / "SKILL.md").read_text(), RTL)

    def test_incomplete_zip_cannot_borrow_external_helpers(self):
        (self.src / "BUNDLED_SKILLS").write_text("eda-install\n")
        self.support(["tools/installer.sh"])
        external = self.src.parent / "tools/installer.sh"
        external.parent.mkdir()
        external.write_text("outside the package")
        support = self.src / "eda-install/_support"
        for state in ("absent", "partial", "symlink"):
            if state == "partial":
                (support / "tools").mkdir(parents=True)
            if state == "symlink":
                (support / "tools/installer.sh").symlink_to(external)
            for flags in ([], ["--link"]):
                with self.subTest(state=state, flags=flags):
                    self.cli("--codex", "--user", *flags, expect=2)
                    self.assertEqual(self.names(self.target), [])


if __name__ == "__main__":
    unittest.main()
