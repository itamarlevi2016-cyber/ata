"""Extract plain text from many file types. Pure Python except PDF (PyMuPDF)."""
import email
import email.policy
import html
import os
import re
import struct
import zipfile

from .textutil import fix_reversed_hebrew

TEXT_EXT = {
    ".txt", ".md", ".csv", ".tsv", ".log", ".ini", ".json", ".xml", ".yaml",
    ".yml", ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".cs", ".sql",
    ".bat", ".ps1", ".sh", ".css", ".srt", ".vtt", ".tex", ".bib",
}
HTML_EXT = {".html", ".htm", ".xhtml"}
MAIL_EXT = {".eml", ".mht", ".mhtml"}
DOCX_EXT = {".docx", ".docm", ".dotx", ".dotm"}
XLSX_EXT = {".xlsx", ".xlsm", ".xltx"}
PPTX_EXT = {".pptx", ".pptm", ".ppsx"}
ODF_EXT = {".odt", ".ods", ".odp"}
OTHER_EXT = {".pdf", ".rtf", ".doc", ".epub", ".xls", ".ppt", ".msg", ".one"}

SUPPORTED_EXT = (TEXT_EXT | HTML_EXT | MAIL_EXT | DOCX_EXT | XLSX_EXT | PPTX_EXT
                 | ODF_EXT | OTHER_EXT)

# Plain-text files above this size are skipped (logs, data dumps)
MAX_TEXT_FILE_MB = 30

# Groups for the type filter in the UI
TYPE_GROUPS = {
    "Word": DOCX_EXT | {".doc", ".rtf", ".odt"},
    "PDF": {".pdf"},
    "Excel": XLSX_EXT | {".xls", ".ods", ".csv", ".tsv"},
    "PowerPoint": PPTX_EXT | {".ppt", ".odp"},
    "OneNote": {".one"},
    "דואר": {".eml", ".msg"},
    "טקסט / HTML": (TEXT_EXT - {".csv", ".tsv"}) | HTML_EXT | {".epub", ".mht", ".mhtml"},
}


class ExtractError(Exception):
    pass


# ---------------------------------------------------------------- plain text
def decode_bytes(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    # UTF-16 without BOM: many NULs at odd/even positions
    sample = data[:4000]
    if sample and sample.count(b"\x00") > len(sample) // 4:
        le = sample[1::2].count(b"\x00") > sample[0::2].count(b"\x00")
        return data.decode("utf-16-le" if le else "utf-16-be", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Mostly UTF-8 with a few bad bytes -> keep UTF-8; otherwise Hebrew Windows
    text = data.decode("utf-8", "replace")
    if text.count("\ufffd") <= max(3, len(text) // 200):
        return text
    return data.decode("cp1255", "replace")


def read_text(path):
    if os.path.getsize(path) > MAX_TEXT_FILE_MB * 1024 * 1024:
        raise ExtractError(f"קובץ טקסט גדול מ-{MAX_TEXT_FILE_MB}MB")
    with open(path, "rb") as f:
        return decode_bytes(f.read())


# ---------------------------------------------------------------- XML helpers
_TAG_RE = re.compile(r"<[^>]+>")


def _xml_text(xml: str, para_tags=("w:p", "a:p", "text:p", "text:h", "row")) -> str:
    # Turn paragraph ends / tabs / breaks into whitespace, then drop tags.
    for t in para_tags:
        xml = xml.replace(f"</{t}>", "\n")
    xml = re.sub(r"<(w:tab|w:br|w:cr|a:br|text:tab|text:line-break|text:s)\b[^>]*/?>",
                 " ", xml)
    xml = re.sub(r"</(c|si|w:tc|table:table-cell)>", " ", xml)
    return html.unescape(_TAG_RE.sub("", xml))


def _zip_read(z, name):
    return z.read(name).decode("utf-8", "replace")


def _natural_key(name):
    return [int(s) if s.isdigit() else s for s in re.split(r"(\d+)", name)]


def extract_docx(path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        parts = ["word/document.xml"]
        parts += sorted(n for n in names if re.match(r"word/(header|footer)\d*\.xml$", n))
        parts += [n for n in ("word/footnotes.xml", "word/endnotes.xml",
                              "word/comments.xml") if n in names]
        out = []
        for p in parts:
            if p in names:
                xml = _zip_read(z, p)
                # Drop deleted text (track changes) and field instructions
                xml = re.sub(r"<w:delText\b[^>]*>.*?</w:delText>", "", xml, flags=re.S)
                xml = re.sub(r"<w:instrText\b[^>]*>.*?</w:instrText>", "", xml, flags=re.S)
                out.append(_xml_text(xml))
        return "\n".join(out)


def extract_xlsx(path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            xml = _zip_read(z, "xl/sharedStrings.xml")
            for si in re.findall(r"<si\b[^>]*>(.*?)</si>", xml, flags=re.S):
                shared.append(html.unescape(_TAG_RE.sub("", si)))
        out = []
        sheets = sorted((n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)),
                        key=_natural_key)
        cell_re = re.compile(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", re.S)
        for s in sheets:
            xml = _zip_read(z, s)
            for row in re.findall(r"<row\b[^>]*>(.*?)</row>", xml, flags=re.S):
                cells = []
                for attrs, inner in cell_re.findall(row):
                    if not inner:
                        continue
                    t = re.search(r'\bt="(\w+)"', attrs)
                    t = t.group(1) if t else "n"
                    if t == "s":
                        v = re.search(r"<v>(\d+)</v>", inner)
                        if v and int(v.group(1)) < len(shared):
                            cells.append(shared[int(v.group(1))])
                    elif t == "inlineStr":
                        cells.append(html.unescape(_TAG_RE.sub("", inner)))
                    else:
                        v = re.search(r"<v>(.*?)</v>", inner, flags=re.S)
                        if v:
                            cells.append(html.unescape(v.group(1)))
                if cells:
                    out.append("\t".join(cells))
        return "\n".join(out)


def extract_pptx(path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        slides = sorted((n for n in names
                         if re.match(r"ppt/(slides/slide|notesSlides/notesSlide)\d+\.xml$", n)),
                        key=_natural_key)
        return "\n\n".join(_xml_text(_zip_read(z, s)) for s in slides)


def extract_odf(path):
    with zipfile.ZipFile(path) as z:
        return _xml_text(_zip_read(z, "content.xml"))


def extract_epub(path):
    with zipfile.ZipFile(path) as z:
        parts = sorted((n for n in z.namelist()
                        if n.lower().endswith((".xhtml", ".html", ".htm"))),
                       key=_natural_key)
        return "\n\n".join(html_to_text(_zip_read(z, p)) for p in parts)


# ---------------------------------------------------------------- HTML
def html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", s)
    s = re.sub(r"(?i)<(br|/p|/div|/h\d|/li|/tr)\b[^>]*>", "\n", s)
    s = _TAG_RE.sub(" ", s)
    return html.unescape(s)


def extract_html(path):
    with open(path, "rb") as f:
        data = f.read()
    m = re.search(rb'charset=["\']?([\w-]+)', data[:3000], re.I)
    text = None
    if m:
        try:
            text = data.decode(m.group(1).decode("ascii"), "replace")
        except LookupError:
            pass
    if text is None:
        text = decode_bytes(data)
    return html_to_text(text)


# ---------------------------------------------------------------- RTF
_RTF_DEST_SKIP = {
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header",
    "footer", "headerl", "headerr", "footerl", "footerr", "listtable",
    "listoverridetable", "rsidtbl", "generator", "themedata", "colorschememapping",
    "datastore", "latentstyles", "xmlnstbl", "fldinst", "bkmkstart", "bkmkend",
    "revtbl", "pgdsctbl", "filetbl", "mmathPr", "wgrffmtfilter",
}
_RTF_TOKEN = re.compile(rb"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}\r\n]+)|[\r\n]+",
                        re.S)


def extract_rtf(path):
    with open(path, "rb") as f:
        data = f.read()
    m = re.search(rb"\\ansicpg(\d+)", data[:2000])
    codepage = f"cp{m.group(1).decode()}" if m else "cp1255"
    try:
        "".encode(codepage)
    except LookupError:
        codepage = "cp1255"
    fonts_cp = {}  # font number -> codepage from \fcharset
    for fm in re.finditer(rb"\\f(\d+)[^{}]*?\\fcharset(\d+)", data[:200000]):
        cs = int(fm.group(2))
        cp = {177: "cp1255", 178: "cp1256", 0: "cp1252", 204: "cp1251", 161: "cp1253"}.get(cs)
        if cp:
            fonts_cp[fm.group(1)] = cp

    out = []
    pending = bytearray()
    cur_cp = codepage
    stack = []
    skip = False
    uc = 1
    skip_chars = 0
    first_in_group = False

    def flush():
        if pending:
            out.append(pending.decode(cur_cp, "replace"))
            pending.clear()

    for m in _RTF_TOKEN.finditer(data):
        word, arg, hexc, sym, brace, text = m.groups()
        if brace == b"{":
            flush()
            stack.append((skip, uc, cur_cp))
            first_in_group = True
            continue
        if brace == b"}":
            flush()
            if stack:
                skip, uc, cur_cp = stack.pop()
            first_in_group = False
            continue
        was_first = first_in_group
        first_in_group = False
        if sym is not None:
            if sym == b"*" and was_first:
                skip = True
                first_in_group = False
            elif not skip and sym in (b"\\", b"{", b"}"):
                pending.extend(sym)
            elif not skip and sym == b"~":
                pending.extend(b" ")
            continue
        if word is not None:
            w = word.decode()
            if w in _RTF_DEST_SKIP:
                skip = True
            if skip:
                continue
            if w == "uc" and arg:
                uc = int(arg)
            elif w == "u" and arg:
                flush()
                n = int(arg)
                out.append(chr(n + 65536 if n < 0 else n))
                skip_chars = uc
            elif w in ("par", "line", "sect", "page", "row"):
                flush()
                out.append("\n")
            elif w in ("tab", "cell"):
                flush()
                out.append("\t")
            elif w == "f" and arg is not None:
                flush()
                cur_cp = fonts_cp.get(arg, codepage)
            continue
        if skip:
            continue
        if hexc is not None:
            if skip_chars:
                skip_chars -= 1
                continue
            pending.append(int(hexc, 16))
            continue
        if text is not None:
            if skip_chars:
                n = min(skip_chars, len(text))
                text = text[n:]
                skip_chars -= n
            pending.extend(text)
    flush()
    return "".join(out)


# ---------------------------------------------------------------- legacy .doc
def extract_doc(path):
    """Read text from a Word 97-2003 .doc via its piece table."""
    import olefile
    if not olefile.isOleFile(path):
        # Some ".doc" files are really RTF or HTML
        with open(path, "rb") as f:
            head = f.read(10)
        if head.startswith(b"{\\rtf"):
            return extract_rtf(path)
        return extract_html(path)
    with olefile.OleFileIO(path) as ole:
        wd = ole.openstream("WordDocument").read()
        flags = struct.unpack_from("<H", wd, 0x0A)[0]
        if flags & 0x0100:
            raise ExtractError("קובץ מוצפן")
        table_name = "1Table" if flags & 0x0200 else "0Table"
        if not ole.exists(table_name):
            raise ExtractError("מבנה doc לא מוכר")
        table = ole.openstream(table_name).read()
        fc_clx, lcb_clx = struct.unpack_from("<II", wd, 0x01A2)
        clx = table[fc_clx:fc_clx + lcb_clx]
        pos = 0
        while pos < len(clx) and clx[pos] == 0x01:  # Prc entries
            cb = struct.unpack_from("<H", clx, pos + 1)[0]
            pos += 3 + cb
        if pos >= len(clx) or clx[pos] != 0x02:
            raise ExtractError("טבלת קטעים חסרה")
        lcb = struct.unpack_from("<I", clx, pos + 1)[0]
        plc = clx[pos + 5:pos + 5 + lcb]
        n = (lcb - 4) // 12
        cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
        out = []
        for i in range(n):
            pcd_off = 4 * (n + 1) + 8 * i
            fc = struct.unpack_from("<I", plc, pcd_off + 2)[0]
            count = cps[i + 1] - cps[i]
            if fc & 0x40000000:
                start = (fc & ~0x40000000) // 2
                out.append(wd[start:start + count].decode("cp1252", "replace"))
            else:
                out.append(wd[fc:fc + 2 * count].decode("utf-16-le", "replace"))
        text = "".join(out)
        # Word control characters -> whitespace; drop field codes
        text = re.sub("\x13[^\x14\x15]*\x14?", "", text)
        text = re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f\x15]", "\n", text)
        return text.replace("\r", "\n")


# ---------------------------------------------------------------- PDF
_MARK_RE = re.compile("[\u0591-\u05C7]")


def pdf_pages(path):
    """Text of every page."""
    import pymupdf
    pages = []
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ExtractError("קובץ מוגן בסיסמה")
        for page in doc:
            t = page.get_text("text")
            # Pointed (niqqud) Hebrew: MuPDF inserts spaces between the marks
            # and their letters. If the page is heavily pointed, rely only on
            # the real space characters of the PDF.
            if len(_MARK_RE.findall(t)) > len(t) * 0.05:
                t = page.get_text("text", flags=pymupdf.TEXT_INHIBIT_SPACES
                                  | pymupdf.TEXT_PRESERVE_WHITESPACE)
            pages.append(fix_reversed_hebrew(t).replace("\f", " "))
    return pages


def extract_pdf(path):
    # A form feed between the pages lets us tell later which page a match is on.
    return "\f".join(pdf_pages(path))


# ---------------------------------------------------------------- legacy Excel
def extract_xls(path):
    import xlrd
    book = xlrd.open_workbook(path, on_demand=True)
    out = []
    try:
        for sheet in book.sheets():
            for r in range(sheet.nrows):
                cells = [str(v) for v in sheet.row_values(r) if v not in ("", None)]
                if cells:
                    out.append("\t".join(cells))
    finally:
        book.release_resources()
    return "\n".join(out)


# ---------------------------------------------------------------- legacy PowerPoint
def extract_ppt(path):
    """Text atoms from a PowerPoint 97-2003 .ppt."""
    import olefile
    with olefile.OleFileIO(path) as ole:
        if not ole.exists("PowerPoint Document"):
            raise ExtractError("מבנה ppt לא מוכר")
        data = ole.openstream("PowerPoint Document").read()
    out = []
    pos, end = 0, len(data)
    while pos + 8 <= end:
        ver_inst, rtype, rlen = struct.unpack_from("<HHI", data, pos)
        pos += 8
        if (ver_inst & 0x0F) == 0x0F:  # container: walk into it
            continue
        body = data[pos:pos + rlen]
        if rtype == 0x0FA0:    # TextCharsAtom (UTF-16)
            out.append(body.decode("utf-16-le", "replace"))
        elif rtype == 0x0FA8:  # TextBytesAtom (8-bit)
            out.append(body.decode("cp1252", "replace"))
        elif rtype == 0x0FBA:  # CString (titles, notes)
            out.append(body.decode("utf-16-le", "replace"))
        pos += rlen
    # Drop the master-slide placeholders ("Click to edit Master title style")
    out = [t for t in out if t.strip() not in ("*", "") and not t.startswith("Click to edit Master")]
    return "\n".join(t.replace("\r", "\n") for t in out)


# ---------------------------------------------------------------- mail / mht
def extract_mail(path):
    with open(path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=email.policy.default)
    out = []
    for key in ("subject", "from", "to"):
        if msg[key]:
            out.append(str(msg[key]))
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html") or part.is_attachment():
            continue
        try:
            body = part.get_content()
        except (LookupError, ValueError):
            payload = part.get_payload(decode=True) or b""
            body = decode_bytes(payload)
        if isinstance(body, bytes):
            body = decode_bytes(body)
        out.append(html_to_text(body) if ctype == "text/html" else body)
    return "\n".join(out)


def extract_msg(path):
    """Outlook .msg: subject, sender and body streams."""
    import olefile
    out = []
    with olefile.OleFileIO(path) as ole:
        for prop in ("0037", "0C1A", "0E04", "1000"):  # subject, sender, to, body
            for suffix, enc in (("001F", "utf-16-le"), ("001E", "cp1255")):
                name = f"__substg1.0_{prop}{suffix}"
                if ole.exists(name):
                    out.append(ole.openstream(name).read().decode(enc, "replace"))
                    break
        if len(out) < 2 and ole.exists("__substg1.0_10130102"):  # HTML body
            out.append(html_to_text(decode_bytes(ole.openstream("__substg1.0_10130102").read())))
    return "\n".join(out)


# ---------------------------------------------------------------- OneNote
# A OneNote section file (.one) keeps every paragraph as a "property" inside
# a "property set". We look for the properties that hold text and read the
# set around each of them. This works without walking the whole file
# structure, for both the desktop format and the format downloaded from
# OneDrive.
_ONE_TEXT_UNICODE = 0x1C001C22   # RichEditTextUnicode
_ONE_TEXT_ASCII = 0x1C003498     # TextExtendedAscii
_ONE_TITLE = 0x1C001CF3          # CachedTitleString
_ONE_TEXT_IDS = (_ONE_TEXT_UNICODE, _ONE_TEXT_ASCII, _ONE_TITLE)
_ONE_FIXED = {0x1: 0, 0x2: 0, 0x3: 1, 0x4: 2, 0x5: 4, 0x6: 8,
              0x8: 0, 0xA: 0, 0xC: 0}           # data size by property type
_ONE_COUNTED = (0x9, 0xB, 0xD)                  # 4-byte count, ids kept elsewhere


# field marks, formula marks and the "embedded object" placeholder
_ONE_JUNK_RE = re.compile("[\x00\ufdd0-\ufdef\ufffc]")


def _one_parse_set(data, pos, depth=0):
    """Parse a property set at pos. Returns ([(id, bytes)], end) or None."""
    n = len(data)
    if depth > 4 or pos + 2 > n:
        return None
    count = struct.unpack_from("<H", data, pos)[0]
    if not 0 < count <= 200 or pos + 2 + 4 * count > n:
        return None
    ids = struct.unpack_from(f"<{count}I", data, pos + 2)
    p = pos + 2 + 4 * count
    out = []
    for pid in ids:
        kind = (pid >> 26) & 0x1F
        if kind in _ONE_FIXED:
            p += _ONE_FIXED[kind]
        elif kind == 0x7:                        # length + data
            if p + 4 > n:
                return None
            size = struct.unpack_from("<I", data, p)[0]
            if size > 50_000_000 or p + 4 + size > n:
                return None
            out.append((pid, data[p + 4:p + 4 + size]))
            p += 4 + size
        elif kind in _ONE_COUNTED:
            p += 4
        elif kind == 0x10:                       # array of property sets
            if p + 4 > n:
                return None
            sets = struct.unpack_from("<I", data, p)[0]
            p += 4
            if sets:
                if sets > 10_000:
                    return None
                p += 4                           # the id shared by the sets
                for _ in range(sets):
                    sub = _one_parse_set(data, p, depth + 1)
                    if sub is None:
                        return None
                    out += sub[0]
                    p = sub[1]
        elif kind == 0x11:                       # one nested property set
            sub = _one_parse_set(data, p, depth + 1)
            if sub is None:
                return None
            out += sub[0]
            p = sub[1]
        else:
            return None
        if p > n:
            return None
    return out, p


def extract_one(path):
    with open(path, "rb") as f:
        data = f.read()
    texts, seen, done, tried = [], set(), set(), set()
    budget = 2_000_000   # parse attempts; a normal file needs a few thousand
    for wanted in _ONE_TEXT_IDS:
        needle = struct.pack("<I", wanted)
        hit = data.find(needle)
        while hit != -1:
            # the id is entry k of some set that starts 2 + 4k bytes earlier
            for k in range(0, 200):
                start = hit - 4 * k - 2
                if start < 0:
                    break
                if start in done:
                    break
                if start in tried:
                    continue
                tried.add(start)
                budget -= 1
                if budget < 0:
                    return "\n".join(texts)
                parsed = _one_parse_set(data, start)
                if parsed is None:
                    continue
                done.add(start)
                for pid, raw in parsed[0]:
                    if pid == _ONE_TEXT_ASCII:
                        t = raw.decode("cp1252", "replace")
                    elif pid in (_ONE_TEXT_UNICODE, _ONE_TITLE):
                        t = raw.decode("utf-16-le", "replace")
                    else:
                        continue
                    t = _ONE_JUNK_RE.sub("", t.replace("\x0b", "\n")).strip()
                    if t and t not in seen:   # old versions of a page repeat its text
                        seen.add(t)
                        texts.append(t)
                break
            hit = data.find(needle, hit + 4)
    return "\n".join(texts)


# ---------------------------------------------------------------- dispatch
def extract(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in TEXT_EXT:
        return read_text(path)
    if ext in HTML_EXT:
        return extract_html(path)
    if ext in DOCX_EXT:
        return extract_docx(path)
    if ext in XLSX_EXT:
        return extract_xlsx(path)
    if ext in PPTX_EXT:
        return extract_pptx(path)
    if ext in ODF_EXT:
        return extract_odf(path)
    if ext == ".pdf":
        return extract_pdf(path)
    if ext == ".rtf":
        return extract_rtf(path)
    if ext == ".doc":
        return extract_doc(path)
    if ext == ".epub":
        return extract_epub(path)
    if ext == ".xls":
        return extract_xls(path)
    if ext == ".ppt":
        return extract_ppt(path)
    if ext in MAIL_EXT:
        return extract_mail(path)
    if ext == ".msg":
        return extract_msg(path)
    if ext == ".one":
        return extract_one(path)
    raise ExtractError("סוג קובץ לא נתמך")
