#!/usr/bin/env python3
"""Verify the two WPE replacements against a flat ARMhf runtime and stage a patch.

Use Python 3.11+ and LLVM_BIN pointing to LLVM's bin directory. This performs
static checks only. It never runs a target executable or modifies the runtime.
"""
import argparse
from dataclasses import dataclass
import hashlib
import mmap
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

LLVM = Path(os.environ.get("LLVM_BIN", "/opt/homebrew/opt/llvm@22/bin"))
ENGINE = "libWPEWebKit-2.0.so.1"
BUNDLE = "libWPEInjectedBundle.so"
REQUIRED = {
    ENGINE: {
        "_ZN6WebKit14WebProcessMainEiPPc", "_ZN6WebKit18NetworkProcessMainEiPPc",
        "_ZN6WebKit14GPUProcessMainEiPPc", "webkit_web_view_get_wpe_view",
        "webkit_web_view_get_snapshot", "webkit_web_view_evaluate_javascript",
        "wpe_display_headless_get_type", "wpe_buffer_shm_get_data",
        "wpe_event_pointer_button_new", "jsc_value_is_number",
    },
    BUNDLE: {"WKBundleInitialize"},
}


@dataclass
class ABI:
    needed: set[str]
    imports: set[str]
    exports: set[str]


def inspect(path, *, replacement=False):
    flags = ["--wide", "--file-header", "--dynamic", "--dyn-syms"]
    if replacement:
        flags.extend(["--arch-specific", "--program-headers"])
    text = subprocess.check_output([LLVM / "llvm-readelf", *flags, path], text=True,
                                   env=dict(os.environ, LC_ALL="C"))
    abi = re.search(r"Flags:\s+(0x[\da-fA-F]+)", text)
    if (not abi or int(abi[1], 16) & 0xff000600 != 0x05000400
            or not re.search(r"Class:\s+ELF32\b", text)
            or not re.search(r"Data:.*little endian", text)
            or not re.search(r"Machine:\s+ARM\b", text)
            or not re.search(r"Type:\s+DYN\b", text)):
        raise ValueError(f"{path.name}: expected little-endian ARMhf EABI5 ELF32")
    if replacement:
        # LLD can retain only the attributes of the first startup object.
        # EF_ARM_ABI_FLOAT_HARD was checked on the final ELF above. Reject
        # an explicit incompatible ABI_VFP_args, but permit an absent tag.
        vfp = re.findall(r"TagName: ABI_VFP_args\s+Description: ([^\n]+)", text)
        if (re.search(r"^\s*INTERP\s", text, re.MULTILINE)
                or "Description: ARM v7\n" not in text
                or len(vfp) != text.count("TagName: ABI_VFP_args")
                or any(value.strip() != "AAPCS VFP" for value in vfp)
                or not re.search(r"Type:\s+DYN \(Shared object file\)", text)):
            raise ValueError(f"{path.name}: expected ARMv7 hard-float shared library")
        if re.search(r"\((?:RPATH|RUNPATH|FILTER|AUXILIARY|AUDIT|DEPAUDIT)\)", text):
            raise ValueError(f"{path.name}: unexpected runtime path, rebuild with CMAKE_SKIP_RPATH=ON")
    soname = re.findall(r"\(SONAME\).*?\[(.*?)\]", text)
    if (path.name == ENGINE or soname) and soname != [path.name]:
        raise ValueError(f"{path.name}: incompatible SONAME")
    needed = re.findall(r"\(NEEDED\).*?\[(.*?)\]", text)
    if (len(needed) != text.count("(NEEDED)") or
            any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*", s) for s in needed)):
        raise ValueError(f"{path.name}: expected flat dependency names")
    if "Symbol table '.dynsym'" not in text:
        raise ValueError(f"{path.name}: missing dynamic symbols")
    imports, exports, functions = set(), set(), set()
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 8 or not fields[0].rstrip(":").isdigit():
            continue
        kind, bind, visibility, section, name = fields[3:8]
        if section == "UND":
            if bind == "GLOBAL":  # Undefined weak symbols can legally remain missing.
                imports.add(name)
        elif bind in ("GLOBAL", "WEAK", "UNIQUE") and visibility in ("DEFAULT", "PROTECTED"):
            # foo@@V satisfies foo and foo@V. foo@V satisfies only foo@V.
            exports.add(name.replace("@@", "@"))
            if "@@" in name:
                exports.add(name.partition("@@")[0])
            if kind == "FUNC" and ("@" not in name or "@@" in name):
                functions.add(name.partition("@@")[0])
    if replacement:
        missing = REQUIRED[path.name] - functions
        if missing:
            raise ValueError(f"{path.name}: missing entry points {sorted(missing)}")
    return ABI(set(needed), imports, exports)


def verify(stage, runtime, controllers):
    libraries = {name: inspect(stage / name, replacement=True) for name in REQUIRED}
    if ENGINE not in libraries[BUNDLE].needed:
        raise ValueError(f"{BUNDLE} does not depend on {ENGINE}")

    def resolve(name):
        if name not in libraries:
            dependency = runtime / name
            if dependency.is_symlink() or not dependency.is_file():
                raise ValueError(f"Missing flat runtime dependency {name}")
            libraries[name] = inspect(dependency)
        return libraries[name]

    def check(name, obj):
        pending, seen, missing = obj.needed.copy(), {name}, obj.imports.copy()
        while pending:
            lib = pending.pop()
            seen.add(lib)
            info = resolve(lib)
            pending.update(info.needed - seen)
            missing.difference_update(info.exports)
        if missing:
            raise ValueError(f"{name}: {len(missing)} unresolved imports, including {sorted(missing)[:8]}")
        print(f"{name}: {len(obj.imports)} imports resolved against {len(seen) - 1} libraries")

    for name in REQUIRED:
        check(name, libraries[name])
    for controller in controllers:
        obj = inspect(controller)
        if ENGINE not in obj.needed:
            raise ValueError(f"{controller.name}: expected a WPE controller")
        check(controller.name, obj)
    if not controllers:
        print("Warning: no controller supplied. Use --controller to check its imports.", file=sys.stderr)


def run(args):
    build = args.build.resolve(strict=True)
    runtime = args.runtime.resolve(strict=True)
    out = args.output
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        raise ValueError("Expected a new or empty output directory")
    if any(not (runtime / name).is_file() for name in REQUIRED):
        raise ValueError("Expected the previous flat runtime directory containing both WPE libraries")
    controllers = set(args.controller)
    controllers.update(runtime / n for n in ("prai-wpe", "libprmain.so") if (runtime / n).is_file())
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as scratch:
        stage = Path(scratch) / "patch"
        stage.mkdir()
        sums = []
        for name in sorted(REQUIRED):
            source = (build / "lib" / name).resolve(strict=True)
            if not source.is_relative_to(build) or not source.is_file():
                raise ValueError(f"{name}: expected a regular file in the build tree")
            target = stage / name
            subprocess.run([LLVM / "llvm-strip", "--strip-unneeded", "-o", target, source], check=True)
            target.chmod(0o644)
            with target.open("rb") as stream:
                with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    if any(data.find(s) >= 0 for s in (b"/Users/", b"/Volumes/", b"/opt/homebrew/",
                                                       b"/private/tmp/", os.fsencode(build) + b"/")):
                        print(f"Warning: {name} contains host strings. Map file prefixes before release.",
                              file=sys.stderr)
                    sums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
        verify(stage, runtime, sorted(controllers))
        (stage / "SHA256SUMS").write_text("".join(sums), encoding="ascii")
        stage.rename(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path, help="Ninja build directory with lib/ outputs")
    parser.add_argument("runtime", type=Path, help="existing flat ARMhf library directory")
    parser.add_argument("output", type=Path, help="new or empty patch directory")
    parser.add_argument("--controller", type=Path, action="append", default=[],
                        help="also verify this ARMhf controller, e.g. libprmain.so (repeatable)")
    try:
        run(parser.parse_args())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Staging failed: {error}\n")
