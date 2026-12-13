# Lufux

<img src="lufux.svg" align="right" width="180" alt="Lufux Logo">

**English | [Русский](README_ru.md)**

A simple GUI tool for making bootable USB drives on Linux: ISOHybrid images, Windows installers and Windows To Go. Built with Python, GTK4 and Libadwaita.

<p align="left">
  <a href="https://github.com/Advnirr/lufux/releases">
    <img src="https://img.shields.io/badge/release-v1.4.2--stable-007EC6?style=flat-square" alt="Release">
  </a>
  <a href="https://github.com/Advnirr/lufux/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/license-GPL--3.0-FF5722?style=flat-square" alt="License">
  </a>
</p>

---

## ⚙️ Features

* **Windows Support:** Automatically detects Windows ISOs and applies the correct partition scheme (GPT/FAT32 for UEFI, or MBR/NTFS for Legacy BIOS).
* **Large WIM Handling:** Automatically detects solid `.esd` archives and `.wim` files larger than 4GB, splitting or converting them on the fly to bypass FAT32 limitations.
* **Windows To Go:** Installs Windows onto the USB drive itself, so it boots as a full portable system rather than an installer. Writes a hand-built BCD store keyed to the drive's own GPT GUIDs, verified to reach OOBE from a real removable stick.
* **Edition Choice:** A multi-edition ISO gets a list, so Windows To Go deploys the edition you pick instead of whichever one happens to come first.
* **Drive Speed Check:** Measures sequential and 4 KB random writes before a Windows To Go deployment and warns you if the drive is too slow to run Windows from.
* **Linux / Isohybrid Support:** Writes images directly block-for-block through UDisks2 with optional post-write verification for guaranteed bootability of Linux distributions.
* **Native:** GTK4/Adwaita interface.

<details>
<summary><b>Screenshots</b></summary>

<img src="screenshots/drive.png" alt="Choosing a drive">

<img src="screenshots/windows.png" alt="A Windows image">

<img src="screenshots/togo.png" alt="Windows To Go, ready to write">

<img src="screenshots/flashing.png" alt="Writing the drive">

</details>

## 📦 Dependencies

To run Lufux, you need the following system packages (all disk work goes through `udisks2`, no root needed):

* **Arch Linux:** `python-gobject`, `gtk4`, `libadwaita`, `wimlib`, `dosfstools`, `ntfs-3g`, `udisks2` (optional for MBR/Legacy BIOS: `grub`)
* **Debian / Ubuntu:** `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `wimtools`, `dosfstools`, `ntfs-3g`, `udisks2` (optional for MBR/Legacy BIOS: `grub-common`, `grub-pc-bin`)
* **Fedora:** `python3-gobject`, `gtk4`, `libadwaita`, `wimlib-utils`, `dosfstools`, `ntfsprogs`, `udisks2` (optional for MBR/Legacy BIOS: `grub2-tools`, `grub2-pc-modules`)

## 🚀 Installation

### Arch Linux / CachyOS (Recommended)

**Installation via AUR Helper**

The package is available on the Arch User Repository, so you can install it using Yay:
```bash
yay -S lufux-git
```

**Installation via PKGBUILD**

On Arch and Arch-based distributions you can build the package from the `PKGBUILD`:
```bash
git clone https://github.com/Advnirr/lufux.git
cd lufux
makepkg -si
```

### Debian / Ubuntu

Download `lufux_<version>_all.deb` from [Releases](https://github.com/Advnirr/lufux/releases) and install it:
```bash
sudo apt install ./lufux_*_all.deb
```
Works on Debian 13 and Ubuntu 24.04 or newer.

### Fedora

Download the `.rpm` from [Releases](https://github.com/Advnirr/lufux/releases) and install it:
```bash
sudo dnf install ./lufux-*.noarch.rpm
```

You can also build both packages with `tools/build-packages.sh`. It needs `dpkg-deb`, `rpmbuild` and `gettext` (`msgfmt`) and puts the files in `dist/`.

### Flatpak (Any Distro)

```bash
flatpak install --user https://advnirr.github.io/lufux/io.github.Advnirr.Lufux.flatpakref
```
Updates come with `flatpak update`. The host system still needs `udisks2`, `dosfstools` and `ntfs-3g` (`ntfsprogs` on Fedora). The Flatpak reads ISO images only from your home folder.

### Manual Run (Any Distro)
You can run Lufux directly from the source code without installing it system-wide:
```bash
git clone https://github.com/Advnirr/lufux.git
cd lufux
python3 main.py
```
Install the dependencies listed above first.

## 🧪 Tests

```bash
python3 -m unittest discover -s tests
```

They cover what can be checked without a drive: the BCD store Lufux builds,
reading GPT GUIDs, ISO inspection, drive filtering, direct writing and
verification, Windows and Windows To Go logic, the capacity check, dependency
detection, the speed test, translation catalogs, version consistency and
`PKGBUILD` checksums. They never touch a real device and do not need root.

## 🌐 Translations

Strings live in `po/` as gettext catalogs (English, Russian and German are
included). To add a language, copy `po/lufux.pot` to `po/<code>.po` (for
example `fr.po`) and translate it. After changing strings in the code, run
`tools/update-po.sh`. A source checkout reads `po/` directly; packages compile
it with `msgfmt`. The tests fail if a string is missing from a catalog or a
translation loses a `{placeholder}`.

## ⚠️ Warnings

* **The selected drive is erased completely,** in every mode. Check the device name on the summary page before you start.
* **NVMe drives are not listed.** This also hides Thunderbolt / USB4 enclosures, which connect the SSD over PCIe instead of USB. A normal USB-C enclosure works: `lsblk -o NAME,TRAN` shows `usb` for it. The filter keeps the internal system drive out of the list, and Lufux cannot tell the two apart yet. Fixing this needs someone with that hardware to help test.
* **Wait for the Done button before pulling the drive out.** Lufux unmounts everything before it reports success. Cancelling or closing the app during a flash cleanly unmounts the image and drive without leaving stale mounts, but any previous data on the drive is already erased and the drive will be unbootable until you flash it again or reformat it.
* **During a long flash the log stays quiet.** Only stage names go to the log, while the progress bar shows live speed and ETA.
* **Windows To Go needs a fast drive.** Writing takes hours, and then Windows runs from that drive. A cheap USB 2.0 stick is bad at both. Lufux tests the drive first and warns you if it is too slow.
* **If Windows To Go crashes with INACCESSIBLE_BOOT_DEVICE (0x7B), try another USB port.** A working drive can fail on one USB controller and boot fine on another. `lsusb -t` shows which bus the drive is on, and `grep -H . /sys/bus/usb/devices/usb*/serial` shows which controller each bus belongs to.

## 💜 Support

If Lufux helped you, you can support development:

**USDT** · TON network

```
UQDFela8stCZykNL2cLw2erPkzjAgSf-GLXoJuiTEmEckTNB
```

## License
This project is licensed under the GNU General Public License v3.0 (GPL-3.0). See the [LICENSE](LICENSE) file for details.
