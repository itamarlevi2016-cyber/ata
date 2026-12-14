"""A one-line text box that behaves correctly with Hebrew.

Tk shows Hebrew in the right order (Windows reorders the letters when it
draws them), but Tk itself believes the text runs left to right. So its own
cursor is drawn at the wrong end, and a click at the end of a Hebrew word
puts the cursor at the beginning, where Backspace has nothing to delete.

RtlEntry keeps the text as it is and takes over the cursor: it works out
where every letter is really drawn, draws its own cursor there, and maps
clicks and arrow keys to the right place in the text.
"""
import sys
import tkinter as tk
from tkinter import font as tkfont

from .bidi import bidi_levels, cursor_offsets


IS_WINDOWS = sys.platform.startswith("win")


def ctrl_key(event):
    """Which letter was pressed with Ctrl, whatever the keyboard language.
    (With a Hebrew layout Tk reports Ctrl+C as Ctrl+ב, so the usual
    shortcuts never fire. The key's position on the keyboard is the same.)"""
    if IS_WINDOWS and 65 <= event.keycode <= 90:
        return chr(event.keycode).lower()
    return event.keysym.lower()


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
        self.bind("<Control-KeyPress>", self._ctrl)
        self.bind("<Button-3>", self._menu)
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
    def _has_focus(self):
        # (focus_get() fails while a drop-down list is open)
        try:
            return str(self.tk.call("focus")) == str(self)
        except tk.TclError:
            return False

    def _too_long(self):
        """Text wider than the box: Tk scrolls it in its own way, so there
        we fall back to Tk's own cursor."""
        return self._font.measure(self.get()) > self.winfo_width() - 12

    def _refresh(self, _e=None):
        long_text = self._too_long()
        self.configure(insertbackground="#000000" if long_text else self.cget("background"))
        if not self._has_focus() or long_text:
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
        if not self._has_focus():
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
        if self._too_long():
            self.after_idle(self._refresh)
            return None            # Tk's own handling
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
        if self._too_long():
            return None            # Tk's own handling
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

    # -- clipboard
    def _ctrl(self, event):
        action = {"a": self._select_all, "c": self.copy, "x": self.cut,
                  "v": self.paste}.get(ctrl_key(event))
        if action:
            action()
            return "break"
        return None

    def _selected(self):
        if self.selection_present():
            return self.index("sel.first"), self.index("sel.last")
        return None

    def copy(self):
        """Copy the selection, or the whole line if nothing is selected."""
        sel = self._selected()
        text = self.get()[sel[0]:sel[1]] if sel else self.get()
        if text:
            self.clipboard_clear()
            self.clipboard_append(text)

    def cut(self):
        self.copy()
        sel = self._selected()
        self.delete(*(sel or (0, "end")))
        self._refresh()

    def paste(self):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            return
        text = " ".join(text.split())[:500]   # one line, single spaces, sane length
        sel = self._selected()
        if sel:
            self.delete(*sel)
            self.icursor(sel[0])
        self.insert("insert", text)
        self._refresh()

    def _menu(self, event):
        self.focus_set()
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="גזור", command=self.cut)
        m.add_command(label="העתק", command=self.copy)
        m.add_command(label="הדבק", command=self.paste)
        m.add_separator()
        m.add_command(label="בחר הכל", command=self._select_all)
        m.tk_popup(event.x_root, event.y_root)
        return "break"
