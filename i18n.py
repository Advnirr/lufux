"""Translations: gettext catalogs, picked by the saved choice or the locale.

Installed copies read the compiled .mo files. A source checkout has none, so
it reads po/ directly and needs no build step.
"""
import ast
import gettext
import os

DOMAIN = "lufux"
HERE = os.path.dirname(os.path.abspath(__file__))
LOCALE_DIRS = (
    os.path.join(HERE, "locale"),
    "/app/share/locale",
    "/usr/local/share/locale",
    "/usr/share/locale",
)
PO_DIR = os.path.join(HERE, "po")

_tr = gettext.NullTranslations()
_lang = "en"
_initialized = False


def _(text):
    if not _initialized:
        set_language()
    return _tr.gettext(text)


def _candidates(lang):
    """Language codes to try, as gettext does: ru_RU.UTF-8 gives ru_RU, then ru."""
    if lang:
        names = [lang]
    else:
        locale = ""
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            value = os.environ.get(var)
            if value:
                locale = value.split(".")[0].split("@")[0]
                break
        # POSIX/C locale disables LANGUAGE, matching GNU gettext
        if locale in ("C", "POSIX"):
            return
        language_env = os.environ.get("LANGUAGE")
        if language_env:
            names = language_env.split(":")
        elif locale:
            names = [locale]
        else:
            names = []
    for name in names:
        name = name.split(".")[0].split("@")[0]
        if not name:
            continue
        if name in ("C", "POSIX", "en") or name.startswith(("en_", "en-")):
            return
        yield name
        if "_" in name:
            yield name.split("_", 1)[0]
        elif "-" in name:
            yield name.split("-", 1)[0]


def read_po(path):
    """{msgid: msgstr} out of a .po file, untranslated and fuzzy entries left out."""
    catalog = {}
    entry = {}
    field = None
    fuzzy = False

    def flush():
        if entry.get("msgid") and entry.get("msgstr") and not fuzzy:
            catalog[entry["msgid"]] = entry["msgstr"]

    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            # a comment or a msgid after a msgstr starts the next entry
            if field == "msgstr" and (line.startswith("#") or line.startswith("msgid ")):
                flush()
                entry, field, fuzzy = {}, None, False
            if not line:
                flush()
                entry, field, fuzzy = {}, None, False
            elif line.startswith("#,"):
                fuzzy = fuzzy or "fuzzy" in line
            elif line.startswith("msgid "):
                field = "msgid"
                entry[field] = ast.literal_eval(line[6:])
            elif line.startswith("msgstr "):
                field = "msgstr"
                entry[field] = ast.literal_eval(line[7:])
            elif line.startswith('"') and field:
                entry[field] += ast.literal_eval(line)
    flush()
    return catalog


class _PoTranslations(gettext.NullTranslations):
    def __init__(self, catalog):
        super().__init__()
        self._catalog = catalog

    def gettext(self, message):
        return self._catalog.get(message, message)


def _load_mo(directory, code):
    mo = os.path.join(directory, code, "LC_MESSAGES", DOMAIN + ".mo")
    if os.path.isfile(mo):
        with open(mo, "rb") as f:
            return gettext.GNUTranslations(f)
    return None


def _load_po(code):
    po = os.path.join(PO_DIR, code + ".po")
    if os.path.isfile(po):
        return _PoTranslations(read_po(po))
    return None


def _find(code):
    local_mo = os.path.join(HERE, "locale")
    if os.path.exists("/.flatpak-info"):
        dirs = [d for d in LOCALE_DIRS if d == "/app/share/locale"] + [
            d for d in LOCALE_DIRS if d != "/app/share/locale"
        ]
        sources = [(True, d) for d in dirs] + [(False, None)]
    else:
        local_dirs = [d for d in LOCALE_DIRS if d == local_mo]
        other_dirs = [d for d in LOCALE_DIRS if d != local_mo]
        sources = [(True, d) for d in local_dirs] + [(False, None)] + [(True, d) for d in other_dirs]

    for is_mo, directory in sources:
        try:
            tr = _load_mo(directory, code) if is_mo else _load_po(code)
        except (OSError, ValueError, SyntaxError):
            continue
        if tr:
            return tr
    return None


def set_language(lang=None):
    """Load the catalog for lang ("ru_RU.UTF-8"), or for the locale when None."""
    global _tr, _lang, _initialized
    _initialized = True
    for code in _candidates(lang):
        tr = _find(code)
        if tr:
            _tr, _lang = tr, code
            return
    _tr, _lang = gettext.NullTranslations(), "en"


def language():
    """The code of the loaded catalog, "en" when the strings are untranslated."""
    if not _initialized:
        set_language()
    return _lang
