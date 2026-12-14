"""Open a file at the place where the search found something.

- PDF: at the right page (how depends on the program that opens PDFs).
- Word documents: Word is asked to jump to the passage.
- Anything else, or if something goes wrong: the file is opened normally.
"""
import ntpath
import os
import pathlib
import re
import subprocess
import sys

from . import extract as ex
from .textutil import clean_text

IS_WINDOWS = sys.platform.startswith("win")
WORD_EXT = {".docx", ".docm", ".doc", ".rtf", ".dotx", ".dotm"}
PAGE_BREAK = "\f"   # extract_pdf puts this between the pages
_ONE_LINE_RE = re.compile(r"[\r\n\t\f\x0b]")


def open_plain(path):
    if IS_WINDOWS:
        os.startfile(path)  # noqa: S606 - opening the user's own file
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


# ------------------------------------------------------------ PDF
def pdf_page(path, text, offset):
    """Page number (from 1) that holds character `offset` of the indexed text."""
    if PAGE_BREAK in text:
        return text.count(PAGE_BREAK, 0, offset) + 1
    # Index made by an older version (no page marks): read the PDF again.
    pos = 0
    for number, page in enumerate(ex.pdf_pages(path), 1):
        pos += len(clean_text(page)) + 1
        if offset < pos:
            return number
    return 1


def default_program(ext):
    """Full path of the program Windows uses for this file type, or ''."""
    if not IS_WINDOWS:
        return ""
    import ctypes
    size = ctypes.c_ulong(1024)
    buf = ctypes.create_unicode_buffer(size.value)
    # ASSOCF_NONE, ASSOCSTR_EXECUTABLE
    hr = ctypes.windll.shlwapi.AssocQueryStringW(0, 2, ext, None, buf, ctypes.byref(size))
    return buf.value if hr == 0 else ""


def pdf_command(program, path, page):
    """Command line that opens the PDF at a page, or None if the program
    is not one we know how to tell."""
    name = ntpath.basename(program).lower()
    if name in ("msedge.exe", "chrome.exe", "brave.exe", "firefox.exe", "opera.exe",
                "vivaldi.exe"):
        return [program, pathlib.Path(path).as_uri() + f"#page={page}"]
    if name in ("acrobat.exe", "acrord32.exe", "pdfxedit.exe", "pdfxcview.exe"):
        return [program, "/A", f"page={page}", path]
    if name in ("foxitpdfreader.exe", "foxitreader.exe", "foxitpdfeditor.exe"):
        return [program, path, "/A", f"page={page}"]
    if name == "sumatrapdf.exe":
        return [program, "-page", str(page), path]
    return None


def open_pdf(path, page):
    cmd = pdf_command(default_program(".pdf"), path, page) if page > 1 else None
    if cmd:
        subprocess.Popen(cmd)
    else:
        open_plain(path)
    return page


# ------------------------------------------------------------ Word
# The path and the text to find are passed in environment variables, so
# nothing from a document is ever part of the command itself.
_WORD_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
  try { $w = [Runtime.InteropServices.Marshal]::GetActiveObject('Word.Application') }
  catch { $w = New-Object -ComObject Word.Application }
  $w.Visible = $true
  $d = $w.Documents.Open($env:MECHAPES_PATH)
  $d.Activate()
  $w.Activate()
  $s = $d.ActiveWindow.Selection
  [void]$s.HomeKey(6)
  $found = $false
  foreach ($t in @($env:MECHAPES_FIND1, $env:MECHAPES_FIND2, $env:MECHAPES_FIND3)) {
    if ($t -and -not $found) {
      $s.Find.ClearFormatting()
      $s.Find.Forward = $true
      $s.Find.MatchWildcards = $false
      $found = $s.Find.Execute($t)
    }
  }
} catch { Invoke-Item -LiteralPath $env:MECHAPES_PATH }
"""


def find_strings(text, start, end, first_word_end):
    """Things for Word to look for, from the most exact to the least: the
    passage (as much of it as is safe to search for), its first few words,
    and only its first word."""
    passage = text[start:max(end, start + 60)]
    passage = _ONE_LINE_RE.split(passage)[0]      # Word cannot search across these
    passage = passage[:200].rstrip()
    few = " ".join(passage.split(" ")[:3])
    word = text[start:first_word_end]
    esc = lambda s: s.replace("^", "^^")  # noqa: E731 - ^ is special in Word's search
    return esc(passage), esc(few), esc(word)


def open_word(path, find1, find2, find3=""):
    env = dict(os.environ, MECHAPES_PATH=path, MECHAPES_FIND1=find1, MECHAPES_FIND2=find2,
               MECHAPES_FIND3=find3)
    subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
         "-Command", _WORD_SCRIPT],
        env=env, creationflags=0x08000000)  # CREATE_NO_WINDOW


# ------------------------------------------------------------ OneNote
# OneNote (the desktop program) is asked for its pages, the page that holds
# the passage is found, and OneNote jumps to that page and paragraph.
# Pages of the section with the same name as the file are checked first.
_ONENOTE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
  $one = New-Object -ComObject OneNote.Application
  $h = ''
  $one.GetHierarchy('', 4, [ref]$h)
  $doc = [xml]$h
  $ns = New-Object Xml.XmlNamespaceManager($doc.NameTable)
  $ns.AddNamespace('one', $doc.DocumentElement.NamespaceURI)
  $pages = @($doc.SelectNodes('//one:Section[not(@isInRecycleBin="true")]/one:Page', $ns))
  $same = @($pages | Where-Object { $_.ParentNode.name -eq $env:MECHAPES_SECTION })
  $other = @($pages | Where-Object { $_.ParentNode.name -ne $env:MECHAPES_SECTION })
  $want = ($env:MECHAPES_FIND1 -replace '\s+', ' ').Trim()
  $found = $false
  $checked = 0
  foreach ($p in ($same + $other)) {
    $checked++
    if ($checked -gt 4000) { break }
    $c = ''
    try { $one.GetPageContent($p.ID, [ref]$c, 0) } catch { continue }
    $px = [xml]$c
    $pns = New-Object Xml.XmlNamespaceManager($px.NameTable)
    $pns.AddNamespace('one', $px.DocumentElement.NamespaceURI)
    foreach ($t in $px.SelectNodes('//one:T', $pns)) {
      $text = [System.Net.WebUtility]::HtmlDecode(($t.InnerText -replace '<[^>]+>', ''))
      $text = ($text -replace '\s+', ' ')
      if ($text.Contains($want)) {
        $oid = $t.ParentNode.GetAttribute('objectID')
        try { $one.NavigateTo($p.ID, $oid, $false) } catch { $one.NavigateTo($p.ID) }
        $found = $true
        break
      }
    }
    if ($found) { break }
  }
  if (-not $found) { Invoke-Item -LiteralPath $env:MECHAPES_PATH }
} catch { Invoke-Item -LiteralPath $env:MECHAPES_PATH }
"""


def onenote_section_name(path):
    """Name of the section a .one file holds. Backup copies are named like
    'Notes.one (On 11-12-2026).one'."""
    name = ntpath.basename(path)
    if name.lower().endswith(".one"):
        name = name[:-4]
    cut = name.lower().rfind(".one (")
    if cut != -1 and name.endswith(")"):
        name = name[:cut]
    return name


def open_onenote(path, find1):
    env = dict(os.environ, MECHAPES_PATH=path, MECHAPES_FIND1=find1,
               MECHAPES_SECTION=onenote_section_name(path))
    subprocess.Popen(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
         "-Command", _ONENOTE_SCRIPT],
        env=env, creationflags=0x08000000)  # CREATE_NO_WINDOW


# ------------------------------------------------------------ entry point
def open_at(path, text, starts, ends, match):
    """Open `path` at the match (a tuple of word positions), if we know how.
    Returns a short note for the status line, or ''."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if match and text:
            start, end = starts[match[0]], ends[match[-1]]
            if ext == ".pdf":
                page = open_pdf(path, pdf_page(path, text, start))
                return f"עמוד {page}" if page > 1 else ""
            if ext in WORD_EXT and IS_WINDOWS:
                open_word(path, *find_strings(text, start, end, ends[match[0]]))
                return "נפתח ב-Word במקום שנמצא"
            if ext == ".one" and IS_WINDOWS:
                # a short passage: less chance that formatting breaks the match
                passage = text[start:max(end, start + 40)]
                passage = _ONE_LINE_RE.split(passage)[0][:80].strip()
                open_onenote(path, passage)
                return "מחפש את הדף ב-OneNote… (במחברת גדולה זה יכול לקחת זמן)"
    except Exception:  # noqa: BLE001 - whatever failed, still open the file
        pass
    open_plain(path)
    return ""
