import hashlib
import posixpath
import warnings
from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from lxml import etree
from openpyxl import load_workbook
from openpyxl.cell.rich_text import CellRichText
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter, range_boundaries
from openpyxl.utils.exceptions import InvalidFileException

from .locales import detect_label, english, language_code
from .text_rules import translatable, valid_target


MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
MAX_XML = 160 * 1024**2
MAX_ARCHIVE = 450 * 1024**2


class WorkbookError(ValueError):
    pass


def tag(name):
    return f"{{{MAIN}}}{name}"


def xml(data):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.parse(BytesIO(data), parser)
    if root.docinfo.doctype:
        raise WorkbookError("Deklaracje DTD w pliku Excel nie są obsługiwane.")
    return root


def relationships(archive, part=""):
    directories, base = posixpath.split(part)
    filename = posixpath.join(directories, "_rels", f"{base}.rels")
    if filename not in archive.namelist():
        return []
    return list(xml(archive.read(filename)).getroot())


def resolve_part(part, relative):
    if relative.startswith("/"):
        return relative.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(part), relative))


def as_text(value):
    if isinstance(value, CellRichText):
        return str(value)
    return "" if value is None else str(value)


@dataclass(frozen=True)
class Header:
    row: int
    columns: dict
    sources: dict
    targets: dict
    uncertain: tuple


@dataclass(frozen=True)
class Mapping:
    sheet: str
    header: int
    source: int
    source_language: str
    targets: dict
    context: tuple = ()


@dataclass(frozen=True)
class Entry:
    sheet: str
    cell: str
    source: str
    target: str
    language: str
    context: tuple
    source_language: str


class Workbook:
    def __init__(self, data, filename):
        if len(data) > 75 * 1024**2:
            raise WorkbookError("Plik przekracza limit przesyłania 75 MB.")
        self.data = bytes(data)
        self.digest = hashlib.sha256(data).hexdigest()
        self.filename = filename
        self.notices = []
        self.sheet_parts = {}
        self.special = {}
        self.ranges = {}
        try:
            with ZipFile(BytesIO(data)) as archive:
                self._inspect(archive)
            with warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter("always")
                self.book = load_workbook(BytesIO(data), data_only=False, rich_text=True, keep_links=False)
            if captured:
                self.notices.append("Odczyt wykrył dodatkowe elementy Excela. Eksport zachowa oryginalne części pakietu.")
        except WorkbookError:
            raise
        except (BadZipFile, InvalidFileException, KeyError, IndexError, AttributeError, ValueError,
                TypeError, OSError, RuntimeError, etree.XMLSyntaxError) as error:
            raise WorkbookError("Nie można odczytać tego pliku. Zapisz go w Excelu jako zwykły .xlsx lub .xlsm bez szyfrowania.") from error
        self.sheets = {sheet.title: sheet for sheet in self.book.worksheets if sheet.title in self.sheet_parts}
        if not self.sheets:
            raise WorkbookError("Nie znaleziono edytowalnych arkuszy w obsługiwanym formacie OOXML.")

    def _inspect(self, archive):
        members = archive.infolist()
        if len(members) > 20000 or sum(item.file_size for item in members) > MAX_ARCHIVE:
            raise WorkbookError("Rozpakowany skoroszyt przekracza limit rozmiaru aplikacji.")
        if any(item.flag_bits & 1 or item.file_size > MAX_XML for item in members):
            raise WorkbookError("Skoroszyt jest zaszyfrowany lub zawiera część większą niż 160 MB.")
        names = archive.namelist()
        if len(set(names)) != len(names):
            raise WorkbookError("Pakiet zawiera zduplikowane części.")
        lowered = [name.lower() for name in names]
        if any(name.startswith("_xmlsignatures/") for name in lowered):
            raise WorkbookError("Skoroszyt ma podpis cyfrowy. Zmiana treści unieważniłaby podpis.")
        if any("vbaproject" in name for name in lowered):
            self.notices.append("Plik zawiera makra VBA. Ich zawartość zostanie zachowana.")
        if any(name.startswith(("xl/pivot", "xl/externallinks", "xl/querytables", "xl/drawings")) for name in lowered):
            self.notices.append("Plik zawiera elementy dodatkowe, np. tabele przestawne, połączenia lub rysunki. "
                                "Raport i podgląd obejmują komórki arkuszy.")
        if any(name.endswith("/calcchain.xml") for name in lowered):
            self.notices.append("Wartości formuł zapisane w pamięci podręcznej przeliczą się zgodnie z ustawieniami Excela.")
        office = next((rel for rel in relationships(archive) if rel.get("Type", "").endswith("/officeDocument")), None)
        if office is None:
            raise WorkbookError("Pakiet nie zawiera skoroszytu Excel.")
        book_part = resolve_part("", office.get("Target"))
        book = xml(archive.read(book_part)).getroot()
        if book.tag != tag("workbook"):
            raise WorkbookError("Format Strict OOXML nie jest obsługiwany. Zapisz plik jako zwykły skoroszyt Excel.")
        rels = {rel.get("Id"): rel for rel in relationships(archive, book_part)}
        sheets = book.find(tag("sheets"))
        if sheets is None:
            return
        for sheet in sheets.findall(tag("sheet")):
            name = sheet.get("name")
            rel = rels[sheet.get(f"{{{OFFICE_REL}}}id")]
            if not rel.get("Type", "").endswith("/worksheet"):
                continue
            part = resolve_part(book_part, rel.get("Target"))
            root = xml(archive.read(part)).getroot()
            if root.tag != tag("worksheet") or root.find(tag("sheetProtection")) is not None:
                self.notices.append(f"Arkusz „{name}” jest chroniony lub ma nieobsługiwany typ i został wyłączony.")
                continue
            self.sheet_parts[name] = part
            self.special[name] = {
                cell.get("r") for cell in root.iter(tag("c"))
                if {"cm", "vm", "ph"} & set(cell.attrib) or cell.find(tag("extLst")) is not None
            }
            refs = [(child.get("ref"), "scalenie") for child in root.iter(tag("mergeCell"))]
            refs += [(child.get("ref"), "hiperłącze") for child in root.iter(tag("hyperlink"))]
            refs += [(child.get("ref"), "zakres formuły") for child in root.iter(tag("f"))]
            for sheet_rel in relationships(archive, part):
                kind = sheet_rel.get("Type", "").rsplit("/", 1)[-1]
                if kind in {"table", "pivotTable"} and sheet_rel.get("TargetMode") != "External":
                    extra_part = resolve_part(part, sheet_rel.get("Target"))
                    extra_root = xml(archive.read(extra_part)).getroot()
                    if kind == "pivotTable":
                        location = extra_root.find(tag("location"))
                        if location is not None:
                            refs.append((location.get("ref"), "tabela przestawna"))
                    elif extra_root.get("tableType") in {"xml", "queryTable"} or extra_root.get("connectionId"):
                        refs.append((extra_root.get("ref"), "dane ze źródła zewnętrznego"))
            self.ranges[name] = [(range_boundaries(ref), reason) for ref, reason in refs if ref]

    def headers(self, sheet, row):
        columns = {}
        for (index, col), cell in self.sheets[sheet]._cells.items():
            if index == row and cell.value is not None:
                columns[col] = as_text(cell.value)
        return self._header(row, columns)

    @staticmethod
    def _header(row, columns):
        sources, targets, uncertain = {}, {}, []
        for col, value in columns.items():
            code, ambiguous = detect_label(value)
            if ambiguous:
                uncertain.append(col)
            if english(code):
                sources[col] = code
            elif code and not ambiguous:
                targets[col] = code
        return Header(row, dict(sorted(columns.items())), sources, targets, tuple(sorted(uncertain)))

    def scan(self, sheet, maximum=60):
        rows = defaultdict(dict)
        for (row, col), cell in self.sheets[sheet]._cells.items():
            if row <= maximum and isinstance(cell.value, (str, CellRichText)):
                rows[row][col] = as_text(cell.value)
        candidates = [self._header(row, columns) for row, columns in sorted(rows.items())]
        return [header for header in candidates if header.sources and header.targets]

    def preview(self, sheet, header, limit=4):
        result = defaultdict(dict)
        ws = self.sheets[sheet]
        columns = self.headers(sheet, header).columns
        for (row, col), cell in ws._cells.items():
            if header < row <= header + limit and col in columns:
                result[row][f"{get_column_letter(col)} · {columns[col]}"] = as_text(cell.value)
        return [dict(Wiersz=row, **values) for row, values in sorted(result.items())]

    def _unsafe(self, sheet, row, col, cell):
        coord = f"{get_column_letter(col)}{row}"
        if coord in self.special[sheet]:
            return "metadane komórki"
        for (left, top, right, bottom), reason in self.ranges[sheet]:
            if left <= col <= right and top <= row <= bottom:
                return reason
        if cell is not None and cell.value is not None:
            if cell.data_type in {"f", "e"}:
                return "formuła lub błąd Excela"
            if not isinstance(cell.value, str):
                return "dane nietekstowe lub tekst formatowany"
        return None

    def entries(self, mappings):
        result, skipped = [], Counter()
        seen_sheets = set()
        for mapping in mappings:
            sheet = self.sheets[mapping.sheet]
            if mapping.sheet in seen_sheets or not english(language_code(mapping.source_language)):
                raise WorkbookError("Każdy arkusz wymaga jednej konfiguracji z angielską kolumną źródłową.")
            if mapping.source in mapping.targets or (set(mapping.context) & ({mapping.source} | mapping.targets.keys())):
                raise WorkbookError("Kolumny źródłowe, docelowe i kontekstowe muszą być rozłączne.")
            if not mapping.targets or any(not language_code(code) or english(code) for code in mapping.targets.values()):
                raise WorkbookError("Przypisz języki BCP 47 do kolumn docelowych.")
            seen_sheets.add(mapping.sheet)
            for (row, col), cell in sheet._cells.items():
                if row <= mapping.header or col != mapping.source or cell.value is None:
                    continue
                source = as_text(cell.value)
                if cell.data_type in {"f", "e"} or not isinstance(cell.value, (str, CellRichText)) or not translatable(source):
                    skipped["źródło nietłumaczalne"] += len(mapping.targets)
                    continue
                raw_context = [sheet._cells.get((row, index)) for index in mapping.context]
                context = tuple(value for item in raw_context if item and item.data_type not in {"f", "e"}
                                and (value := as_text(item.value).strip()[:360]))
                for target_col, language in sorted(mapping.targets.items()):
                    target = sheet._cells.get((row, target_col))
                    reason = self._unsafe(mapping.sheet, row, target_col, target)
                    if reason:
                        skipped[reason] += 1
                        continue
                    result.append(Entry(mapping.sheet, f"{get_column_letter(target_col)}{row}", source,
                                        as_text(target.value) if target else "", language, context, mapping.source_language))
        return result, skipped

    def export(self, changes):
        """Copy the archive, editing only worksheet parts containing approved text changes."""
        grouped = defaultdict(dict)
        for entry, value in changes:
            row, col = coordinate_to_tuple(entry.cell)
            cell = self.sheets[entry.sheet]._cells.get((row, col))
            if self._unsafe(entry.sheet, row, col, cell) or not valid_target(entry.source, value):
                raise WorkbookError(f"Zapis komórki {entry.sheet}!{entry.cell} został zablokowany.")
            if value != entry.target:
                grouped[self.sheet_parts[entry.sheet]][(row, col)] = value
        if not grouped:
            return self.data
        output = BytesIO()
        with ZipFile(BytesIO(self.data)) as original, ZipFile(output, "w") as translated:
            translated.comment = original.comment
            for part in original.infolist():
                content = original.read(part)
                if part.filename in grouped:
                    content = self._patch_sheet(content, grouped[part.filename])
                translated.writestr(copy(part), content)
        return output.getvalue()

    @staticmethod
    def _patch_sheet(content, changes):
        tree = xml(content)
        changes_by_row = defaultdict(dict)
        for (row, col), value in changes.items():
            changes_by_row[row][col] = value
        sheet_data = tree.getroot().find(tag("sheetData"))
        if sheet_data is None:
            raise WorkbookError("Arkusz nie zawiera standardowego obszaru danych.")
        for row in sheet_data.findall(tag("row")):
            targets = changes_by_row.pop(int(row.get("r", "0")), None)
            if not targets:
                continue
            originals = {coordinate_to_tuple(cell.get("r"))[1]: cell for cell in row.findall(tag("c"))}
            ordered = iter(sorted(originals.items()))
            next_col, next_cell = next(ordered, (None, None))
            for col, value in sorted(targets.items()):
                while next_col is not None and next_col < col:
                    next_col, next_cell = next(ordered, (None, None))
                cell = originals.get(col)
                if cell is None:
                    cell = etree.Element(tag("c"), r=f"{get_column_letter(col)}{row.get('r')}")
                    if next_cell is not None:
                        next_cell.addprevious(cell)
                    else:
                        extension = row.find(tag("extLst"))
                        row.insert(row.index(extension) if extension is not None else len(row), cell)
                for child in list(cell):
                    if child.tag in {tag("v"), tag("is")}:
                        cell.remove(child)
                cell.set("t", "inlineStr")
                text = etree.SubElement(etree.SubElement(cell, tag("is")), tag("t"))
                text.set(XML_SPACE, "preserve")
                text.text = value
        if changes_by_row:
            raise WorkbookError("Brakuje numerów wierszy w pliku źródłowym.")
        dimension = tree.getroot().find(tag("dimension"))
        if dimension is not None and dimension.get("ref"):
            left, top, right, bottom = range_boundaries(dimension.get("ref"))
            min_left, min_top, max_right, max_bottom = left, top, right, bottom
            for row, col in changes:
                min_left, min_top = min(min_left, col), min(min_top, row)
                max_right, max_bottom = max(max_right, col), max(max_bottom, row)
            if (left, top, right, bottom) != (min_left, min_top, max_right, max_bottom):
                dimension.set("ref", f"{get_column_letter(min_left)}{min_top}:{get_column_letter(max_right)}{max_bottom}")
        return etree.tostring(tree, encoding="UTF-8", xml_declaration=True)
