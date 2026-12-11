import hashlib
import json
import time
import uuid
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import streamlit as st
from openpyxl.utils.cell import column_index_from_string, get_column_letter

from translator.engine import batches, process_job, reuse_cache
from translator.local_model import LocalProvider, cpu_threads, model_file, model_identity
from translator.locales import display_locale, english, manual_locale
from translator.storage import DEVICES, MODEL_FILE, Store, json_text
from translator.text_rules import valid_target
from translator.workbook import Mapping, Workbook, WorkbookError
from translator.workflow import MODES, Terminology, context_text, local_quality, output_changes, prepare


TITLE = "Manufacturing AI Excel Translator"
PAGES = ("Skoroszyt", "Weryfikacja", "Pamięć tłumaczeń", "Glosariusz", "Historia", "Ustawienia")
STATES = {"ready": "Gotowe do uruchomienia", "running": "W trakcie", "complete": "Przetworzone",
          "interrupted": "Do wznowienia"}

st.set_page_config(page_title=TITLE, page_icon="🌐", layout="wide")
st.markdown("""
    <style>
    [data-testid="stMainBlockContainer"] { max-width: 76rem; padding-top: 2rem; }
    .masthead { padding: clamp(1.3rem, 3vw, 2.5rem); margin-bottom: 1.15rem; color: #eef9f4;
        background: linear-gradient(112deg, #102d2b 0%, #124442 68%, #166153 100%);
        border: 1px solid #236054; border-radius: 1rem; }
    .masthead h1 { font-size: clamp(1.65rem, 4vw, 2.85rem); line-height: 1.15;
        font-weight: 720; letter-spacing: -0.035em; color: #fff; padding: 0; margin: 0; }
    .masthead p { margin: .55rem 0 0; color: #c3e3da; font-size: 1rem; }
    [data-testid="stMetric"] { border: 1px solid #bdd4cb; padding: 1rem 1.1rem; border-radius: .75rem; }
    [data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
    @media (max-width: 620px) { [data-testid="stMainBlockContainer"] { padding-top: 1.4rem; } }
    </style>
    <div class="masthead">
      <h1>Manufacturing AI Excel Translator</h1>
      <p>Lokalne tłumaczenie i weryfikacja arkuszy Excel dla produkcji</p>
    </div>
""", unsafe_allow_html=True)


def go(page):
    st.session_state["_next_page"] = page
    st.rerun()


@st.cache_resource
def store_resource(path):
    return Store(path)


def store_instance():
    from translator.storage import data_path
    return store_resource(str(data_path() / "translator.sqlite3"))


def show_performance(work, settings):
    cols = st.columns(3)
    cols[0].metric("Pozycje do modelu", sum(len(batch.requests) for batch in work))
    cols[1].metric("Planowane partie", len(work))
    cols[2].metric("Wątki CPU", cpu_threads(settings["threads"]) if work else "—")
    if work:
        st.caption(f"Tryb obliczeń  ·  {DEVICES[settings['device']]}. "
                   "Czas zależy od sprzętu i długości tekstów.")


def show_payloads(work, key):
    if not work:
        st.info("W planie nie ma pozycji wymagających uruchomienia modelu.")
        return
    with st.expander("Zobacz dane przetwarzane przez model lokalny"):
        st.caption("Partie zawierają tekst, język, dopasowane terminy i wybrany kontekst. "
                   "Tryb weryfikacji uwzględnia aktualne tłumaczenie.")
        batch_num = st.number_input("Numer partii do podglądu", 1, len(work), key=f"{key}-batch")
        st.json(work[batch_num - 1].payload(), expanded=True)
        st.download_button("Pobierz podgląd wszystkich partii", lambda: json.dumps(
            [batch.payload() for batch in work], ensure_ascii=False, indent=2).encode("utf-8"),
            file_name="podglad-partii-lokalnych.json", mime="application/json", on_click="ignore", key=f"{key}-payload")


def settings_page(store):
    st.header("Ustawienia")
    st.subheader("Model lokalny")
    settings = store.settings()
    path = model_file(settings)
    if note := st.session_state.pop("model_note", None):
        st.success(note)
    if path:
        st.caption(f"{path.name} · {path.stat().st_size / 1024**3:.2f} GiB na dysku · {cpu_threads(settings['threads'])} wątków CPU")
    else:
        st.warning(f"Brak pliku modelu. Rozpakuj cały folder models lub wskaż lokalny plik {MODEL_FILE}.")
    with st.form("model-settings"):
        raw_path = st.text_input("Plik GGUF", value=settings["model_path"],
                                 help="Ścieżka lokalna do modelu Qwen3 Instruct zgodnego z ChatML.")
        left, middle, right = st.columns([1.4, 1, 1])
        modes = list(DEVICES)
        device = left.selectbox("Tryb obliczeń", modes, index=modes.index(settings["device"]), format_func=DEVICES.get)
        threads = middle.number_input("Wątki CPU", 0, 32, value=settings["threads"],
                                    help="0 dobiera liczbę wątków na podstawie rdzeni fizycznych.")
        size = right.number_input("Maks. pozycji w partii", 1, 32, value=settings["batch_size"])
        if st.form_submit_button("Zapisz ustawienia"):
            try:
                store.save_settings(raw_path, threads, size, device)
                st.session_state["model_note"] = "Zapisano ustawienia modelu."
                st.rerun()
            except ValueError as error:
                st.error(str(error))
    st.subheader("Pamięć podręczna modelu")
    st.caption("Kolejne pliki mogą użyć tych samych wyników. Zatwierdzone wpisy są w zakładce Pamięć tłumaczeń.")
    if st.checkbox("Potwierdzam wyczyszczenie wyników z pamięci podręcznej"):
        if st.button("Wyczyść pamięć podręczną modelu"):
            store.clear_cache()
            st.session_state.pop("plan", None)
            st.success("Wyczyszczono pamięć podręczną modelu.")
    st.caption(f"Katalog danych lokalnych  {store.path.parent}")


def terms_page(store, kind):
    glossary = kind == "glossary"
    st.header("Glosariusz produkcyjny" if glossary else "Pamięć tłumaczeń")
    st.caption("Zatwierdzone terminy mają pierwszeństwo. Podaj wariant regionalny, np. de-CH." if glossary else
               "Zatwierdzone wpisy są dostępne przy kolejnych plikach. Kontekst można pozostawić pusty dla terminu ogólnego.")
    entries = store.terms(kind)
    if note := st.session_state.pop("terms_note", None):
        st.success(note)
    needle = st.text_input("Szukaj w terminach", key=f"search-{kind}").casefold()
    filtered = [row for row in entries if any(needle in str(row[key]).casefold()
                for key in ("source", "language", "target", "context"))]
    page = st.number_input("Strona wpisów", 1, max(1, (len(filtered) + 99) // 100), key=f"terms-page-{kind}-{needle}")
    visible = filtered[(page - 1) * 100:page * 100]
    if visible:
        st.dataframe([{"Angielski": row["source"], "Język": row["language"], "Tłumaczenie": row["target"],
                       "Kontekst": row["context"], "Zatwierdzony": bool(row["approved"]), "Zmieniono (UTC)": row["updated"]}
                      for row in visible], hide_index=True)
    else:
        st.info("Brak wpisów pasujących do wyszukiwania.")
    by_id = {row["id"]: row for row in visible}
    choice = st.selectbox("Wpis do edycji", [None, *by_id],
                          format_func=lambda value: "Nowy wpis" if value is None else
                          f"{by_id[value]['source']} → {by_id[value]['language']} · #{value}", key=f"choose-{kind}")
    row = by_id.get(choice, {})
    with st.form(f"term-{kind}-{choice}-{row.get('updated')}"):
        c1, c2 = st.columns([3, 1])
        source = c1.text_area("Tekst angielski", value=row.get("source", ""))
        language = c2.text_input("Język docelowy", value=row.get("language", ""))
        target = st.text_area("Tłumaczenie", value=row.get("target", ""))
        context = st.text_input("Kontekst", value=row.get("context", ""))
        approved = st.checkbox("Zatwierdzony", value=bool(row.get("approved", True)))
        if st.form_submit_button("Zapisz wpis", type="primary"):
            try:
                store.save_term(kind, source, language, target, context, approved, choice)
                st.session_state["terms_note"] = "Zapisano wpis."
                st.rerun()
            except ValueError as error:
                st.error(str(error))
    if choice is not None and st.checkbox("Potwierdzam usunięcie tego wpisu", key=f"del-ok-{kind}-{choice}"):
        if st.button("Usuń wpis", key=f"del-{kind}-{choice}"):
            store.delete_term(kind, choice)
            st.session_state["terms_note"] = "Usunięto wpis."
            st.rerun()
    with st.expander("Import i eksport JSON"):
        file = st.file_uploader("Plik terminologii", type=["json"], key=f"import-{kind}")
        agree = st.checkbox("Aktualizuj wpisy o tym samym źródle, języku i kontekście", key=f"import-ok-{kind}")
        if st.button("Importuj wpisy", disabled=not file or not agree, key=f"import-btn-{kind}"):
            try:
                count = store.import_terms(kind, file.getvalue())
                st.success(f"Zaimportowano wpisy ({count}).")
            except ValueError as error:
                st.error(str(error))
        st.download_button("Eksportuj terminologię", lambda: store.export_terms(kind), f"{kind}.json",
                           "application/json", on_click="ignore", key=f"export-{kind}")


def workbook_upload():
    upload = st.file_uploader("Skoroszyt", type=["xlsx", "xlsm"], help="Limit przesyłania 75 MB.",
                              label_visibility="collapsed", key="workbook-upload")
    if st.button("Analizuj plik", disabled=not upload, type="primary"):
        try:
            book = Workbook(upload.getvalue(), upload.name)
            st.session_state["book"] = book
            for key in ("active_job", "plan", "exported", "entry_cache"):
                st.session_state.pop(key, None)
        except WorkbookError as error:
            st.error(str(error))
    book = st.session_state.get("book")
    if book:
        st.caption(f"Skoroszyt w sesji  ·  {book.filename}")
        for notice in book.notices:
            st.warning(notice)
    return book


def choose_mapping(book, sheet):
    prefix = f"{book.digest}-{sheet}"
    candidates = book.scan(sheet)
    default = candidates[0].row if len(candidates) == 1 else None
    with st.expander(sheet, expanded=True):
        top, detail = st.columns([1, 3])
        header_row = top.number_input("Wiersz nagłówków", 1, 1048575, value=default, key=f"header-{prefix}",
                                      placeholder="Podaj numer")
        if len(candidates) > 1:
            detail.warning("Wykryto kilka możliwych wierszy nagłówków. Wybierz właściwy: "
                           + ", ".join(str(item.row) for item in candidates))
        elif not candidates:
            detail.info("Wprowadź numer wiersza nagłówków. Skan obejmuje pierwszych 60 wierszy.")
        else:
            detail.caption(f"Wykryty wiersz nagłówków  {default}")
        if not header_row:
            return None
        prefix += f"-{header_row}"
        header = book.headers(sheet, header_row)
        extras = st.text_input("Dodaj kolumny bez nagłówka (np. D, F)", key=f"extras-{prefix}")
        columns = dict(header.columns)
        if extras.strip():
            try:
                for label in extras.replace(";", ",").split(","):
                    col = column_index_from_string(label.strip().upper())
                    if col > 16384:
                        raise ValueError
                    columns.setdefault(col, "")
            except ValueError:
                st.error("Podaj litery kolumn Excela od A do XFD, oddzielone przecinkiem.")
                return None
        columns = dict(sorted(columns.items()))

        def display_col(col):
            return "Wybierz kolumnę" if col is None else f"{get_column_letter(col)} · {columns.get(col) or 'bez nagłówka'}"

        if header.uncertain:
            st.caption("Nagłówki wymagające ręcznej interpretacji  ·  " +
                       ", ".join(display_col(col) for col in header.uncertain))
        left, right = st.columns(2)
        default_source = next(iter(header.sources)) if len(header.sources) == 1 else None
        source = left.selectbox("Kolumna źródłowa", [None, *columns], index=[None, *columns].index(default_source),
                                format_func=display_col, key=f"source-{prefix}")
        from_label = header.sources.get(source) or "en"
        source_locale = left.text_input("Wariant języka angielskiego", value=from_label, key=f"source-code-{prefix}-{source}")
        target_options = [col for col in columns if col != source]
        targets = right.multiselect("Kolumny docelowe", target_options,
                                    default=[col for col in header.targets if col != source],
                                    format_func=display_col, key=f"targets-{prefix}-{source}")
        possible_context = [col for col in columns if col != source and col not in targets]
        context = right.multiselect("Opcjonalny kontekst dla modelu", possible_context, max_selections=8,
                                    format_func=display_col, key=f"context-{prefix}-{source}",
                                    help="Do 360 znaków z wybranej komórki, bez nazw kolumn. Zaznacz tylko potrzebne pola.")
        target_map = {}
        target_fields = st.columns(min(4, len(targets))) if targets else []
        for index, col in enumerate(targets):
            default_code = header.targets.get(col, manual_locale(columns[col]) or "")
            field = target_fields[index % len(target_fields)]
            tag = field.text_input(f"{display_col(col)} · język", value=default_code, key=f"code-{prefix}-{col}")
            code = manual_locale(tag)
            if code and not english(code):
                target_map[col] = code
                field.caption(display_locale(code))
            else:
                field.error("Wpisz język inny niż angielski (np. de-CH).")
        preview = book.preview(sheet, header_row)
        if preview:
            st.dataframe(preview, hide_index=True)
        source_code = manual_locale(source_locale)
        if not english(source_code):
            st.error("Źródło wymaga kodu języka angielskiego.")
        if source and targets and len(target_map) == len(targets) and english(source_code):
            return Mapping(sheet, header_row, source, source_code, target_map, tuple(context))
        return None


def mapping_dict(mapping):
    value = asdict(mapping)
    value["targets"] = {str(col): code for col, code in mapping.targets.items()}
    return value


def restore_mappings(config):
    return [Mapping(value["sheet"], value["header"], value["source"], value["source_language"],
                    {int(col): code for col, code in value["targets"].items()}, tuple(value["context"]))
            for value in config["mappings"]]


def open_job(store, job, book):
    if not book or job["digest"] != book.digest:
        return None
    cached = st.session_state.get("entry_cache")
    if cached and cached[0] == job["id"]:
        return cached[1]
    entries, _ = book.entries(restore_mappings(job["config"]))
    st.session_state["entry_cache"] = (job["id"], entries)
    return entries


def active_job(store):
    job = store.job(st.session_state.get("active_job")) if st.session_state.get("active_job") else None
    return job, st.session_state.get("book")


def run_job(store, job, entries, path, settings):
    bar = st.progress(0., "Uruchamianie lokalnego modelu…")
    provider = LocalProvider(path, settings["threads"], settings["device"])
    started = time.monotonic()

    def update(done, total):
        elapsed = time.monotonic() - started
        minutes = round(elapsed * (total - done) / max(done, 1) / 60)
        eta = f" · ok. {minutes} min do końca" if done < total and minutes >= 1 else ""
        engine = getattr(provider, "device_label", "Model lokalny")
        bar.progress(done / total, f"{engine} · Zapisane pozycje  {done} / {total}{eta}")

    process_job(store, job, entries, provider, update, batch_size=settings["batch_size"])
    st.session_state["last_execution"] = (job["id"], getattr(provider, "device_label", "Model lokalny"))


def new_job(store, book):
    st.subheader("Struktura pliku")
    default_sheets = st.session_state.get(f"defaults-{book.digest}")
    if default_sheets is None:
        default_sheets = [name for name, sheet in book.sheets.items()
                          if sheet.sheet_state == "visible" and book.scan(name)]
        if not default_sheets and len(book.sheets) == 1:
            default_sheets = list(book.sheets)
        st.session_state[f"defaults-{book.digest}"] = default_sheets
    selected = st.multiselect("Arkusze do przetworzenia", list(book.sheets), default=default_sheets,
                              format_func=lambda name: name if book.sheets[name].sheet_state == "visible" else f"{name} · ukryty",
                              key=f"sheet-{book.digest}")
    mappings = [choose_mapping(book, sheet) for sheet in selected]
    if not selected:
        st.info("Wybierz co najmniej jeden arkusz.")
        return
    st.subheader("Tryb pracy")
    mode = st.selectbox("Operacja", list(MODES), format_func=MODES.get, key="mode")
    notes = {
        "missing": "Uzupełnia puste komórki w wybranych językach.",
        "all": "Tworzy ponownie tłumaczenia, korzystając z zatwierdzonego glosariusza.",
        "review": "Ocenia istniejące tłumaczenia i przedstawia propozycje, także dla pustych komórek.",
        "smart": "Uzupełnia puste komórki. Sugeruje poprawki w istniejących tłumaczeniach do zatwierdzenia.",
    }
    st.caption(notes[mode])
    mapping_signature = hashlib.sha256(json_text([
        mapping_dict(mapping) if mapping else None for mapping in mappings
    ]).encode()).hexdigest()
    confirmed = st.checkbox("Sprawdziłem arkusze, nagłówki i przypisania języków",
                            key=f"map-checked-{book.digest}-{mapping_signature}")
    overwrite = mode != "all" or st.checkbox("Zgadzam się na zastąpienie istniejących tłumaczeń",
                                              key=f"replace-{book.digest}")
    if not all(mappings):
        st.info("Dokończ przypisanie źródła i języków docelowych w każdym wybranym arkuszu.")
        return
    settings = store.settings()
    path = model_file(settings)
    config = {"mappings": [mapping_dict(mapping) for mapping in mappings], "settings": settings}
    identity = model_identity(path) if path else None
    signature = hashlib.sha256(json_text([book.digest, mode, config, identity]).encode()).hexdigest()
    if st.button("Przygotuj plan", disabled=not confirmed or not overwrite, type="primary"):
        with st.spinner("Porównywanie komórek z glosariuszem i pamięcią tłumaczeń…"):
            entries, skipped = book.entries(mappings)
            tasks = prepare(entries, mode, Terminology(store))
            reuse_cache(store, tasks, entries, identity, mode)
            st.session_state["plan"] = (signature, uuid.uuid4().hex, entries, skipped, tasks)
    planned = st.session_state.get("plan")
    if not planned or planned[0] != signature or not confirmed or not overwrite:
        return
    _, plan_id, entries, skipped, tasks = planned
    st.subheader("Plan tłumaczenia")
    st.caption(f"Komórki tłumaczeń  {len(entries):,}  ·  Unikalne pozycje w planie  {len(tasks):,}")
    if skipped:
        st.info("Pominięte komórki  ·  " + " · ".join(f"{name} ({count})" for name, count in skipped.items()))
    if not entries:
        st.warning("W wybranym zakresie nie znaleziono edytowalnych komórek z angielskim źródłem.")
        return
    work = list(batches(((i, task.request) for i, task in enumerate(tasks)), settings["batch_size"]))
    show_performance(work, settings)
    show_payloads(work, plan_id)
    if work and not path:
        st.info("Wskaż plik GGUF w Ustawieniach lub rozpakuj folder models z pakietu.")
    if st.button("Rozpocznij tłumaczenie", disabled=bool(work and not path), type="primary"):
        config.update({"groups": [task.indices for task in tasks], "skipped": dict(skipped)})
        job_id = store.create_job(book, mode, config, tasks)
        st.session_state["active_job"] = job_id
        st.session_state["entry_cache"] = (job_id, entries)
        st.session_state.pop("plan", None)
        if work:
            run_job(store, store.job(job_id), entries, path, settings)
        st.rerun()


def report(store, job, book, entries):
    st.subheader("Wynik i raport jakości")
    groups = job["config"]["groups"]
    records = store.tasks(job["id"])
    changes = output_changes(entries, groups, records)
    completed, issues, counts = local_quality(entries, changes, groups, records, Terminology(store))
    needs_review = sum(not row["decision"] and ((row["result"] or {}).get("state") in {"proposal", "manual"})
                       for row in records)
    focus = st.columns(4)
    focus[0].metric("Z tekstem docelowym", f"{completed:,} / {len(entries):,}".replace(",", " "))
    focus[1].metric("Puste komórki", len(entries) - completed)
    focus[2].metric("Komórki z uwagami", len(issues))
    focus[3].metric("Pozycje do decyzji", needs_review)
    distinct = len({entry.language for entry in entries})
    strings = len({(entry.source, entry.context) for entry in entries})
    st.caption(f"Języki docelowe  {distinct}  ·  Unikalne teksty z kontekstem  {strings}  ·  Zmiany w kopii  {len(changes)}")
    if job["config"]["skipped"]:
        st.caption("Pominięte komórki  ·  " + " · ".join(f"{name} ({count})"
                   for name, count in job["config"]["skipped"].items()))

    if counts:
        with st.expander("Szczegóły raportu jakości"):
            st.dataframe([{"Uwaga": label, "Liczba komórek": count} for label, count in counts.most_common()],
                         hide_index=True)

            def report_json():
                return json.dumps([{"arkusz": entries[i].sheet, "komórka": entries[i].cell,
                                    "język": entries[i].language, "uwagi": sorted(labels)}
                                   for i, labels in sorted(issues.items())], indent=2, ensure_ascii=False).encode("utf-8")

            st.download_button("Pobierz raport jakości", report_json, "raport-jakosci.json",
                               "application/json", on_click="ignore")
    if needs_review and st.button("Przejdź do weryfikacji"):
        go("Weryfikacja")

    with st.expander("Podgląd wyników", expanded=bool(changes)):
        scope = st.radio("Pokaż", ("Zmienione", "Z uwagami", "Wszystkie"), horizontal=True,
                         index=0 if changes else 1, key=f"scope-{job['id']}")
        indices = sorted(changes if scope == "Zmienione" else issues if scope == "Z uwagami" else range(len(entries)))
        if indices:
            page = st.number_input("Strona wyników", 1, (len(indices) + 99) // 100, key=f"results-{job['id']}-{scope}")
            st.dataframe([{"Arkusz": entries[i].sheet, "Komórka": entries[i].cell, "Język": entries[i].language,
                           "Angielski": entries[i].source, "Przed": entries[i].target,
                           "Po": changes.get(i, entries[i].target), "Uwagi": " · ".join(sorted(issues.get(i, ())))}
                          for i in indices[(page - 1) * 100:page * 100]], hide_index=True)
        else:
            st.caption("Brak wyników w tym widoku.")
    if needs_review or job["state"] != "complete":
        st.info("W kopii znajdą się dotychczasowe zmiany. Pozycje oczekujące na decyzję zachowają obecną treść.")
    signature = hashlib.sha256(json_text(changes).encode()).hexdigest()
    if st.button("Przygotuj kopię Excel", type="primary"):
        try:
            with st.spinner("Zapisywanie kopii skoroszytu…"):
                bytes_out = book.export((entries[i], value) for i, value in changes.items())
            st.session_state["exported"] = (job["id"], signature, bytes_out)
        except WorkbookError as error:
            st.error(str(error))
    saved = st.session_state.get("exported")
    if saved and saved[:2] == (job["id"], signature):
        source = Path(book.filename)
        mime = ("application/vnd.ms-excel.sheet.macroEnabled.12" if source.suffix.lower() == ".xlsm"
                else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        st.download_button("Pobierz kopię Excel", saved[2], f"{source.stem}_tłumaczenie{source.suffix}", mime,
                           on_click="ignore")


def workbook_page(store):
    st.header("Skoroszyt")
    book = workbook_upload()
    if not book:
        st.caption("Wczytaj plik .xlsx lub .xlsm, aby odczytać arkusze i kolumny językowe.")
        return
    job, _ = active_job(store)
    if not job or job["digest"] != book.digest:
        new_job(store, book)
        return
    if st.button("Nowe zadanie dla tego pliku"):
        for key in ("active_job", "plan", "exported", "entry_cache"):
            st.session_state.pop(key, None)
        st.rerun()
    entries = open_job(store, job, book)
    st.caption(f"{MODES[job['mode']]}  ·  {STATES.get(job['state'], job['state'])}")
    execution = st.session_state.get("last_execution")
    if execution and execution[0] == job["id"]:
        st.caption(f"Ostatnie uruchomienie  ·  {execution[1]}")
    if job["message"]:
        st.warning(job["message"])
    if job["expires"] > time.time():
        st.info("Zadanie jest przetwarzane w innej sesji.")
        if st.button("Odśwież stan zadania"):
            st.rerun()
        return
    pending = store.tasks(job["id"], pending_only=True)
    if pending:
        settings = store.settings()
        work = list(batches(((row["id"], row["request"]) for row in pending), settings["batch_size"]))
        st.subheader("Wznów zapisane zadanie")
        show_performance(work, settings)
        show_payloads(work, job["id"])
        path = model_file(settings)
        if not path:
            st.info("Wskaż lokalny plik GGUF w Ustawieniach.")
        if st.button("Wznów tłumaczenie", disabled=not path, type="primary"):
            run_job(store, job, entries, path, settings)
            st.rerun()
    report(store, job, book, entries)


def review_page(store):
    st.header("Weryfikacja tłumaczeń")
    job, book = active_job(store)
    entries = open_job(store, job, book) if job else None
    if entries is None:
        st.info("Otwórz zadanie z aktywnego skoroszytu lub z Historii.")
        return
    if job["expires"] > time.time():
        st.info("Zadanie wciąż przetwarza partie. Odśwież widok po zakończeniu bieżącego uruchomienia.")
        st.button("Odśwież")
        return
    groups = job["config"]["groups"]
    records = store.tasks(job["id"])
    filters = ("Do decyzji", "Zatwierdzone", "Odrzucone", "Wszystkie pozycje")
    scope = st.radio("Stan pozycji", filters, horizontal=True)
    needle = st.text_input("Szukaj tekstu, języka lub adresu komórki").casefold()
    visible = {}
    for row in records:
        data = row["result"] or {}
        decision = row["decision"]
        if scope == filters[0] and (decision or data.get("state") not in {"proposal", "manual"}):
            continue
        if (scope == filters[1] and decision != "accept") or (scope == filters[2] and decision != "reject"):
            continue
        group = groups[row["id"]]
        entry = entries[group[0]]
        if any(needle in value.casefold() for value in (entry.source, entry.language, data.get("value", ""),
                                                        entry.sheet, entry.cell)):
            visible[row["id"]] = (row, entry, group)
    if note := st.session_state.pop("review_note", None):
        st.success(note)
    if not visible:
        st.info("Brak pozycji w tym widoku.")
        return
    page = st.number_input("Strona weryfikacji", 1, (len(visible) + 49) // 50, key=f"review-page-{scope}-{needle}")
    choices = list(visible)[(page - 1) * 50:page * 50]
    choice = st.selectbox("Pozycja", choices, format_func=lambda item:
                          f"{visible[item][1].sheet}!{visible[item][1].cell} · {visible[item][1].language} · "
                          f"{visible[item][1].source[:100]}", key=f"review-choice-{job['id']}")
    row, entry, group = visible[choice]
    data = row["result"] or {}
    st.caption(f"{display_locale(entry.language)}  ·  Powiązane komórki  {len(group)}" +
               (f"  ·  {data['origin']}" if data.get("origin") else ""))
    if len(group) > 1:
        with st.expander("Komórki objęte decyzją"):
            st.dataframe([{"Arkusz": entries[i].sheet, "Komórka": entries[i].cell, "Obecna treść": entries[i].target}
                          for i in group[:200]], hide_index=True)
            if len(group) > 200:
                st.caption("Lista pokazuje pierwszych 200 adresów.")
    if data.get("issues"):
        st.warning(" · ".join(data["issues"]))
    old, source = st.columns(2)
    source.text("Tekst źródłowy")
    source.code(entry.source, language=None, wrap_lines=True)
    old.text("Obecne tłumaczenie")
    old.code(entry.target if entry.target.strip() else "Pusta komórka", language=None, wrap_lines=True)
    if entry.context:
        st.caption("Kontekst")
        st.text(context_text(entry))
    proposed = row["replacement"] if row["decision"] == "accept" else data.get("value") or entry.target
    with st.form(f"decision-{job['id']}-{choice}-{row['decision']}"):
        value = st.text_area("Tekst do zapisania", value=proposed, height=100)
        remember = st.checkbox("Zapisz zatwierdzone tłumaczenie w pamięci")
        buttons = st.columns([1, 1, 3])
        accept = buttons[0].form_submit_button("Zatwierdź", type="primary")
        reject = buttons[1].form_submit_button("Odrzuć")
        if accept or reject:
            if accept and not valid_target(entry.source, value):
                st.error("Tekst musi zawierać te same znaczniki techniczne co źródło i mieścić się w limicie Excela.")
            else:
                term = (entry.source, entry.language, value, context_text(entry)) if remember and accept else None
                try:
                    store.decide(job["id"], choice, "accept" if accept else "reject", value if accept else None, term)
                    st.session_state["review_note"] = "Zapisano decyzję."
                    st.rerun()
                except ValueError as error:
                    st.error(str(error))


def history_page(store):
    st.header("Historia tłumaczeń")
    records = store.jobs()
    if not records:
        st.info("Historia pojawi się po uruchomieniu pierwszego zadania.")
        return
    if note := st.session_state.pop("history_note", None):
        st.success(note)
    page = st.number_input("Strona historii", 1, (len(records) + 49) // 50)
    records = records[(page - 1) * 50:page * 50]
    st.dataframe([{"Plik": row["filename"], "Tryb": MODES[row["mode"]], "Utworzono (UTC)": row["created"],
                   "Stan": "Do wznowienia" if row["state"] == "running" and row["expires"] < time.time()
                   else STATES.get(row["state"], row["state"]), "Tokeny wej.": row["input_tokens"],
                   "Tokeny wyj.": row["output_tokens"]} for row in records], hide_index=True)
    by_id = {row["id"]: row for row in records}
    choice = st.selectbox("Zadanie", list(by_id), format_func=lambda item:
                         f"{by_id[item]['filename']} · {by_id[item]['created']} · {item[:8]}")
    book = st.session_state.get("book")
    same = book and book.digest == by_id[choice]["digest"]
    if not same:
        st.info("Aby otworzyć zadanie, wczytaj i przeanalizuj dokładnie ten sam plik źródłowy w zakładce Skoroszyt.")
    if st.button("Otwórz zadanie", type="primary", disabled=not same):
        st.session_state["active_job"] = choice
        go("Skoroszyt")
    if st.checkbox("Potwierdzam usunięcie zadania i zapisanych wyników", key=f"delete-job-ok-{choice}"):
        if st.button("Usuń z historii", key=f"delete-job-{choice}"):
            if store.delete_job(choice):
                st.session_state["history_note"] = "Usunięto zadanie."
                st.rerun()
            else:
                st.error("Poczekaj na zakończenie przetwarzania zadania.")


store = store_instance()
if config_error := store.config_error:
    st.warning(config_error)
if next_page := st.session_state.pop("_next_page", None):
    st.session_state["navigation"] = next_page
page = st.radio("Nawigacja", PAGES, horizontal=True, key="navigation", label_visibility="collapsed")
st.divider()
if page == "Skoroszyt":
    workbook_page(store)
elif page == "Weryfikacja":
    review_page(store)
elif page == "Pamięć tłumaczeń":
    terms_page(store, "memory")
elif page == "Glosariusz":
    terms_page(store, "glossary")
elif page == "Historia":
    history_page(store)
else:
    settings_page(store)
