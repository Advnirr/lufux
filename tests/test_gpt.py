"""gpt_guids reads a GPT itself; check it against a disk parted made and sfdisk reads.

The GUIDs go into the BCD as raw bytes and are never printed, so a mixed-endian
slip here produces a store that boots nothing and says nothing about why.
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bcd_logic as B


def _find_tool(name):
    found = shutil.which(name)
    if found:
        return found
    for directory in ("/sbin", "/usr/sbin"):
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


PARTED = _find_tool("parted")
SFDISK = _find_tool("sfdisk")
HAVE_TOOLS = bool(PARTED and SFDISK)


def make_synthetic_gpt(sector_size, disk_guid, part_guids, *, bad_crc=False, header_size=92):
    """Build a minimal GPT disk image for a given sector size."""
    entry_size = 128
    count = 128
    entry_lba = 2
    entries = bytearray(count * entry_size)
    type_guid = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7").bytes_le
    for idx, pguid in enumerate(part_guids):
        off = idx * entry_size
        entries[off:off + 16] = type_guid
        entries[off + 16:off + 32] = pguid

    header = bytearray(max(92, header_size))
    header[0:8] = b"EFI PART"
    struct.pack_into("<I", header, 0x08, 0x00010000)
    struct.pack_into("<I", header, 0x0C, header_size)
    struct.pack_into("<Q", header, 0x18, 1)
    header[0x38:0x48] = disk_guid
    struct.pack_into("<QII", header, 0x48, entry_lba, count, entry_size)
    crc = zlib.crc32(header[:header_size]) & 0xFFFFFFFF
    if bad_crc:
        crc ^= 1
    struct.pack_into("<I", header, 0x10, crc)

    img = bytearray(sector_size * entry_lba)
    img[sector_size:sector_size + len(header)] = header
    img += entries
    return bytes(img)


class SyntheticGpt(unittest.TestCase):
    DISK_GUID = uuid.UUID("12345678-1234-5678-9abc-def012345678").bytes_le
    PART1_GUID = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee").bytes_le
    PART2_GUID = uuid.UUID("11111111-2222-3333-4444-555555555555").bytes_le

    def write_img(self, data):
        f = tempfile.NamedTemporaryFile(delete=False)
        try:
            f.write(data)
        finally:
            f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_valid_gpt_reads_for_512_and_4096_byte_sectors(self):
        for sector in (512, 4096):
            with self.subTest(sector=sector):
                path = self.write_img(
                    make_synthetic_gpt(sector, self.DISK_GUID, [self.PART1_GUID, self.PART2_GUID])
                )
                self.assertEqual(B.gpt_guids(path, 1), (self.PART1_GUID, self.DISK_GUID))
                self.assertEqual(B.gpt_guids(path, 2), (self.PART2_GUID, self.DISK_GUID))

    def test_bad_crc32_is_refused(self):
        for sector in (512, 4096):
            with self.subTest(sector=sector):
                path = self.write_img(
                    make_synthetic_gpt(sector, self.DISK_GUID, [self.PART1_GUID], bad_crc=True)
                )
                with self.assertRaises(ValueError):
                    B.gpt_guids(path, 1)

    def test_truncated_header_is_refused(self):
        for sector in (512, 4096):
            with self.subTest(sector=sector):
                full = make_synthetic_gpt(sector, self.DISK_GUID, [self.PART1_GUID])
                path = self.write_img(full[:sector + 40])
                with self.assertRaises(ValueError):
                    B.gpt_guids(path, 1)
                extended = make_synthetic_gpt(sector, self.DISK_GUID, [self.PART1_GUID], header_size=128)
                path2 = self.write_img(extended[:sector + 100])
                with self.assertRaises(ValueError):
                    B.gpt_guids(path2, 1)


@unittest.skipUnless(HAVE_TOOLS, "needs parted and sfdisk")
class GptGuids(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="lufux-test-")
        cls.img = os.path.join(cls.tmp, "gpt.img")
        with open(cls.img, "wb") as f:
            f.truncate(64 << 20)
        # the same two-partition layout the Windows To Go script lays down
        subprocess.run([PARTED, "-s", cls.img, "mklabel", "gpt",
                        "mkpart", "ESP", "fat32", "1MiB", "33MiB",
                        "mkpart", "Windows", "ntfs", "33MiB", "100%"],
                       check=True, capture_output=True)
        out = subprocess.run([SFDISK, "--json", cls.img],
                             check=True, capture_output=True, text=True).stdout
        cls.table = json.loads(out)["partitiontable"]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_disk_guid_matches_sfdisk(self):
        _, disk = B.gpt_guids(self.img, 2)
        self.assertEqual(str(uuid.UUID(bytes_le=disk)).upper(), self.table["id"])

    def test_partition_guid_matches_sfdisk(self):
        for number in (1, 2):
            with self.subTest(partition=number):
                part, _ = B.gpt_guids(self.img, number)
                expected = self.table["partitions"][number - 1]["uuid"]
                self.assertEqual(str(uuid.UUID(bytes_le=part)).upper(), expected)

    def test_an_fd_reads_the_same_and_stays_open(self):
        fd = os.open(self.img, os.O_RDONLY)
        try:
            self.assertEqual(B.gpt_guids(fd, 2), B.gpt_guids(self.img, 2))
            os.fstat(fd)
        finally:
            os.close(fd)

    def test_guids_are_raw_and_of_the_right_length(self):
        part, disk = B.gpt_guids(self.img, 2)
        self.assertEqual((len(part), len(disk)), (16, 16))
        # bytes_le, not the printed order: the same UUID read the other way
        # round must not match
        self.assertNotEqual(str(uuid.UUID(bytes=part)).upper(),
                            self.table["partitions"][1]["uuid"])

    def test_an_unused_partition_is_refused(self):
        with self.assertRaises(ValueError):
            B.gpt_guids(self.img, 3)

    def test_a_disk_without_a_gpt_is_refused(self):
        empty = os.path.join(self.tmp, "empty.img")
        with open(empty, "wb") as f:
            f.truncate(8 << 20)
        with self.assertRaises(ValueError):
            B.gpt_guids(empty, 1)

    def test_the_guids_reach_the_store_unchanged(self):
        part, disk = B.gpt_guids(self.img, 2)
        store = B.build_bcd(part, disk)
        # raw, so they appear in the hive exactly as the GPT holds them
        self.assertIn(part, store)
        self.assertIn(disk, store)


if __name__ == "__main__":
    unittest.main()
