"""The dd mode: the copy itself and which disks udisks lets through."""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import universal_logic as U
import udisks_logic as D


class Copy(unittest.TestCase):
    def run_copy(self, image, target, stopped=lambda: False):
        with tempfile.TemporaryDirectory() as tmp:
            iso = os.path.join(tmp, "image.iso")
            with open(iso, "wb") as f:
                f.write(image)
            dev = os.path.join(tmp, "dev")
            with open(dev, "wb") as f:
                f.write(target)
            fd = os.open(dev, os.O_RDWR)
            try:
                seen = []
                done = U.copy_image(iso, fd, lambda d, t: seen.append((d, t)), stopped)
            finally:
                os.close(fd)
            with open(dev, "rb") as f:
                return done, f.read(), seen

    def test_the_image_lands_at_the_start(self):
        image = os.urandom(U.CHUNK + 123)
        done, data, seen = self.run_copy(image, b"\xff" * (U.CHUNK * 3))
        self.assertTrue(done)
        self.assertEqual(data[:len(image)], image)
        self.assertEqual(seen[-1], (len(image), len(image)))

    def test_the_old_backup_gpt_is_wiped(self):
        done, data, _ = self.run_copy(b"\x01" * 4096, b"\xff" * (U.TAIL * 4))
        self.assertEqual(data[-U.TAIL:], bytes(U.TAIL))
        # what lies between the image and the tail is left alone
        self.assertEqual(data[4096:4097], b"\xff")

    def test_tail_wipe_when_target_is_within_tail_of_image(self):
        image = b"\x02" * 4096
        target = b"\xff" * (4096 + 8192)
        done, data, _ = self.run_copy(image, target)
        self.assertTrue(done)
        self.assertEqual(data[:4096], image)
        self.assertEqual(data[4096:], bytes(8192))

    def test_empty_image_is_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso = os.path.join(tmp, "empty.iso")
            open(iso, "wb").close()
            dev = os.path.join(tmp, "dev")
            original = b"\xaa" * 8192
            with open(dev, "wb") as f:
                f.write(original)
            fd = os.open(dev, os.O_RDWR)
            try:
                with self.assertRaises(ValueError):
                    U.copy_image(iso, fd, lambda d, t: None, lambda: False)
            finally:
                os.close(fd)
            with open(dev, "rb") as f:
                self.assertEqual(f.read(), original)

    def test_oversized_image_is_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso = os.path.join(tmp, "big.iso")
            with open(iso, "wb") as f:
                f.write(b"\x55" * 16384)
            dev = os.path.join(tmp, "dev")
            original = b"\xaa" * 8192
            with open(dev, "wb") as f:
                f.write(original)
            fd = os.open(dev, os.O_RDWR)
            try:
                with self.assertRaises(OSError):
                    U.copy_image(iso, fd, lambda d, t: None, lambda: False)
            finally:
                os.close(fd)
            with open(dev, "rb") as f:
                self.assertEqual(f.read(), original)

    def test_stopping_writes_nothing_more(self):
        image = os.urandom(U.CHUNK * 2)
        calls = []
        def stopped():
            calls.append(1)
            return len(calls) > 1
        done, data, _ = self.run_copy(image, bytes(U.CHUNK * 4), stopped)
        self.assertFalse(done)
        self.assertEqual(data[:U.CHUNK], image[:U.CHUNK])
        self.assertEqual(data[U.CHUNK:U.CHUNK * 2], bytes(U.CHUNK))


class Verify(unittest.TestCase):
    def check(self, image, target):
        with tempfile.TemporaryDirectory() as tmp:
            iso = os.path.join(tmp, "image.iso")
            with open(iso, "wb") as f:
                f.write(image)
            dev = os.path.join(tmp, "dev")
            with open(dev, "wb") as f:
                f.write(target)
            fd = os.open(dev, os.O_RDWR)
            try:
                return U.verify_image(iso, fd, lambda d, t: None, lambda: False)
            finally:
                os.close(fd)

    def test_a_good_copy_passes(self):
        image = os.urandom(U.CHUNK * 2 + 4096)
        self.assertTrue(self.check(image, image + bytes(U.CHUNK)))

    def test_a_changed_byte_fails(self):
        image = os.urandom(U.CHUNK * 2)
        bad = bytearray(image)
        bad[U.CHUNK + 5] ^= 1
        with self.assertRaises(U.Mismatch):
            self.check(image, bytes(bad))

    def test_a_drive_smaller_than_the_image_fails(self):
        image = os.urandom(U.CHUNK * 2)
        with self.assertRaises(U.Mismatch):
            self.check(image, image[:U.CHUNK])


def disk(dev, size=8 << 30, removable=False, bus="usb", partition=False,
         hint_system=False, hint_ignore=False, read_only=False, time_detected=0):
    drive = "/drive/" + dev
    block = {"org.freedesktop.UDisks2.Block": {
        "Device": list(dev.encode()) + [0], "Size": size, "Drive": drive,
        "HintSystem": hint_system, "HintIgnore": hint_ignore, "ReadOnly": read_only}}
    if partition:
        block["org.freedesktop.UDisks2.Partition"] = {}
    return {
        "/block/" + dev + ("p" if partition else ""): block,
        drive: {"org.freedesktop.UDisks2.Drive": {
            "Removable": removable, "ConnectionBus": bus, "Vendor": "Ven", "Model": "Stick",
            "Serial": "", "WWN": "", "TimeDetected": time_detected}},
    }


class Listing(unittest.TestCase):
    def listed(self, *disks):
        objects = {}
        for d in disks:
            objects.update(d)
        with mock.patch.object(D, "objects", return_value=objects), \
             mock.patch.object(D, "_root_backing_disks", return_value=set()), \
             mock.patch.object(D, "bus"):
            return [dev for dev, _, _ in D.list_drives()]

    def test_usb_and_removable_disks_are_listed(self):
        self.assertEqual(self.listed(disk("/dev/sdb"), disk("/dev/sdc", removable=True, bus="")),
                         ["/dev/sdb", "/dev/sdc"])

    def test_an_internal_disk_is_not(self):
        self.assertEqual(self.listed(disk("/dev/sda", bus="")), [])

    def test_nvme_and_partitions_are_not(self):
        # the nvme rule is issue #2: an enclosure looks like the system disk
        self.assertEqual(self.listed(disk("/dev/nvme1n1"), disk("/dev/sdb", partition=True)), [])

    def test_an_empty_card_reader_is_not(self):
        self.assertEqual(self.listed(disk("/dev/sdd", size=0, removable=True)), [])

    def test_system_ignore_and_readonly_hints_are_excluded(self):
        self.assertEqual(self.listed(
            disk("/dev/sdb", hint_system=True),
            disk("/dev/sdc", hint_ignore=True),
            disk("/dev/sdd", read_only=True),
        ), [])

    def test_disk_with_root_or_boot_mount_is_excluded(self):
        for mp in (b"/\x00", b"/boot\x00"):
            with self.subTest(mount=mp):
                objs = disk("/dev/sdb")
                objs["/block/sdb1"] = {
                    D.BLOCK: {"Device": list(b"/dev/sdb1\x00"), "Size": 4 << 30, "Drive": "/drive//dev/sdb"},
                    D.PARTITION: {"Table": "/block//dev/sdb"},
                    D.FILESYSTEM: {"MountPoints": [list(mp)]},
                }
                self.assertEqual(self.listed(objs), [])

    def test_disk_with_active_swap_is_excluded(self):
        objs = disk("/dev/sdb")
        objs["/block/sdb1"] = {
            D.BLOCK: {"Device": list(b"/dev/sdb1\x00"), "Size": 2 << 30, "Drive": "/drive//dev/sdb"},
            D.PARTITION: {"Table": "/block//dev/sdb"},
            D.SWAPSPACE: {"Active": True},
        }
        self.assertEqual(self.listed(objs), [])

    def test_disk_with_luks_cleartext_mounted_at_root_is_excluded(self):
        objs = disk("/dev/sdb")
        objs["/block/sdb1"] = {
            D.BLOCK: {"Device": list(b"/dev/sdb1\x00"), "Size": 4 << 30, "Drive": "/drive//dev/sdb"},
            D.PARTITION: {"Table": "/block//dev/sdb"},
            D.ENCRYPTED: {"CleartextDevice": "/block/dm-0"},
        }
        objs["/block/dm-0"] = {
            D.BLOCK: {"Device": list(b"/dev/dm-0\x00"), "Size": 4 << 30,
                      "CryptoBackingDevice": "/block/sdb1"},
            D.FILESYSTEM: {"MountPoints": [list(b"/\x00")]},
        }
        self.assertEqual(self.listed(objs), [])


class Identity(unittest.TestCase):
    def identity(self, objects, dev="/dev/sdb"):
        with mock.patch.object(D, "objects", return_value=objects), \
             mock.patch.object(D, "bus"), \
             mock.patch.object(D, "resolve", return_value="/block/" + dev):
            return D.drive_identity(dev)

    def test_another_disk_under_the_same_name_differs(self):
        first = disk("/dev/sdb")
        other = disk("/dev/sdb", size=16 << 30)
        self.assertNotEqual(self.identity(first), self.identity(other))

    def test_time_detected_distinguishes_replugged_drives(self):
        first = disk("/dev/sdb", time_detected=1000)
        replugged = disk("/dev/sdb", time_detected=2000)
        self.assertNotEqual(self.identity(first), self.identity(replugged))

    def test_the_same_disk_is_the_same(self):
        self.assertEqual(self.identity(disk("/dev/sdb")), self.identity(disk("/dev/sdb")))

    def test_an_unknown_name_is_none(self):
        self.assertIsNone(self.identity({}))


class MountedIso(unittest.TestCase):
    def test_loop_is_deleted_on_normal_and_exceptional_exit(self):
        loop = "/block/loop0"
        for abort in (False, True):
            with self.subTest(abort=abort), tempfile.NamedTemporaryFile() as iso, \
                 tempfile.TemporaryDirectory() as mountpoint, \
                 mock.patch.object(D, "bus"), \
                 mock.patch.object(D, "call") as call, \
                 mock.patch.object(D, "_wait_for_iso_fs", return_value=loop) as wait, \
                 mock.patch.object(D, "mount", return_value=mountpoint) as mount, \
                 mock.patch.object(D, "unmount") as unmount:
                order = mock.Mock()
                for name, operation in (("call", call), ("wait", wait),
                                        ("mount", mount), ("unmount", unmount)):
                    order.attach_mock(operation, name)
                call.return_value = (mock.Mock(unpack=mock.Mock(return_value=(loop,))), None)
                try:
                    with D.mounted_iso(iso.name, interactive=False) as root:
                        self.assertEqual(root, mountpoint)
                        if abort:
                            raise RuntimeError("consumer aborted")
                except RuntimeError as err:
                    self.assertTrue(abort)
                    self.assertEqual(str(err), "consumer aborted")
                self.assertEqual(
                    [entry.args[3] if entry[0] == "call" else entry[0]
                     for entry in order.mock_calls if entry[0] != "call().unpack"],
                    ["LoopSetup", "wait", "mount", "unmount", "Delete"],
                )


if __name__ == "__main__":
    unittest.main()
