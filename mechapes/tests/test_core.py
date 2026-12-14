"""Core tests: extraction, indexing and search. Run: python -m pytest tests"""
import os
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mechapes import extract as ex  # noqa: E402
from mechapes import search as se  # noqa: E402
from mechapes.index import ERR_CRASH, ERR_TIMEOUT, Indexer, add_folder, connect  # noqa: E402
from mechapes.textutil import fix_reversed_hebrew, tokenize  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.fixture(scope="module")
def samples():
    d = tempfile.mkdtemp()
    sys.path.insert(0, HERE)
    import make_samples
    make_samples.main(d)
    return d


@pytest.fixture(scope="module")
def db(samples):
    path = os.path.join(tempfile.mkdtemp(), "index.db")
    con = connect(path)
    Indexer.add_folder(con, samples)
    res = Indexer(path, workers=2).run()
    assert res["errors"] == 0, res
    return con


def test_tokenize_niqqud_and_quotes():
    terms, _, _ = tokenize('וּבַיּוֹם הַשְּׁבִיעִי הרמב"ם ז\'')
    assert terms == ["וביום", "השביעי", "הרמבם", "ז"]


def test_reversed_pdf_text():
    assert fix_reversed_hebrew("םולש םלוע ןאכ ץרא ףוס ךלמ") == "מלך סוף ארץ כאן עולם שלום"


@pytest.mark.parametrize("name", ["sample.docx", "sample.doc", "sample.rtf",
                                  "sample.odt", "sample.pdf", "sample_utf8.txt"])
def test_extract_contains_text(samples, name):
    path = os.path.join(samples, name)
    if not os.path.exists(path):
        pytest.skip("converter not available")
    text = ex.extract(path)
    terms = tokenize(text)[0]
    assert "משה" in terms and "ממצרים" in terms, text[:300]


def test_extract_others(samples):
    assert "המקדש" in ex.extract(os.path.join(samples, "sample.xlsx"))
    assert "ירושלים" in ex.extract(os.path.join(samples, "sample.pptx"))
    assert "בראשית" in ex.extract(os.path.join(samples, "sample_1255.txt"))
    assert '"ציטוט"' in ex.extract(os.path.join(samples, "sample.html"))


def names(results):
    return sorted(os.path.basename(r.path) for r in results)


def test_all_words(db):
    res, _, missing = se.run_search(db, "משה ממצרים")
    assert not missing
    assert "sample.docx" in names(res) and "sample.pdf" in names(res)


def test_prefix_stripping(db):
    # "יום" should find "היום" and "וביום"
    res, q, _ = se.run_search(db, "יום", strip_prefixes=True)
    assert "sample.docx" in names(res)
    assert {"היום", "וביום"} <= set(q.slots[0].terms)
    res, _, _ = se.run_search(db, "יום", strip_prefixes=False)
    assert "sample.docx" not in names(res)


def test_near(db):
    # "משה ... העם" with 1 word between (אל)
    res, _, _ = se.run_search(db, "משה העם", mode=se.MODE_NEAR, gap=1)
    assert "sample.docx" in names(res)
    res, _, _ = se.run_search(db, "משה העם", mode=se.MODE_NEAR, gap=0)
    assert res == []
    # reversed order: only when unordered
    res, _, _ = se.run_search(db, "העם משה", mode=se.MODE_NEAR, gap=1)
    assert res == []
    res, _, _ = se.run_search(db, "העם משה", mode=se.MODE_NEAR, gap=1, ordered=False)
    assert "sample.docx" in names(res)


def test_phrase_and_niqqud_query(db):
    res, _, _ = se.run_search(db, "בַּיּוֹם הַשְּׁבִיעִי", mode=se.MODE_PHRASE)
    assert "sample.docx" in names(res)


def test_wildcard_alternatives_exclude(db):
    res, _, _ = se.run_search(db, "ירושל*")
    assert "sample.pptx" in names(res) and "sample.xlsx" not in names(res)
    res, _, _ = se.run_search(db, "ירושלים|המקדש")
    assert {"sample.pptx", "sample.xlsx"} <= set(names(res))
    res, _, _ = se.run_search(db, "משה -fox")
    assert res == []


def test_filters(db):
    res, _, _ = se.run_search(db, "משה", exts={".pdf"})
    assert names(res) == ["sample.pdf"]
    res, _, _ = se.run_search(db, "משה", folder_ids={9999})
    assert res == []


def test_snippets(db):
    from mechapes.index import load_file_text
    res, q, _ = se.run_search(db, "משה העם", mode=se.MODE_NEAR, gap=2)
    r = [r for r in res if r.path.endswith(".docx")][0]
    text, starts, ends = load_file_text(db, r.file_id)
    snips = se.make_snippets(text, starts, ends, r.matches)
    s, hls = snips[0]
    assert [s[a:b] for a, b in hls] == ["משה", "העם"]


def test_update_detects_changes(samples, db):
    path = os.path.join(samples, "sample_utf8.txt")
    with open(path, "a", encoding="utf-8") as f:
        f.write(" מילהחדשהלגמרי")
    os.utime(path, (1, 2_000_000_000))
    dbfile = db.execute("PRAGMA database_list").fetchone()[2]
    Indexer(dbfile, workers=1).run()
    res, _, _ = se.run_search(db, "מילהחדשהלגמרי")
    assert names(res) == ["sample_utf8.txt"]
    os.remove(path)
    Indexer(dbfile, workers=1).run()
    res, _, missing = se.run_search(db, "מילהחדשהלגמרי")
    assert res == []


def test_crash_and_hang_are_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MECHAPES_TEST_HOOK", "1")
    docs = tmp_path / "docs"
    docs.mkdir()
    for i in range(6):
        (docs / f"good{i}.txt").write_text(f"מילה{i} טובה", encoding="utf-8")
    (docs / "a__crash__.txt").write_text("x", encoding="utf-8")
    (docs / "b__hang__.txt").write_text("x", encoding="utf-8")
    dbfile = str(tmp_path / "i.db")
    con = connect(dbfile)
    add_folder(con, str(docs))
    t0 = time.time()
    res = Indexer(dbfile, workers=3, timeout=2).run()
    assert time.time() - t0 < 30
    errs = dict(con.execute("SELECT path, error FROM files WHERE error IS NOT NULL"))
    assert {os.path.basename(p): e for p, e in errs.items()} == {
        "a__crash__.txt": ERR_CRASH, "b__hang__.txt": ERR_TIMEOUT}
    assert res["errors"] == 2
    found, _, _ = se.run_search(con, "טובה")
    assert len(found) == 6


def test_offline_folder_keeps_index(tmp_path):
    docs = tmp_path / "usb"
    docs.mkdir()
    (docs / "a.txt").write_text("דיסק נייד", encoding="utf-8")
    dbfile = str(tmp_path / "i.db")
    con = connect(dbfile)
    add_folder(con, str(docs))
    Indexer(dbfile, workers=1).run()
    docs.rename(tmp_path / "unplugged")
    res = Indexer(dbfile, workers=1).run()
    assert res["offline"] == [str(docs)]
    assert len(se.run_search(con, "נייד")[0]) == 1


def test_nested_folders(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    con = connect(str(tmp_path / "i.db"))
    assert add_folder(con, str(tmp_path / "a" / "b")) is None
    assert add_folder(con, str(tmp_path / "a" / "b" )) is not None   # duplicate
    assert add_folder(con, str(tmp_path / "a")) is None              # merges b
    assert [r[0] for r in con.execute("SELECT path FROM folders")] == [str(tmp_path / "a")]
    assert add_folder(con, str(tmp_path / "a" / "b")) is not None    # inside a
    # a folder that the scan of its parent skips stays a folder of its own
    hidden = tmp_path / "a" / "AppData" / "Local" / "OneNote"
    hidden.mkdir(parents=True)
    (hidden / "n.txt").write_text("מחברת נסתרת", encoding="utf-8")
    assert add_folder(con, str(hidden)) is None
    dbfile = con.execute("PRAGMA database_list").fetchone()[2]
    Indexer(dbfile, workers=1).run()
    assert len(se.run_search(con, "נסתרת")[0]) == 1
    # adding a parent above both keeps the skipped one separate, and its files
    assert add_folder(con, str(tmp_path)) is None
    assert sorted(r[0] for r in con.execute("SELECT path FROM folders")) == [
        str(tmp_path), str(hidden)]
    Indexer(dbfile, workers=1).run()
    Indexer(dbfile, workers=1).run()
    assert len(se.run_search(con, "נסתרת")[0]) == 1


def test_failed_reread_keeps_old_text(tmp_path, monkeypatch):
    f = tmp_path / "doc.docx"
    import docx
    d = docx.Document()
    d.add_paragraph("טקסט שנקרא בהצלחה")
    d.save(str(f))
    dbfile = str(tmp_path / "i.db")
    con = connect(dbfile)
    add_folder(con, str(tmp_path))
    Indexer(dbfile, workers=1).run()
    assert len(se.run_search(con, "בהצלחה")[0]) == 1
    good = f.read_bytes()
    f.write_bytes(good[:200])                      # half-written file
    res = Indexer(dbfile, workers=1).run()
    assert res["errors"] == 1
    assert len(se.run_search(con, "בהצלחה")[0]) == 1   # still searchable
    f.write_bytes(good)                            # complete again
    os.utime(f, (1, 1_900_000_000))
    assert Indexer(dbfile, workers=1).run()["errors"] == 0
    assert con.execute("SELECT error FROM files").fetchone()[0] is None


def test_query_punctuation_splits_like_index(db):
    q = se.parse_query("בית-ספר ע.נ. -טיוטה משה|אהרן")
    assert [s.alts for s in q.slots] == [["בית"], ["ספר"], ["ע"], ["נ"], ["משה", "אהרן"]]
    assert [s.alts for s in q.excludes] == [["טיוטה"]]
    res, _, _ = se.run_search(db, "ספר-המדע", mode=se.MODE_PHRASE)
    assert "sample.docx" in names(res)


def test_all_mode_lazy_matches(db):
    res, q, _ = se.run_search(db, "משה ממצרים")
    r = [r for r in res if r.path.endswith(".docx")][0]
    assert r.matches is None
    m = se.file_matches(db, q, r.file_id)
    assert len(m) == 3  # משה x2, ממצרים x1


def test_unordered_many_words(db):
    res, _, _ = se.run_search(db, "העם זכור משה לאמר אל ויאמר", mode=se.MODE_NEAR,
                              gap=0, ordered=False)
    assert "sample.docx" in names(res)
    res, _, _ = se.run_search(db, "העם זכור משה לאמר אל ממצרים", mode=se.MODE_NEAR,
                              gap=0, ordered=False)
    assert "sample.docx" not in names(res)


def test_more_formats(samples):
    assert "מוזמנים" in ex.extract(os.path.join(samples, "sample.eml"))
    for name, word in (("sample.xls", "המקדש"), ("sample.ppt", "ירושלים")):
        p = os.path.join(samples, name)
        if os.path.exists(p):
            assert word in ex.extract(p)


def test_path_prefix_filter(tmp_path):
    for sub in ("a", "ab"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "f.txt").write_text("מילה משותפת", encoding="utf-8")
    dbfile = str(tmp_path / "i.db")
    con = connect(dbfile)
    add_folder(con, str(tmp_path))
    Indexer(dbfile, workers=1).run()
    assert len(se.run_search(con, "משותפת")[0]) == 2
    res = se.run_search(con, "משותפת", path_prefix=str(tmp_path / "a"))[0]
    assert [r.path for r in res] == [str(tmp_path / "a" / "f.txt")]


def test_computer_roots():
    from mechapes.index import computer_roots
    roots = computer_roots()
    assert roots and all(os.path.isdir(r) for r in roots)


def test_suffixes_spelling_names(tmp_path):
    (tmp_path / "a.txt").write_text("קראתי בספרים רבים על השולחן", encoding="utf-8")
    (tmp_path / "חשבונית מס.txt").write_text("אין כאן כלום", encoding="utf-8")
    (tmp_path / "פירוש הרמב\u05f4ם.txt").write_text("ריק", encoding="utf-8")
    dbfile = str(tmp_path / "i.db")
    con = connect(dbfile)
    add_folder(con, str(tmp_path))
    Indexer(dbfile, workers=1).run()
    assert se.run_search(con, "ספר")[2] == ["ספר"]
    res, q, _ = se.run_search(con, "ספר", suffixes=True)
    assert len(res) == 1 and q.slots[0].terms == ["בספרים"]
    assert se.run_search(con, "שלחן")[0] == []
    assert len(se.run_search(con, "שלחן", spelling=True)[0]) == 1
    assert se.run_search(con, "חשבונית")[0] == []
    res, _, missing = se.run_search(con, "חשבונית", in_names=True)
    assert [os.path.basename(r.path) for r in res] == ["חשבונית מס.txt"]
    assert res[0].name_match and not missing
    res, _, _ = se.run_search(con, "רמבם פירוש", in_names=True)
    assert len(res) == 1 and "פירוש" in res[0].path


def test_old_index_is_migrated(tmp_path):
    import sqlite3
    dbfile = str(tmp_path / "old.db")
    old = sqlite3.connect(dbfile)
    old.execute("CREATE TABLE terms(id INTEGER PRIMARY KEY, term TEXT UNIQUE NOT NULL)")
    old.execute("INSERT INTO terms(term) VALUES('שולחן')")
    old.commit()
    old.close()
    con = connect(dbfile)
    assert con.execute("SELECT skel FROM terms").fetchone()[0] == "שלחן"


def test_cursor_positions():
    from mechapes.rtlentry import cursor_offsets
    m = lambda s: len(s) * 10  # noqa: E731 - every letter 10 wide
    # Hebrew: position 0 is at the right end, the end of the text at the left
    assert cursor_offsets("משה העם", m) == [70, 60, 50, 40, 30, 20, 10, 0]
    assert cursor_offsets("abc", m) == [0, 10, 20, 30]
    assert cursor_offsets("", m) == [0]
    # a number inside Hebrew keeps its own order
    assert cursor_offsets("דף 12", m)[-1] == 20


def test_open_at_place(tmp_path):
    import pymupdf
    from mechapes import opener
    pdf = str(tmp_path / "pages.pdf")
    doc = pymupdf.open()
    for word in ("alpha", "beta", "gamma"):
        doc.new_page().insert_text((72, 72), f"page with {word} inside")
    doc.save(pdf)
    text = ex.extract(pdf)
    assert text.count("\f") == 2
    off = text.index("gamma")
    assert opener.pdf_page(pdf, text, off) == 3
    assert opener.pdf_page(pdf, text, text.index("alpha")) == 1
    # an index made before page marks existed: the PDF is read again
    old = text.replace("\f", "\n")
    assert opener.pdf_page(pdf, old, old.index("beta")) == 2

    cmd = opener.pdf_command(r"C:\x\msedge.exe", pdf, 3)
    assert cmd[1].startswith("file:///") and cmd[1].endswith("#page=3")
    assert opener.pdf_command(r"C:\x\Acrobat.exe", pdf, 3)[1:3] == ["/A", "page=3"]
    assert opener.pdf_command(r"C:\x\unknown.exe", pdf, 3) is None

    t = "שורה ראשונה\nויאמר משה אל העם לאמר זכור את היום הזה אשר יצאתם ממצרים\nשורה"
    a = t.index("משה")
    passage, few, word = opener.find_strings(t, a, a + 10, a + 3)
    assert word == "משה" and passage.startswith("משה אל העם") and "\n" not in passage
    assert few == "משה אל העם"
    assert opener.find_strings("a^b c", 0, 5, 3) == ("a^^b c", "a^^b c", "a^^b")


def test_onenote_section(tmp_path):
    """A hand-made file with OneNote property sets (Unicode and plain text)."""
    import struct

    def prop_set(props):
        ids = b"".join(struct.pack("<I", pid) for pid, _ in props)
        body = b"".join(struct.pack("<I", len(d)) + d if (pid >> 26) & 0x1F == 7 else d
                        for pid, d in props)
        return struct.pack("<H", len(props)) + ids + body

    heb = "בין השמשות ספק מן היום".encode("utf-16-le")
    blob = (b"\xe4\x52\x5c\x7b" + b"\x00" * 60
            + prop_set([(0x14001C01, b"\x05\x00\x00\x00"),      # some 4-byte property
                        (0x1C001C22, heb),                        # RichEditTextUnicode
                        (0x08001C10, b"")])                       # a flag
            + b"\x99" * 37
            + prop_set([(0x1C003498, b"plain english note")])      # TextExtendedAscii
            + prop_set([(0x1C001C22, heb)]))                       # an older copy
    path = tmp_path / "section.one"
    path.write_bytes(blob)
    assert ex.extract(str(path)) == "בין השמשות ספק מן היום\nplain english note"

    dbfile = str(tmp_path / "i.db")
    con = connect(dbfile)
    add_folder(con, str(tmp_path))
    assert Indexer(dbfile, workers=1).run()["errors"] == 0
    res, _, _ = se.run_search(con, "השמשות ספק", mode=se.MODE_PHRASE)
    assert [os.path.basename(r.path) for r in res] == ["section.one"]


def test_onenote_section_names():
    from mechapes import opener
    f = opener.onenote_section_name
    assert f(r"C:\\x\\הערות.one") == "הערות"
    assert f(r"C:\\x\\Notes.one (On 11-12-2026).one") == "Notes"
    assert f(r"C:\\x\\a.b.one") == "a.b"


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="needs PowerShell")
def test_powershell_scripts_are_valid():
    """The scripts that drive Word and OneNote must at least parse."""
    import subprocess
    from mechapes import opener
    for script in (opener._WORD_SCRIPT, opener._ONENOTE_SCRIPT):
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[void][scriptblock]::Create($env:MECHAPES_SCRIPT)"],
            env=dict(os.environ, MECHAPES_SCRIPT=script), capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def test_screen_order_of_mixed_lines():
    """Hebrew lines with brackets, numbers and English, as they must look
    on screen from left to right (checked against the Unicode algorithm)."""
    from mechapes.bidi import is_rtl_paragraph, to_visual
    line = 'שבת (דף ל"ד:) אמר 3 דברים: abc def, וסיים.'
    visual, order = to_visual(line, True)
    assert visual == '.םייסו ,abc def :םירבד 3 רמא (:ד"ל ףד) תבש'
    assert sorted(order) == list(range(len(line)))
    assert to_visual("see (abc) שלום", True)[0] == "םולש (see (abc"
    assert to_visual("abc שלום def", False)[0] == "abc םולש def"
    # a point stays on its letter
    v, _ = to_visual("בָּרָא", True)
    assert v == "א" + "רָ" + "בָּ"
    assert is_rtl_paragraph('(1) שלום') and not is_rtl_paragraph("Hello שלום")
    assert to_visual("", True) == ("", [])
    # percent and currency signs stay on their side of the number
    assert to_visual("מחיר: 50% הנחה", True)[0] == "החנה 50% :ריחמ"
    assert to_visual("עולה ₪100 בלבד", True)[0] == "דבלב ₪100 הלוע"


def test_onenote_scan_is_bounded(tmp_path):
    """A file full of the text marker must not take minutes."""
    import struct
    path = tmp_path / "bad.one"
    path.write_bytes(struct.pack("<I", 0x1C001C22) * 300_000)
    t0 = time.time()
    ex.extract(str(path))
    assert time.time() - t0 < 20


def test_name_search_respects_excluded_words(tmp_path):
    (tmp_path / "דוח סופי.txt").write_text("א", encoding="utf-8")
    (tmp_path / "דוח טיוטה.txt").write_text("א", encoding="utf-8")
    dbfile = str(tmp_path / "i.db")
    con = connect(dbfile)
    add_folder(con, str(tmp_path))
    Indexer(dbfile, workers=1).run()
    res, _, _ = se.run_search(con, "דוח -טיוטה", in_names=True)
    assert [os.path.basename(r.path) for r in res] == ["דוח סופי.txt"]
