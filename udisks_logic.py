"""UDisks2 over D-Bus: the drive list and everything that needs root.

polkit asks the password, no root process of our own, so this also works
inside a Flatpak.
"""
import contextlib
import os
import re
import time

from gi.repository import Gio, GLib

from i18n import _

UDISKS = "org.freedesktop.UDisks2"
MANAGER = "/org/freedesktop/UDisks2/Manager"
BLOCK = "org.freedesktop.UDisks2.Block"
FILESYSTEM = "org.freedesktop.UDisks2.Filesystem"
PARTITION = "org.freedesktop.UDisks2.Partition"
DRIVE = "org.freedesktop.UDisks2.Drive"
ENCRYPTED = "org.freedesktop.UDisks2.Encrypted"
SWAPSPACE = "org.freedesktop.UDisks2.Swapspace"
# major 8 only, as lsblk -I 8 did: no NVMe, no SD cards, see issue #2
DEVICE_RE = re.compile(r"^/dev/sd[a-z]+$")
# Microsoft basic data, what parted's msftdata flag set
BASIC_DATA = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"
NO_OPTIONS = GLib.Variant("(a{sv})", ({},))
SYSTEM_MOUNTS = frozenset({"/", "/boot", "/boot/efi", "/efi", "/home", "/usr", "/var"})


def bus():
    return Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def call(conn, path, iface, method, args, reply, fds=None, interactive=True):
    # interactive, or udisks refuses at once instead of letting polkit ask;
    # no timeout, the password dialog waits for the user
    flags = (Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION if interactive
             else Gio.DBusCallFlags.NONE)
    return conn.call_with_unix_fd_list_sync(
        UDISKS, path, iface, method, args, GLib.VariantType(reply),
        flags, GLib.MAXINT, fds, None)


def objects(conn):
    reply, _ = call(conn, "/org/freedesktop/UDisks2", "org.freedesktop.DBus.ObjectManager",
                    "GetManagedObjects", None, "(a{oa{sa{sv}}})")
    return reply.unpack()[0]


def _bytes(value):
    return bytes(value).rstrip(b"\0").decode(errors="replace")


def _backing_disks_for_devno(start_devno):
    disks = set()
    visited = set()
    stack = [start_devno]
    while stack:
        devno = stack.pop()
        if devno in visited:
            continue
        visited.add(devno)
        sys_path = f"/sys/dev/block/{devno}"
        try:
            if not os.path.exists(sys_path):
                continue
            real = os.path.realpath(sys_path)
        except OSError:
            continue
        slaves_dir = os.path.join(real, "slaves")
        has_slaves = False
        try:
            for slave in os.listdir(slaves_dir):
                has_slaves = True
                try:
                    with open(os.path.join(slaves_dir, slave, "dev"), encoding="ascii") as f:
                        stack.append(f.read().strip())
                except OSError:
                    pass
        except OSError:
            pass
        if not has_slaves:
            if os.path.exists(os.path.join(real, "partition")):
                name = os.path.basename(os.path.dirname(real))
            else:
                name = os.path.basename(real)
            if name:
                disks.add(f"/dev/{name}")
    return disks


def _root_backing_disks():
    """Physical /dev/<name> disks backing / on the running host, empty on error."""
    disks = set()
    try:
        st = os.stat("/")
        major = os.major(st.st_dev)
        if major:
            disks |= _backing_disks_for_devno(f"{major}:{os.minor(st.st_dev)}")
    except OSError:
        pass
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            for line in f:
                left, sep, right = line.partition(" - ")
                if not sep:
                    continue
                lfields = left.split()
                rfields = right.split()
                if len(lfields) >= 5 and lfields[4] == "/" and len(rfields) >= 2:
                    source = rfields[1]
                    if source.startswith("/dev/"):
                        try:
                            rst = os.stat(source)
                            disks |= _backing_disks_for_devno(
                                f"{os.major(rst.st_rdev)}:{os.minor(rst.st_rdev)}")
                        except OSError:
                            pass
    except OSError:
        pass
    return disks


def _descendant_objects(objs, disk_obj):
    """All block objects belonging to disk_obj, deepest (outermost) first."""
    levels = [[disk_obj]]
    seen = {disk_obj}
    while True:
        layer = []
        for obj, ifaces in objs.items():
            if obj in seen:
                continue
            part = ifaces.get(PARTITION)
            blk = ifaces.get(BLOCK)
            if ((part and part.get("Table") in seen)
                    or (blk and blk.get("CryptoBackingDevice") in seen)):
                layer.append(obj)
        if not layer:
            break
        seen.update(layer)
        levels.append(layer)
    return [obj for layer in reversed(levels) for obj in layer]


def _is_system_disk(objs, disk_obj, dev, root_disks=None):
    """True when disk_obj (or any partition / LUKS descendant) holds OS mounts or active swap."""
    if root_disks is None:
        root_disks = _root_backing_disks()
    if dev in root_disks:
        return True
    for obj in _descendant_objects(objs, disk_obj):
        ifaces = objs.get(obj, {})
        fs = ifaces.get(FILESYSTEM)
        if fs:
            for mp in fs.get("MountPoints", ()):
                if _bytes(mp) in SYSTEM_MOUNTS:
                    return True
        swap = ifaces.get(SWAPSPACE)
        if swap and swap.get("Active"):
            return True
    return False


def list_drives():
    """[(device, size, model)] of the USB and removable disks, sorted by device."""
    objs = objects(bus())
    root_disks = _root_backing_disks()
    drives = []
    for obj, ifaces in objs.items():
        block = ifaces.get(BLOCK)
        if not block or PARTITION in ifaces:
            continue
        if block.get("HintSystem") or block.get("HintIgnore") or block.get("ReadOnly"):
            continue
        drive = objs.get(block.get("Drive"), {}).get(DRIVE)
        dev = _bytes(block.get("Device", b""))
        if not drive or not DEVICE_RE.match(dev) or not block.get("Size"):
            continue
        # the same rule as lsblk's RM and TRAN columns
        if not drive["Removable"] and drive["ConnectionBus"] != "usb":
            continue
        if _is_system_disk(objs, obj, dev, root_disks):
            continue
        model = " ".join(x for x in (drive["Vendor"], drive["Model"]) if x)
        drives.append((dev, block["Size"], model))
    return sorted(drives)


def resolve(conn, dev):
    reply, _ = call(conn, MANAGER, "org.freedesktop.UDisks2.Manager", "ResolveDevice",
                    GLib.Variant("(a{sv}a{sv})", ({"path": GLib.Variant("s", dev)}, {})), "(ao)")
    paths = reply.unpack()[0]
    if not paths:
        raise LookupError(f"udisks does not know {dev}")
    return paths[0]


def drive_identity(dev):
    """What tells this disk from one that takes its name later, None if unknown.

    A replug can hand /dev/sdX to another disk between choosing and writing.
    """
    try:
        conn = bus()
        objs = objects(conn)
        block = objs[resolve(conn, dev)][BLOCK]
        drive = objs.get(block["Drive"], {}).get(DRIVE, {})
        return (
            block["Drive"],
            drive.get("Serial", ""),
            drive.get("WWN", ""),
            block["Size"],
            drive.get("TimeDetected", 0),
            drive.get("TimeMediaDetected", 0),
        )
    except (GLib.Error, LookupError):
        return None


def require_drive(dev, expected_ident):
    if expected_ident is None or drive_identity(dev) != expected_ident:
        raise OSError(_("{dev} is another drive than the one chosen. Choose it again.").format(dev=dev))


def device_size(dev):
    """The device's size in bytes, 0 when udisks does not know it."""
    try:
        conn = bus()
        reply, _ = call(conn, resolve(conn, dev), "org.freedesktop.DBus.Properties", "Get",
                        GLib.Variant("(ss)", (BLOCK, "Size")), "(v)")
        return reply.unpack()[0]
    except (GLib.Error, LookupError):
        return 0


def unmount_all(conn, path):
    # unmount filesystems, deactivate swap, and lock LUKS from deepest descendant up
    objs = objects(conn)
    unlocked_backing = {
        ifaces[BLOCK]["CryptoBackingDevice"]
        for ifaces in objs.values()
        if BLOCK in ifaces and ifaces[BLOCK].get("CryptoBackingDevice", "/") != "/"
    }
    for obj in _descendant_objects(objs, path):
        ifaces = objs.get(obj, {})
        fs = ifaces.get(FILESYSTEM)
        if fs and fs.get("MountPoints"):
            call(conn, obj, FILESYSTEM, "Unmount", NO_OPTIONS, "()")
        swap = ifaces.get(SWAPSPACE)
        if swap and swap.get("Active"):
            call(conn, obj, SWAPSPACE, "Stop", NO_OPTIONS, "()")
        enc = ifaces.get(ENCRYPTED)
        if enc and (enc.get("CleartextDevice", "/") != "/" or obj in unlocked_backing):
            call(conn, obj, ENCRYPTED, "Lock", NO_OPTIONS, "()")


def _wait_for_fs(conn, path, timeout=10):
    # udisks probes a new device after the call that made it returns
    end = time.monotonic() + timeout
    while True:
        fs = objects(conn).get(path, {}).get(FILESYSTEM)
        if fs is not None:
            return fs
        if time.monotonic() > end:
            raise LookupError(f"no filesystem on {path}")
        time.sleep(0.2)


def _wait_for_iso_fs(conn, loop, timeout=10):
    """Wait for a filesystem on loop, or fall back to a child partition of loop."""
    end = time.monotonic() + timeout
    while True:
        objs = objects(conn)
        if FILESYSTEM in objs.get(loop, {}):
            return loop
        for obj, ifaces in objs.items():
            part = ifaces.get(PARTITION)
            if part and part.get("Table") == loop and FILESYSTEM in ifaces:
                return obj
        if time.monotonic() > end:
            raise LookupError(f"no filesystem on {loop}")
        time.sleep(0.2)


def mount(conn, path, interactive=True):
    """Mount the filesystem on path and return where it went."""
    fs = _wait_for_fs(conn, path)
    # the desktop may have automounted it a moment ago
    if fs["MountPoints"]:
        return _bytes(fs["MountPoints"][0])
    try:
        reply, _ = call(conn, path, FILESYSTEM, "Mount", NO_OPTIONS, "(s)",
                        interactive=interactive)
        return reply.unpack()[0]
    except GLib.Error as err:
        if "AlreadyMounted" in str(err):
            mps = objects(conn).get(path, {}).get(FILESYSTEM, {}).get("MountPoints")
            if mps:
                return _bytes(mps[0])
        raise


def unmount(conn, path, interactive=True):
    for attempt in range(5):
        try:
            call(conn, path, FILESYSTEM, "Unmount", NO_OPTIONS, "()", interactive=interactive)
            return
        except GLib.Error as err:
            if "DeviceBusy" in str(err) and attempt < 4:
                time.sleep(0.5)
                continue
            return


class PortalPath(OSError):
    """The file is only reachable through the document portal."""


def _portal_dirs():
    dirs = ["/run/flatpak/doc/", f"/run/user/{os.getuid()}/doc/"]
    runtime = GLib.get_user_runtime_dir()
    if runtime:
        runtime_doc = os.path.join(runtime, "doc") + "/"
        if runtime_doc not in dirs:
            dirs.append(runtime_doc)
    return tuple(dirs)


def host_path(path):
    """The real path of a file the document portal handed over, if this sandbox can read it."""
    real = os.path.realpath(path)
    prefix = next((d for d in _portal_dirs() if real.startswith(d)), None)
    if not prefix:
        return path
    rest = real[len(prefix):]
    parts = rest.split("/", 1)
    doc_id = parts[0]
    tail = parts[1] if len(parts) > 1 else ""
    try:
        reply = Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.freedesktop.portal.Documents", "/org/freedesktop/portal/documents",
            "org.freedesktop.portal.Documents", "GetHostPaths", GLib.Variant("(as)", ([doc_id],)),
            GLib.VariantType("(a{say})"), Gio.DBusCallFlags.NONE, -1, None)
        host = _bytes(reply.unpack()[0][doc_id])
    except (GLib.Error, KeyError):
        return path
    if tail and os.path.isdir(host):
        host = os.path.join(host, tail)
    return host if os.access(host, os.R_OK) else path


def is_portal_path(path):
    """True when path cannot be resolved outside the document portal."""
    host = host_path(path)
    return os.path.realpath(host).startswith(_portal_dirs())


@contextlib.contextmanager
def mounted_iso(iso, interactive=True):
    """Mount the ISO read-only through a loop device and yield its mount point.

    Not from the document portal: its files are a FUSE mount root cannot read,
    udisks then times out and leaves the loop device behind.
    """
    iso = host_path(iso)
    if os.path.realpath(iso).startswith(_portal_dirs()):
        raise PortalPath(iso)
    conn = bus()
    # the fd list takes the fd over and closes it
    fds = Gio.UnixFDList.new_from_array([os.open(iso, os.O_RDONLY | os.O_CLOEXEC)])
    reply, _ = call(conn, MANAGER, "org.freedesktop.UDisks2.Manager", "LoopSetup",
                    GLib.Variant("(ha{sv})", (0, {
                        "read-only": GLib.Variant("b", True),
                        "no-part-scan": GLib.Variant("b", True),
                    })), "(o)", fds, interactive=interactive)
    loop = reply.unpack()[0]
    target = loop
    try:
        target = _wait_for_iso_fs(conn, loop)
        mnt = mount(conn, target, interactive=interactive)
        if not os.path.isdir(mnt):
            raise OSError(f"mounted ISO path is not accessible: {mnt}")
        try:
            os.listdir(mnt)
        except OSError as err:
            raise OSError(f"mounted ISO path is not readable ({mnt}): {err}") from err
        yield mnt
    finally:
        unmount(conn, target, interactive=interactive)
        with contextlib.suppress(GLib.Error):
            call(conn, loop, "org.freedesktop.UDisks2.Loop", "Delete",
                 NO_OPTIONS, "()", interactive=interactive)


def make_volume(conn, path, scheme, label):
    """Wipe the disk and put one partition across it, starting at 1 MiB.

    gpt gets FAT32, mbr gets NTFS on an active partition. Returns the partition.
    """
    gpt = scheme == "gpt"
    call(conn, path, BLOCK, "Format",
         GLib.Variant("(sa{sv})", ("gpt" if gpt else "dos", {})), "()")
    options = {} if gpt else {"partition-type": GLib.Variant("s", "primary")}
    reply, _ = call(conn, path, "org.freedesktop.UDisks2.PartitionTable", "CreatePartitionAndFormat",
                    GLib.Variant("(ttssa{sv}sa{sv})", (
                        1 << 20, 0, BASIC_DATA if gpt else "0x07", "", options,
                        "vfat" if gpt else "ntfs", {"label": GLib.Variant("s", label)})),
                    "(o)")
    part = reply.unpack()[0]
    if not gpt:
        # some BIOSes boot a USB disk only with an active partition
        call(conn, part, PARTITION, "SetFlags", GLib.Variant("(ta{sv})", (0x80, {})), "()")
    return part


def open_device(conn, path, mode, flags=0):
    """An fd on the whole device. O_EXCL: refused while anything holds it."""
    reply, fds = call(conn, path, BLOCK, "OpenDevice",
                      GLib.Variant("(sa{sv})", (mode, {"flags": GLib.Variant(
                          "i", os.O_EXCL | os.O_CLOEXEC | flags)})), "(h)")
    return fds.get(reply.unpack()[0])


def can_format(fstype):
    """Whether udisks has the mkfs for fstype."""
    try:
        reply, _ = call(bus(), MANAGER, "org.freedesktop.UDisks2.Manager", "CanFormat",
                        GLib.Variant("(s)", (fstype,)), "((bs))")
        return reply.unpack()[0][0]
    except GLib.Error:
        return False


def is_canceled(error):
    """True when the user dismissed the password dialog."""
    return "NotAuthorizedDismissed" in getattr(error, "message", "")
