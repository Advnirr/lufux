"""Isohybrid images, written block for block to an fd udisks opens."""
import errno
import fcntl
import mmap
import os

from gi.repository import GLib

from i18n import _
from udisks_logic import BLOCK, bus, call, open_device, resolve, unmount_all

CHUNK = 4 << 20
# what wipefs used to clear: the backup GPT of the drive's old layout
TAIL = 1 << 20


def get_locale_dict():
    return {
        "unmount": _("Unmounting..."),
        "copy": _("Copying image..."),
        "sync": _("Syncing I/O (sync)..."),
        "verify": _("Verifying..."),
        "mismatch": _("The image was not written correctly"),
    }


def _drop_direct(fd):
    try:
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        if flags & os.O_DIRECT:
            fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~os.O_DIRECT)
    except OSError:
        pass
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    except OSError:
        pass


def copy_image(iso, fd, progress, stopped):
    """Copy iso onto fd. False if stopped() said to stop part way."""
    with open(iso, "rb") as src:
        total = os.fstat(src.fileno()).st_size
        if total <= 0:
            raise ValueError("image is empty")
        size = os.fstat(fd).st_size or os.lseek(fd, 0, os.SEEK_END)
        if total > size:
            raise OSError(f"image ({total} bytes) is larger than target device ({size} bytes)")
        if size > total:
            start = max(total, size - TAIL)
            zeros = memoryview(bytes(size - start))
            offset = start
            while zeros:
                n = os.pwrite(fd, zeros, offset)
                if n <= 0:
                    raise OSError("short write while clearing tail")
                zeros = zeros[n:]
                offset += n
        os.lseek(fd, 0, os.SEEK_SET)
        done = 0
        while chunk := src.read(CHUNK):
            if stopped():
                return False
            view = memoryview(chunk)
            while view:
                n = os.write(fd, view)
                if n <= 0:
                    raise OSError("short write to device")
                view = view[n:]
            done += len(chunk)
            progress(done, total)
    return True


class Mismatch(OSError):
    """What was read back differs from the image."""


def verify_image(iso, fd, progress, stopped):
    """Read fd back and compare with iso. False if stopped part way."""
    # past the page cache, or this compares the image with itself
    direct = False
    try:
        fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) | os.O_DIRECT)
        direct = True
    except OSError:
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass
    total = os.path.getsize(iso)
    # O_DIRECT needs an aligned buffer, and mmap memory is page aligned
    buf = mmap.mmap(-1, CHUNK)
    try:
        done = 0
        with open(iso, "rb") as src:
            while chunk := src.read(CHUNK):
                if stopped():
                    return False
                need = len(chunk)
                got = 0
                while got < need:
                    if direct and ((done + got) % 4096 != 0 or got % 4096 != 0):
                        _drop_direct(fd)
                        direct = False
                    try:
                        n = os.preadv(fd, [memoryview(buf)[got:]], done + got)
                    except OSError as err:
                        if direct and err.errno == errno.EINVAL:
                            _drop_direct(fd)
                            direct = False
                            continue
                        raise
                    if n == 0:
                        break
                    got += n
                if got < need or buf[:need] != chunk:
                    raise Mismatch(get_locale_dict()["mismatch"])
                done += need
                progress(done, total)
        return True
    finally:
        buf.close()


def write_image(iso, dev, status, progress, stopped, verify=False):
    """Write iso onto dev, read it back if verify. False if stopped part way.

    progress(done, total) counts bytes, from zero again for the read back.
    Raises GLib.Error for anything udisks refuses, OSError for a failed write
    and Mismatch for a failed check.
    """
    T = get_locale_dict()
    with open(iso, "rb") as probe:
        total = os.fstat(probe.fileno()).st_size
    if total <= 0:
        raise ValueError("image is empty")

    conn = bus()
    path = resolve(conn, dev)
    try:
        reply, _ = call(conn, path, "org.freedesktop.DBus.Properties", "Get",
                        GLib.Variant("(ss)", (BLOCK, "Size")), "(v)")
        dev_size = reply.unpack()[0]
    except GLib.Error:
        dev_size = 0
    if dev_size and total > dev_size:
        raise OSError(f"image ({total} bytes) is larger than target device ({dev_size} bytes)")

    status(T["unmount"])
    unmount_all(conn, path)

    # O_SYNC: otherwise the copy fills the page cache in a second and the
    # whole write happens during fsync, with the bar already at 100%
    fd = open_device(conn, path, "rw" if verify else "w", os.O_SYNC)
    try:
        status(T["copy"])
        if not copy_image(iso, fd, progress, stopped):
            return False
        status(T["sync"])
        os.fsync(fd)
        if verify:
            status(T["verify"])
            if not verify_image(iso, fd, progress, stopped):
                return False
    finally:
        os.close(fd)
    return True
