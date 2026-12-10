import codecs
import os
import re
import select
import shutil
import struct
import subprocess  # nosec B404 - argv lists only, run as the user
import tempfile

from gi.repository import GLib

import deps_logic
from i18n import _
from udisks_logic import (FILESYSTEM, NO_OPTIONS, bus, call, make_volume, mount,
                          mounted_iso, open_device, require_drive, resolve, unmount, unmount_all)

def get_locale_dict():
    return {
        "prep": _("Preparing drive..."),
        "copy_base": _("Copying base files..."),
        "copy_wim": _("Directly copying WIM..."),
        "split_wim": _("Splitting WIM image..."),
        "conv_lzx": _("Converting to LZX (Solid archive)..."),
        "grub": _("Installing the Legacy BIOS bootloader (GRUB)..."),
        "sync": _("Syncing I/O (sync)..."),
        "no_space": _("Not enough space in {dir} to repack the image"),
    }

CHUNK = 4 << 20
SYNC_EVERY = 64 << 20
# FAT32 holds files up to 4 GiB - 1; the script splits from 4 GB, as it did
SPLIT_FROM = 4_000_000_000
SPLIT_MB = "3800"
WIM_NAMES = ("sources/install.wim", "sources/install.esd")
# "Splitting WIM: 60 MiB of 4107 MiB (1%) written",
# "Extracting file data: 3 GiB of 11 GiB (27%) done"
WIM_PROGRESS = re.compile(r"(\d+) (\w*B) of (\d+) (\w*B)")
WIM_UNITS = {"B": 0, "KiB": 10, "MiB": 20, "GiB": 30, "TiB": 40}
# wimlib cannot split a solid ESD and says so with this code
WIMLIB_ERR_SOLID = 68


class Stopped(Exception):
    pass


def _copy_file(src, dst, advance, stopped):
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        unsynced = 0
        while chunk := fi.read(CHUNK):
            if stopped():
                raise Stopped
            fo.write(chunk)
            unsynced += len(chunk)
            # otherwise install.wim lands in the page cache, the bar shows 100%
            # long before the drive has it, and a cancel waits minutes
            if unsynced >= SYNC_EVERY:
                fo.flush()
                os.fdatasync(fo.fileno())
                unsynced = 0
            advance(len(chunk))
        fo.flush()
        os.fsync(fo.fileno())


def find_wim_image(root):
    """Find sources/install.wim or sources/install.esd case-insensitively, or None."""
    try:
        entries = os.listdir(root)
    except OSError:
        return None
    sources_dir = None
    for entry in entries:
        if entry.lower() == "sources":
            candidate = os.path.join(root, entry)
            if os.path.isdir(candidate) and not os.path.islink(candidate):
                sources_dir = candidate
                break
    if not sources_dir:
        return None
    try:
        src_entries = os.listdir(sources_dir)
    except OSError:
        return None
    by_lower = {e.lower(): os.path.join(sources_dir, e) for e in src_entries}
    for target in ("install.wim", "install.esd"):
        path = by_lower.get(target)
        if path and os.path.isfile(path) and not os.path.islink(path):
            return path
    return None


def _copy_tree(src, dst, skip, progress, stopped):
    files = []
    for root, dirs, names in os.walk(src):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        rel = os.path.relpath(root, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for name in names:
            full_src = os.path.join(root, name)
            if os.path.islink(full_src):
                continue
            path = os.path.normpath(os.path.join(rel, name))
            if path.lower() not in skip:
                files.append(path)
    total = sum(os.path.getsize(os.path.join(src, f)) for f in files) or 1
    done = 0

    def advance(n):
        nonlocal done
        done += n
        progress(done, total)

    for f in files:
        _copy_file(os.path.join(src, f), os.path.join(dst, f), advance, stopped)


def _wimlib(args, progress, stopped, allow_solid=False):
    """Run wimlib-imagex as the user. Its return code, or Stopped."""
    wimlib = deps_logic.find_cmd("wimlib-imagex") or "wimlib-imagex"
    tail = []
    with subprocess.Popen([wimlib, *args], stdout=subprocess.PIPE,  # nosec B603
                          stderr=subprocess.STDOUT) as proc:
        fd = proc.stdout.fileno()
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""

        def handle_line(line):
            nonlocal tail
            match = WIM_PROGRESS.search(line)
            if match and {match.group(2), match.group(4)} <= WIM_UNITS.keys():
                progress(int(match.group(1)) << WIM_UNITS[match.group(2)],
                         max(int(match.group(3)) << WIM_UNITS[match.group(4)], 1))
            elif line.strip():
                tail = (tail + [line.strip()])[-5:]

        try:
            while True:
                if stopped():
                    raise Stopped
                ready, _, _ = select.select([fd], [], [], 0.2)
                if not ready:
                    if proc.poll() is not None:
                        data = os.read(fd, 4096)
                        if not data:
                            break
                    else:
                        continue
                else:
                    data = os.read(fd, 4096)
                    if not data:
                        break
                pending += decoder.decode(data, final=False)
                parts = re.split(r"[\r\n]+", pending)
                pending = parts.pop()
                for line in parts:
                    handle_line(line)
            pending += decoder.decode(b"", final=True)
            if pending:
                handle_line(pending)
            if stopped():
                raise Stopped
            code = proc.wait()
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    if code == 0 or (allow_solid and code == WIMLIB_ERR_SOLID):
        return code
    raise OSError("\n".join(tail) or f"wimlib-imagex: {code}")


def _fill(src, dst, fat32, T, status, progress, stopped):
    status(T["copy_base"])
    _copy_tree(src, dst, WIM_NAMES, progress, stopped)

    image = find_wim_image(src)
    if not image:
        return
    sources_dst = os.path.join(dst, "sources")
    os.makedirs(sources_dst, exist_ok=True)
    size = os.path.getsize(image)
    if size < SPLIT_FROM or not fat32:
        status(T["copy_wim"])
        done = [0]

        def advance(n):
            done[0] += n
            progress(done[0], size or 1)

        _copy_file(image, os.path.join(sources_dst, os.path.basename(image)), advance, stopped)
        return

    swm = os.path.join(sources_dst, "install.swm")
    status(T["split_wim"])
    if _wimlib(["split", image, swm, SPLIT_MB], progress, stopped, allow_solid=True) == 0:
        return

    # a solid ESD: repack it as LZX first, which wimlib can split
    for f in os.listdir(sources_dst):
        if f.lower().endswith(".swm"):
            os.remove(os.path.join(sources_dst, f))
    work = os.path.join(GLib.get_user_cache_dir(), "lufux")
    os.makedirs(work, exist_ok=True)
    if shutil.disk_usage(work).free < int(size * 1.7):
        raise OSError(T["no_space"].format(dir=work))
    with tempfile.TemporaryDirectory(dir=work, prefix="repack-") as tmpdir:
        repacked = os.path.join(tmpdir, "install.wim")
        status(T["conv_lzx"])
        _wimlib(["export", image, "all", repacked, "--compress=maximum"],
                progress, stopped, allow_solid=False)
        status(T["split_wim"])
        _wimlib(["split", repacked, swm, SPLIT_MB], progress, stopped, allow_solid=False)


# GRUB 2.14 include/grub/i386/pc/boot.h and offsets.h, what grub-bios-setup
# patches when it embeds core.img right after the MBR
SECTOR = 512
BPB = slice(0x3, 0x5a)
KERNEL_SECTOR = slice(0x5c, 0x64)
BOOT_DRIVE = 0x64
DRIVE_CHECK = slice(0x66, 0x68)
TABLE = slice(0x1b8, 0x1fe)
BLOCKLIST = 12
CORE_SEGMENT = 0x800 + (SECTOR >> 4)
NO_RS_LENGTH = SECTOR + 0x14
# the gap before the partition at 1 MiB
MAX_CORE_SECTORS = 2047
GRUB_MODULES = ("biosdisk", "part_msdos", "ntfs", "ntldr")
# everything is built into core.img, nothing of GRUB's lives on the NTFS
GRUB_CFG = "ntldr /bootmgr\nboot\n"


def bios_boot_code(boot_img, core_img, sector0):
    """(MBR, core sectors) to write at LBA 0 and from LBA 1 on.

    What grub-bios-setup does for this one layout, which it will not do on an
    fd: it wants the device path and probes the whole disk.
    """
    if len(boot_img) != SECTOR:
        raise OSError(f"invalid boot.img size: {len(boot_img)}")
    if len(sector0) != SECTOR:
        raise OSError(f"invalid MBR sector size: {len(sector0)}")
    if len(core_img) < NO_RS_LENGTH + 2:
        raise OSError(f"core.img too small: {len(core_img)}")

    boot = bytearray(boot_img)
    boot[BPB] = sector0[BPB]
    boot[TABLE] = sector0[TABLE]
    # a BIOS that passes a wrong drive number is answered with 0x80
    boot[DRIVE_CHECK] = b"\x90\x90"
    boot[BOOT_DRIVE] = 0xFF
    boot[KERNEL_SECTOR] = (1).to_bytes(8, "little")

    part1_start = struct.unpack_from("<I", sector0, 0x1c6)[0]
    if part1_start == 1:
        max_sectors = 0
    elif part1_start > 1:
        max_sectors = part1_start - 1
    else:
        max_sectors = MAX_CORE_SECTORS

    nsec = -(-len(core_img) // SECTOR)
    if nsec > max_sectors:
        raise OSError("core.img does not fit before the partition")
    core = bytearray(core_img) + bytes(nsec * SECTOR - len(core_img))
    if core[NO_RS_LENGTH:NO_RS_LENGTH + 2] == b"\xff\xff":
        raise OSError("core.img version mismatch")
    first = SECTOR - BLOCKLIST
    at = first
    while at >= 0 and int.from_bytes(core[at + 8:at + 10], "little"):
        core[at:at + BLOCKLIST] = bytes(BLOCKLIST)
        at -= BLOCKLIST
    end = first
    if nsec > 1:
        # the first sector is loaded by boot.img, the rest by this list
        core[first:first + BLOCKLIST] = ((2).to_bytes(8, "little") + (nsec - 1).to_bytes(2, "little")
                                         + CORE_SEGMENT.to_bytes(2, "little"))
        end -= BLOCKLIST
    core[end:end + BLOCKLIST] = bytes(BLOCKLIST)
    return bytes(boot), bytes(core)


def _grub_images():
    """(boot.img, core.img) built from the GRUB on this system or in the Flatpak."""
    mkimage = deps_logic.find_cmd("grub-mkimage") or deps_logic.find_cmd("grub2-mkimage")
    modules = deps_logic.find_grub_bios_dir()
    if not mkimage or not modules:
        raise FileNotFoundError("grub-mkimage")
    with tempfile.TemporaryDirectory() as tmp:
        cfg = os.path.join(tmp, "early.cfg")
        with open(cfg, "w", encoding="ascii") as f:
            f.write(GRUB_CFG)
        core = os.path.join(tmp, "core.img")
        # (,msdos1): the first partition of whichever drive the BIOS booted
        proc = subprocess.run(  # nosec B603
            [mkimage, "-O", "i386-pc", "-d", modules, "-o", core, "-c", cfg,
             "-p", "(,msdos1)/", *GRUB_MODULES], check=False, capture_output=True)
        if proc.returncode:
            err = proc.stderr.decode(errors="replace").strip()
            raise OSError(err or f"grub-mkimage failed with code {proc.returncode}")
        with open(os.path.join(modules, "boot.img"), "rb") as f:
            boot = f.read()
        with open(core, "rb") as f:
            return boot, f.read()


def _pwrite_all(fd, data, offset):
    view = memoryview(data)
    while view:
        n = os.pwrite(fd, view, offset)
        if n <= 0:
            raise OSError("short write to device")
        view = view[n:]
        offset += n


def _install_bios_boot(conn, path, grub_images=None):
    boot_img, core_img = grub_images if grub_images is not None else _grub_images()
    fd = open_device(conn, path, "rw")
    try:
        boot, core = bios_boot_code(boot_img, core_img, os.pread(fd, SECTOR, 0))
        _pwrite_all(fd, core, SECTOR)
        _pwrite_all(fd, boot, 0)
        os.fsync(fd)
    finally:
        os.close(fd)


def write_windows(iso, dev, status, progress, stopped, scheme="gpt", *, expected_ident=None):
    """Windows installer media through udisks. False if stopped.

    gpt: FAT32 for UEFI. mbr: NTFS with GRUB for Legacy BIOS.
    Raises GLib.Error for anything udisks refuses, OSError for the rest.
    """
    T = get_locale_dict()
    grub_images = _grub_images() if scheme == "mbr" else None
    conn = bus()
    path = resolve(conn, dev)

    try:
        with mounted_iso(iso) as src:
            if stopped():
                raise Stopped
            status(T["prep"])
            require_drive(dev, expected_ident)
            unmount_all(conn, path)
            if stopped():
                raise Stopped
            require_drive(dev, expected_ident)
            part = make_volume(conn, path, scheme, "WINUSB")
            mounted = False
            try:
                usb = mount(conn, part)
                mounted = True
                _fill(src, usb, scheme == "gpt", T, status, progress, stopped)
                status(T["sync"])
                # an unmount that fails here must fail the flash: data may be unwritten
                call(conn, part, FILESYSTEM, "Unmount", NO_OPTIONS, "()")
                mounted = False
            finally:
                if mounted:
                    unmount(conn, part)
        if scheme == "mbr":
            if stopped():
                raise Stopped
            # last: closing the disk makes udev reread the partition table,
            # and the partition object goes away for a moment
            status(T["grub"])
            require_drive(dev, expected_ident)
            _install_bios_boot(conn, path, grub_images)
        return True
    except Stopped:
        return False
