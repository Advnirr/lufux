"""Windows installer media through udisks: the parts that need no drive."""
import os
import struct
import sys
import tempfile
import unittest
from contextlib import contextmanager
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import udisks_logic as U
import windows_logic as W


class CopyTree(unittest.TestCase):
    def test_everything_but_the_image_is_copied(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            os.makedirs(os.path.join(src, "sources"))
            os.makedirs(os.path.join(src, "efi", "boot"))
            for name, data in (("setup.exe", b"a"), ("efi/boot/bootx64.efi", b"bb"),
                               ("sources/boot.wim", b"ccc"), ("sources/install.wim", b"big")):
                with open(os.path.join(src, name), "wb") as f:
                    f.write(data)
            seen = []
            W._copy_tree(src, dst, W.WIM_NAMES, lambda d, t: seen.append((d, t)), lambda: False)
            self.assertFalse(os.path.exists(os.path.join(dst, "sources", "install.wim")))
            with open(os.path.join(dst, "efi", "boot", "bootx64.efi"), "rb") as f:
                self.assertEqual(f.read(), b"bb")
            self.assertEqual(seen[-1], (6, 6))

    def test_stopping_raises(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            with open(os.path.join(src, "setup.exe"), "wb") as f:
                f.write(b"a")
            with self.assertRaises(W.Stopped):
                W._copy_tree(src, dst, W.WIM_NAMES, lambda d, t: None, lambda: True)

    def test_symlinks_are_skipped_without_following(self):
        with tempfile.TemporaryDirectory() as src, \
             tempfile.TemporaryDirectory() as dst, \
             tempfile.TemporaryDirectory() as outside:
            secret = os.path.join(outside, "secret.txt")
            with open(secret, "wb") as f:
                f.write(b"secret")
            os.makedirs(os.path.join(outside, "extdir"))
            with open(os.path.join(outside, "extdir", "nested.txt"), "wb") as f:
                f.write(b"nested")
            with open(os.path.join(src, "real.txt"), "wb") as f:
                f.write(b"ok")
            os.symlink(secret, os.path.join(src, "link.txt"))
            os.symlink(os.path.join(outside, "extdir"), os.path.join(src, "linkdir"))
            W._copy_tree(src, dst, W.WIM_NAMES, lambda d, t: None, lambda: False)
            self.assertTrue(os.path.isfile(os.path.join(dst, "real.txt")))
            self.assertFalse(os.path.lexists(os.path.join(dst, "link.txt")))
            self.assertFalse(os.path.lexists(os.path.join(dst, "linkdir")))


class FindWimImage(unittest.TestCase):
    def test_finds_uppercase_and_mixed_case_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "SOURCES"))
            wim = os.path.join(tmp, "SOURCES", "INSTALL.WIM")
            with open(wim, "wb") as f:
                f.write(b"wim")
            self.assertEqual(W.find_wim_image(tmp), wim)

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Sources"))
            esd = os.path.join(tmp, "Sources", "Install.esd")
            with open(esd, "wb") as f:
                f.write(b"esd")
            self.assertEqual(W.find_wim_image(tmp), esd)

        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(W.find_wim_image(tmp))


class Wimlib(unittest.TestCase):
    def run_fake(self, body, stopped=lambda: False, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "wimlib-imagex")
            with open(fake, "w") as f:
                f.write("#!/bin/sh\n" + body + "\n")
            os.chmod(fake, 0o755)
            seen = []
            with mock.patch.object(W.deps_logic, "find_cmd", return_value=fake):
                code = W._wimlib(["split"], lambda d, t: seen.append((d, t)), stopped, **kwargs)
            return code, seen

    def test_progress_is_read_in_bytes(self):
        code, seen = self.run_fake(
            r"printf 'Splitting WIM: 60 MiB of 4107 MiB (1%%) written\r'")
        self.assertEqual(code, 0)
        self.assertEqual(seen, [(60 << 20, 4107 << 20)])

    def test_apply_progress_in_gib(self):
        _, seen = self.run_fake(
            r"printf 'Extracting file data: 3 GiB of 11 GiB (27%%) done\r'")
        self.assertEqual(seen, [(3 << 30, 11 << 30)])

    def test_a_solid_esd_is_reported_not_raised(self):
        self.assertEqual(self.run_fake("exit 68", allow_solid=True)[0], W.WIMLIB_ERR_SOLID)

    def test_solid_esd_raises_by_default(self):
        with self.assertRaises(OSError):
            self.run_fake("exit 68")

    def test_another_failure_raises_with_what_wimlib_said(self):
        with self.assertRaises(OSError) as caught:
            self.run_fake("echo 'ERROR: disk full'; exit 1")
        self.assertIn("disk full", str(caught.exception))

    def test_stopping_kills_it(self):
        with self.assertRaises(W.Stopped):
            self.run_fake("echo line; exec sleep 30", stopped=lambda: True)


class Fill(unittest.TestCase):
    def locale(self):
        return {k: k for k in ("copy_base", "copy_wim", "split_wim", "conv_lzx", "no_space")}

    def test_ntfs_copies_case_insensitive_wim_directly(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            os.makedirs(os.path.join(src, "SOURCES"))
            with open(os.path.join(src, "SOURCES", "INSTALL.WIM"), "wb") as f:
                f.write(b"0123456789abcdef")
            statuses = []
            with mock.patch.object(W, "SPLIT_FROM", 8):
                W._fill(src, dst, False, self.locale(), statuses.append,
                        lambda d, t: None, lambda: False)
            self.assertEqual(statuses, ["copy_base", "copy_wim"])
            with open(os.path.join(dst, "sources", "INSTALL.WIM"), "rb") as f:
                self.assertEqual(f.read(), b"0123456789abcdef")

    def test_fat32_splits_large_wim(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            os.makedirs(os.path.join(src, "sources"))
            wim = os.path.join(src, "sources", "install.wim")
            with open(wim, "wb") as f:
                f.write(b"0123456789")
            calls = []

            def fake_wimlib(args, progress, stopped, allow_solid=False):
                calls.append((args, allow_solid))
                return 0

            with mock.patch.object(W, "SPLIT_FROM", 8), \
                 mock.patch.object(W, "_wimlib", side_effect=fake_wimlib):
                W._fill(src, dst, True, self.locale(), lambda s: None,
                        lambda d, t: None, lambda: False)
            self.assertEqual(calls, [(
                ["split", wim, os.path.join(dst, "sources", "install.swm"), W.SPLIT_MB],
                True,
            )])

    def test_solid_esd_is_repacked_into_temp_dir_and_cleaned_up(self):
        with tempfile.TemporaryDirectory() as src, \
             tempfile.TemporaryDirectory() as dst, \
             tempfile.TemporaryDirectory() as cache:
            os.makedirs(os.path.join(src, "sources"))
            esd = os.path.join(src, "sources", "install.esd")
            with open(esd, "wb") as f:
                f.write(b"0123456789")
            calls = []
            repack_dirs = []

            def fake_wimlib(args, progress, stopped, allow_solid=False):
                calls.append((args, allow_solid))
                if len(calls) == 1:
                    with open(args[2], "wb") as f:
                        f.write(b"partial")
                    return W.WIMLIB_ERR_SOLID
                if args[0] == "export":
                    repack_dirs.append(os.path.dirname(args[3]))
                    self.assertTrue(os.path.isdir(os.path.dirname(args[3])))
                return 0

            with mock.patch.object(W, "SPLIT_FROM", 8), \
                 mock.patch.object(W, "_wimlib", side_effect=fake_wimlib), \
                 mock.patch.object(W.GLib, "get_user_cache_dir", return_value=cache):
                W._fill(src, dst, True, self.locale(), lambda s: None,
                        lambda d, t: None, lambda: False)

            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[0][0][0], "split")
            self.assertTrue(calls[0][1])
            self.assertEqual(calls[1][0][0], "export")
            self.assertFalse(calls[1][1])
            self.assertEqual(calls[2][0][0], "split")
            self.assertEqual(calls[2][0][1], calls[1][0][3])
            self.assertFalse(calls[2][1])
            self.assertFalse(os.path.exists(os.path.join(dst, "sources", "install.swm")))
            self.assertFalse(os.path.exists(repack_dirs[0]))

    def test_export_returning_68_raises(self):
        with tempfile.TemporaryDirectory() as src, \
             tempfile.TemporaryDirectory() as dst, \
             tempfile.TemporaryDirectory() as cache, \
             tempfile.TemporaryDirectory() as bindir:
            os.makedirs(os.path.join(src, "sources"))
            with open(os.path.join(src, "sources", "install.esd"), "wb") as f:
                f.write(b"0123456789")
            fake = os.path.join(bindir, "wimlib-imagex")
            with open(fake, "w") as f:
                f.write("#!/bin/sh\nexit 68\n")
            os.chmod(fake, 0o755)
            with mock.patch.object(W, "SPLIT_FROM", 8), \
                 mock.patch.object(W.deps_logic, "find_cmd", return_value=fake), \
                 mock.patch.object(W.GLib, "get_user_cache_dir", return_value=cache):
                with self.assertRaises(OSError):
                    W._fill(src, dst, True, self.locale(), lambda s: None,
                            lambda d, t: None, lambda: False)


class WriteWindows(unittest.TestCase):
    def test_drive_replaced_during_iso_mount_is_left_alone(self):
        confirmed = object()
        identity = [confirmed]

        @contextmanager
        def mount_iso(_iso):
            identity[0] = object()
            yield "/iso"

        with mock.patch.object(W, "bus"), \
             mock.patch.object(W, "resolve", return_value="/block/sdb"), \
             mock.patch.object(W, "mounted_iso", mount_iso), \
             mock.patch.object(U, "drive_identity", side_effect=lambda dev: identity[0]), \
             mock.patch.object(W, "unmount_all") as unmount_all, \
             mock.patch.object(W, "make_volume") as make_volume:
            with self.assertRaises(OSError):
                W.write_windows("/fake.iso", "/dev/sdb", mock.Mock(), mock.Mock(),
                                lambda: False, expected_ident=confirmed)
            unmount_all.assert_not_called()
            make_volume.assert_not_called()

    def test_mounts_iso_before_wiping_drive(self):
        with mock.patch.object(W, "bus"), \
             mock.patch.object(W, "resolve", return_value="/block/sdb"), \
             mock.patch.object(W, "mounted_iso", side_effect=U.PortalPath("/run/flatpak/doc/1/a.iso")), \
             mock.patch.object(W, "unmount_all") as unmount_all, \
             mock.patch.object(W, "make_volume") as make_volume:
            with self.assertRaises(U.PortalPath):
                W.write_windows("/run/flatpak/doc/1/a.iso", "/dev/sdb",
                                lambda s: None, lambda d, t: None, lambda: False)
            make_volume.assert_not_called()
            unmount_all.assert_not_called()


def fake_core(sectors):
    """A core.img: no_rs_length set, an old blocklist left in the first sector."""
    core = bytearray(sectors * 512)
    core[W.NO_RS_LENGTH:W.NO_RS_LENGTH + 2] = (0x400).to_bytes(2, "little")
    core[500:512] = (7).to_bytes(8, "little") + (3).to_bytes(2, "little") + (0x900).to_bytes(2, "little")
    return bytes(core[:-100])


class BiosBoot(unittest.TestCase):
    def setUp(self):
        self.boot_img = bytes(range(256)) * 2
        self.sector0 = bytearray(512)
        self.sector0[0x1b8:0x1fe] = b"\xab" * (0x1fe - 0x1b8)
        self.boot, self.core = W.bios_boot_code(self.boot_img, fake_core(20), bytes(self.sector0))

    def test_the_partition_table_survives(self):
        self.assertEqual(self.boot[0x1b8:0x1fe], b"\xab" * (0x1fe - 0x1b8))
        self.assertEqual(self.boot[0x1fe:], self.boot_img[0x1fe:])

    def test_boot_img_points_at_sector_1(self):
        self.assertEqual(int.from_bytes(self.boot[0x5c:0x64], "little"), 1)
        self.assertEqual(self.boot[0x64], 0xFF)
        self.assertEqual(self.boot[0x66:0x68], b"\x90\x90")

    def test_the_blocklist_loads_the_rest_after_the_first_sector(self):
        self.assertEqual(len(self.core), 20 * 512)
        start = int.from_bytes(self.core[500:508], "little")
        length = int.from_bytes(self.core[508:510], "little")
        segment = int.from_bytes(self.core[510:512], "little")
        self.assertEqual((start, length, segment), (2, 19, 0x820))
        # and a terminator below it
        self.assertEqual(self.core[488:500], bytes(12))

    def test_a_core_too_big_for_the_gap_is_refused(self):
        with self.assertRaises(OSError):
            W.bios_boot_code(self.boot_img, fake_core(2048), bytes(512))

    def test_single_sector_core_is_refused(self):
        with self.assertRaises(OSError):
            W.bios_boot_code(self.boot_img, bytes(512), bytes(512))

    def test_version_mismatch_marker_is_refused(self):
        core = bytearray(fake_core(4))
        core[W.NO_RS_LENGTH:W.NO_RS_LENGTH + 2] = b"\xff\xff"
        with self.assertRaises(OSError):
            W.bios_boot_code(self.boot_img, bytes(core), bytes(512))

    def test_partition_start_caps_the_core_gap(self):
        mbr = bytearray(512)
        struct.pack_into("<I", mbr, 0x1c6, 10)
        _, core = W.bios_boot_code(self.boot_img, fake_core(9), bytes(mbr))
        self.assertEqual(len(core), 9 * 512)
        with self.assertRaises(OSError):
            W.bios_boot_code(self.boot_img, fake_core(10), bytes(mbr))
        struct.pack_into("<I", mbr, 0x1c6, 1)
        with self.assertRaises(OSError):
            W.bios_boot_code(self.boot_img, fake_core(2), bytes(mbr))


if __name__ == "__main__":
    unittest.main()
