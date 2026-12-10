#!/bin/sh
# Copies lufux into DESTDIR (under PREFIX, default /usr).
# Needs msgfmt (gettext) for the translations.
set -eu
umask 022

root="${1:?usage: install.sh DESTDIR [SRCDIR]}"
root="${root%/}"
prefix="${PREFIX:-/usr}"
prefix="${prefix%/}"
src="${2:-${SRCDIR:-$(dirname "$(dirname "$(readlink -f "$0")")")}}"
share="$root$prefix/share"
bin="$root$prefix/bin"

install -Dm644 "$src/main.py" "$share/lufux/main.py"
for module in "$src"/*_logic.py "$src/i18n.py"; do
    install -Dm644 "$module" "$share/lufux/${module##*/}"
done
install -d "$bin"
cat > "$bin/lufux" <<EOF
#!/bin/sh
exec /usr/bin/python3 $prefix/share/lufux/main.py "\$@"
EOF
chmod 0755 "$bin/lufux"

for po in "$src"/po/*.po; do
    lang=$(basename "$po" .po)
    install -d "$share/locale/$lang/LC_MESSAGES"
    msgfmt --check -o "$share/locale/$lang/LC_MESSAGES/lufux.mo" "$po"
    chmod 0644 "$share/locale/$lang/LC_MESSAGES/lufux.mo"
done
install -Dm644 "$src/io.github.Advnirr.Lufux.desktop" \
    "$share/applications/io.github.Advnirr.Lufux.desktop"
install -Dm644 "$src/io.github.Advnirr.Lufux.metainfo.xml" "$share/metainfo/io.github.Advnirr.Lufux.metainfo.xml"
install -Dm644 "$src/lufux.svg" "$share/icons/hicolor/scalable/apps/io.github.Advnirr.Lufux.svg"
