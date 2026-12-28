"""Offline checks for stage.py. Run with python3 -B Tools/PrAI/test_stage.py."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import stage
else:
    import stage


def elf(needed=(), imports=(), exports=()):
    """Minimal llvm-readelf output including versioned and weak symbols."""
    rows = ["Class: ELF32", "Data: 2's complement, little endian",
            "Type: DYN (Shared object file)", "Machine: ARM", "Flags: 0x5000400",
            "Description: ARM v7", "TagName: ABI_VFP_args", "Description: AAPCS VFP"]
    rows.extend(f"(NEEDED) Shared library: [{name}]" for name in needed)
    rows.extend(["Symbol table '.dynsym'", "1: 00000000 0 NOTYPE WEAK DEFAULT UND optional"])
    rows.extend(f"{i}: 00000000 0 FUNC GLOBAL DEFAULT UND {name}" for i, name in enumerate(imports, 2))
    rows.extend(f"{i}: 00000100 8 FUNC GLOBAL DEFAULT 12 {name}" for i, name in enumerate(exports, 2 + len(imports)))
    return "\n".join(rows) + "\n"


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.patch = self.runtime / "patch"
        self.controller = self.runtime / "prai-wpe"
        self.engine = self.patch / stage.ENGINE
        self.bundle = self.patch / stage.BUNDLE
        self.provider = self.runtime / "libprovider.so"
        self.files = {
            self.engine: f"(SONAME) Library soname: [{stage.ENGINE}]\n"
                         + elf(["libdep.so"], ["read", "read@V2", "read@V1"], stage.REQUIRED[stage.ENGINE]),
            self.bundle: elf([stage.ENGINE], ["webkit_web_view_get_snapshot"], ["WKBundleInitialize"]),
            self.controller: elf([stage.ENGINE], ["wpe_buffer_shm_get_data"]),
            self.runtime / "libdep.so": elf(["libprovider.so"]),
            self.provider: elf(["libdep.so"], exports=["read@@V2", "read@V1"]),
        }
        for path in self.files:
            if path.parent == self.runtime:
                path.touch()
        self.enterContext(patch.object(stage.subprocess, "check_output",
                                       side_effect=lambda cmd, **kwargs: self.files[cmd[-1]]))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def verify(self):
        stage.verify(self.patch, self.runtime, [self.controller])

    def test_transitive_cycle_with_default_and_legacy_versions(self):
        self.verify()

    def test_nondefault_version_cannot_supply_unversioned_import(self):
        self.files[self.provider] = elf(exports=["read@V2", "read@V1"])
        with self.assertRaisesRegex(ValueError, "1 unresolved imports"):
            self.verify()

    def test_unrelated_library_cannot_supply_missing_version(self):
        self.files[self.provider] = elf(exports=["read@@V2"])
        other = self.runtime / "libother.so"
        other.touch()
        self.files[other] = elf(exports=["read@V1"])
        with self.assertRaisesRegex(ValueError, "read@V1"):
            self.verify()

    def test_missing_transitive_dependency(self):
        self.provider.unlink()
        with self.assertRaisesRegex(ValueError, "Missing flat runtime dependency"):
            self.verify()

    def test_controller_must_link_against_replacement(self):
        self.files[self.controller] = elf([stage.ENGINE], ["removed_api"])
        with self.assertRaisesRegex(ValueError, "removed_api"):
            self.verify()

    def test_lld_hard_float_without_optional_attribute(self):
        self.files[self.bundle] = self.files[self.bundle].replace(
            "TagName: ABI_VFP_args\nDescription: AAPCS VFP\n", "")
        self.verify()

    def test_reject_invalid_replacement(self):
        original = self.files[self.bundle]
        for before, after, reason in [
            ("0x5000400", "0x5000200", "ARMhf"),
            ("AAPCS VFP", "Base AAPCS", "hard-float"),
            ("ARM v7", "ARM v6", "hard-float"),
            ("WKBundleInitialize", "missing", "entry points"),
            (stage.ENGINE, "../" + stage.ENGINE, "flat dependency names"),
            ("Class:", "(RUNPATH) Library runpath: [build]\nClass:", "runtime path"),
            (stage.ENGINE, "libdep.so", "does not depend"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.files[self.bundle] = original.replace(before, after)
                self.verify()


if __name__ == "__main__":
    unittest.main()
