import ctypes
import ctypes.util
import fcntl
import os
import re
import shutil
import struct
import subprocess  # nosec B404 - argv lists only, run as the user
import tempfile
import time

from gi.repository import GLib

import deps_logic
from bcd_logic import build_bcd, gpt_guids
from i18n import _
from speed_logic import measure_fd
from udisks_logic import (BASIC_DATA, BLOCK, FILESYSTEM, NO_OPTIONS, PARTITION, bus, call,
                          mount, mounted_iso, objects, open_device, require_drive, resolve,
                          unmount, unmount_all)
from windows_logic import SYNC_EVERY, Stopped, find_wim_image

# Random writes dominate Windows startup even on drives with good sequential throughput.
WTG_MIN_SEQ_MBPS = 15.0
WTG_MIN_RAND_IOPS = 100


def slow_drive(seq, iops):
    return seq < WTG_MIN_SEQ_MBPS or iops < WTG_MIN_RAND_IOPS


def get_locale_dict():
    return {
        "prep": _("Preparing drive..."),
        "part": _("Creating partitions (ESP + Windows)..."),
        "no_image": _("install.wim/install.esd not found in the image"),
        "no_index": _("The selected edition is not present in the image"),
        "no_bootmgr": _("bootmgfw.efi not found in the image"),
        "speed": _("Measuring drive speed..."),
        "apply": _("Deploying Windows to the drive (this takes a while)..."),
        "boot": _("Installing the UEFI bootloader..."),
        "sync": _("Syncing I/O (sync)...")
    }


ESP_TYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
ESP_SIZE = 512 << 20
BLKSSZGET = 0x1268
FD_PREFIX = "/proc/self/fd/"

# wimlib.h
EXTRACT_FLAG_NTFS = 1
MSG_EXTRACT_FILE_STRUCTURE = 3
MSG_EXTRACT_STREAMS = 4
MSG_EXTRACT_METADATA = 6
STATUS_ABORT = 1
ERR_ABORTED_BY_PROGRESS = 76
PROGRESS_FUNC = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


class _Extract(ctypes.Structure):
    # the start of wimlib_progress_info_extract
    _fields_ = [("image", ctypes.c_uint32), ("extract_flags", ctypes.c_uint32),
                ("wimfile_name", ctypes.c_void_p), ("image_name", ctypes.c_void_p),
                ("target", ctypes.c_void_p), ("reserved", ctypes.c_void_p),
                ("total_bytes", ctypes.c_uint64), ("completed_bytes", ctypes.c_uint64)]


class _NtfsDevice(ctypes.Structure):
    # the start of ntfs-3g's struct ntfs_device
    _fields_ = [("d_ops", ctypes.c_void_p), ("d_state", ctypes.c_ulong),
                ("d_name", ctypes.c_char_p), ("d_private", ctypes.c_void_p)]


NTFS_OPEN = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(_NtfsDevice), ctypes.c_int)
# ntfs-3g's ND_Open, ND_ReadOnly and ND_Block bits
ND_OPEN, ND_READONLY, ND_BLOCK = 1, 2, 8

_lib = None
_keep = []


def _hook_ntfs_open(path):
    """Let libntfs-3g take a udisks fd as /proc/self/fd/N.

    It opens the device by path, and that fd cannot be reopened as a user.
    open is the first entry of its exported ntfs_device_unix_io_ops.
    """
    ops = ctypes.c_void_p.in_dll(ctypes.CDLL(path), "ntfs_device_unix_io_ops")
    orig = NTFS_OPEN(ops.value)
    libc = ctypes.CDLL(None)
    libc.malloc.argtypes = [ctypes.c_size_t]
    libc.malloc.restype = ctypes.c_void_p
    libc.free.argtypes = [ctypes.c_void_p]
    libc.free.restype = None

    def open_fd(dev, flags):
        try:
            name = dev.contents.d_name.decode(errors="replace")
            if not name.startswith(FD_PREFIX):
                return orig(dev, flags)
            if dev.contents.d_state & ND_OPEN:
                return -1
            # ntfs-3g closes it and frees d_private itself
            priv = libc.malloc(ctypes.sizeof(ctypes.c_int))
            if not priv:
                return -1
            try:
                dup_fd = os.dup(int(name[len(FD_PREFIX):]))
            except (OSError, ValueError):
                libc.free(priv)
                return -1
            ctypes.c_int.from_address(priv).value = dup_fd
            dev.contents.d_private = priv
            state = ND_OPEN | ND_BLOCK
            if flags & os.O_ACCMODE != os.O_RDWR:
                state |= ND_READONLY
            dev.contents.d_state |= state
            return 0
        except Exception:  # noqa: BLE001
            return -1

    hook = NTFS_OPEN(open_fd)
    _keep.extend((orig, hook))
    ops.value = ctypes.cast(hook, ctypes.c_void_p).value


def _wimlib():
    global _lib
    if _lib:
        return _lib
    lib = ctypes.CDLL(ctypes.util.find_library("wim") or "libwim.so.15")
    lib.wimlib_open_wim.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    lib.wimlib_register_progress_function.argtypes = [ctypes.c_void_p, PROGRESS_FUNC, ctypes.c_void_p]
    lib.wimlib_extract_image.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    lib.wimlib_free.argtypes = [ctypes.c_void_p]
    lib.wimlib_get_error_string.restype = ctypes.c_char_p
    # the copy wimlib itself loaded, whatever its soname
    ntfs = None
    with open("/proc/self/maps", encoding="utf-8") as maps:
        for line in maps:
            parts = line.split(None, 5)
            if len(parts) == 6:
                mapped = parts[5].strip().removesuffix(" (deleted)")
                if "/libntfs-3g.so" in mapped:
                    ntfs = mapped
                    break
    if not ntfs:
        raise OSError("wimlib is built without NTFS-3G")
    _hook_ntfs_open(ntfs)
    _lib = lib
    return lib


def _wim_error(lib, code):
    return lib.wimlib_get_error_string(code).decode(errors="replace")


def _apply(image, index, fd, progress, stopped, slow):
    """wimlib apply onto the NTFS behind fd, in this process."""
    lib = _wimlib()
    wim = ctypes.c_void_p()
    code = lib.wimlib_open_wim(image.encode(), 0, ctypes.byref(wim))
    if code:
        raise OSError(_wim_error(lib, code))

    sync_every = (4 << 20) if slow else SYNC_EVERY
    synced = 0
    last_sync = time.monotonic()
    failed = []

    def report(msg, info, _ctx):
        nonlocal synced, last_sync
        if stopped():
            return STATUS_ABORT
        if msg not in (MSG_EXTRACT_FILE_STRUCTURE, MSG_EXTRACT_STREAMS, MSG_EXTRACT_METADATA):
            return 0
        e = _Extract.from_address(info)
        # NTFS directory creation dirties pages before the stream counter moves.
        due = slow and time.monotonic() - last_sync >= 2
        if due or (msg == MSG_EXTRACT_STREAMS and e.completed_bytes - synced >= sync_every):
            try:
                os.fdatasync(fd)
            except OSError as err:
                failed.append(err)
                return STATUS_ABORT
            if stopped():
                return STATUS_ABORT
            last_sync = time.monotonic()
            if msg == MSG_EXTRACT_STREAMS:
                synced = e.completed_bytes
        if msg == MSG_EXTRACT_STREAMS:
            progress(e.completed_bytes, max(e.total_bytes, 1))
        return 0

    callback = PROGRESS_FUNC(report)
    try:
        lib.wimlib_register_progress_function(wim, callback, None)
        # NTFS mode: wimlib writes the volume itself and keeps Windows metadata
        code = lib.wimlib_extract_image(wim, index, f"{FD_PREFIX}{fd}".encode(), EXTRACT_FLAG_NTFS)
    finally:
        lib.wimlib_free(wim)
    if failed:
        raise failed[0]
    if code == ERR_ABORTED_BY_PROGRESS:
        raise Stopped
    if code:
        raise OSError(_wim_error(lib, code))


def _partition(conn, table, offset, size, ptype, name, fstype, label):
    reply, _ = call(conn, table, "org.freedesktop.UDisks2.PartitionTable", "CreatePartitionAndFormat",
                    GLib.Variant("(ttssa{sv}sa{sv})", (offset, size, ptype, name, {}, fstype,
                                                       {"label": GLib.Variant("s", label)})), "(o)")
    return reply.unpack()[0]


def _speed_test(conn, path, stopped=None):
    """(MB/s, ops/s), or None when it cannot be measured."""
    try:
        fd = open_device(conn, path, "rw", os.O_DIRECT | os.O_SYNC)
    except GLib.Error:
        return None
    try:
        return measure_fd(fd, True, stopped=stopped)
    except InterruptedError:
        raise Stopped from None
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)


def set_ntfs_start(fd, start):
    """Write the partition start into the NTFS boot sector and its backup.

    Windows needs it to boot. mkntfs writes 0 where the kernel does not
    tell it, on a loop device for one.
    """
    boot = bytearray(os.pread(fd, 512, 0))
    if boot[3:11] != b"NTFS    ":
        raise OSError("no NTFS boot sector")
    sector = struct.unpack_from("<H", boot, 0x0b)[0]
    sectors = struct.unpack_from("<Q", boot, 0x28)[0]
    struct.pack_into("<I", boot, 0x1c, start)
    os.pwrite(fd, boot, 0)
    # the backup sits right after the volume
    backup = sectors * sector
    if os.pread(fd, 11, backup)[3:11] == b"NTFS    ":
        os.pwrite(fd, boot, backup)


PE_ARCH_BOOT = {
    0x8664: "bootx64.efi",
    0xaa64: "bootaa64.efi",
    0x014c: "bootia32.efi",
}

_INVALID_INDEX_RE = re.compile(
    r"invalid image|does not exist|image.*not found|out of range|there are only",
    re.IGNORECASE,
)


def _find_entry_ci(directory, name):
    target = name.lower()
    try:
        for entry in os.listdir(directory):
            if entry.lower() == target:
                return os.path.join(directory, entry)
    except OSError:
        return None
    return None


def _efi_boot_filename(efi_path):
    try:
        with open(efi_path, "rb") as f:
            header = f.read(64)
            if len(header) < 64 or header[:2] != b"MZ":
                return "bootx64.efi"
            pe_off = struct.unpack_from("<I", header, 0x3c)[0]
            f.seek(pe_off)
            pe = f.read(6)
            if len(pe) == 6 and pe[:4] == b"PE\x00\x00":
                machine = struct.unpack_from("<H", pe, 4)[0]
                return PE_ARCH_BOOT.get(machine, "bootx64.efi")
    except OSError:
        pass
    return "bootx64.efi"


def _install_boot(boot, esp, store):
    """Copy the boot files extracted from the image and the BCD onto the ESP."""
    ms = os.path.join(esp, "EFI", "Microsoft", "Boot")
    shutil.copytree(boot, ms, dirs_exist_ok=True)
    fonts = _find_entry_ci(os.path.dirname(boot), "Fonts")
    if fonts and os.path.isdir(fonts):
        shutil.copytree(fonts, os.path.join(ms, "Fonts"), dirs_exist_ok=True)
    bootmgfw = _find_entry_ci(boot, "bootmgfw.efi")
    if not bootmgfw or not os.path.isfile(bootmgfw):
        raise OSError("bootmgfw.efi not found")
    os.makedirs(os.path.join(esp, "EFI", "Boot"), exist_ok=True)
    boot_name = _efi_boot_filename(bootmgfw)
    shutil.copyfile(bootmgfw, os.path.join(esp, "EFI", "Boot", boot_name))
    with open(os.path.join(ms, "BCD"), "wb") as f:
        f.write(store)


def _extract_boot(image, index, dest, T):
    env = dict(os.environ, WIMLIB_IMAGEX_IGNORE_CASE="1")
    wimlib = deps_logic.find_cmd("wimlib-imagex") or "wimlib-imagex"
    proc = subprocess.run(  # nosec B603
        [wimlib, "extract", image, str(index), "/Windows/Boot/EFI", f"--dest-dir={dest}"],
        env=env, capture_output=True, check=False)
    if proc.returncode:
        stderr = proc.stderr.decode(errors="replace").strip()
        if _INVALID_INDEX_RE.search(stderr):
            raise OSError(T["no_index"])
        raise OSError(stderr or f"wimlib-imagex extract failed ({proc.returncode})")
    boot = _find_entry_ci(dest, "EFI")
    if not boot or not os.path.isdir(boot):
        raise OSError(T["no_bootmgr"])
    bootmgfw = _find_entry_ci(boot, "bootmgfw.efi")
    if not bootmgfw or not os.path.isfile(bootmgfw):
        raise OSError(T["no_bootmgr"])
    # best-effort extraction of UEFI boot fonts
    subprocess.run(  # nosec B603
        [wimlib, "extract", image, str(index), "/Windows/Boot/Fonts", f"--dest-dir={dest}"],
        env=env, capture_output=True, check=False)
    return boot


def _open_win_partition(conn, win):
    unmount(conn, win)
    try:
        return open_device(conn, win, "rw")
    except GLib.Error as err:
        msg = str(err).lower()
        if "busy" in msg or "ebusy" in msg:
            time.sleep(0.5)
            unmount(conn, win)
            return open_device(conn, win, "rw")
        raise


def write_windows_togo(iso, dev, status, progress, stopped, img_index, ask_speed,
                       expected_ident=None):
    """Windows To Go through udisks. False if stopped.

    ask_speed(MB/s, ops/s) returns whether to go on.
    """
    T = get_locale_dict()
    index = int(img_index)
    if index < 1:
        raise ValueError(f"invalid image index: {index}")

    # preflight before wiping the target drive
    _wimlib()
    conn = bus()
    path = resolve(conn, dev)

    try:
        with mounted_iso(iso) as src, tempfile.TemporaryDirectory(prefix="lufux-") as tmp:
            image = find_wim_image(src)
            if not image:
                raise OSError(T["no_image"])
            boot = _extract_boot(image, index, tmp, T)
            if stopped():
                raise Stopped

            status(T["prep"])
            require_drive(dev, expected_ident)
            unmount_all(conn, path)
            if stopped():
                raise Stopped
            require_drive(dev, expected_ident)
            call(conn, path, BLOCK, "Format", GLib.Variant("(sa{sv})", ("empty", {})), "()")

            status(T["speed"])
            require_drive(dev, expected_ident)
            speed = _speed_test(conn, path, stopped)
            if speed and not ask_speed(*speed):
                return False
            if stopped():
                raise Stopped

            status(T["part"])
            require_drive(dev, expected_ident)
            call(conn, path, BLOCK, "Format", GLib.Variant("(sa{sv})", ("gpt", {})), "()")
            esp = _partition(conn, path, 1 << 20, ESP_SIZE, ESP_TYPE, "ESP", "vfat", "ESP")
            win = _partition(conn, path, (1 << 20) + ESP_SIZE, 0, BASIC_DATA, "Windows", "ntfs", "Windows")
            info = objects(conn)[win][PARTITION]
            fd = open_device(conn, path, "r")
            try:
                part_guid, disk_guid = gpt_guids(fd, info["Number"])
            finally:
                os.close(fd)

            if stopped():
                raise Stopped
            status(T["apply"])
            fd = _open_win_partition(conn, win)
            try:
                sector = struct.unpack("i", fcntl.ioctl(fd, BLKSSZGET, b"\0" * 4))[0]
                set_ntfs_start(fd, info["Offset"] // sector)
                _apply(image, index, fd, progress, stopped, slow=bool(speed and slow_drive(*speed)))
                os.fsync(fd)
            finally:
                os.close(fd)

            if stopped():
                raise Stopped
            status(T["boot"])
            mnt = mount(conn, esp)
            try:
                _install_boot(boot, mnt, build_bcd(part_guid, disk_guid))
                status(T["sync"])
                call(conn, esp, FILESYSTEM, "Unmount", NO_OPTIONS, "()")
            except BaseException:
                unmount(conn, esp)
                raise
        return True
    except Stopped:
        return False
