#!/usr/bin/env python3
"""Stage a pinned Debian armhf build sysroot without running target binaries.

Requires Python 3.11+, curl and bsdtar. Each row is name, SHA-256 and a
path relative to https://deb.debian.org/debian/. The lock comes from the
verified sid index and the browser's existing runtime pins. Only use
trusted lock files. No dpkg maintainer scripts or executables run.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
MIRRORS = ("https://deb.debian.org/debian/", "https://ftp.debian.org/debian/")


def valid(source, digest):
    if not source.is_file():
        return False
    with source.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def fetch(row, cache):
    name, digest, path = row.split()
    if (not re.fullmatch(r"[a-z0-9][a-z0-9.+-]*", name)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not re.fullmatch(r"pool/main/[a-zA-Z0-9/_.+~-]+_(armhf|all)\.deb", path)
            or ".." in path):
        raise ValueError(f"Invalid armhf package record: {row}")
    output = cache / (name + ".deb")
    if valid(output, digest):
        return output
    for mirror in MIRRORS:
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            local = Path(tmp) / "download.deb"
            result = subprocess.run(["curl", "--proto", "=https", "--retry", "2",
                                     "--max-time", "90", "-fsSL", mirror + path, "-o", local])
            if not result.returncode and valid(local, digest):
                local.replace(output)
                return output
    raise ValueError(f"Could not retrieve verified package {path}")


def unpack(path, root):
    skip = ["./usr/share/doc", "./usr/share/locale", "./usr/share/man", "./usr/bin", "./etc"]
    with subprocess.Popen(["bsdtar", "-xOf", path, "data.tar.*"], stdout=subprocess.PIPE) as data:
        subprocess.run(["bsdtar", "-xf", "-", "-C", root, "--no-same-owner",
                        "--no-same-permissions", *("--exclude=" + p for p in skip)],
                       stdin=data.stdout, check=True)
    if data.returncode:
        raise ValueError(f"Archive read failed for {path}")


def stage(root, cache, lock):
    root.mkdir(parents=True)
    cache.mkdir(parents=True, exist_ok=True)
    rows = lock.read_text(encoding="ascii").splitlines()
    if len(set(row.split()[0] for row in rows)) != len(rows):
        raise ValueError("Duplicate package name in lock")
    with ThreadPoolExecutor(8) as pool:
        for i, path in enumerate(pool.map(lambda row: fetch(row, cache), rows), 1):
            unpack(path, root)
            if not i % 20:
                print(f"{i}/{len(rows)} packages staged", flush=True)
    # Debian merged /usr. Relative links keep the tree relocatable.
    (root / "lib").symlink_to("usr/lib")
    # Ninja normalizes Clang's lib/../include entries in dependency files.
    # Resolve both forms to the same headers for incremental builds.
    (root / "include").symlink_to("usr/include")
    for p in (root / "usr").rglob("*"):
        if p.is_symlink() and p.readlink().is_absolute():
            target = root / p.readlink().relative_to("/")
            p.unlink()
            p.symlink_to(os.path.relpath(target, p.parent))
    print(f"Staged {len(rows)} verified packages at {root}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=HERE / "root")
    parser.add_argument("--cache", type=Path, default=HERE / "archives")
    parser.add_argument("--lock", type=Path, default=HERE / "armhf.lock")
    args = parser.parse_args()
    stage(args.directory.resolve(), args.cache.resolve(), args.lock.resolve())
