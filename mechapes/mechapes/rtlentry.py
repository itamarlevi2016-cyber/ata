"""A one-line text box that behaves correctly with Hebrew.

Tk shows Hebrew in the right order (Windows reorders the letters when it
draws them), but Tk itself believes the text runs left to right. So its own
cursor is drawn at the wrong end, and a click at the end of a Hebrew word
puts the cursor at the beginning, where Backspace has nothing to delete.

RtlEntry keeps the text as it is and takes over the cursor: it works out
where every letter is really drawn, draws its own cursor there, and maps
clicks and arrow keys to the right place in the text.
"""
import tkinter as tk
from tkinter import font as tkfont


def _kind(c):
    if "֐" <= c <= "׿" or "יִ" <= c <= "ﭏ":
        return "R"
    if c.isdigit():
        return "EN"
    if c.isalpha():
        return "L"
    return "N"


def bidi_levels(text):
    """Direction level of every character (0 = left-to-right, 1 = Hebrew,
    2 = a number inside Hebrew), for a line whose base direction is
    left-to-right. That is how Windows draws the text of a Tk widget.
    A simplified form of the Unicode bidirectional algorithm."""
    kinds = [_kind(c) for c in text]
    n = len(kinds)
    # one separator between two digits belongs to the number: 1.5, 12-13
    for i in range(1, n - 1):
        if kinds[i] == "N" and text[i] in ".,:/-+" and kinds[i - 1] == kinds[i + 1] == "EN":
            kinds[i] = "EN"
    # numbers continue the direction of the last letter before them
    strong = "L"
    for i, k in enumerate(kinds):
        if k in ("L", "R"):
            strong = k
        elif k == "EN" and strong == "L":
            kinds[i] = "L"
    # spaces and punctuation take the direction of both neighbours when
    # these agree (a number counts as Hebrew here); otherwise left-to-right
    i = 0
    while i < n:
        if kinds[i] != "N":
            i += 1
            continue
        j = i
        while j < n and kinds[j] == "N":
            j += 1
        before = kinds[i - 1] if i else "L"
        after = kinds[j] if j < n else "L"
        before = "R" if before in ("R", "EN") else "L"
        after = "R" if after in ("R", "EN") else "L"
        for k in range(i, j):
            kinds[k] = "R" if before == after == "R" else "L"
        i = j
    return [{"L": 0, "R": 1, "EN": 2}[k] for k in kinds]


def visual_order(levels):
    """Indexes of the characters in the order they appear on screen,
    from left to right."""
    order = list(range(len(levels)))
    for level in range(max(levels, default=0), 0, -1):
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


def cursor_offsets(text, measure):
    """Horizontal offset (from the left edge of the text) of the cursor for
    every position 0..len(text). `measure(s)` gives the width of a string."""
    n = len(text)
    if not n:
        return [0]
    levels = bidi_levels(text)
    order = visual_order(levels)
    visual = "".join(text[i] for i in order)
    edge = [measure(visual[:k]) for k in range(n + 1)]   # edges between drawn letters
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


class RtlEntry(tk.Entry):
    def __init__(self, master, **kw):
        kw.setdefault("justify", "right")
        kw.setdefault("relief", "solid")
        kw.setdefault("bd", 1)
        kw.setdefault("highlightthickness", 1)
        kw.setdefault("highlightcolor", "#0067c0")
        kw.setdefault("highlightbackground", "#c8c8c8")
        super().__init__(master, **kw)
        # hide Tk's own cursor (it is drawn in the wrong place for Hebrew)
        self.configure(insertbackground=self.cget("background"), insertwidth=1)
        self._font = tkfont.Font(font=self.cget("font"))
        self._caret = tk.Frame(self, width=2, background="#000000", cursor="xterm")
        self._blink = None
        self._on = False
        for seq in ("<KeyRelease>", "<FocusIn>", "<Configure>", "<ButtonRelease-1>"):
            self.bind(seq, self._refresh, add="+")
        self.bind("<FocusOut>", self._focus_out, add="+")
        self.bind("<Button-1>", self._click)
        self.bind("<B1-Motion>", lambda e: "break")       # no partial selection
        self.bind("<Double-Button-1>", self._select_all)
        self.bind("<Triple-Button-1>", self._select_all)
        self.bind("<Control-a>", self._select_all)
        self.bind("<Control-A>", self._select_all)
        self.bind("<Left>", lambda e: self._step(-1))
        self.bind("<Right>", lambda e: self._step(1))
        for seq in ("<Shift-Left>", "<Shift-Right>", "<Control-Left>", "<Control-Right>",
                    "<Shift-Control-Left>", "<Shift-Control-Right>"):
            self.bind(seq, lambda e: "break")
        var = kw.get("textvariable")
        if var is not None:
            var.trace_add("write", lambda *_: self.after_idle(self._refresh))

    # -- geometry
    def _offsets(self):
        return cursor_offsets(self.get(), self._font.measure)

    def _text_left(self):
        """x of the left edge of the drawn text."""
        text = self.get()
        if text:
            try:
                # (tkinter's own .bbox() is the grid one, so call the widget's)
                return int(self.tk.splitlist(self.tk.call(self._w, "bbox", 0))[0])
            except (tk.TclError, ValueError, IndexError):
                pass
        inset = int(self.cget("bd")) + int(self.cget("highlightthickness")) + 1
        if self.cget("justify") == "right":
            return self.winfo_width() - inset - self._font.measure(text) - 1
        return inset

    # -- cursor
    def _refresh(self, _e=None):
        if self.focus_get() is not self:
            self._caret.place_forget()
            return
        offsets = self._offsets()
        i = min(self.index("insert"), len(offsets) - 1)
        x = self._text_left() + offsets[i]
        h = self._font.metrics("linespace")
        y = max(1, (self.winfo_height() - h) // 2)
        # sit just outside the letter the cursor follows: to its left for a
        # Hebrew letter, to its right for a Latin one
        text = self.get()
        after_hebrew = bool(text) and bidi_levels(text)[max(i - 1, 0)] % 2 == 1
        x = min(max(x - (3 if after_hebrew and i else 1), 1), self.winfo_width() - 3)
        self._caret.place(x=x, y=y, width=2, height=h)
        self._on = True
        self._caret.configure(background="#000000")
        if self._blink:
            self.after_cancel(self._blink)
        self._blink = self.after(600, self._tick)

    def _tick(self):
        self._blink = None
        if self.focus_get() is not self:
            return
        self._on = not self._on
        self._caret.configure(background="#000000" if self._on else self.cget("background"))
        self._blink = self.after(600 if self._on else 400, self._tick)

    def _focus_out(self, _e=None):
        if self._blink:
            self.after_cancel(self._blink)
            self._blink = None
        self._caret.place_forget()

    # -- mouse and keys
    def _click(self, event):
        self.focus_set()
        self.selection_clear()
        offsets = self._offsets()
        x = event.x - self._text_left()
        best = min(range(len(offsets)), key=lambda i: (abs(offsets[i] - x), i))
        self.icursor(best)
        self._refresh()
        return "break"

    def _step(self, direction):
        """Move the cursor one place to the left (-1) or right (+1) on screen."""
        self.selection_clear()
        offsets = self._offsets()
        cur = offsets[min(self.index("insert"), len(offsets) - 1)]
        if direction < 0:
            cands = [(cur - o, i) for i, o in enumerate(offsets) if o < cur]
        else:
            cands = [(o - cur, i) for i, o in enumerate(offsets) if o > cur]
        if cands:
            self.icursor(min(cands)[1])
        self._refresh()
        return "break"

    def _select_all(self, _e=None):
        self.selection_range(0, "end")
        self.icursor("end")
        self._refresh()
        return "break"
