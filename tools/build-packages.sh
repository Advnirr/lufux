#!/bin/sh
# Builds the .deb and the .rpm into dist/: build-packages.sh [deb] [rpm]
# Needs dpkg-deb and rpmbuild. Uses the working tree, not a tag.
set -eu

root=$(dirname "$(dirname "$(readlink -f "$0")")")
version=$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$root/main.py")
: "${version:?failed to read APP_VERSION}"
deb_ver=$(sed -n 's/^Version: //p' "$root/packaging/deb/control")
rpm_ver=$(sed -n 's/^Version:[[:space:]]*//p' "$root/packaging/lufux.spec")
if [ "$deb_ver" != "$version" ] || [ "$rpm_ver" != "$version" ]; then
    echo "version mismatch: main.py=$version deb=$deb_ver rpm=$rpm_ver" >&2
    exit 1
fi
dist="$root/dist"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$dist"

build_deb() {
    stage="$work/deb"
    sh "$root/packaging/install.sh" "$stage"
    install -Dm644 "$root/packaging/deb/copyright" "$stage/usr/share/doc/lufux/copyright"
    install -d "$stage/DEBIAN"
    size=$(du -sk --exclude=DEBIAN "$stage" | cut -f1)
    awk -v size="$size" '
        !inserted && /^Description:/ { print "Installed-Size: " size; inserted = 1 }
        { print }
        END { if (!inserted) print "Installed-Size: " size }
    ' "$root/packaging/deb/control" > "$stage/DEBIAN/control"
    chmod 0644 "$stage/DEBIAN/control"
    dpkg-deb --root-owner-group --build "$stage" "$dist/lufux_${version}_all.deb"
}

build_rpm() {
    top="$work/rpm"
    mkdir -p "$top/SOURCES"
    # named like GitHub's tarball of the tag, which Source0 points to
    (cd "$root" && tar -czf "$top/SOURCES/v$version-stable.tar.gz" \
        --transform "s|^|lufux-$version-stable/|" \
        main.py i18n.py *_logic.py po io.github.Advnirr.Lufux.desktop io.github.Advnirr.Lufux.metainfo.xml lufux.svg \
        LICENSE README.md packaging/install.sh)
    rpmbuild -bb --define "_topdir $top" "$root/packaging/lufux.spec"
    cp "$top"/RPMS/noarch/*.rpm "$dist/"
}

[ $# -gt 0 ] || set -- deb rpm
for kind in "$@"; do
    case $kind in
        deb) build_deb ;;
        rpm) build_rpm ;;
        *) echo "usage: build-packages.sh [deb] [rpm]" >&2; exit 2 ;;
    esac
done
ls -l "$dist"
