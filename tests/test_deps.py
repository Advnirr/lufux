"""Dependency detection and the install command built from it.

The command is handed to pkexec, so it is built as argv lists and never as a
shell string; these tests are what keeps a package name from becoming one.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import deps_logic as D


class InstallCommand(unittest.TestCase):
    def cmd(self, missing, base="arch"):
        with mock.patch.object(D, "get_distro_info", return_value=(base, "Test Linux")):
            return D.get_install_cmd(missing)

    def test_arch_installs_in_one_step(self):
        self.assertEqual(self.cmd(["wimlib-imagex"]),
                         [["pkexec", "pacman", "-S", "--noconfirm", "wimlib"]])

    def test_debian_updates_before_installing(self):
        self.assertEqual(self.cmd(["mkfs.ntfs"], base="debian"), [
            ["pkexec", "apt-get", "update"],
            ["pkexec", "apt-get", "install", "-y", "ntfs-3g"],
        ])

    def test_fedora_uses_its_own_package_names(self):
        self.assertEqual(self.cmd(["wimlib-imagex", "mkfs.ntfs"], base="fedora"),
                         [["pkexec", "dnf", "install", "-y", "ntfsprogs", "wimlib-utils"]])

    def test_packages_are_deduplicated_and_ordered(self):
        cmd = self.cmd(["mkfs.ntfs", "mkfs.ntfs", "mkfs.vfat"])
        self.assertEqual(cmd[0][-2:], ["dosfstools", "ntfs-3g"])

    def test_one_command_can_need_two_packages(self):
        # Debian and Fedora ship grub-mkimage and the BIOS modules separately
        self.assertEqual(self.cmd(["grub-mkimage"], base="debian")[1][-2:],
                         ["grub-common", "grub-pc-bin"])
        self.assertEqual(self.cmd(["grub-mkimage"], base="fedora")[0][-2:],
                         ["grub2-pc-modules", "grub2-tools"])
        self.assertEqual(self.cmd(["grub-mkimage"])[0][-1], "grub")

    def test_nothing_to_install_returns_nothing(self):
        self.assertIsNone(self.cmd([]))
        self.assertIsNone(self.cmd(["something-not-in-the-map"]))

    def test_an_unrecognised_distro_is_not_guessed_at(self):
        self.assertIsNone(self.cmd(["mkfs.vfat"], base="unknown"))

    def test_the_command_is_argv_lists_never_a_shell_string(self):
        for base in ("arch", "debian", "fedora"):
            with self.subTest(base=base):
                for step in self.cmd(["mkfs.vfat", "grub-mkimage"], base=base):
                    self.assertIsInstance(step, list)
                    self.assertTrue(all(isinstance(arg, str) for arg in step))
                    self.assertEqual(step[0], "pkexec")


class RequiredCommands(unittest.TestCase):
    def test_every_required_command_is_packaged_on_every_distro(self):
        required = {"wimlib-imagex", "grub-mkimage", "mkfs.vfat", "mkfs.ntfs"}
        with mock.patch.object(D, "_have_cmd", return_value=False):
            required |= set(D.check_dependencies(bios_boot=False))
            required |= set(D.check_dependencies(bios_boot=True))
        for base, packages in D.PKG_MAP.items():
            with self.subTest(base=base):
                self.assertEqual([cmd for cmd in sorted(required) if cmd not in packages], [])

    def test_gpt_media_and_windows_to_go_need_only_wimlib(self):
        with mock.patch.object(D, "_have_cmd", return_value=False):
            self.assertEqual(D.check_dependencies(), ["wimlib-imagex"])
        with mock.patch.object(D, "_have_cmd", lambda name: name == "wimlib-imagex"):
            self.assertEqual(D.check_dependencies(), [])

    def test_the_dd_path_needs_nothing(self):
        with mock.patch.object(D, "_have_cmd", return_value=False):
            self.assertEqual(D.check_dependencies(windows=False), [])

    def test_a_command_only_in_sbin_counts_as_present(self):
        # sbin is off a normal user's PATH on Debian, where shutil.which alone
        # reports parted missing while it is installed
        with mock.patch.object(D.shutil, "which", return_value=None), \
             mock.patch.object(D.os, "access", lambda path, mode: path == "/sbin/parted"):
            self.assertTrue(D._have_cmd("parted"))
            self.assertFalse(D._have_cmd("rsync"))

    def test_find_cmd_rejects_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir = os.path.join(tmp, "wimlib-imagex")
            os.mkdir(fake_dir)
            with mock.patch.object(D.shutil, "which", return_value=fake_dir), \
                 mock.patch.object(D, "SEARCH_DIRS", (tmp,)):
                self.assertIsNone(D.find_cmd("wimlib-imagex"))


class DistroAndPackages(unittest.TestCase):
    def distro_from(self, content, flatpak=False):
        with tempfile.TemporaryDirectory() as tmp:
            os_rel = os.path.join(tmp, "os-release")
            with open(os_rel, "w", encoding="utf-8") as f:
                f.write(content)
            with mock.patch.object(D, "_os_release_paths", return_value=(os_rel,)), \
                 mock.patch.object(D, "in_flatpak", return_value=flatpak):
                return D.get_distro_info()

    def test_id_wins_over_id_like_regardless_of_order(self):
        self.assertEqual(
            self.distro_from("ID_LIKE=ubuntu\nID=arch\nPRETTY_NAME=\"Arch\"\n"),
            ("arch", "Arch"),
        )
        self.assertEqual(
            self.distro_from("ID_LIKE=debian\nID=customlinux\nPRETTY_NAME=\"Custom\"\n"),
            ("debian", "Custom"),
        )

    def test_single_quoted_values_are_stripped(self):
        self.assertEqual(
            self.distro_from("ID='fedora'\nPRETTY_NAME='Fedora 42'\n"),
            ("fedora", "Fedora 42"),
        )

    def test_flatpak_reads_host_os_release_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            host_rel = os.path.join(tmp, "host-os-release")
            sandbox_rel = os.path.join(tmp, "sandbox-os-release")
            with open(host_rel, "w", encoding="utf-8") as f:
                f.write('ID=arch\nPRETTY_NAME="Host Arch"\n')
            with open(sandbox_rel, "w", encoding="utf-8") as f:
                f.write('ID=debian\nPRETTY_NAME="Flatpak Runtime"\n')
            with mock.patch.object(D, "in_flatpak", return_value=True):
                self.assertEqual(D._os_release_paths()[0], "/run/host/os-release")
            with mock.patch.object(D, "in_flatpak", return_value=True), \
                 mock.patch.object(D, "_os_release_paths", return_value=(host_rel, sandbox_rel)):
                self.assertEqual(D.get_distro_info(), ("arch", "Host Arch"))

    def test_missing_packages(self):
        self.assertEqual(D.missing_packages(["mkfs.ntfs", "grub-mkimage"], base="debian"),
                         ["grub-common", "grub-pc-bin", "ntfs-3g"])
        self.assertEqual(D.missing_packages(["mkfs.vfat"], base="unknown"), [])
        self.assertEqual(D.missing_packages(["unknown-cmd"], base="arch"), [])

    def test_can_run_install_cmd_false_in_flatpak(self):
        cmd = [["pkexec", "pacman", "-S", "--noconfirm", "wimlib"]]
        with mock.patch.object(D, "in_flatpak", return_value=True), \
             mock.patch.object(D, "find_cmd", return_value="/usr/bin/fake"):
            self.assertFalse(D.can_run_install_cmd(cmd))
        with mock.patch.object(D, "in_flatpak", return_value=False), \
             mock.patch.object(D, "find_cmd", return_value="/usr/bin/fake"):
            self.assertTrue(D.can_run_install_cmd(cmd))
        with mock.patch.object(D, "in_flatpak", return_value=False), \
             mock.patch.object(D, "find_cmd", return_value=None):
            self.assertFalse(D.can_run_install_cmd(cmd))


class BiosGrub(unittest.TestCase):
    def check(self, bios_boot, have_cmds=(), have_module=False):
        # every other tool is present, so only the GRUB checks decide
        with mock.patch.object(D, "_have_cmd", lambda name: name in have_cmds or not name.startswith("grub")), \
             mock.patch.object(D.os.path, "isfile", lambda path: have_module and path in D.GRUB_BIOS_MODULES):
            return D.check_dependencies(bios_boot=bios_boot)

    def test_only_mbr_media_asks_for_grub(self):
        self.assertEqual(self.check(bios_boot=False), [])
        self.assertEqual(self.check(bios_boot=True), ["grub-mkimage"])

    def test_fedoras_grub2_mkimage_counts(self):
        self.assertEqual(self.check(True, have_cmds=("grub2-mkimage",), have_module=True), [])

    def test_the_command_without_bios_modules_is_not_enough(self):
        # a UEFI-only GRUB has grub-mkimage and would fail after the wipe
        self.assertEqual(self.check(True, have_cmds=("grub-mkimage",)), ["grub-mkimage"])

    def test_mbr_media_does_not_need_wimlib(self):
        with mock.patch.object(D, "_have_cmd", lambda name: name == "grub-mkimage"), \
             mock.patch.object(D.os.path, "isfile", return_value=True):
            self.assertEqual(D.check_dependencies(bios_boot=True), [])

    def test_find_grub_bios_dir_requires_boot_img_and_all_four_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in D.GRUB_BIOS_FILES:
                open(os.path.join(tmp, name), "wb").close()
            with mock.patch.object(D, "GRUB_BIOS_DIRS", (tmp,)):
                self.assertEqual(D.find_grub_bios_dir(), tmp)
            for name in D.GRUB_BIOS_FILES:
                with self.subTest(missing=name):
                    path = os.path.join(tmp, name)
                    os.remove(path)
                    try:
                        with mock.patch.object(D, "GRUB_BIOS_DIRS", (tmp,)):
                            self.assertIsNone(D.find_grub_bios_dir())
                    finally:
                        open(path, "wb").close()


if __name__ == "__main__":
    unittest.main()
