import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache

import langcodes

from .locales import display_locale
from .text_rules import TOKEN, protect, valid_target


MODES = {
    "missing": "Uzupełnij braki",
    "all": "Przetłumacz od nowa",
    "review": "Sprawdź istniejące tłumaczenia",
    "smart": "Tłumaczenie inteligentne",
}


@dataclass
class Task:
    indices: list = field(default_factory=list)
    request: dict | None = None
    result: dict | None = None


def context_text(entry):
    return " | ".join(entry.context)


def result(state, value="", issues=(), origin=""):
    return dict(state=state, value=value, issues=list(issues), origin=origin)


def term_key(value):
    return " ".join(value.casefold().split())


def words(value):
    return re.findall(r"[^\W_]+", value.casefold())


def glossary_mismatches(value, preferred):
    normalized = term_key(value)
    return any(not re.search(rf"(?<!\w){re.escape(term_key(translation))}(?!\w)", normalized)
               for translation in preferred)


class Terminology:
    def __init__(self, store):
        self.memory = {}
        self.glossary = defaultdict(dict)
        self.phrase_heads = defaultdict(lambda: defaultdict(set))
        self.hints = lru_cache(maxsize=16384)(self._hints)
        for row in store.terms("memory", approved_only=True):
            self.memory[(row["source"], row["language"], row["context"])] = row["target"]
        for row in store.terms("glossary", approved_only=True):
            code, source = row["language"], term_key(row["source"])
            self.glossary[code][(source, row["context"])] = row["target"]
            tokens = words(source)
            if tokens:
                self.phrase_heads[code][tokens[0]].add(source)

    def preferred(self, entry):
        code, source, context = entry.language, term_key(entry.source), context_text(entry)
        for locale in dict.fromkeys((code, code.split("-")[0])):
            terms = self.glossary.get(locale, {})
            exact = terms.get((source, context)) or terms.get((source, ""))
            if exact and valid_target(entry.source, exact):
                return exact
        return None

    def remembered(self, entry):
        source, code, context = entry.source, entry.language, context_text(entry)
        value = self.memory.get((source, code, context), self.memory.get((source, code, "")))
        return value if value and valid_target(entry.source, value) else None

    def _hints(self, source, code, context):
        normalized = term_key(source)
        base = code.split("-")[0]
        candidates = set()
        for first in set(words(normalized)):
            candidates.update(self.phrase_heads[base].get(first, ()))
            candidates.update(self.phrase_heads[code].get(first, ()))
        hits = []
        for term in sorted(candidates, key=lambda value: (-len(value), value)):
            if not re.search(rf"(?<!\w){re.escape(term)}(?!\w)", normalized):
                continue
            regional = self.glossary[code]
            general = self.glossary[base]
            preferred = regional.get((term, context)) or regional.get((term, "")) or \
                general.get((term, context)) or general.get((term, ""))
            if preferred:
                hits.append((term, preferred))
        return tuple(hits)


def prepare(entries, mode, terminology):
    grouped = {}
    for index, entry in enumerate(entries):
        has_target = bool(entry.target.strip())
        if mode == "missing" and has_target:
            continue
        operation = "review" if has_target and mode in {"review", "smart"} else "translate"
        key = (entry.source, entry.source_language, entry.language, entry.context,
               entry.target if operation == "review" else "", operation)
        if key in grouped:
            grouped[key].indices.append(index)
            continue
        task = grouped[key] = Task([index])
        preferred = terminology.preferred(entry)
        hints = terminology.hints(entry.source, entry.language, context_text(entry))[:12]
        remembered = terminology.remembered(entry) if mode != "all" else None
        if remembered and glossary_mismatches(remembered, (target for _, target in hints)):
            remembered = None
        local = preferred or remembered
        origin = "Glosariusz" if preferred else "Pamięć tłumaczeń"
        if local:
            if operation == "review":
                task.result = (result("pass", origin=origin) if local == entry.target else
                               result("proposal", local, ["Różni się od zatwierdzonego odpowiednika."], origin))
            else:
                task.result = result("proposal" if mode == "review" else "auto", local,
                                     ["Brak tłumaczenia."] if mode == "review" else (), origin)
            continue
        if "⟦P" in entry.source:
            task.result = result("manual", issues=["Źródło zawiera ciąg zarezerwowany dla znaczników."], origin="Lokalnie")
            continue
        protected, _ = protect(entry.source)
        task.request = {
            "operation": operation,
            "source": protected,
            "source_locale": entry.source_language,
            "target_locale": entry.language,
            "target_name": display_locale(entry.language, "en"),
            "context": list(entry.context),
            "glossary": [{"english": source, "preferred": target} for source, target in hints],
        }
        if operation == "review":
            task.request["current"] = protect(entry.target)[0]
            task.request["current_placeholder_mismatch"] = not valid_target(entry.source, entry.target)
    return list(grouped.values())


def output_changes(entries, groups, records):
    changes = {}
    for row in records:
        data = row["result"] or {}
        value = None
        if row["decision"] == "accept":
            value = row["replacement"]
        elif not row["decision"] and data.get("state") == "auto":
            value = data["value"]
        if value is not None:
            for index in groups[row["id"]]:
                if value != entries[index].target:
                    changes[index] = value
    return changes


SCRIPT_MARKERS = {
    "Cyrl": ("CYRILLIC",), "Grek": ("GREEK",), "Arab": ("ARABIC",), "Hebr": ("HEBREW",),
    "Deva": ("DEVANAGARI",), "Hang": ("HANGUL",), "Hans": ("CJK",), "Hant": ("CJK",),
    "Jpan": ("CJK", "HIRAGANA", "KATAKANA"), "Thai": ("THAI",), "Latn": ("LATIN",),
}


@lru_cache(maxsize=512)
def script_markers(code):
    return SCRIPT_MARKERS.get(langcodes.Language.get(code).maximize().script, ())


def unexpected_script(value, language):
    visible = TOKEN.sub(" ", value)
    letters = [char for char in visible if char.isalpha()]
    markers = script_markers(language)
    return markers and len(letters) >= 5 and not any(
        any(marker in unicodedata.name(char, "") for marker in markers) for char in letters
    )


def local_quality(entries, changes, groups, records, terminology):
    issues = defaultdict(set)
    source_targets, target_sources = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
    completed = 0
    for index, entry in enumerate(entries):
        value = changes.get(index, entry.target)
        if not value.strip():
            issues[index].add("Brak tłumaczenia")
            continue
        completed += 1
        if not valid_target(entry.source, value):
            issues[index].add("Niezgodne znaczniki lub nieprawidłowa treść komórki")
        source_key, target_key = term_key(entry.source), term_key(value)
        if source_key == target_key and len(words(entry.source)) > 1:
            issues[index].add("Tekst identyczny ze źródłem angielskim")
        if unexpected_script(value, entry.language):
            issues[index].add("Pismo nie pasuje do języka docelowego")
        preferred = terminology.preferred(entry)
        if preferred and term_key(preferred) != target_key:
            issues[index].add("Odpowiednik inny niż w zatwierdzonym glosariuszu")
        elif not preferred:
            hints = terminology.hints(entry.source, entry.language, context_text(entry))
            if glossary_mismatches(value, (translation for _, translation in hints)):
                issues[index].add("Sprawdź użycie terminu z glosariusza w zdaniu")
        source_targets[(source_key, entry.language, entry.context)][target_key].append(index)
        target_sources[(target_key, entry.language)][source_key].append(index)
    for index_collection, notice in (
        (source_targets, "Różne tłumaczenia w tym samym kontekście"),
        (target_sources, "Ten sam tekst docelowy dla różnych źródeł"),
    ):
        for variants in index_collection.values():
            if len(variants) > 1:
                for indices in variants.values():
                    for index in indices:
                        issues[index].add(notice)
    for row in records:
        if row["decision"]:
            continue
        for issue in (row["result"] or {}).get("issues", []):
            for index in groups[row["id"]]:
                issues[index].add(issue)
    counts = Counter(issue for group in issues.values() for issue in group)
    return completed, issues, counts
