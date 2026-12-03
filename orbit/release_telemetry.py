"""Normalize explicit release provenance and component inventory records."""
import csv
import re


_ORIGIN_FIELDS = {
    "introducedby", "firstbadrelease", "firstbadbuild", "firstbadartifact", "firstbadversion",
    "firstfailingrelease", "firstfaultyrelease", "regressionorigin", "regressionfirstseenin",
    "regressionfirstrelease", "regressionrelease", "regressionintroducedin", "regressionintroducedby",
    "causalrelease", "causalartifact", "causalversion", "culpritbuild", "culpritrelease",
    "defectintroducedin", "firstaffectedrelease", "defectorigin", "faultoriginrelease",
    "sourcefirstbadartifact", "sourcefirstbadrelease", "sourcefirstbadbuild", "diffintroducingrelease",
    "regressionintroduced", "regressionbegan",
}
_VERSION_FIELDS = {"artifact", "release", "version", "build", "image", "releaseid", "deploy", "deployment"}
_COMPONENT_FIELDS = {"component", "module", "loadedcomponent"}
_OPERATION_FIELDS = {"symbol", "operation", "changedoperation", "changedsymbol", "spanoperation", "codeoperation"}
_DIGEST_FIELDS = {"sha", "sha256", "digest", "checksum", "hash", "fingerprint",
                  "componentdigest", "modulehash", "componentsha", "componentsha256", "sourcehash", "sourcedigest",
                  "componentchecksum", "componenthash", "sourcechecksum", "binarychecksum", "codefingerprint",
                  "textsha256", "codesha256", "textdigest", "textchecksum", "sourcefingerprint", "componentfingerprint"}


def _key(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _fields(text):
    return [(_key(key), value) for key, value in re.findall(
        r"""(?<![\w.])["']?([a-z][\w.-]*)["']?\s*[=:]\s*["'`]?([\w.:-]+)""", text, re.I)]


_UNCERTAIN_ORIGIN = re.compile(
    r"\b(?:unconfirmed|unproven|suspected|hypothetical|ruled out|refuted|was not causal|"
    r"not responsible|failed to reproduce|comparison only|unrelated)\b", re.I)


def inline_text(value):
    """Read visible Markdown text. Link destinations never supply evidence."""
    value = re.sub(r"!?\[([^\]\n]+)\]\([^\s)]+(?:\s+[\"'][^)]*[\"'])?\)", r"\1", value)
    value = re.sub(r"(?<!`)\x60+([^\x60\n]+)\x60+(?!`)", r"\1", value)
    value = re.sub(r"(?<!\w)(\*{1,2}|_{1,2})([^\n]+?)\1(?!\w)", r"\2", value)
    # Use labels in prose and Markdown field lists without interpreting
    # arbitrary "=" pairs inside link targets.
    return re.sub(r"<code>([^<\n]+)</code>", r"\1", value, flags=re.I)


def attributed_origins(text):
    """Explicit fault origin only. Running versions and support references are contextual."""
    result = set()
    for clause in re.split(r"[;\n]|(?<=[.!?])\s+", inline_text(text)):
        if _UNCERTAIN_ORIGIN.search(clause):
            continue
        result.update(value for key, value in _fields(clause) if key in _ORIGIN_FIELDS)
        label = re.match(r"^\s*(?:[>-]\s*)*(?:[*+]\s*)?([a-z][a-z _.-]{2,45})\s*[:=]\s*([\w.-]+)\s*$",
                         clause, re.I)
        if label and _key(label[1]) in _ORIGIN_FIELDS:
            result.add(label[2])
    return result


def _record(fields):
    fields = list(fields)
    versions, components, operations, digests = (
        {value for key, value in fields if key in names}
        for names in (_VERSION_FIELDS, _COMPONENT_FIELDS, _OPERATION_FIELDS, _DIGEST_FIELDS)
    )
    if len(versions) != 1 or len(digests) != 1 or len(components) > 1 or len(operations) > 1:
        return None
    component = next(iter(components), None)
    operation = next(iter(operations), None)
    if operation and component:
        if operation.casefold().split(".", 1)[0] != component.casefold():
            return None
    if operation or component:
        return next(iter(versions)), operation or component, next(iter(digests))
    return None


def _table_cells(line, delimiter):
    try:
        cells = next(csv.reader([line.strip().strip("|")], delimiter=delimiter))
    except csv.Error:
        return []
    return [cell.strip().strip("`") for cell in cells]


_MARKDOWN_SEPARATOR = re.compile(r":?-{3,}:?")
_INVENTORY_STATUS_FIELDS = {"status", "verification", "provenance", "notes", "note"}
_UNVERIFIED_ROW = re.compile(
    r"\b(?:unverified|unconfirmed|unknown|missing|not (?:collected|verified)|"
    r"checksum mismatch|fingerprint mismatch)\b", re.I
)


def _markdown_cells(line):
    """Split unescaped table separators and keep Markdown wrappers in cells."""
    line = re.sub(r"^\s*(?:>\s*)+", "", line).strip()
    if "|" not in line:
        return []
    cells = re.split(r"(?<!\\)\|", line)
    if line.startswith("|"):
        cells.pop(0)
    if line.endswith("|") and not line.endswith(r"\|"):
        cells.pop()
    return [inline_text(cell.replace(r"\|", "|")).strip() for cell in cells]


def _inventory_header(cells):
    keys = [_key(cell) for cell in cells]
    if (all(sum(k in wanted for k in keys) == 1 for wanted in (_VERSION_FIELDS, _DIGEST_FIELDS))
            and any(k in _COMPONENT_FIELDS | _OPERATION_FIELDS for k in keys)
            and sum(k in _COMPONENT_FIELDS for k in keys) <= 1
            and sum(k in _OPERATION_FIELDS for k in keys) <= 1):
        return keys
    return None


def _markdown_entries(text):
    """Read consecutive rows of a Markdown table with a real alignment row."""
    lines = text.splitlines()
    i = 0
    while i + 1 < len(lines):
        # Log transports may prepend a diagnostic to the first table line.
        # Split an explicit prose/pipe boundary only before the header.
        header_line = re.sub(r"^[^|]*;\s*(?=\|)", "", lines[i])
        header = _inventory_header(_markdown_cells(header_line))
        alignment = _markdown_cells(lines[i + 1])
        if not header or len(alignment) != len(header) or not all(
            _MARKDOWN_SEPARATOR.fullmatch(cell) for cell in alignment
        ):
            i += 1
            continue
        i += 2
        while i < len(lines):
            cells = _markdown_cells(lines[i])
            if len(cells) != len(header):
                break
            # A new table may begin directly after this one. Do not attach
            # its rows to a previous header.
            if _inventory_header(cells):
                break
            item = _record(zip(header, cells))
            if item:
                ref, component, digest = item
                if any(key in _INVENTORY_STATUS_FIELDS and _UNVERIFIED_ROW.search(cell)
                       for key, cell in zip(header, cells)):
                    digest = "unverified"
                yield ref, component, digest
            i += 1


def inventory_entries(text):
    """Read labelled records, TSV, CSV and Markdown inventory rows.

    Delimited rows require a header that uniquely identifies all three
    columns. Unlabelled rows are neither components nor deployment evidence.
    """
    yield from _markdown_entries(text)
    columns = None
    delimiter = None
    for line in re.split(r"[\n;]", text):
        fields = _fields(line)
        # Tolerate adjacent logfmt entries without combining the fields of
        # multiple releases. Start a new entry at each version key.
        entry = []
        for key, value in fields:
            if key in _VERSION_FIELDS and any(k in _VERSION_FIELDS for k, _ in entry):
                item = _record(entry)
                if item:
                    yield item
                entry = []
            entry.append((key, value))
        item = _record(entry)
        if item:
            yield item
        if not line.strip() or re.fullmatch(r"[|:\-\s]+", line):
            continue
        candidate_delimiter = next((d for d in ("\t", ",") if d in line and "|" not in line), None)
        if not candidate_delimiter:
            columns = delimiter = None
            continue
        cells = _table_cells(line, candidate_delimiter)
        header = _inventory_header(cells)
        if header:
            columns, delimiter = header, candidate_delimiter
            continue
        if columns and delimiter == candidate_delimiter and len(cells) == len(columns):
            item = _record(zip(columns, cells))
            if item:
                yield item
        else:
            columns = delimiter = None
