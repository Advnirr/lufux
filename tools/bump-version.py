#!/usr/bin/env python3
"""Set the version everywhere it is written: bump-version.py 1.3.7

It lives in main.py, the PKGBUILD, the RPM spec, the Debian control file and
both READMEs. tests/test_version.py fails when they disagree.

What this does not touch, because it lives outside the repo: the AUR package,
whose pkgver() derives from the git tag. Tag and release first, then update it.
"""
import hashlib
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# file, pattern with the version as its one group
EDITS = [
    ("main.py", r'^APP_VERSION = "([\d.]+)"'),
    ("PKGBUILD", r"^pkgver=([\d.]+)"),
    ("packaging/lufux.spec", r"^Version:\s+([\d.]+)"),
    ("packaging/deb/control", r"^Version: ([\d.]+)"),
    ("README.md", r"badge/release-v([\d.]+)--stable"),
    ("README_ru.md", r"badge/release-v([\d.]+)--stable"),
]

PKGREL_RE = re.compile(r"^pkgrel=(\d+)", re.MULTILINE)
SPEC_RELEASE_RE = re.compile(r"^Release:\s+(\d+)", re.MULTILINE)
SOURCE_ARRAY_RE = re.compile(r"^source=\((.*?)\)", re.MULTILINE | re.DOTALL)
SUMS_ARRAY_RE = re.compile(r"^sha256sums=\((.*?)\)", re.MULTILINE | re.DOTALL)


def format_sha256sums(sums):
    lines = [f"sha256sums=('{sums[0]}'"]
    for digest in sums[1:]:
        lines.append(f"            '{digest}'")
    lines[-1] += ")"
    return "\n".join(lines)


def main(argv):
    if len(argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", argv[1]):
        raise SystemExit("usage: bump-version.py X.Y.Z")
    version = argv[1]

    # Phase 1: validate every file and regex match in memory before writing anything.
    originals = {}
    updated = {}
    status = []

    for name, pattern in EDITS:
        path = os.path.join(ROOT, name)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        originals[name] = text
        match = re.search(pattern, text, re.MULTILINE)
        if not match:
            raise SystemExit(f"{name}: no version to replace, pattern changed?")
        old_ver = match.group(1)
        if old_ver == version:
            updated[name] = text
            status.append(f"{name}: already {version}")
        else:
            updated[name] = text[:match.start(1)] + version + text[match.end(1):]
            status.append(f"{name}: {old_ver} -> {version}")

    pkgbuild = updated["PKGBUILD"]
    pkgrel_match = PKGREL_RE.search(pkgbuild)
    if not pkgrel_match:
        raise SystemExit("PKGBUILD: no pkgrel to replace, pattern changed?")
    if pkgbuild != originals["PKGBUILD"] and pkgrel_match.group(1) != "1":
        pkgbuild = pkgbuild[:pkgrel_match.start(1)] + "1" + pkgbuild[pkgrel_match.end(1):]
        updated["PKGBUILD"] = pkgbuild

    spec = updated["packaging/lufux.spec"]
    rel_match = SPEC_RELEASE_RE.search(spec)
    if not rel_match:
        raise SystemExit("packaging/lufux.spec: no Release to replace, pattern changed?")
    if spec != originals["packaging/lufux.spec"] and rel_match.group(1) != "1":
        spec = spec[:rel_match.start(1)] + "1" + spec[rel_match.end(1):]
        updated["packaging/lufux.spec"] = spec

    source_match = SOURCE_ARRAY_RE.search(pkgbuild)
    sums_match = SUMS_ARRAY_RE.search(pkgbuild)
    if not source_match or not sums_match:
        raise SystemExit("PKGBUILD: missing source=() or sha256sums=() array")
    sources = re.findall(r"""["']([^"']+)["']""", source_match.group(1))
    if not sources:
        raise SystemExit("PKGBUILD: source=() is empty")

    new_sums = []
    for src in sources:
        if src in updated:
            data = updated[src].encode("utf-8")
        else:
            src_path = os.path.join(ROOT, src)
            if not os.path.isfile(src_path):
                raise SystemExit(f"PKGBUILD: source file not found: {src}")
            with open(src_path, "rb") as f:
                data = f.read()
        new_sums.append(hashlib.sha256(data).hexdigest())

    new_sums_block = format_sha256sums(new_sums)
    pkgbuild_with_sums = (
        pkgbuild[:sums_match.start()] + new_sums_block + pkgbuild[sums_match.end():]
    )
    if pkgbuild_with_sums != pkgbuild:
        updated["PKGBUILD"] = pkgbuild_with_sums
        status.append("PKGBUILD: updated sha256sums")

    # Phase 2: write all changed files now that validation succeeded.
    for name, _ in EDITS:
        if updated[name] != originals[name]:
            path = os.path.join(ROOT, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(updated[name])

    for line in status:
        print(line)

    print(
        f"\nStill to do by hand: add a <release> entry to io.github.Advnirr.Lufux.metainfo.xml, "
        f"update the %changelog in packaging/lufux.spec, create the tag v{version}-stable, "
        f"publish the GitHub release, and update the AUR clone."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
