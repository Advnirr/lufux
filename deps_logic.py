import os
import shutil

# a value is one package, or a tuple where a distro splits the tool up
PKG_MAP = {
    "arch": {
        "wimlib-imagex": "wimlib",
        "mkfs.vfat": "dosfstools",
        "mkfs.ntfs": "ntfs-3g",
        "grub-mkimage": "grub"
    },
    "debian": {
        "wimlib-imagex": "wimtools",
        "mkfs.vfat": "dosfstools",
        "mkfs.ntfs": "ntfs-3g",
        # grub-mkimage is in grub-common, the BIOS modules in grub-pc-bin;
        # neither installs a bootloader onto this machine, unlike grub-pc
        "grub-mkimage": ("grub-common", "grub-pc-bin")
    },
    "fedora": {
        "wimlib-imagex": "wimlib-utils",
        "mkfs.vfat": "dosfstools",
        "mkfs.ntfs": "ntfsprogs",
        "grub-mkimage": ("grub2-tools", "grub2-pc-modules")
    }
}

# mkfs.* live in sbin, which is not on a normal user's PATH on Debian
SEARCH_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/usr/local/bin", "/usr/local/sbin")

# grub-mkimage alone is not enough: a UEFI-only GRUB install has the command
# but not the i386-pc modules, and it would fail only after the drive is wiped.
# /app is the Flatpak's own GRUB.
GRUB_BIOS_DIRS = (
    "/app/lib/grub/i386-pc",
    "/usr/lib/grub/i386-pc",
    "/usr/lib/grub2/i386-pc",
    "/usr/share/grub2/i386-pc",
)
GRUB_BIOS_FILES = (
    "boot.img",
    "biosdisk.mod",
    "part_msdos.mod",
    "ntfs.mod",
    "ntldr.mod",
)
GRUB_BIOS_MODULES = tuple(
    os.path.join(d, f) for d in GRUB_BIOS_DIRS for f in GRUB_BIOS_FILES
)


def in_flatpak():
    return os.path.exists("/.flatpak-info")


def find_cmd(name):
    found = shutil.which(name)
    if found and not os.path.isdir(found):
        return found
    for d in SEARCH_DIRS:
        p = os.path.join(d, name)
        if not os.path.isdir(p) and os.access(p, os.X_OK):
            return p
    return None


def _have_cmd(name):
    return bool(find_cmd(name))


def find_grub_bios_dir():
    for d in GRUB_BIOS_DIRS:
        if all(os.path.isfile(os.path.join(d, f)) for f in GRUB_BIOS_FILES):
            return d
    return None


def _have_bios_grub():
    return ((_have_cmd("grub-mkimage") or _have_cmd("grub2-mkimage"))
            and find_grub_bios_dir() is not None)


def check_dependencies(windows=True, bios_boot=False):
    """Tools of ours the mode needs. mkfs is udisks' business, asked separately."""
    # the dd path goes through udisks and runs nothing of ours
    if not windows:
        return []
    # MBR media needs GRUB's images, the rest wimlib
    if bios_boot:
        return [] if _have_bios_grub() else ["grub-mkimage"]
    return [] if _have_cmd("wimlib-imagex") else ["wimlib-imagex"]


def _os_release_paths():
    if in_flatpak():
        return ("/run/host/os-release", "/etc/os-release", "/usr/lib/os-release")
    return ("/etc/os-release", "/usr/lib/os-release")


def get_distro_info():
    os_id = ""
    id_like = ""
    distro_name = "Unknown Linux"

    for path in _os_release_paths():
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    val = val.strip().strip("\"'")
                    if key == "ID":
                        os_id = val.lower()
                    elif key == "ID_LIKE":
                        id_like = val
                    elif key == "PRETTY_NAME" and val:
                        distro_name = val
        except OSError:
            continue
        break

    base = "unknown"
    if os_id in ("arch", "cachyos", "manjaro", "endeavouros"):
        base = "arch"
    elif os_id in ("debian", "ubuntu", "linuxmint", "pop"):
        base = "debian"
    elif os_id in ("fedora", "rhel"):
        base = "fedora"

    if base == "unknown" and id_like:
        like_tokens = set(id_like.lower().split())
        if "arch" in like_tokens:
            base = "arch"
        elif "debian" in like_tokens or "ubuntu" in like_tokens:
            base = "debian"
        elif "fedora" in like_tokens or "rhel" in like_tokens:
            base = "fedora"

    if base == "unknown":
        etc = "/run/host/etc" if in_flatpak() else "/etc"
        if os.path.exists(os.path.join(etc, "arch-release")):
            base = "arch"
        elif os.path.exists(os.path.join(etc, "debian_version")):
            base = "debian"
        elif os.path.exists(os.path.join(etc, "fedora-release")):
            base = "fedora"

    return base, distro_name


def missing_packages(missing_cmds, base=None):
    if base is None:
        base, _ = get_distro_info()
    pkg_map = PKG_MAP.get(base)
    if not pkg_map:
        return []
    packages = set()
    for cmd in missing_cmds:
        pkg = pkg_map.get(cmd)
        if pkg:
            packages.update((pkg,) if isinstance(pkg, str) else pkg)
    return sorted(packages)


def get_install_cmd(missing_cmds):
    # list of argv lists (no shell), so package names can't be injected
    base, _ = get_distro_info()
    if base == "unknown":
        return None

    packages = missing_packages(missing_cmds, base=base)
    if not packages:
        return None

    if base == "arch":
        return [["pkexec", "pacman", "-S", "--noconfirm", *packages]]
    elif base == "debian":
        return [
            ["pkexec", "apt-get", "update"],
            ["pkexec", "apt-get", "install", "-y", *packages],
        ]
    elif base == "fedora":
        return [["pkexec", "dnf", "install", "-y", *packages]]

    return None


def can_run_install_cmd(cmd):
    if not cmd or in_flatpak() or not find_cmd("pkexec"):
        return False
    return all(len(step) >= 2 and bool(find_cmd(step[1])) for step in cmd)
