"""Windows To Go: the parts that need no drive."""
import os
import struct
import sys
import tempfile
import unittest
from contextlib import nullcontext
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import udisks_logic as U
import windows_togo_logic as G


def ntfs_volume(path, sectors):
    """A file with an NTFS boot sector at 0 and its backup after the volume."""
    boot = bytearray(512)
    boot[3:11] = b"NTFS    "
    struct.pack_into("<H", boot, 0x0b, 512)
    struct.pack_into("<Q", boot, 0x28, sectors)
    with open(path, "wb") as f:
        f.write(boot)
        f.seek(sectors * 512)
        f.write(boot)


class NtfsStart(unittest.TestCase):
    def test_both_boot_sectors_get_the_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ntfs.img")
            ntfs_volume(path, 100)
            fd = os.open(path, os.O_RDWR)
            try:
                G.set_ntfs_start(fd, 1050624)
                for at in (0, 100 * 512):
                    self.assertEqual(struct.unpack("<I", os.pread(fd, 4, at + 0x1c))[0], 1050624)
            finally:
                os.close(fd)

    def test_something_else_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.img")
            with open(path, "wb") as f:
                f.truncate(4096)
            fd = os.open(path, os.O_RDWR)
            try:
                with self.assertRaises(OSError):
                    G.set_ntfs_start(fd, 2048)
                self.assertEqual(os.pread(fd, 4096, 0), bytes(4096))
            finally:
                os.close(fd)


def fake_pe(machine):
    """Minimal MZ + PE header with the given COFF machine type."""
    dos = bytearray(0x40)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3c, 0x40)
    return bytes(dos) + b"PE\x00\x00" + struct.pack("<H", machine)


class InstallBoot(unittest.TestCase):
    def test_detects_efi_fallback_name_from_pe_machine(self):
        for machine, expected in ((0x8664, "bootx64.efi"),
                                  (0xaa64, "bootaa64.efi"),
                                  (0x014c, "bootia32.efi")):
            with self.subTest(expected=expected), \
                 tempfile.TemporaryDirectory() as src, \
                 tempfile.TemporaryDirectory() as esp:
                boot_dir = os.path.join(src, "EFI")
                os.makedirs(boot_dir)
                payload = fake_pe(machine)
                with open(os.path.join(boot_dir, "bootmgfw.efi"), "wb") as f:
                    f.write(payload)
                G._install_boot(boot_dir, esp, b"BCD-STORE")
                fallback = os.path.join(esp, "EFI", "Boot", expected)
                self.assertTrue(os.path.isfile(fallback))
                with open(fallback, "rb") as f:
                    self.assertEqual(f.read(), payload)
                with open(os.path.join(esp, "EFI", "Microsoft", "Boot", "BCD"), "rb") as f:
                    self.assertEqual(f.read(), b"BCD-STORE")


class Preflight(unittest.TestCase):
    def test_drive_replaced_during_boot_extraction_is_left_alone(self):
        confirmed = object()
        identity = [confirmed]

        def extract_boot(*args):
            identity[0] = object()
            return "/efi"

        with mock.patch.object(G, "_wimlib"), \
             mock.patch.object(G, "bus"), \
             mock.patch.object(G, "resolve", return_value="/block/sdb"), \
             mock.patch.object(G, "mounted_iso", return_value=nullcontext("/iso")), \
             mock.patch.object(G, "find_wim_image", return_value="/iso/install.wim"), \
             mock.patch.object(G, "_extract_boot", side_effect=extract_boot), \
             mock.patch.object(U, "drive_identity", side_effect=lambda dev: identity[0]), \
             mock.patch.object(G, "unmount_all") as unmount_all, \
             mock.patch.object(G, "call") as call:
            with self.assertRaises(OSError):
                G.write_windows_togo("/fake.iso", "/dev/sdb", mock.Mock(), mock.Mock(),
                                     lambda: False, 1, mock.Mock(), expected_ident=confirmed)
            unmount_all.assert_not_called()
            call.assert_not_called()

    def test_invalid_img_index_raises_value_error(self):
        for bad in (0, -1):
            with self.subTest(img_index=bad), \
                 mock.patch.object(G, "_wimlib") as wimlib, \
                 mock.patch.object(G, "call") as call:
                with self.assertRaises(ValueError):
                    G.write_windows_togo("/fake.iso", "/dev/sdb",
                                         lambda s: None, lambda d, t: None,
                                         lambda: False, bad, lambda seq, iops: True)
                wimlib.assert_not_called()
                call.assert_not_called()

    def test_preflight_wimlib_error_never_formats_drive(self):
        with mock.patch.object(G, "_wimlib", side_effect=OSError("no ntfs-3g")), \
             mock.patch.object(G, "call") as call:
            with self.assertRaises(OSError):
                G.write_windows_togo("/fake.iso", "/dev/sdb",
                                     lambda s: None, lambda d, t: None,
                                     lambda: False, 1, lambda seq, iops: True)
            call.assert_not_called()

    def test_preflight_mounted_iso_error_never_formats_drive(self):
        with mock.patch.object(G, "_wimlib"), \
             mock.patch.object(G, "bus"), \
             mock.patch.object(G, "resolve", return_value="/block/sdb"), \
             mock.patch.object(G, "mounted_iso", side_effect=U.PortalPath("/run/flatpak/doc/1/win.iso")), \
             mock.patch.object(G, "call") as call:
            with self.assertRaises(U.PortalPath):
                G.write_windows_togo("/run/flatpak/doc/1/win.iso", "/dev/sdb",
                                     lambda s: None, lambda d, t: None,
                                     lambda: False, 1, lambda seq, iops: True)
            call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
