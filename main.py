import gi
import os
import subprocess  # nosec B404 - all calls below use argv lists, never shell=True
import threading
import time
import re
import json
import queue
import tempfile
from pathlib import Path

import i18n
from i18n import _

# Flatpak points XDG_CONFIG_HOME into the sandbox
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "lufux"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULT_CONFIG = {"theme": 0, "lang": "", "verify": True}
LANGUAGE_OPTIONS = (
    ("en_US.UTF-8", "English"),
    ("ru_RU.UTF-8", "Русский"),
    ("de_DE.UTF-8", "Deutsch"),
)

# The ESP the Windows To Go script carves out (1 MiB gap + 512 MiB), plus what
# NTFS spends on its own metadata, plus the room Windows wants left over: it
# still has OOBE to finish after the apply. Deploying is measured in hours, so
# running out of space is worth catching before the first byte is written and
# not at the end.
WTG_ESP_BYTES = 513 * 1024 ** 2
WTG_NTFS_OVERHEAD = 1.03
WTG_FREE_MARGIN = 2 * 1024 ** 3

# what the package installer runs as root; $PATH is the user's, so it is
# never searched
TRUSTED_BIN_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/usr/local/bin", "/usr/local/sbin")


def resolve_bin(name):
    for directory in TRUSTED_BIN_DIRS:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return name


def trusted_bin(name):
    """The absolute path of a program pkexec is to run as root.

    pkexec looks a bare name up in the caller's $PATH, before it clears the
    environment, so handing it "bash" runs whichever bash that PATH lists
    first - as root.
    """
    path = resolve_bin(name)
    if not os.path.isabs(path):
        raise FileNotFoundError(f"{name} is not in {', '.join(TRUSTED_BIN_DIRS)}")
    return path


def pkexec_argv(program, *args):
    return [trusted_bin('pkexec'), trusted_bin(program), *args]


def reselect(drives, chosen, first):
    """The row to select once the drive list has been replaced, or None.

    set_model() puts the selection back on the first row, so a stick plugged in
    or pulled on step 1 used to move the choice silently onto another drive.
    The choice now follows its device name, and if that drive is gone no drive
    is chosen for the user rather than another one. Only a list that had no
    drives before gets its first row picked.
    """
    names = [d.split()[0] for d in drives]
    if chosen in names:
        return names.index(chosen)
    if chosen is None and first and drives:
        return 0
    return None


def is_drive_row(text):
    """False for the rows of the drive list that stand for no drive."""
    return text not in (T["no_drives"], T["pick_drive"])

def list_iso_editions(iso_path):
    """[(image index, name, size)] for the Windows images in an ISO, [] if unreadable.

    Windows To Go deploys one image out of install.wim, and a retail ISO carries
    several - Home, Pro, Education. A current Windows ISO keeps its tree in UDF,
    so it has to be mounted; udisks does that as the plain user, no password.
    Raises PortalPath when the image is only reachable via the document portal.
    """
    wimlib = find_cmd("wimlib-imagex")
    if not wimlib:
        return []
    try:
        with mounted_iso(iso_path, interactive=False) as root:
            image = find_wim_image(root)
            if not image:
                return []
            info = subprocess.run(  # nosec B603
                [wimlib, 'info', image],
                text=True, capture_output=True, check=False, timeout=120).stdout
        return parse_wim_info(info)
    except PortalPath:
        raise
    # a listing that fails costs the edition choice, never the flash
    except (OSError, ValueError, LookupError, GLib.Error, subprocess.SubprocessError):
        return []


def parse_wim_info(info):
    """[(index, name, size)] out of `wimlib-imagex info` on a WIM.

    The size is what the image occupies once applied, which is not what
    "Total Bytes" says: that field adds up file sizes, and Windows keeps
    WinSxS as hard links, so every linked file is counted again for each name
    it has. "Hard Link Bytes" is that duplication, and wimlib applies the
    links as links, so it never reaches the drive. A real Windows 11 image
    measured 18.5 GiB by the first figure and 11.3 GiB by the difference -
    and 11.9 GiB is what actually landed on a stick.

    Both figures stay 0 if a future wimlib stops printing them, and the
    capacity check then skips itself rather than guessing.
    """
    editions = []
    cur_idx = None
    cur_name = None
    cur_total = 0
    cur_hardlink = 0

    def flush():
        if cur_idx is not None:
            name = cur_name if cur_name else f"Image {cur_idx}"
            editions.append((cur_idx, name, max(0, cur_total - cur_hardlink)))

    for line in info.splitlines():
        # "Display Name:" is a different key and must not be picked up here
        if line.startswith("Index:"):
            flush()
            try:
                cur_idx = int(line.split(":", 1)[1].strip())
            except ValueError:
                cur_idx = None
            cur_name = None
            cur_total = 0
            cur_hardlink = 0
        elif cur_idx is None:
            continue
        elif line.startswith("Name:") and cur_name is None:
            cur_name = line.split(":", 1)[1].strip()
        elif line.startswith("Total Bytes:"):
            try:
                cur_total = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("Hard Link Bytes:"):
            try:
                cur_hardlink = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
    flush()
    return editions


def fmt_size(size):
    """Bytes as a human figure with its unit; a netinst ISO is not 0.0 GiB."""
    if size >= 1024 ** 3:
        return f"{size / 1024 ** 3:.1f} GiB"
    return f"{size / 1024 ** 2:.0f} MiB"


def load_config():
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        # ValueError covers both JSONDecodeError and the UnicodeDecodeError a
        # non-UTF-8 config raises; this runs at import, so escaping it means
        # the app dies with a traceback and no window
        return dict(DEFAULT_CONFIG)

    cfg = dict(DEFAULT_CONFIG)
    if not isinstance(data, dict):
        return cfg
    # values are used as an env var and a theme index, so type-check them too
    if isinstance(data.get("lang"), str):
        cfg["lang"] = data["lang"]
    if isinstance(data.get("verify"), bool):
        cfg["verify"] = data["verify"]
    theme = data.get("theme")
    if isinstance(theme, int) and not isinstance(theme, bool) and theme in (0, 1, 2):
        cfg["theme"] = theme
    return cfg


def save_config(cfg):
    tmp_path = None
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=CONFIG_DIR, prefix=".config.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cfg, f)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
        os.replace(tmp_path, CONFIG_FILE)
    except OSError:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


APP_CONFIG = load_config()
if APP_CONFIG.get("lang"):
    # GTK's own strings follow LANG/LANGUAGE
    os.environ["LANG"] = APP_CONFIG["lang"]
    os.environ.pop("LANGUAGE", None)
i18n.set_language(APP_CONFIG.get("lang") or None)

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, GLib, Gio, Gdk

from windows_logic import find_wim_image, write_windows
from windows_togo_logic import WTG_MIN_SEQ_MBPS, WTG_MIN_RAND_IOPS, slow_drive, write_windows_togo
from universal_logic import write_image
from udisks_logic import (PortalPath, can_format, device_size, drive_identity, is_canceled,
                          is_portal_path, list_drives, mounted_iso)
from deps_logic import (can_run_install_cmd, check_dependencies, find_cmd,
                        get_distro_info, get_install_cmd, missing_packages)
from iso_logic import identify, iso_kind, volume_label, windows_name

APP_VERSION = "1.5.0"
GITHUB_URL = "https://github.com/Advnirr/lufux"
WEB_URL = "https://advnirr.org/"

def get_locale_dict():
    return {
        "title": "Lufux",
        "about": _("About"),
        "btn_next": _("Next"),
        "btn_back": _("Back"),
        "btn_start": _("Start Flashing"),
        "btn_cancel": _("Cancel"),
        "btn_yes": _("Yes, wipe it"),
        "btn_done": _("Done"),
        "drop_iso": _("Drop to choose the image"),
        "notify_done": _("Image written"),
        "notify_failed": _("Writing failed"),
        "notify_body": _("{name} on {dev}"),
        "step_drive": _("Step 1: Select Drive"),
        "step_iso": _("Step 2: Select ISO"),
        "step_summary": _("Step 3: Summary"),
        "no_drives": _("No drives found"),
        "pick_drive": _("Select a drive"),
        "select_iso": _("Select ISO Image"),
        "iso_filter": _("ISO Images"),
        "iso_not_selected": _("No ISO selected"),
        "os_type": _("OS Type:"),
        "edition": _("Windows edition:"),
        "edition_reading": _("Reading the image..."),
        "os_win": _("Windows"),
        "os_lin": _("Linux / Isohybrid"),
        "os_other": _("Unknown / Other"),
        "partition_scheme": _("Partition Scheme (for Windows):"),
        "scheme_gpt": _("GPT (UEFI / FAT32)"),
        "scheme_mbr": _("MBR (Legacy BIOS / NTFS)"),
        "wtg_mode": _("Windows To Go (bootable Windows on USB)"),
        "wtg_summary": _("Windows To Go (GPT / UEFI)"),
        "summary_drive": _("Target Drive"),
        "summary_iso": _("Selected ISO"),
        "summary_os": _("Detected OS"),
        "summary_scheme": _("Partition Scheme"),
        "summary_edition": _("Edition"),
        "verify_row": _("Verify after writing"),
        "verify_hint": _("Compare the drive with the image"),
        "speed_eta": _("{pct}% · {speed} MB/s · {eta} left"),
        "warn1_title": _("Warning!"),
        "warn1_body": _("All data on drive\n<b>{dev}</b>\nwill be PERMANENTLY DESTROYED.\n\nContinue?"),
        "warn2_title": _("Final Warning"),
        "warn2_body": _("Are you absolutely sure? This action cannot be undone."),
        "done": _("Flashing completed successfully"),
        "canceled": _("Canceled by user"),
        "err_crit": _("Critical Error:"),
        "console_ready": _("Initialization... Waiting to start.\n"),
        "interrupt_title": _("Interrupt flashing progress?"),
        "interrupt_body": _("The image writing process is still ongoing. Are you sure you want to interrupt it? The drive will be unbootable."),
        "interrupt_yes": _("Yes, interrupt"),
        "err_interrupted": _("Interrupted by user"),
        "stopping": _("Stopping the flashing process..."),
        "stopping_elapsed": _("Stopping · {elapsed} elapsed · Keep the drive connected"),
        "stopping_wait": _("Lufux can close once stopping is over. Otherwise the image stays mounted."),
        "btn_restart": _("Restart"),
        "btn_close_app": _("Close Program"),
        "btn_close_dialog": _("Close"),
        "btn_view_log": _("View Log"),
        "settings": _("Settings"),
        "theme": _("Theme"),
        "theme_sys": _("System"),
        "theme_light": _("Light"),
        "theme_dark": _("Dark"),
        "language": _("Language"),
        "lang_restart_title": _("Language Change"),
        "lang_restart_body": _("The new language will be applied after restarting the application."),
        "dep_missing_title": _("Missing Dependencies"),
        "dep_missing_body": _("The following system packages are required:\n<b>{deps}</b>\n\nDetected distribution: <b>{distro}</b>\nInstall them now?"),
        "dep_unsupported": _("Missing packages: <b>{deps}</b>\nPlease install them manually using your package manager."),
        "btn_install": _("Install"),
        "iso_portal": _("Lufux cannot open the image from this folder. Move it to your home folder."),
        "speed_title": _("This drive is too slow"),
        "speed_body": _(
            "Measured on this drive:\n"
            "• sequential write — <b>{seq} MB/s</b>\n"
            "• random 4 KB write — <b>{iops} ops/s</b>\n\n"
            "That is low; the bar is {min_seq} MB/s and {min_iops} ops/s. "
            "Windows will be running off this drive, and at that speed it "
            "boots in hours and stalls on almost anything you do.\n\n"
            "Writing takes hours either way. The drive is already erased, so "
            "cancelling leaves it empty."
        ),
        "speed_ok": _("Drive speed: {seq} MB/s, {iops} ops/s — good enough"),
        "speed_slow": _("Drive speed: {seq} MB/s, {iops} ops/s — too low"),
        "btn_continue_anyway": _("Continue anyway"),
        "speed_canceled": _("Flashing cancelled: the drive is too slow"),
        "cap_block_title": _("The image will not fit"),
        "cap_block_body": _(
            "Writing this needs <b>{needed}</b> and the drive holds "
            "<b>{size}</b>.\n\n"
            "Use a larger drive, or pick a smaller edition."
        ),
        "cap_tight_title": _("Almost nothing will be left free"),
        "cap_tight_body": _(
            "About <b>{free}</b> would be free once the deployment "
            "finishes.\n\n"
            "Windows still has its first-run setup to get through, and it may "
            "not finish with that little room."
        ),
        "err_code": _("Code:"),
        "drive_changed": _("{dev} is another drive than the one chosen. Choose it again."),
        "flash_failed": _("Flashing did not finish. The log has the details."),
        "scheme_dd": _("Isohybrid (dd block copy)")
    }

T = get_locale_dict()

class LufuxWindow(Adw.ApplicationWindow):
    def __init__(self, iso_path=None, drive=None, **kwargs):
        super().__init__(**kwargs)
        self.set_title(T["title"])
        self.set_default_size(600, 520)

        self.iso_path = None
        self.iso_job_id = 0
        self.iso_label_text = ""
        self.iso_portal_blocked = False
        # the ISO being scanned for what system it holds
        self.analyzing = None
        # the iso_job_id whose editions were read or are being read
        self.editions_read = None
        self.reading_editions = False
        self.selected_dev = None
        self.drive_ident = None
        # [(image index, name, size)] read out of the chosen ISO, empty until then
        self.editions = []
        self.pages = ["page_drive", "page_iso", "page_summary", "page_flash"]
        self.current_step = 0

        self.is_flashing = False
        self.installing_deps = False
        self.speed_refused = False
        self.speed_answer = None
        self.worker = None
        # background jobs other than the flash that report back to this window
        self.jobs = 0
        self._active_interrupt_dialog = None
        self._active_speed_dialog = None
        self._stopping_timer_id = None
        self.refresh_id = None

        self.connect("close-request", self.on_close_request)
        self.connect("destroy", lambda *_: self._remove_timers())

        # Nautilus on Hyprland offers only MOVE; the file stays where it is
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
        drop.connect("enter", self.on_drag_enter)
        drop.connect("leave", lambda *_: self.drop_hint.set_visible(False))
        drop.connect("drop", self.on_drop)
        self.add_controller(drop)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        overlay = Gtk.Overlay(child=main_box)
        self.set_content(overlay)

        self.drop_hint = Gtk.Box(can_target=False, visible=False)
        self.drop_hint.add_css_class("drop-hint")
        self.drop_hint.append(Gtk.Label(label=T["drop_iso"], hexpand=True, css_classes=["title-2"]))
        overlay.add_overlay(self.drop_hint)

        header = Adw.HeaderBar()
        main_box.append(header)
        menu = Gio.Menu.new()
        menu.append(T["settings"], "win.settings")
        menu.append(T["about"], "win.about")

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        header.pack_end(menu_btn)

        act_about = Gio.SimpleAction.new("about", None)
        act_about.connect("activate", self.show_about)
        self.add_action(act_about)

        act_settings = Gio.SimpleAction.new("settings", None)
        act_settings.connect("activate", self.show_settings)
        self.add_action(act_settings)

        self.view_stack = Adw.ViewStack()
        self.view_stack.set_vexpand(True)
        main_box.append(self.view_stack)

        self.view_stack.add_named(self.setup_page_drive(), "page_drive")
        self.view_stack.add_named(self.setup_page_iso(), "page_iso")
        self.view_stack.add_named(self.setup_page_summary(), "page_summary")
        self.view_stack.add_named(self.setup_page_flash(), "page_flash")

        self.nav_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.nav_box.set_margin_start(15)
        self.nav_box.set_margin_end(15)
        self.nav_box.set_margin_bottom(15)
        self.nav_box.set_margin_top(10)
        main_box.append(self.nav_box)

        self.btn_back = Gtk.Button(label=T["btn_back"])
        self.btn_back.connect("clicked", self.go_back)
        self.nav_box.append(self.btn_back)

        self.dots_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER, hexpand=True)
        self.dots_box.set_valign(Gtk.Align.CENTER)
        self.dots = []
        for _i in range(3):
            dot = Gtk.Box()
            dot.set_size_request(10, 10)
            dot.set_valign(Gtk.Align.CENTER)
            dot.set_halign(Gtk.Align.CENTER)
            dot.add_css_class("wizard-dot")
            self.dots.append(dot)
            self.dots_box.append(dot)
        self.nav_box.append(self.dots_box)

        self.btn_next = Gtk.Button(label=T["btn_next"])
        self.btn_next.add_css_class("suggested-action")
        self.btn_next.connect("clicked", self.go_next)
        self.nav_box.append(self.btn_next)

        self.update_ui_state()

        self.last_drives = []
        self.auto_refresh_drives()
        self.refresh_id = GLib.timeout_add_seconds(2, self.auto_refresh_drives)
        if drive:
            names = [d.split()[0] for d in self.last_drives]
            if drive in names:
                self.drive_dropdown.set_selected(names.index(drive))
        if iso_path:
            self.set_iso(iso_path)

        self.apply_saved_theme()

    def apply_saved_theme(self):
        idx = APP_CONFIG.get("theme", 0)
        style_mgr = Adw.StyleManager.get_default()
        if idx == 1:
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        elif idx == 2:
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        else:
            style_mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)

    # --- Pages ---

    def setup_page_drive(self):
        page = Adw.StatusPage(title=T["step_drive"], icon_name="drive-removable-media-symbolic")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15, halign=Gtk.Align.CENTER)
        page.set_child(box)

        self.drive_dropdown = Gtk.DropDown()
        self.drive_dropdown.connect("notify::selected", lambda *_: self.update_ui_state())
        box.append(self.drive_dropdown)
        return page

    def setup_page_iso(self):
        page = Adw.StatusPage(title=T["step_iso"], icon_name="media-optical-symbolic")
        self.iso_system = ""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=15, halign=Gtk.Align.CENTER)
        page.set_child(box)

        self.iso_btn = Gtk.Button(label=T["select_iso"])
        self.iso_btn.connect("clicked", self.on_select_iso)
        box.append(self.iso_btn)

        self.iso_name = Gtk.Label()
        self.iso_name.add_css_class("title-3")
        self.iso_name.set_visible(False)
        box.append(self.iso_name)

        self.iso_label = Gtk.Label(label=T["iso_not_selected"])
        self.iso_label.add_css_class("dim-label")
        box.append(self.iso_label)

        box.append(Gtk.Label(label=T["os_type"]))
        self.os_dropdown = Gtk.DropDown.new_from_strings([T["os_win"], T["os_lin"], T["os_other"]])
        self.os_dropdown.set_selected(2)
        self.os_dropdown.set_size_request(280, -1)
        box.append(self.os_dropdown)

        self.scheme_label = Gtk.Label(label=T["partition_scheme"])
        self.scheme_label.set_visible(False)
        box.append(self.scheme_label)

        self.scheme_dropdown = Gtk.DropDown.new_from_strings([T["scheme_gpt"], T["scheme_mbr"]])
        self.scheme_dropdown.set_visible(False)
        self.scheme_dropdown.set_size_request(280, -1)
        box.append(self.scheme_dropdown)

        # Windows To Go: deploy a runnable Windows instead of installer media.
        # Forces GPT/UEFI, so the scheme selector is hidden while it is on.
        self.wtg_check = Gtk.CheckButton(label=T["wtg_mode"])
        self.wtg_check.set_visible(False)
        self.wtg_check.connect("toggled", self.on_wtg_toggled)
        box.append(self.wtg_check)

        # Which edition to deploy. Only Windows To Go picks a single image out
        # of the ISO; installer media copies the whole file either way.
        self.edition_label = Gtk.Label(label=T["edition"])
        self.edition_label.set_visible(False)
        box.append(self.edition_label)

        self.edition_dropdown = Gtk.DropDown.new_from_strings([T["edition_reading"]])
        self.edition_dropdown.set_visible(False)
        self.edition_dropdown.set_size_request(280, -1)
        box.append(self.edition_dropdown)

        self.os_dropdown.connect("notify::selected", self.on_os_changed)

        return page

    def on_os_changed(self, dropdown, param):
        is_windows = dropdown.get_selected() == 0
        if is_windows:
            # also when the user corrects a wrong guess
            self.start_reading_editions()
        self.wtg_check.set_visible(is_windows)
        wtg = is_windows and self.wtg_check.get_active()
        self.scheme_label.set_visible(is_windows and not wtg)
        self.scheme_dropdown.set_visible(is_windows and not wtg)
        self.update_edition_visible()
        self.update_iso_badge()
        self.update_ui_state()

    def update_iso_badge(self):
        """Name the system in the chosen ISO."""
        if not self.iso_path or self.analyzing is not None:
            return
        windows = self.os_dropdown.get_selected() == 0
        if windows:
            name = windows_name(self.editions)
        else:
            name = identify(self.iso_label_text, os.path.basename(self.iso_path))
        self.iso_system = name
        self.iso_name.set_label(name)
        self.iso_name.set_visible(True)

    def on_wtg_toggled(self, check):
        # Windows To Go is always GPT/UEFI, so hide the scheme picker
        wtg = check.get_active()
        self.scheme_label.set_visible(not wtg)
        self.scheme_dropdown.set_visible(not wtg)
        self.update_edition_visible()
        self.update_ui_state()

    def update_edition_visible(self):
        # Nothing to choose from a single-edition image, and nothing to choose
        # at all until the ISO has been read
        wtg = self.os_dropdown.get_selected() == 0 and self.wtg_check.get_active()
        show = wtg and len(self.editions) > 1
        self.edition_label.set_visible(show)
        self.edition_dropdown.set_visible(show)

    def selected_img_index(self):
        """The WIM image to deploy: the one picked, or the first if unknown."""
        pos = self.edition_dropdown.get_selected()
        if self.editions and 0 <= pos < len(self.editions):
            return self.editions[pos][0]
        return 1

    def selected_img_bytes(self):
        """Uncompressed size of the image to deploy, 0 when it is not known."""
        pos = self.edition_dropdown.get_selected()
        if self.editions and 0 <= pos < len(self.editions):
            return self.editions[pos][2]
        return self.editions[0][2] if self.editions else 0

    def start_reading_editions(self):
        """Read the Windows editions out of the ISO, once per ISO selection."""
        iso = self.iso_path
        job_id = self.iso_job_id
        if not iso or self.editions_read == job_id:
            return
        self.editions_read = job_id
        self.reading_editions = True
        self.jobs += 1
        self.update_ui_state()
        # not a daemon: at exit Python waits for it, so the ISO gets unmounted
        threading.Thread(target=self.read_editions, args=(iso, job_id)).start()

    def read_editions(self, iso, job_id):
        portal_blocked = False
        try:
            editions = list_iso_editions(iso)
        except PortalPath:
            editions = []
            portal_blocked = True
        GLib.idle_add(self.apply_editions, job_id, editions, portal_blocked)

    def apply_editions(self, job_id, editions, portal_blocked):
        self.jobs -= 1
        # a second ISO can be chosen while the first one is still being read
        if job_id != self.iso_job_id:
            return False
        self.reading_editions = False
        self.iso_portal_blocked = portal_blocked
        self.editions = editions
        names = [name for _idx, name, _size in editions] or [T["edition_reading"]]
        self.edition_dropdown.set_model(Gtk.StringList.new(names))
        self.edition_dropdown.set_selected(0)
        self.update_edition_visible()
        self.update_iso_badge()
        if self.current_step == 2:
            self.update_summary_data()
        self.update_ui_state()
        return False

    def setup_page_summary(self):
        page = Adw.StatusPage(title=T["step_summary"], icon_name="emblem-system-symbolic")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, halign=Gtk.Align.CENTER)
        box.set_size_request(400, -1)
        page.set_child(box)

        pref_group = Adw.PreferencesGroup()
        box.append(pref_group)

        self.sum_drive = Adw.ActionRow(title=T["summary_drive"], use_markup=False)
        self.sum_iso = Adw.ActionRow(title=T["summary_iso"], use_markup=False)
        self.sum_os = Adw.ActionRow(title=T["summary_os"], use_markup=False)
        self.sum_scheme = Adw.ActionRow(title=T["summary_scheme"])
        self.sum_edition = Adw.ActionRow(title=T["summary_edition"], use_markup=False)
        self.sum_edition.set_visible(False)

        pref_group.add(self.sum_drive)
        pref_group.add(self.sum_iso)
        pref_group.add(self.sum_os)
        pref_group.add(self.sum_scheme)
        pref_group.add(self.sum_edition)

        self.sum_verify = Adw.SwitchRow(title=T["verify_row"], subtitle=T["verify_hint"])
        self.sum_verify.set_active(APP_CONFIG.get("verify", True))
        self.sum_verify.connect("notify::active", self.on_verify_toggled)
        pref_group.add(self.sum_verify)
        return page

    def on_verify_toggled(self, row, param):
        APP_CONFIG["verify"] = row.get_active()
        save_config(APP_CONFIG)

    def setup_page_flash(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(15)
        box.set_margin_end(15)
        box.set_margin_bottom(15)
        box.set_margin_top(15)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add_css_class("view")
        self.console_buffer = Gtk.TextBuffer()
        self.console_buffer.set_text(T["console_ready"])
        self.console_end_mark = self.console_buffer.create_mark(
            "end", self.console_buffer.get_end_iter(), False
        )
        self.console_view = Gtk.TextView(buffer=self.console_buffer, editable=False, monospace=True)
        self.console_view.set_margin_start(10)
        self.console_view.set_margin_top(10)
        self.console_view.set_margin_bottom(10)
        scroll.set_child(self.console_view)
        box.append(scroll)

        self.flash_progress = Gtk.ProgressBar()
        self.flash_progress.set_show_text(True)
        box.append(self.flash_progress)

        self.btn_done = Gtk.Button(label=T["btn_done"])
        self.btn_done.add_css_class("suggested-action")
        self.btn_done.set_visible(False)
        self.btn_done.connect("clicked", lambda _: self.close())
        box.append(self.btn_done)

        self.fail_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, homogeneous=True)
        self.fail_box.set_visible(False)
        btn_restart = Gtk.Button(label=T["btn_restart"])
        btn_restart.add_css_class("suggested-action")
        btn_restart.connect("clicked", lambda _: self.restart_wizard())
        btn_close = Gtk.Button(label=T["btn_close_app"])
        btn_close.add_css_class("destructive-action")
        btn_close.connect("clicked", lambda _: self.close())
        self.fail_box.append(btn_restart)
        self.fail_box.append(btn_close)
        box.append(self.fail_box)

        return box

    # --- Navigations ---

    def go_next(self, btn):
        if self.current_step == 2:
            self.request_start()
            return

        if self.current_step == 0:
            self.remember_drive()
        if self.current_step < 2:
            self.current_step += 1
            self.update_ui_state()

    def remember_drive(self):
        # the list stops refreshing past step 1, so the chosen disk is pinned
        # here and checked again right before writing
        sel = self.drive_dropdown.get_selected_item()
        self.drive_ident = drive_identity(f"/dev/{sel.get_string().split()[0]}")

    def go_back(self, btn):
        if self.current_step > 0:
            self.current_step -= 1
            self.update_ui_state()

    def update_ui_state(self):
        self.view_stack.set_visible_child_name(self.pages[self.current_step])

        for i, dot in enumerate(self.dots):
            if i == self.current_step:
                dot.add_css_class("active")
            else:
                dot.remove_css_class("active")

        self.btn_back.set_sensitive(self.current_step > 0)

        if self.current_step == 0:
            self.btn_next.set_label(T["btn_next"])
            sel = self.drive_dropdown.get_selected_item()
            is_valid_drive = sel is not None and is_drive_row(sel.get_string())
            self.btn_next.set_sensitive(is_valid_drive)

        elif self.current_step == 1:
            self.btn_next.set_label(T["btn_next"])
            # the OS guess decides the summary, wait for it; WTG also needs editions
            wtg = self.os_dropdown.get_selected() == 0 and self.wtg_check.get_active()
            waiting = self.analyzing is not None or (wtg and self.reading_editions)
            self.btn_next.set_sensitive(self.iso_path is not None and not waiting)

        elif self.current_step == 2:
            self.btn_next.set_label(T["btn_start"])
            self.btn_next.set_sensitive(True)
            self.update_summary_data()

        if self.installing_deps:
            self.btn_back.set_sensitive(False)
            self.btn_next.set_sensitive(False)

    def update_summary_data(self):
        sel_drive = self.drive_dropdown.get_selected_item().get_string()
        self.selected_dev = f"/dev/{sel_drive.split()[0]}"

        self.sum_drive.set_subtitle(sel_drive)
        self.sum_iso.set_subtitle(os.path.basename(self.iso_path))

        os_idx = self.os_dropdown.get_selected()
        os_text = T["os_win"] if os_idx == 0 else T["os_lin"] if os_idx == 1 else T["os_other"]
        if self.iso_system and self.iso_system != os_text:
            os_text = f"{self.iso_system} · {os_text}"
        self.sum_os.set_subtitle(os_text)

        # a single-edition image never shows the picker, so the summary is the
        # only place that says which Windows is about to be written
        wtg = os_idx == 0 and self.wtg_check.get_active()
        self.sum_edition.set_visible(wtg and bool(self.editions))
        if wtg and self.editions:
            self.sum_edition.set_subtitle(
                {idx: name for idx, name, _ in self.editions}.get(
                    self.selected_img_index(), ""))

        if wtg:
            self.sum_scheme.set_subtitle(T["wtg_summary"])
        elif os_idx == 0:
            scheme_idx = self.scheme_dropdown.get_selected()
            scheme_text = T["scheme_gpt"] if scheme_idx == 0 else T["scheme_mbr"]
            self.sum_scheme.set_subtitle(scheme_text)
        else:
            self.sum_scheme.set_subtitle(T["scheme_dd"])
        # only dd writes the image as is, so only it can be compared
        self.sum_verify.set_visible(os_idx != 0)

    # --- Confirmation and start ---

    def request_start(self):
        if self.os_dropdown.get_selected() == 0 and (
            self.iso_portal_blocked or is_portal_path(self.iso_path)
        ):
            dialog = Adw.AlertDialog(heading=T["err_crit"], body=T["iso_portal"])
            dialog.add_response("ok", T["btn_close_dialog"])
            dialog.choose(self, None, lambda *_: None)
            return

        problem = self.capacity_problem()
        if problem:
            kind, needed, size = problem
            if kind == "block":
                self.show_capacity_block(needed, size)
            else:
                self.show_capacity_warning(size - needed)
            return

        self.proceed_to_warnings()

    def capacity_problem(self):
        """("block"|"tight", needed, drive size) if it may not fit, else None.

        "block" means it cannot fit at all, "tight" that Windows would be left
        with almost nothing free. Any missing number returns None: a check that
        cannot be made must not stand in the way of a flash.
        """
        size = device_size(self.selected_dev)
        if size <= 0:
            return None

        wtg = self.os_dropdown.get_selected() == 0 and self.wtg_check.get_active()
        if wtg:
            image = self.selected_img_bytes()
            if image <= 0:
                return None
            needed = WTG_ESP_BYTES + int(image * WTG_NTFS_OVERHEAD)
        else:
            # the other modes put the ISO itself on the drive, whole
            try:
                needed = os.path.getsize(self.iso_path)
            except OSError:
                return None

        if needed > size:
            return ("block", needed, size)
        if wtg and size - needed < WTG_FREE_MARGIN:
            return ("tight", needed, size)
        return None

    def show_capacity_block(self, needed, size):
        dialog = Adw.AlertDialog(
            heading=T["cap_block_title"],
            body=T["cap_block_body"].format(
                needed=GLib.markup_escape_text(fmt_size(needed)),
                size=GLib.markup_escape_text(fmt_size(size)),
            ),
        )
        dialog.set_body_use_markup(True)
        dialog.add_response("ok", T["btn_close_dialog"])
        dialog.choose(self, None, lambda *_: None)

    def show_capacity_warning(self, free):
        dialog = Adw.AlertDialog(
            heading=T["cap_tight_title"],
            body=T["cap_tight_body"].format(free=GLib.markup_escape_text(fmt_size(free))),
        )
        dialog.set_body_use_markup(True)
        dialog.add_response("cancel", T["btn_cancel"])
        dialog.add_response("continue", T["btn_continue_anyway"])
        dialog.choose(self, None, self.on_capacity_response)

    def on_capacity_response(self, dialog, result):
        if dialog.choose_finish(result) == "continue":
            self.proceed_to_warnings()

    def proceed_to_warnings(self):
        # deps check: dd needs none of the Windows tools, and GRUB is only needed
        # for the MBR media it makes BIOS-bootable
        windows = self.os_dropdown.get_selected() == 0
        wtg = windows and self.wtg_check.get_active()
        bios_boot = (windows
                     and not self.wtg_check.get_active()
                     and self.scheme_dropdown.get_selected() == 1)
        missing = check_dependencies(windows=windows, bios_boot=bios_boot)
        # udisks runs the host's mkfs, which only it can see
        if windows:
            needs = ("ntfs",) if bios_boot else ("vfat", "ntfs") if wtg else ("vfat",)
            missing += [f"mkfs.{fs}" for fs in needs if not can_format(fs)]
        if missing:
            self.prompt_install_dependencies(missing)
        else:
            self.show_warn1_dialog()

    def prompt_install_dependencies(self, missing):
        base, distro_name = get_distro_info()
        pkgs = missing_packages(missing, base) or missing
        deps_str = GLib.markup_escape_text(", ".join(pkgs))
        install_cmd = get_install_cmd(missing)

        if not install_cmd or not can_run_install_cmd(install_cmd):
            dialog = Adw.AlertDialog(
                heading=T["dep_missing_title"],
                body=T["dep_unsupported"].format(deps=deps_str)
            )
            dialog.set_body_use_markup(True)
            dialog.add_response("ok", T["btn_close_dialog"])
            dialog.choose(self, None, lambda *_: None)
            return

        body = T["dep_missing_body"].format(
            deps=deps_str,
            distro=GLib.markup_escape_text(distro_name),
        )
        dialog = Adw.AlertDialog(heading=T["dep_missing_title"], body=body)
        dialog.set_body_use_markup(True)
        dialog.add_response("cancel", T["btn_cancel"])
        dialog.add_response("install", T["btn_install"])
        dialog.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)
        dialog.choose(
            self, None, lambda dlg, res, cmd=install_cmd: self.on_install_deps_response(dlg, res, cmd)
        )

    def on_install_deps_response(self, dialog, result, install_cmd):
        resp = dialog.choose_finish(result)
        if resp == "install":
            self.installing_deps = True
            self.btn_back.set_sensitive(False)
            self.btn_next.set_sensitive(False)
            self.jobs += 1
            threading.Thread(
                target=self.install_deps_worker, args=(install_cmd,), daemon=True
            ).start()

    def install_deps_worker(self, install_cmd):
        # install_cmd is a list of argv lists, run without shell
        try:
            for cmd in install_cmd:
                # cmd is ["pkexec", program, ...]; the program is pinned like
                # every other one that runs as root
                argv = pkexec_argv(cmd[1], *cmd[2:])
                proc = subprocess.run(argv, text=True, capture_output=True, check=False)  # nosec B603
                if proc.returncode != 0:
                    GLib.idle_add(
                        self.show_deps_error,
                        f"{T['err_code']} {proc.returncode}:\n{proc.stderr}",
                    )
                    return
            GLib.idle_add(self.on_deps_installed_success)
        # background thread: an escaping exception would leave btn_next
        # disabled with no dialog and no way out but restarting the app
        except Exception as e:  # noqa: BLE001
            GLib.idle_add(self.show_deps_error, str(e))

    def on_deps_installed_success(self):
        self.jobs -= 1
        self.installing_deps = False
        self.update_ui_state()
        if self.current_step == 2:
            self.show_warn1_dialog()
        return False

    def show_deps_error(self, err_text):
        self.jobs -= 1
        self.installing_deps = False
        self.update_ui_state()
        dialog = Adw.AlertDialog(heading=T["err_crit"], body=err_text[:500])
        dialog.add_response("ok", T["btn_close_dialog"])
        dialog.choose(self, None, lambda *_: None)
        return False

    def show_warn1_dialog(self):
        dialog = Adw.AlertDialog(
            heading=T["warn1_title"],
            body=T["warn1_body"].format(dev=GLib.markup_escape_text(self.selected_dev))
        )
        dialog.set_body_use_markup(True)
        dialog.add_response("cancel", T["btn_cancel"])
        dialog.add_response("yes", T["btn_yes"])
        dialog.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.choose(self, None, self.on_warn1_response)

    def on_warn1_response(self, dialog, result):
        response = dialog.choose_finish(result)
        if response == "yes":
            dialog2 = Adw.AlertDialog(
                heading=T["warn2_title"],
                body=T["warn2_body"]
            )
            dialog2.add_response("cancel", T["btn_cancel"])
            dialog2.add_response("yes", T["btn_yes"])
            dialog2.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog2.choose(self, None, self.on_warn2_response)

    def on_warn2_response(self, dialog, result):
        response = dialog.choose_finish(result)
        if response == "yes":
            self.current_step = 3
            self.nav_box.set_visible(False)
            self.btn_done.set_visible(False)
            self.fail_box.set_visible(False)
            self.flash_progress.set_visible(True)
            self.console_buffer.set_text(T["console_ready"])
            self.view_stack.set_visible_child_name("page_flash")
            self.update_flash_progress(0.0)
            self.is_flashing = True
            self.speed_refused = False
            # read the dropdowns here, on the main thread: GTK4 forbids widget
            # access from anywhere else
            os_idx = self.os_dropdown.get_selected()
            scheme = "gpt" if self.scheme_dropdown.get_selected() == 0 else "mbr"
            wtg = self.wtg_check.get_active()
            img_index = self.selected_img_index()
            verify = os_idx != 0 and self.sum_verify.get_active()
            self.worker = threading.Thread(
                target=self.worker_thread,
                args=(self.iso_path, self.selected_dev, self.drive_ident, os_idx, scheme, wtg,
                      img_index, verify),
                daemon=True,
            )
            self.worker.start()

    # --- Window closing ---

    def _remove_timers(self):
        if self.refresh_id is not None:
            GLib.source_remove(self.refresh_id)
            self.refresh_id = None
        if self._stopping_timer_id is not None:
            GLib.source_remove(self._stopping_timer_id)
            self._stopping_timer_id = None

    def on_close_request(self, window):
        if self.is_flashing:
            if self._active_interrupt_dialog is None:
                dialog = Adw.AlertDialog(heading=T["interrupt_title"], body=T["interrupt_body"])
                dialog.add_response("no", T["btn_cancel"])
                dialog.add_response("yes", T["interrupt_yes"])
                dialog.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
                self._active_interrupt_dialog = dialog
                dialog.choose(self, None, self.on_interrupt_response)
            return True
        if self.installing_deps:
            return True
        # the writer still has to unmount and drop the loop device; killed
        # with the process, it leaves both behind
        if self.worker and self.worker.is_alive():
            if self._active_interrupt_dialog is None:
                dialog = Adw.AlertDialog(heading=T["stopping"], body=T["stopping_wait"])
                dialog.add_response("ok", T["btn_close_dialog"])
                self._active_interrupt_dialog = dialog
                dialog.choose(self, None, self._on_stopping_dialog_response)
            return True
        self._remove_timers()
        return False

    def _on_stopping_dialog_response(self, dialog, result):
        if self._active_interrupt_dialog is dialog:
            self._active_interrupt_dialog = None
        dialog.choose_finish(result)

    def on_interrupt_response(self, dialog, result):
        if self._active_interrupt_dialog is dialog:
            self._active_interrupt_dialog = None
        response = dialog.choose_finish(result)
        if response == "yes" and self.is_flashing:
            self.kill_worker()

    def kill_worker(self):
        # the writer runs in this process and checks the flag
        self.is_flashing = False
        if self._active_speed_dialog is not None:
            dlg = self._active_speed_dialog
            self._active_speed_dialog = None
            dlg.force_close()
        if self.speed_answer is not None:
            self.speed_answer.put("abort")
        self.append_log(T["stopping"])
        if self._stopping_timer_id is None:
            started = time.monotonic()
            if self.show_stopping(started):
                self._stopping_timer_id = GLib.timeout_add_seconds(1, self.show_stopping, started)

    def show_stopping(self, started):
        if self.is_flashing or not self.worker or not self.worker.is_alive():
            self._stopping_timer_id = None
            return False
        minutes, seconds = divmod(int(time.monotonic() - started), 60)
        self.flash_progress.set_text(T["stopping_elapsed"].format(elapsed=f"{minutes}:{seconds:02d}"))
        return True

    def show_interrupted_error(self):
        self.flash_progress.set_visible(False)
        self.fail_box.set_visible(True)
        err_dialog = Adw.AlertDialog(heading=T["err_crit"], body=T["err_interrupted"])
        err_dialog.add_response("dismiss", T["btn_view_log"])
        err_dialog.add_response("close", T["btn_close_app"])
        err_dialog.add_response("restart", T["btn_restart"])
        err_dialog.set_close_response("dismiss")
        err_dialog.set_default_response("restart")
        err_dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
        err_dialog.choose(self, None, self.on_error_response)
        return False

    def restart_wizard(self):
        if self._stopping_timer_id is not None:
            GLib.source_remove(self._stopping_timer_id)
            self._stopping_timer_id = None
        self.current_step = 0
        self.update_flash_progress(0.0)
        self.flash_progress.set_visible(True)
        self.btn_done.set_visible(False)
        self.fail_box.set_visible(False)
        self.nav_box.set_visible(True)
        self.console_buffer.set_text(T["console_ready"])
        self.auto_refresh_drives()
        self.update_ui_state()

    def on_error_response(self, dialog, result):
        resp = dialog.choose_finish(result)
        if resp == "close":
            self.close()
        elif resp == "restart":
            self.restart_wizard()

    # --- Methods ---

    def show_about(self, action=None, param=None):
        dialog = Adw.AboutDialog(
            application_name=T["title"],
            application_icon="io.github.Advnirr.Lufux",
            version=APP_VERSION,
            developer_name="Advnirr",
            issue_url=f"{GITHUB_URL}/issues",
            website=WEB_URL,
        )
        dialog.present(self)

    def show_settings(self, action=None, param=None):
        pref_dialog = Adw.PreferencesDialog(title=T["settings"])

        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup()
        page.add(group)
        pref_dialog.add(page)

        theme_row = Adw.ComboRow(title=T["theme"])
        theme_model = Gtk.StringList.new([T["theme_sys"], T["theme_light"], T["theme_dark"]])
        theme_row.set_model(theme_model)

        theme_row.set_selected(APP_CONFIG.get("theme", 0))
        theme_row.connect("notify::selected", self.on_theme_changed)
        group.add(theme_row)

        lang_row = Adw.ComboRow(title=T["language"])
        lang_model = Gtk.StringList.new([label for _, label in LANGUAGE_OPTIONS])
        lang_row.set_model(lang_model)

        # the saved choice can be ahead of the loaded one when it changed mid-flash
        current_lang = APP_CONFIG.get("lang") or i18n.language()
        current_code = re.split(r"[_.@]", current_lang, maxsplit=1)[0]
        codes = [locale.split("_", 1)[0] for locale, _ in LANGUAGE_OPTIONS]
        lang_row.set_selected(codes.index(current_code) if current_code in codes else 0)
        lang_row.connect("notify::selected", self.on_lang_changed)
        group.add(lang_row)

        pref_dialog.present(self)

    def on_theme_changed(self, combo, param):
        idx = combo.get_selected()
        APP_CONFIG["theme"] = idx
        save_config(APP_CONFIG)
        self.apply_saved_theme()

    def on_lang_changed(self, combo, param):
        new_lang = LANGUAGE_OPTIONS[combo.get_selected()][0]

        if APP_CONFIG.get("lang") != new_lang:
            APP_CONFIG["lang"] = new_lang
            save_config(APP_CONFIG)

        if (self.is_flashing or self.jobs or self.installing_deps
                or (self.worker and self.worker.is_alive())):
            dialog = Adw.AlertDialog(
                heading=T["lang_restart_title"],
                body=T["lang_restart_body"]
            )
            dialog.add_response("ok", T["btn_close_dialog"])
            dialog.choose(self, None, lambda *args: None)
        else:
            os.environ["LANG"] = new_lang
            os.environ.pop("LANGUAGE", None)
            i18n.set_language(new_lang)
            # not from inside the dialog's own signal: the dialog goes with the window
            GLib.idle_add(self.rebuild)

    def rebuild(self):
        """Swap this window for a new one in the current language."""
        # read the drive row before T changes: is_drive_row checks T["no_drives"]/T["pick_drive"]
        sel = self.drive_dropdown.get_selected_item()
        drive = sel.get_string().split()[0] if sel and is_drive_row(sel.get_string()) else None
        T.clear()
        T.update(get_locale_dict())
        win = LufuxWindow(application=self.get_application(), iso_path=self.iso_path,
                          drive=drive)
        win.set_default_size(self.get_width(), self.get_height())
        win.present()
        self._remove_timers()
        self.destroy()
        return False

    def auto_refresh_drives(self):
        if self.current_step == 0:
            new_drives = self.get_usb_drives()
            if new_drives != self.last_drives:
                first = self.last_drives in ([], [T["no_drives"]])
                sel = self.drive_dropdown.get_selected_item()
                chosen = None
                if sel is not None and is_drive_row(sel.get_string()):
                    chosen = sel.get_string().split()[0]
                self.last_drives = new_drives
                row = reselect(new_drives, chosen, first)
                rows = new_drives
                if row is None and new_drives != [T["no_drives"]]:
                    # a DropDown always selects some row - INVALID_LIST_POSITION
                    # snaps back to the first - so "no drive" is a row of its own
                    rows = [T["pick_drive"], *new_drives]
                    row = 0
                self.drive_dropdown.set_model(Gtk.StringList.new(rows))
                self.drive_dropdown.set_selected(row or 0)
                self.update_ui_state()
        return True

    def get_usb_drives(self):
        try:
            drives = [" ".join(x for x in (dev.removeprefix("/dev/"), fmt_size(size), model) if x)
                      for dev, size, model in list_drives()]
            return drives if drives else [T["no_drives"]]
        except GLib.Error:
            return [T["no_drives"]]

    def on_select_iso(self, btn):
        dialog = Gtk.FileDialog.new()
        dialog.set_title(T["select_iso"])
        f_iso = Gtk.FileFilter()
        f_iso.set_name(T["iso_filter"])
        # case-insensitive, unlike add_pattern: WIN11.ISO is shown too
        f_iso.add_suffix("iso")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f_iso)
        dialog.set_filters(filters)
        dialog.set_default_filter(f_iso)
        dialog.open(self, None, self.on_file_selected)

    def on_file_selected(self, dialog, result):
        try:
            file = dialog.open_finish(result)
            path = file.get_path() if file else None
            if path and os.path.isfile(path):
                self.set_iso(path)
        except GLib.Error:
            pass

    def on_drag_enter(self, target, x, y):
        if self.current_step > 1:
            return 0
        self.drop_hint.set_visible(True)
        offered = target.get_current_drop().get_actions()
        return Gdk.DragAction.COPY if offered & Gdk.DragAction.COPY else Gdk.DragAction.MOVE

    def on_drop(self, target, files, x, y):
        self.drop_hint.set_visible(False)
        files = files.get_files()
        path = files[0].get_path() if len(files) == 1 else None
        if (self.current_step > 1 or not path
                or not path.lower().endswith(".iso") or not os.path.isfile(path)):
            return False
        self.set_iso(path)
        sel = self.drive_dropdown.get_selected_item()
        if self.current_step == 0 and sel is not None and is_drive_row(sel.get_string()):
            self.remember_drive()
            self.current_step = 1
            self.update_ui_state()
        return True

    def set_iso(self, path):
        self.iso_job_id += 1
        job_id = self.iso_job_id
        self.iso_path = path
        self.iso_system = ""
        self.iso_label_text = ""
        self.iso_portal_blocked = False
        self.editions = []
        self.editions_read = None
        self.reading_editions = False
        self.iso_name.set_visible(False)
        self.iso_label.set_label(os.path.basename(path))
        self.update_edition_visible()
        # reading up to 64 MiB, slow through the portal: not on this thread
        self.analyzing = path
        self.jobs += 1
        threading.Thread(target=self.analyze_worker, args=(path, job_id), daemon=True).start()
        self.update_ui_state()

    def analyze_worker(self, path, job_id):
        kind = iso_kind(path)
        label = volume_label(path)
        GLib.idle_add(self.apply_kind, job_id, kind, label)

    def apply_kind(self, job_id, kind, label):
        self.jobs -= 1
        # a second ISO can be chosen while the first one is still scanned
        if job_id != self.iso_job_id:
            return False
        self.analyzing = None
        self.iso_label_text = label
        self.os_dropdown.set_selected(kind)
        # only Windows has editions; a loop mount of anything else is wasted time
        if kind == 0:
            self.start_reading_editions()
        self.update_iso_badge()
        self.update_ui_state()
        return False

    def append_log(self, msg):
        end_iter = self.console_buffer.get_end_iter()
        self.console_buffer.insert(end_iter, msg + "\n")
        self.console_buffer.move_mark(self.console_end_mark, self.console_buffer.get_end_iter())
        self.console_view.scroll_to_mark(self.console_end_mark, 0.0, True, 0.0, 1.0)
        return False

    # --- Worker ---

    def udisks_worker(self, write, iso, dev, confirmed_ident, *args, **kwargs):
        """Run a writer that goes through udisks, in this process."""
        baseline = None
        last_emit = last_done = 0
        phase = None
        if confirmed_ident is None or drive_identity(dev) != confirmed_ident:
            self.is_flashing = False
            msg = T["drive_changed"].format(dev=dev)
            GLib.idle_add(self.append_log, f"{T['err_crit']} {msg}")
            GLib.idle_add(self.show_flash_failed, T["err_crit"], msg)
            return

        def status(msg):
            nonlocal baseline, last_emit, last_done, phase
            baseline = None
            last_emit = last_done = 0
            phase = msg
            GLib.idle_add(self.update_flash_progress, 0.0, msg)
            GLib.idle_add(self.append_log, f"[*] {msg}")

        def progress(done, total):
            nonlocal baseline, last_emit, last_done
            if total <= 0 or not self.is_flashing:
                return
            done = max(0, min(done, total))
            now = time.monotonic()
            if done < last_done:
                baseline = None
                last_emit = 0
            # WIM setup can take minutes before the first stream is written.
            if baseline is None and done:
                baseline = (now, done)
            last_done = done
            if done < total and now - last_emit < 0.1:
                return
            last_emit = now
            label = phase
            if baseline is not None:
                elapsed = now - baseline[0]
                written = done - baseline[1]
                if elapsed >= 2 and written >= 1024 ** 2:
                    speed = written / elapsed
                    eta = int((total - done) / speed)
                    minutes, seconds = divmod(eta, 60)
                    duration = f"{minutes}:{seconds:02d}"
                    if minutes >= 60:
                        duration = f"{minutes // 60}:{minutes % 60:02d}:{seconds:02d}"
                    label = T["speed_eta"].format(pct=done * 100 // total,
                                                  speed=f"{speed / 1e6:.1f}" if speed >= 50000 else "<0.1",
                                                  eta=duration)
            GLib.idle_add(self.update_flash_progress, done / total, label)

        try:
            done = write(iso, dev, status, progress, lambda: not self.is_flashing, *args, **kwargs)
        except GLib.Error as e:
            self.is_flashing = False
            if is_canceled(e):
                GLib.idle_add(self.append_log, T["canceled"])
                GLib.idle_add(self.show_flash_failed, T["canceled"], "")
            else:
                msg = re.sub(r"^GDBus\.Error:\S+\s*", "", e.message)
                GLib.idle_add(self.append_log, f"{T['err_crit']} {msg}")
                GLib.idle_add(self.show_flash_failed, T["err_crit"], f"{T['flash_failed']}\n\n{msg}")
            return
        except PortalPath:
            self.is_flashing = False
            GLib.idle_add(self.append_log, f"{T['err_crit']} {T['iso_portal']}")
            GLib.idle_add(self.show_flash_failed, T["err_crit"], T["iso_portal"])
            return
        except Exception as e:  # noqa: BLE001
            self.is_flashing = False
            GLib.idle_add(self.append_log, f"{T['err_crit']} {e}")
            GLib.idle_add(self.show_flash_failed, T["err_crit"], f"{T['flash_failed']}\n\n{e}")
            return
        if done:
            GLib.idle_add(self.on_flash_success)
        elif not self.speed_refused:
            GLib.idle_add(self.show_interrupted_error)

    def worker_thread(self, iso, dev, confirmed_ident, os_idx, scheme, wtg, img_index=1, verify=False):
        if os_idx != 0:
            self.udisks_worker(write_image, iso, dev, confirmed_ident, verify)
        elif wtg:
            self.udisks_worker(
                write_windows_togo, iso, dev, confirmed_ident, img_index, self.ask_speed,
                expected_ident=confirmed_ident,
            )
        else:
            self.udisks_worker(write_windows, iso, dev, confirmed_ident, scheme,
                               expected_ident=confirmed_ident)

    # --- Drive speed gate (Windows To Go only) ---

    def ask_speed(self, seq, iops):
        """Called on the writer's thread: wait for the user's answer."""
        if not self.is_flashing:
            return False
        self.speed_answer = queue.Queue()
        GLib.idle_add(self.on_speedtest, seq, iops)
        while self.is_flashing:
            try:
                return self.speed_answer.get(timeout=0.5) == "continue"
            except queue.Empty:
                pass
        return False

    def answer_speedtest(self, answer):
        if self.speed_answer is not None:
            self.speed_answer.put(answer)

    def on_speedtest(self, seq, iops):
        if not self.is_flashing:
            return False
        numbers = {"seq": f"{seq:.1f}", "iops": f"{iops:.0f}"}
        if not slow_drive(seq, iops):
            self.append_log("[*] " + T["speed_ok"].format(**numbers))
            self.answer_speedtest("continue")
            return False

        self.append_log("[*] " + T["speed_slow"].format(**numbers))
        dialog = Adw.AlertDialog(
            heading=T["speed_title"],
            body=T["speed_body"].format(
                min_seq=f"{WTG_MIN_SEQ_MBPS:.0f}",
                min_iops=WTG_MIN_RAND_IOPS,
                **numbers,
            ),
        )
        dialog.set_body_use_markup(True)
        dialog.add_response("cancel", T["btn_cancel"])
        dialog.add_response("continue", T["btn_continue_anyway"])
        dialog.set_response_appearance("continue", Adw.ResponseAppearance.DESTRUCTIVE)
        self._active_speed_dialog = dialog
        dialog.choose(self, None, self.on_speedtest_response)
        return False

    def on_speedtest_response(self, dialog, result):
        if self._active_speed_dialog is dialog:
            self._active_speed_dialog = None
        resp = dialog.choose_finish(result)
        if not self.is_flashing:
            return False
        if resp == "continue":
            self.answer_speedtest("continue")
            return False

        # is_flashing goes down first: the worker exits on this answer, and the
        # reader thread must treat that as the chosen ending, not a failure
        self.is_flashing = False
        self.speed_refused = True
        self.answer_speedtest("abort")
        self.append_log(T["speed_canceled"])
        self.update_flash_progress(0.0)
        self.flash_progress.set_visible(False)
        self.fail_box.set_visible(True)
        canceled = Adw.AlertDialog(heading=T["speed_title"], body=T["speed_canceled"])
        canceled.add_response("dismiss", T["btn_view_log"])
        canceled.add_response("close", T["btn_close_app"])
        canceled.add_response("restart", T["btn_restart"])
        canceled.set_close_response("dismiss")
        canceled.set_default_response("restart")
        canceled.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
        canceled.choose(self, None, self.on_error_response)
        return False

    def notify(self, title, body=""):
        """A desktop notification, when the window is not in front to say it."""
        if self.is_active():
            return
        note = Gio.Notification.new(title)
        # both Flatpak and system packages install the icon under the reverse-DNS app ID
        note.set_icon(Gio.ThemedIcon.new_from_names(["io.github.Advnirr.Lufux"]))
        if body:
            note.set_body(body)
        self.get_application().send_notification("flash", note)

    def show_flash_failed(self, heading, body):
        # a failed flash used to leave only a log line behind: this page hides
        # the navigation and has no Done button, so the app had to be closed
        # before anything could be tried again
        if self._active_interrupt_dialog is not None:
            dlg = self._active_interrupt_dialog
            self._active_interrupt_dialog = None
            dlg.force_close()
        self.update_flash_progress(0.0)
        self.flash_progress.set_visible(False)
        self.fail_box.set_visible(True)
        self.notify(T["notify_failed"], body or heading)
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("dismiss", T["btn_view_log"])
        dialog.add_response("close", T["btn_close_app"])
        dialog.add_response("restart", T["btn_restart"])
        dialog.set_close_response("dismiss")
        dialog.set_default_response("restart")
        dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.choose(self, None, self.on_error_response)
        return False

    def on_flash_success(self):
        self.is_flashing = False
        if self._active_interrupt_dialog is not None:
            dlg = self._active_interrupt_dialog
            self._active_interrupt_dialog = None
            dlg.force_close()
        self.append_log(T["done"])
        self.notify(T["notify_done"], T["notify_body"].format(
            name=self.iso_system or os.path.basename(self.iso_path),
            dev=self.selected_dev.removeprefix("/dev/")))
        self.flash_progress.set_fraction(1.0)

        self.flash_progress.set_visible(False)
        self.btn_done.set_visible(True)
        return False

    def update_flash_progress(self, fraction, label=None):
        # A queued progress event can arrive after the interrupt response.
        if label is not None and not self.is_flashing:
            return False
        self.flash_progress.set_fraction(fraction)
        # None restores the built-in percentage text
        self.flash_progress.set_text(label)
        return False


class LufuxApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="io.github.Advnirr.Lufux")

    def do_startup(self):
        Adw.Application.do_startup(self)
        css_provider = Gtk.CssProvider()
        css_provider.load_from_data(b"""
        .wizard-dot {
            border-radius: 50%;
            background-color: alpha(currentColor, 0.2);
            transition: background-color 0.2s ease-in-out;
        }
        .wizard-dot.active {
            background-color: @accent_bg_color;
        }
        .drop-hint {
            margin: 12px;
            border: 3px dashed @accent_color;
            border-radius: 12px;
            background-color: alpha(@window_bg_color, 0.95);
            color: @accent_color;
        }
        """)
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(
                display, css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self):
        win = self.get_active_window() or (self.get_windows()[0] if self.get_windows() else None)
        if not win:
            win = LufuxWindow(application=self)
        win.present()

if __name__ == '__main__':
    app = LufuxApp()
    app.run(None)
