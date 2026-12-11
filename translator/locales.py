import re
import unicodedata
from functools import lru_cache

import langcodes
from babel import Locale, localedata
from langcodes.tag_parser import LanguageTagError


SOURCE_LABELS = {"source", "source text", "english source", "english source text", "original english"}
METADATA_LABELS = {
    "id", "no", "nr", "key", "resourcekey", "resource key", "translation key", "project",
    "file", "filename", "description", "comment", "comments", "context", "module", "screen",
    "status", "notes", "note", "category", "type", "code", "reference",
}


def normalize_name(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def language_code(value):
    raw = value.strip().removeprefix(".").replace("_", "-")
    if not re.fullmatch(r"[a-zA-Z]{2,8}(?:-[a-zA-Z0-9]{1,8})*", raw):
        return None
    try:
        if langcodes.tag_is_valid(raw):
            code = langcodes.standardize_tag(raw)
            if langcodes.Language.get(code).language not in {None, "und", "mul", "zxx", "mis"}:
                return code if not code.startswith("x-") else None
    except (ValueError, LanguageTagError):
        pass
    return None


@lru_cache(maxsize=1)
def named_languages():
    names = {}
    locales = localedata.locale_identifiers()
    for display in map(Locale.parse, ("en", "pl", "de", "fr", "es", "pt", "it")):
        for tag, name in display.languages.items():
            if name:
                names.setdefault(normalize_name(name), set()).add(tag)
        for tag in locales:
            if "_" in tag:
                name = Locale.parse(tag).get_display_name(display)
                if name:
                    names.setdefault(normalize_name(name), set()).add(tag)
    return {name: {code for tag in tags if (code := language_code(tag))} for name, tags in names.items()}


@lru_cache(maxsize=4096)
def detect_label(value):
    """Return a locale suggestion and whether the header requires a decision."""
    name = normalize_name(value)
    if name in SOURCE_LABELS:
        return "en", False
    names = named_languages().get(name, set())
    matches = names.copy()
    if code := language_code(value):
        matches.add(code)
    if not matches:
        return None, False
    if len(matches) != 1 or name in METADATA_LABELS:
        return None, True
    code = next(iter(matches))
    # A bare three-letter table label can also be an ISO 639-3 code (e.g. SKU).
    return code, not names and bool(re.fullmatch(r"[A-Za-z]{3}", value.strip()))


def manual_locale(value):
    name = normalize_name(value)
    matches = named_languages().get(name, set())
    return language_code(value) or (next(iter(matches)) if len(matches) == 1 else None)


def english(code):
    return bool(code and code.split("-")[0] == "en")


@lru_cache(maxsize=1024)
def display_locale(code, language="pl"):
    return langcodes.Language.get(code).display_name(language)
