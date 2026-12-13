# Lufux

<img src="lufux.svg" align="right" width="180" alt="Lufux Logo">

**[English](README.md) | Русский**

Простая программа с графическим интерфейсом для создания загрузочных флешек в Linux: образы ISOHybrid, установщики Windows и Windows To Go. Написана на Python, GTK4 и Libadwaita.

<p align="left">
  <a href="https://github.com/Advnirr/lufux/releases">
    <img src="https://img.shields.io/badge/release-v1.4.2--stable-007EC6?style=flat-square" alt="Release">
  </a>
  <a href="https://github.com/Advnirr/lufux/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/license-GPL--3.0-FF5722?style=flat-square" alt="License">
  </a>
</p>

---

## ⚙️ Возможности

* **Поддержка Windows:** Сама распознаёт образ Windows и выбирает разметку: GPT/FAT32 для UEFI или MBR/NTFS для Legacy BIOS.
* **Большие WIM-файлы:** Находит сжатые `.esd` и `.wim` больше 4 ГБ и на лету разбивает или конвертирует их, чтобы обойти ограничение FAT32.
* **Windows To Go:** Устанавливает Windows прямо на флешку, и она загружается как обычная система, а не как установщик. Lufux сам собирает хранилище BCD под GPT-идентификаторы накопителя. Проверено до экрана OOBE на настоящей флешке.
* **Выбор редакции:** Если в образе несколько редакций, Lufux покажет список, и Windows To Go поставит выбранную.
* **Проверка скорости:** Перед установкой Windows To Go замеряет последовательную запись и случайную запись блоками по 4 КБ. Если накопитель слишком медленный, Lufux предупредит.
* **Linux / Isohybrid:** Записывает образ поблочно напрямую через UDisks2 с опциональной проверкой после записи, поэтому дистрибутивы Linux загружаются так же, как с оригинального образа.
* **Нативный интерфейс:** GTK4/Adwaita.

<details>
<summary><b>Скриншоты</b></summary>

<img src="screenshots/drive.png" alt="Выбор флешки">

<img src="screenshots/windows.png" alt="Образ Windows">

<img src="screenshots/togo.png" alt="Windows To Go перед записью">

<img src="screenshots/flashing.png" alt="Запись">

</details>

## 📦 Зависимости

Для запуска Lufux нужны системные пакеты (вся работа с дисками идёт через `udisks2`, root не нужен):

* **Arch Linux:** `python-gobject`, `gtk4`, `libadwaita`, `wimlib`, `dosfstools`, `ntfs-3g`, `udisks2` (для MBR/Legacy BIOS дополнительно: `grub`)
* **Debian / Ubuntu:** `python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `wimtools`, `dosfstools`, `ntfs-3g`, `udisks2` (для MBR/Legacy BIOS дополнительно: `grub-common`, `grub-pc-bin`)
* **Fedora:** `python3-gobject`, `gtk4`, `libadwaita`, `wimlib-utils`, `dosfstools`, `ntfsprogs`, `udisks2` (для MBR/Legacy BIOS дополнительно: `grub2-tools`, `grub2-pc-modules`)

## 🚀 Установка

### Arch Linux / CachyOS (Рекомендовано)

**Установка с помощью AUR Helper**

Пакет есть в AUR, его можно поставить через Yay:
```bash
yay -S lufux-git
```

**Установка с помощью PKGBUILD**

На Arch и производных (CachyOS, EndeavourOS и т.п.) можно собрать пакет из `PKGBUILD`:
```bash
git clone https://github.com/Advnirr/lufux.git
cd lufux
makepkg -si
```

### Debian / Ubuntu

Скачайте `lufux_<версия>_all.deb` со страницы [Releases](https://github.com/Advnirr/lufux/releases) и установите:
```bash
sudo apt install ./lufux_*_all.deb
```
Подходит для Debian 13 и Ubuntu 24.04 или новее.

### Fedora

Скачайте `.rpm` со страницы [Releases](https://github.com/Advnirr/lufux/releases) и установите:
```bash
sudo dnf install ./lufux-*.noarch.rpm
```

Пакеты можно собрать и самому через `tools/build-packages.sh`. Для этого нужны `dpkg-deb`, `rpmbuild` и `gettext` (`msgfmt`), готовые файлы появятся в `dist/`.

### Flatpak (Любой дистрибутив)

```bash
flatpak install --user https://advnirr.github.io/lufux/io.github.Advnirr.Lufux.flatpakref
```
Обновления приходят через `flatpak update`. В системе всё равно нужны `udisks2`, `dosfstools` и `ntfs-3g` (`ntfsprogs` на Fedora). Flatpak открывает образы только из домашней папки.

### Ручной запуск (Любой дистрибутив)
Lufux можно запустить прямо из исходников, без установки:
```bash
git clone https://github.com/Advnirr/lufux.git
cd lufux
python3 main.py
```
Перед запуском установите зависимости из списка выше.

## 🧪 Тесты

```bash
python3 -m unittest discover -s tests
```

Тесты проверяют то, что не требует флешки: сборку BCD, чтение GUID из GPT,
разбор ISO, фильтрацию накопителей, прямую запись и проверку, логику Windows
и Windows To Go, проверку объёма, поиск зависимостей, замер скорости, каталоги
переводов, совпадение версий и контрольные суммы в `PKGBUILD`. Реальные диски
они не трогают, root им не нужен.

## 🌐 Переводы

Строки лежат в `po/` в формате gettext (сейчас включены английский, русский
и немецкий). Чтобы добавить язык, скопируйте `po/lufux.pot` в `po/<код>.po`
(например, `fr.po`) и переведите. После правки строк в коде запустите
`tools/update-po.sh`. Из исходников `po/` читается напрямую, пакеты собирают
его через `msgfmt`. Тесты падают, если строки нет в каталоге или перевод
потерял `{подстановку}`.

## ⚠️ Предупреждения

* **Выбранный накопитель стирается полностью** в любом режиме. Перед началом проверьте имя устройства на странице сводки.
* **NVMe-диски в списке не показываются.** Поэтому не видны и коробки Thunderbolt / USB4: они подключают SSD как PCIe, а не как USB. Обычная коробка USB-C работает, для неё `lsblk -o NAME,TRAN` показывает `usb`. Фильтр нужен, чтобы в список не попал системный диск. Как отличить его от такой коробки, пока не понятно: нужен кто-то с этим железом, чтобы проверить.
* **Не вынимайте накопитель, пока не появится кнопка «Готово».** До этого Lufux ещё отмонтирует разделы. При отмене или закрытии программы во время записи Lufux корректно отмонтирует образ и накопитель, не оставляя зависших точек монтирования, однако прежние данные на диске уже будут стёрты, и накопитель не станет загрузочным, пока вы не запишете его заново или не отформатируете.
* **Во время долгой записи лог обновляется редко.** В него пишутся только названия этапов, а прогресс-бар показывает текущую скорость и оставшееся время (ETA).
* **Для Windows To Go нужен быстрый накопитель.** Запись занимает часы, а потом Windows работает прямо с него. Дешёвая флешка USB 2.0 плохо подходит и для того, и для другого. Lufux заранее замерит скорость и предупредит, если накопитель слишком медленный.
* **Если Windows To Go падает с ошибкой INACCESSIBLE_BOOT_DEVICE (0x7B), попробуйте другой порт USB.** Рабочий накопитель может не загрузиться через один контроллер и нормально загрузиться через другой. На какой шине накопитель, показывает `lsusb -t`. Какому контроллеру принадлежит шина, показывает `grep -H . /sys/bus/usb/devices/usb*/serial`.

## 💜 Поддержать

Если Lufux вам помог, можно поддержать разработку:

**USDT** · сеть TON

```
UQDFela8stCZykNL2cLw2erPkzjAgSf-GLXoJuiTEmEckTNB
```

## Лицензия
Проект распространяется по лицензии GNU General Public License v3.0 (GPL-3.0). Подробности в файле [LICENSE](LICENSE).
