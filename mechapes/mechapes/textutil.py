"""Tokenizing and normalizing text (Hebrew-aware)."""
import re
import unicodedata
from array import array

# Hebrew points and cantillation marks (but not the punctuation inside the
# same Unicode block: maqaf U+05BE, paseq U+05C0, sof pasuq U+05C3,
# nun hafukha U+05C6).
_MARKS = "\u0591-\u05BD\u05BF\u05C1\u05C2\u05C4\u05C5\u05C7"
# Quote-like characters that may appear inside a word: רמב"ם, ז'
_INNER_QUOTES = "'\"\u05F3\u05F4\u2019\u201D"

TOKEN_RE = re.compile(
    rf"[\w{_MARKS}]+(?:[{_INNER_QUOTES}][\w{_MARKS}]+)*", re.UNICODE
)
_STRIP_RE = re.compile(rf"[{_MARKS}{_INNER_QUOTES}_]")

HEB_PREFIX_LETTERS = "והבכלמש"
MAX_PREFIX_LEN = 3
MAX_TOKEN_LEN = 60


# Invisible characters that would otherwise split or glue words:
# zero-width space/joiners, LRM/RLM, bidi embeddings/isolates, soft hyphen, BOM
_INVISIBLE_RE = re.compile("[\u200B-\u200F\u202A-\u202E\u2066-\u2069\u00AD\uFEFF]")


def clean_text(text: str) -> str:
    """Unicode-normalize extracted text (ligatures, Hebrew presentation
    forms) and drop invisible formatting characters."""
    text = _INVISIBLE_RE.sub("", text.replace("\x00", ""))
    return unicodedata.normalize("NFKC", text)


def normalize_word(word: str) -> str:
    """Lower-case, remove niqqud/cantillation and inner quote marks."""
    return _STRIP_RE.sub("", word).lower()


def tokenize(text: str):
    """Return (terms, starts, ends): normalized words and their char offsets."""
    terms = []
    starts = array("I")
    ends = array("I")
    for m in TOKEN_RE.finditer(text):
        t = normalize_word(m.group())
        if not t or len(t) > MAX_TOKEN_LEN:
            continue
        terms.append(t)
        starts.append(m.start())
        ends.append(m.end())
    return terms, starts, ends


def is_hebrew_word(word: str) -> bool:
    return bool(word) and all("א" <= c <= "ת" for c in word)


def strip_prefix_ok(term: str, base_len: int) -> bool:
    """True if term = (0..3 Hebrew prefix letters) + something of base_len."""
    plen = len(term) - base_len
    if plen < 0 or plen > MAX_PREFIX_LEN:
        return False
    return all(c in HEB_PREFIX_LETTERS for c in term[:plen])


def prefix_variants(word: str):
    """All forms of a Hebrew word with up to 3 prefix letters (והבכלמש)."""
    out = [word]
    level = [""]
    for _ in range(MAX_PREFIX_LEN):
        level = [p + c for p in level for c in HEB_PREFIX_LETTERS]
        out.extend(p + word for p in level)
    return out


_FINALS_START = set("ךםןףץ")


def fix_reversed_hebrew(text: str) -> str:
    """Some PDFs store Hebrew in visual (reversed) order. Detect that by
    counting words that *start* with a final letter (impossible in normal
    Hebrew) and, if so, reverse each line."""
    words = re.findall(r"[\u05D0-\u05EA]{2,}", text)
    if len(words) < 5:
        return text
    starts_final = sum(1 for w in words if w[0] in _FINALS_START)
    ends_final = sum(1 for w in words if w[-1] in _FINALS_START)
    if starts_final > ends_final and starts_final >= 3:
        return "\n".join(_reverse_line(line) for line in text.split("\n"))
    return text


_LTR_RUN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.,:/%\-]*[A-Za-z0-9]|[A-Za-z0-9]")


def _reverse_line(line):
    # Reverse the line, then put Latin words and numbers back in order.
    return _LTR_RUN_RE.sub(lambda m: m.group()[::-1], line[::-1])


# ------------------------------------------------------------ suffixes
_FINAL_TO_REGULAR = {"ך": "כ", "ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ"}
# Plural, possessive and similar endings
_SUFFIXES = ("ים", "ות", "י", "ו", "ה", "ך", "ם", "ן", "נו", "כם", "כן", "הם", "הן",
             "יו", "יה", "יך", "ינו", "יכם", "יהם", "יהן", "ית", "יות", "יים", "תי")
# For words ending in ה (תורה -> תורות, תורתו ...)
_HE_SUFFIXES = ("ות", "ת", "תו", "תי", "תך", "תה", "תם", "תן", "תנו", "תכם", "תיים")


def suffix_variants(word: str):
    """The word itself plus its common endings: ספר -> ספרים, ספרו, ספרי ..."""
    if len(word) < 2:
        return [word]
    stem = word[:-1] + _FINAL_TO_REGULAR.get(word[-1], word[-1])
    out = [word] + [stem + s for s in _SUFFIXES]
    if word.endswith("ה") and len(word) > 2:
        out += [word[:-1] + s for s in _HE_SUFFIXES]
    return out


def skeleton(word: str) -> str:
    """Spelling-insensitive form: drop ו and י inside the word, so that
    שלחן = שולחן and דבור = דיבור (the first and last letters are kept)."""
    if len(word) < 3:
        return word
    return word[0] + word[1:-1].replace("ו", "").replace("י", "") + word[-1]
