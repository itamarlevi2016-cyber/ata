"""Right-to-left text, worked out by us.

Tk does not lay out Hebrew: it hands each piece of text to Windows, which
reorders the letters inside that piece only, always as if the line were a
left-to-right one. A line that is drawn in several pieces (because part of
it is highlighted) or that mixes Hebrew with English, numbers and
punctuation comes out in a confused order.

So the order of every line is computed here, with a simplified form of the
Unicode bidirectional algorithm, and the line is given to Tk already in
screen order, marked so that Windows leaves it alone (see `LRO`).
"""
import unicodedata

LRO = "‭"   # "left-to-right override": draw the following exactly as given
PDF = "‬"   # end of the override

_MIRROR = {"(": ")", ")": "(", "[": "]", "]": "[", "{": "}", "}": "{",
           "<": ">", ">": "<", "«": "»", "»": "«"}
_NUM_SEP = ".,:/-+"


def _kind(c):
    if "א" <= c <= "ת" or "יִ" <= c <= "ﭏ" or c in "־׀׃׆":
        return "R"
    if "֑" <= c <= "ׇ":
        return "M"   # Hebrew points and accents: belong to the letter before
    if c.isdigit():
        return "EN"
    if c.isalpha():
        return "L"
    if unicodedata.category(c) in ("Mn", "Me") or c == "\u200d":
        return "M"   # any other mark, and the joiner inside emoji
    if c == "\u200f":
        return "R"   # right-to-left mark
    if c == "\u200e":
        return "L"   # left-to-right mark
    return "N"


_CONTROLS = dict.fromkeys(map(ord, "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))


def strip_controls(text):
    """Remove direction-control characters that came with the text (in a
    file name, say); they would break the marking we add ourselves."""
    return text.translate(_CONTROLS)


def is_rtl_paragraph(text):
    """True if the first letter of the text is Hebrew."""
    for c in text:
        k = _kind(c)
        if k == "R":
            return True
        if k == "L":
            return False
    return False


def bidi_levels(text, rtl=False):
    """Direction level of every character. Even = left-to-right, odd =
    right-to-left. `rtl` is the direction of the line as a whole."""
    base = "R" if rtl else "L"
    kinds = [_kind(c) for c in text]
    n = len(kinds)
    # marks take the kind of the character they sit on
    for i in range(n):
        if kinds[i] == "M":
            kinds[i] = kinds[i - 1] if i else "N"
    # one separator between two digits belongs to the number: 1.5, 12-13
    for i in range(1, n - 1):
        if kinds[i] == "N" and text[i] in _NUM_SEP and kinds[i - 1] == kinds[i + 1] == "EN":
            kinds[i] = "EN"
    # a percent or currency sign next to a number belongs to it: 50%, ₪100
    for i in range(n):
        if kinds[i] == "N" and unicodedata.bidirectional(text[i]) == "ET":
            j = i
            while j < n and kinds[j] == "N" and unicodedata.bidirectional(text[j]) == "ET":
                j += 1
            if (i and kinds[i - 1] == "EN") or (j < n and kinds[j] == "EN"):
                for k in range(i, j):
                    kinds[k] = "EN"
    # numbers continue the direction of the last letter before them
    strong = base
    for i, k in enumerate(kinds):
        if k in ("L", "R"):
            strong = k
        elif k == "EN" and strong == "L":
            kinds[i] = "L"
    # spaces and punctuation take the direction of both neighbours when
    # these agree (a number counts as Hebrew here); otherwise the line's
    i = 0
    while i < n:
        if kinds[i] != "N":
            i += 1
            continue
        j = i
        while j < n and kinds[j] == "N":
            j += 1
        before = kinds[i - 1] if i else base
        after = kinds[j] if j < n else base
        before = "R" if before in ("R", "EN") else "L"
        after = "R" if after in ("R", "EN") else "L"
        for k in range(i, j):
            kinds[k] = before if before == after else base
        i = j
    if rtl:
        return [{"R": 1, "L": 2, "EN": 2}[k] for k in kinds]
    return [{"L": 0, "R": 1, "EN": 2}[k] for k in kinds]


def visual_order(levels):
    """Indexes of the characters in the order they appear on screen,
    from left to right."""
    order = list(range(len(levels)))
    if not levels:
        return order
    for level in range(max(levels), 0, -1):
        i = 0
        while i < len(order):
            if levels[order[i]] >= level:
                j = i
                while j < len(order) and levels[order[j]] >= level:
                    j += 1
                order[i:j] = reversed(order[i:j])
                i = j
            else:
                i += 1
    return order


def _simple_rtl(text):
    """Only Hebrew letters and marks, spaces and plain punctuation?"""
    for c in text:
        if c.isascii():
            if c.isalnum():
                return False
        elif not ("֑" <= c <= "״"):
            return False
    return True


def to_visual(text, rtl):
    """The line as it should look on screen, left to right.
    Returns (string, order): order[k] is the position in `text` of the
    k-th character of the string."""
    n = len(text)
    if rtl and _simple_rtl(text):          # fast path: everything is right-to-left
        order = list(range(n - 1, -1, -1))
        levels = None
    else:
        levels = bidi_levels(text, rtl)
        order = visual_order(levels)
    # a mark must stay after its letter: in reversed runs it ended up before
    out = []
    i = 0
    while i < n:
        j = i
        while j < n and _kind(text[order[j]]) == "M":
            j += 1
        if j > i and j < n and (levels is None or levels[order[j]] % 2):
            out.append(order[j])
            out.extend(reversed(order[i:j]))
            i = j + 1
        else:
            out.append(order[i])
            i += 1
    chars = []
    for k in out:
        c = text[k]
        if c in _MIRROR and (levels is None or levels[k] % 2):
            c = _MIRROR[c]                 # brackets face the other way in Hebrew
        chars.append(c)
    return "".join(chars), out


def cursor_offsets(text, measure):
    """Horizontal offset (from the left edge of the text) of the cursor for
    every position 0..len(text), for text that Windows draws as one piece
    of a left-to-right line. `measure(s)` gives the width of a string."""
    n = len(text)
    if not n:
        return [0]
    levels = bidi_levels(text)
    order = visual_order(levels)
    # each letter is measured once (measuring every prefix gets slow on long text)
    edge, widths = [0], {}
    for i in order:
        c = text[i]
        if c not in widths:
            widths[c] = measure(c)
        edge.append(edge[-1] + widths[c])
    slot = {logical: k for k, logical in enumerate(order)}
    out = []
    for i in range(n + 1):
        if i == 0:   # before the first character: its leading edge
            k = slot[0]
            out.append(edge[k + 1] if levels[0] % 2 else edge[k])
        else:        # after character i-1: its trailing edge
            k = slot[i - 1]
            out.append(edge[k] if levels[i - 1] % 2 else edge[k + 1])
    return out
