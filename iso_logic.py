"""What system an ISO holds, from its volume label and file name."""
import os
import re

# the ISO9660 primary volume descriptor: sector 16, label at byte 40
SECTOR = 2048
PVD_OFFSET = 16 * SECTOR
MAX_VD = 32

# (pattern, name); first match wins, so flavours go first
KNOWN = [
    (r"kubuntu", "Kubuntu"),
    (r"xubuntu", "Xubuntu"),
    (r"lubuntu", "Lubuntu"),
    (r"ubuntu", "Ubuntu"),
    (r"cachyos", "CachyOS"),
    (r"endeavouros", "EndeavourOS"),
    (r"manjaro", "Manjaro"),
    (r"garuda", "Garuda Linux"),
    (r"(^|[^a-z])arch", "Arch Linux"),
    (r"fedora", "Fedora"),
    (r"debian", "Debian"),
    (r"mint", "Linux Mint"),
    (r"pop[-_ ]?os", "Pop!_OS"),
    (r"opensuse|suse", "openSUSE"),
    (r"alpine", "Alpine Linux"),
    (r"nixos", "NixOS"),
    (r"kali", "Kali Linux"),
    (r"elementary", "elementary OS"),
    (r"zorin", "Zorin OS"),
    (r"gentoo", "Gentoo"),
    (r"void", "Void Linux"),
    (r"rocky", "Rocky Linux"),
    (r"alma", "AlmaLinux"),
    (r"centos", "CentOS"),
    (r"tails", "Tails"),
    (r"proxmox", "Proxmox"),
]

_NOISE_RE = re.compile(
    r"(?<![a-z0-9])(?:x86_64|x86-64|amd64|arm64|aarch64|i[3-6]86|ppc64le|s390x|riscv64|"
    r"64-?bit|32-?bit|(?:cd|dvd|disc|disk)[-_ ]?\d+)(?![a-z0-9])"
)
_VERSION_RE = re.compile(
    r"(?<![a-z0-9.])(\d+(?:\.\d+)+)(?![\d.])|(?<![a-z0-9.])(\d{1,2})(?![a-z0-9]|\.\d)"
)


def volume_label(path):
    """The ISO9660 volume label, "" when there is none."""
    fallback = ""
    try:
        with open(path, "rb") as f:
            f.seek(PVD_OFFSET)
            for i in range(MAX_VD):
                vd = f.read(SECTOR)
                if len(vd) < 72 or vd[1:6] != b"CD001" or vd[0] == 255:
                    break
                if vd[0] == 1:
                    return vd[40:72].decode("latin-1").strip(" \t\r\n\x00")
                if i == 0 and vd[0] == 0 and not any(vd[7:39]):
                    fallback = vd[40:72].decode("latin-1").strip(" \t\r\n\x00")
    except OSError:
        return ""
    return fallback


def identify(label, filename):
    """The system's name, with its version when the label or file name has one.

    An unknown system is named by its label, or its file name without one.
    """
    stem = os.path.splitext(filename)[0]
    text = f"{label} {stem}".lower()
    cleaned = _NOISE_RE.sub(" ", text)
    for pattern, name in KNOWN:
        match = re.search(pattern, cleaned)
        if match:
            ver = _VERSION_RE.search(cleaned[match.end():]) or _VERSION_RE.search(cleaned)
            if ver:
                return f"{name} {ver.group(1) or ver.group(2)}"
            return name
    return label or stem


def windows_name(editions):
    """"Windows 11" or "Windows Server 2025" out of the edition names, plain "Windows" if none says."""
    for _, name, _ in editions:
        match = re.search(r"Windows (?:Server )?\d+", name)
        if match:
            return match.group()
    return "Windows"


# A current Windows ISO keeps its real tree in UDF and leaves only a README on
# the ISO9660 side, and libarchive cannot read UDF, so the raw image is
# searched. ISO9660 holds names as plain bytes, UDF as UTF-16BE, one path
# component per record, so the markers are single components.
ISO_WINDOWS_STRONG = ("install.wim", "install.esd", "boot.wim")
ISO_WINDOWS_WEAK = ("bootmgr.efi",)
ISO_WINDOWS = ISO_WINDOWS_STRONG + ISO_WINDOWS_WEAK
ISO_LINUX = ("isolinux", "casper", "vmlinuz", "initrd.img", "grub.cfg")
# names live in the volume metadata near the front (630 KB in on the ISO this
# was built against); this bound is what an unrecognised image costs
ISO_SCAN = 64 << 20
ISO_CHUNK = 4 << 20


def _compile_markers(names):
    parts = []
    for name in names:
        raw = name.encode("ascii")
        parts.append(re.escape(raw))
        parts.append(b"".join(b"\x00" + re.escape(bytes([b])) for b in raw))
    return re.compile(b"|".join(parts), re.IGNORECASE)


_WIN_STRONG_RE = _compile_markers(ISO_WINDOWS_STRONG)
_WIN_WEAK_RE = _compile_markers(ISO_WINDOWS_WEAK)
_LINUX_RE = _compile_markers(ISO_LINUX)


def iso_kind(path):
    """0 for Windows, 1 for Linux, 2 for anything else, in one pass.

    A strong Windows marker anywhere wins over Linux; a weak Windows marker
    (bootmgr.efi) only counts as Windows when no Linux marker is present.
    """
    linux = False
    win_weak = False
    try:
        with open(path, "rb") as f:
            carry = b""
            read = 0
            while read < ISO_SCAN:
                buf = f.read(ISO_CHUNK)
                if not buf:
                    break
                read += len(buf)
                window = carry + buf
                if _WIN_STRONG_RE.search(window):
                    return 0
                if not win_weak and _WIN_WEAK_RE.search(window):
                    win_weak = True
                if not linux and _LINUX_RE.search(window):
                    linux = True
                # a name can straddle two chunks
                carry = window[-64:]
    except OSError:
        pass
    if linux:
        return 1
    if win_weak:
        return 0
    return 2
