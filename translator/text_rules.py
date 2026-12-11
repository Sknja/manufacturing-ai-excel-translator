import re
from collections import Counter


HTML = r'<(?:!--[\s\S]*?--|!\[CDATA\[[\s\S]*?\]\]|/?[A-Za-z_][\w:.-]*(?:"[^"]*"|\x27[^\x27]*\x27|[^\x27">])*?)>'
PRINTF = r'%(?:\([\w.]+\)|\d+\$)?[-+#0\x27 ]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlLzjt]*[diuoxXfFeEgGaAcspn%](?![A-Za-z])'
URL = r'(?:https?://|mailto:|www\.)[^\s<>(){}"\x27]+?(?=[.,;:!?]*(?:\s|$|[<>(){}"\x27]))'
EMBEDDED_ID = (
    r'[A-Za-z\d]+(?:_[A-Za-z\d]+)+|[A-Za-z]+[-_]\d+[\w-]*|[A-Z\d]+(?:-[A-Z\d]+)+|'
    r'[a-z][a-z\d]*(?:[A-Z][a-z\d]+)+|[A-Z][a-z\d]+(?:[A-Z][a-z\d]+)+|'
    r'[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*){2,}|(?:[A-Z]+\d+)+'
)
TOKEN = re.compile(
    rf'{HTML}|{URL}|&(?:\w+|#\d+|#x[0-9a-fA-F]+);|'
    rf'\$?\{{\{{[^{{}}\r\n]+\}}\}}|\$?\{{(?:[\w.\[\]-]+)(?:[,!:][^{{}}\r\n]*)?\}}|'
    rf'{PRINTF}|%\d+(?!\w)|\\(?:[nrt]|\\)|\r\n|[\r\n\t]|(?<!\w)(?:{EMBEDDED_ID})(?!\w)'
)
IDENTIFIER = re.compile(
    r'[A-Za-z_][\w-]*(?:[./:\\][\w.-]+)+|'
    r'[A-Za-z\d]+(?:_[A-Za-z\d]+)+|[A-Za-z]+[-_]\d+[\w-]*|'
    r'[A-Z0-9]+(?:-[A-Z0-9]+)+|[a-z][a-z\d]*(?:[A-Z][a-z\d]+)+|'
    r'[A-Z][a-z\d]+(?:[A-Z][a-z\d]+)+|(?:[A-Z]+\d+)+'
)
ILLEGAL_XML = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\uD800-\uDFFF\uFFFE\uFFFF]")
MARKER = re.compile(r"⟦P\d+⟧")


def technical_identifier(value):
    return bool(IDENTIFIER.fullmatch(value.strip()))


def translatable(value):
    if not isinstance(value, str) or technical_identifier(value):
        return False
    return any(char.isalpha() for char in TOKEN.sub("", value))


def protect(value):
    markers = {}

    def replace(match):
        marker = f"⟦P{len(markers) + 1}⟧"
        markers[marker] = match[0]
        return marker

    return TOKEN.sub(replace, value), markers


def restore(value, markers):
    if Counter(MARKER.findall(value)) != Counter(markers.keys()):
        raise ValueError("Znaczniki zostały zmienione, usunięte lub powielone.")
    return MARKER.sub(lambda match: markers[match[0]], value)


def placeholders(value):
    return TOKEN.findall(value)


def ordered_tokens(tokens):
    return [token for token in tokens if token.startswith("<") or token in {"\n", "\r", "\t", "\r\n",
            r"\n", r"\r", r"\t"} or (token.startswith("%") and not re.match(r"%(?:\d+\$|\()", token))]


def valid_target(source, target):
    if not isinstance(target, str) or not target.strip() or ILLEGAL_XML.search(target):
        return False
    if len(target.encode("utf-16-le")) // 2 > 32767 or MARKER.search(target):
        return False
    for trim in (str.lstrip, str.rstrip):
        source_trimmed, target_trimmed = trim(source, " "), trim(target, " ")
        if len(source) - len(source_trimmed) != len(target) - len(target_trimmed):
            return False
    expected, actual = placeholders(source), placeholders(target)
    return Counter(expected) == Counter(actual) and ordered_tokens(expected) == ordered_tokens(actual)
