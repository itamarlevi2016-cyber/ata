"""Tkinter user interface (Hebrew). Laid out like a classic file-search
tool: one search box, a results list, a preview of the matching passages."""
import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

from . import __version__
from . import opener
from . import search as se
from .extract import TYPE_GROUPS
from .bidi import LRO, PDF, is_rtl_paragraph, strip_controls, to_visual
from .rtlentry import RtlEntry, ctrl_key
from .index import (Indexer, add_folder, computer_roots, connect, load_file_text,
                    onenote_folders, remove_folder)

APP_NAME = "מחפש"
HELP_TEXT = """איך מחפשים

מקלידים מילים בשורת החיפוש, והתוצאות מופיעות תוך כדי הקלדה.

סוג החיפוש (בשורה שמתחת לשורת החיפוש):
• מילים קרובות (בדילוג): המילים מופיעות קרוב זו לזו, עם עד N מילים
   בין מילה למילה. "לפי הסדר" דורש את הסדר שבו הקלדתם.
• בכל מקום בקובץ: כל המילים מופיעות בקובץ, לא משנה היכן.
• צירוף מדויק: המילים צמודות, בסדר שהוקלד.

סימנים מיוחדים:
   *      כל רצף אותיות.  לדוגמה:  ירושל*
   ?      אות אחת בדיוק.   לדוגמה:  כ?ב
   |      אחת מכמה אפשרויות (בלי רווח).  לדוגמה:  משה|אהרן
   -מילה  קבצים שהמילה לא מופיעה בהם.  לדוגמה:  -טיוטה

תיבות הסימון שמתחת:
• אותיות שימוש: "ספר" ימצא גם "והספר", "בספר", "שבספר".
• סיומות: "ספר" ימצא גם "ספרים", "ספרו", "ספרי".
• כתיב מלא/חסר: "שלחן" ימצא גם "שולחן". עלול להביא גם מילים אחרות
   שנבדלות רק ב-ו' או ב-י' (כמו "שיר" ו"שר").
• גם בשמות קבצים: מוצא גם קבצים שהמילים מופיעות בשם שלהם.
ניקוד, טעמים וגרשיים לא משנים:  רמב"ם = רמבם.

אזור התצוגה שלמטה: "קטעים" מציג את המקומות שנמצאו בקובץ, "המסמך המלא"
מציג את כל המסמך עם מעבר בין ההתאמות (הבא / הקודם, או F4),
ו"כל התוצאות" מציג קטעים מכל הקבצים ברצף.

העתקה מאזור התצוגה: גוררים על כמה שורות ולוחצים Ctrl+C (או לחיצה ימנית).
הבחירה היא לפי שורות שלמות.

"חפש ב": אפשר לחפש בכל המאגר, או להתמקד בתיקייה אחת (הכפתור "…").
"סוג הקובץ": אפשר להגביל את החיפוש ל-Word, PDF, OneNote ועוד.
מקשים: Esc מנקה את החיפוש, F5 מעדכן את המאגר, Ctrl+F חוזר לשורת החיפוש.
לחיצה כפולה על תוצאה פותחת את הקובץ. לחיצה ימנית: אפשרויות נוספות.
"""

MODE_LABELS = [(se.MODE_NEAR, "מילים קרובות (בדילוג)"),
               (se.MODE_ALL, "בכל מקום בקובץ"),
               (se.MODE_PHRASE, "צירוף מדויק")]
ALL_PLACES = "כל התיקיות"
ALL_TYPES = "כל הסוגים"
ADD_COMPUTER = "➕ הוסף את כל המחשב…"
TYPE_COLORS = {"Word": "#1a4fa0", "PDF": "#a01a1a", "Excel": "#1a7a3a",
               "PowerPoint": "#b8560f", "דואר": "#6a3fa0", "OneNote": "#7719aa"}


_ONE_LINE_RE = re.compile(r"[\r\n\t\f\x0b]")
_WORDS_RE = re.compile(r"\S+\s*|\s+")


def screen(text):
    """Text for a label, in the order it should be read on screen. Windows
    draws a label as a left-to-right line, which misplaces numbers and
    punctuation in Hebrew sentences; this fixes the order line by line."""
    out = []
    for line in strip_controls(str(text)).split("\n"):
        if is_rtl_paragraph(line):
            line = LRO + to_visual(line, True)[0] + PDF
        out.append(line)
    return "\n".join(out)


def screen_path(path):
    """A folder path for a label: the folders stay in their order (drive
    first), and each Hebrew folder name reads correctly."""
    parts = re.split(r"([\\/])", strip_controls(path))
    return LRO + "".join(to_visual(p, True)[0] if is_rtl_paragraph(p) else p
                         for p in parts) + PDF


def single_instance():
    """Windows: False if the program is already running."""
    if not sys.platform.startswith("win"):
        return True
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, "MechapesSingleInstance")
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


# ------------------------------------------------------------ paths
def data_dir():
    """The index lives in %LOCALAPPDATA%\\Mechapes. For portable use (e.g. on a
    USB stick), create a folder named MechapesData next to the program."""
    base = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
            else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    portable = os.path.join(base, "MechapesData")
    if os.path.isdir(portable) and os.access(portable, os.W_OK):
        return portable
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share")
    d = os.path.join(root, "Mechapes")
    os.makedirs(d, exist_ok=True)
    return d


def open_path(path, select=False):
    try:
        if sys.platform.startswith("win"):
            if select:
                # one command string: explorer needs the quotes exactly like this
                subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
            else:
                os.startfile(path)  # noqa: S606 - opening the user's own file
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path] if select else ["open", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) if select else path])
    except OSError as e:
        messagebox.showerror(APP_NAME, f"לא ניתן לפתוח:\n{path}\n\n{e}")


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


# ------------------------------------------------------------ application
class App:
    def __init__(self, root):
        self.root = root
        self.dir = data_dir()
        # Older versions of the program used index.db. They do not know the
        # newer file types and would remove them from a shared index, so
        # this version keeps its own file (and takes over the old one once).
        self.db_path = os.path.join(self.dir, "index2.db")
        old = os.path.join(self.dir, "index.db")
        if not os.path.exists(self.db_path) and os.path.exists(old):
            try:
                for ext in ("", "-wal", "-shm"):
                    if os.path.exists(old + ext):
                        os.replace(old + ext, self.db_path + ext)
            except OSError:
                pass
        self.settings_path = os.path.join(self.dir, "settings.json")
        try:
            self.con = connect(self.db_path)
        except sqlite3.DatabaseError:
            # the index file is damaged: put it aside and start a new one
            for ext in ("", "-wal", "-shm"):
                if os.path.exists(self.db_path + ext):
                    os.replace(self.db_path + ext, self.db_path + ".damaged" + ext)
            self.con = connect(self.db_path)
            self.root.after(800, lambda: messagebox.showwarning(APP_NAME, (
                "קובץ המאגר היה פגום ולכן נוצר מאגר חדש.\n"
                "הקבצים ייקראו מחדש (תפריט \"תיקיות\").")))
        self.settings = self._load_settings()
        self.msgs = queue.Queue()
        self.index_thread = None
        self.rerun_pending = False
        self.pending_adds = []
        self.cancel_event = threading.Event()
        self.results = []
        self.current_query = None
        self.search_seq = 0
        self.typing_job = None
        self.folders_win = None
        self.recent_places = list(self.settings.get("recent_places", []))

        root.title(f"{APP_NAME} {__version__}")
        # A compact window in the middle of the screen (about 60% of it),
        # whatever the screen size or the Windows display scaling.
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w = min(sw - 40, max(900, int(sw * 0.62)))
        h = min(sh - 100, max(520, int(sh * 0.58)))
        default = f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 2 - 30)}"
        saved = self.settings.get("window", default)
        m = re.search(r"\+(-?\d+)\+(-?\d+)$", saved)
        if not m or not (-50 < int(m.group(1)) < sw - 100 and -50 < int(m.group(2)) < sh - 100):
            saved = default   # saved position is off the screen (e.g. another monitor)
        root.geometry(saved)
        root.minsize(820, 440)
        self._build_ui()
        self._build_menu()
        self.refresh_folders()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self.poll)
        if not self.folder_rows():
            root.after(300, self.welcome)
        elif self.auto_update.get():
            root.after(500, self.update_index)

    # ---------------- settings
    def _load_settings(self):
        try:
            with open(self.settings_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        s = {
            "window": self.root.geometry(),
            "mode": self.mode.get(), "gap": self._gap(),
            "ordered": self.ordered.get(), "prefixes": self.prefixes.get(),
            "auto_update": self.auto_update.get(),
            "show_preview": self.show_preview.get(),
            "suffixes": self.suffixes.get(), "spelling": self.spelling.get(),
            "in_names": self.in_names.get(), "view": self.view.get(),
            "recent_places": self.recent_places[:8],
        }
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    # ---------------- layout
    def _build_ui(self):
        st = self.settings
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        fam = "Segoe UI" if sys.platform.startswith("win") else "DejaVu Sans"
        self.root.option_add("*Font", (fam, 10))
        style.configure("Treeview", rowheight=24)

        self.mode = tk.StringVar(value=st.get("mode", se.MODE_NEAR))
        self.gap = tk.StringVar(value=str(st.get("gap", 5)))
        self.ordered = tk.BooleanVar(value=st.get("ordered", False))
        self.prefixes = tk.BooleanVar(value=st.get("prefixes", True))
        self.auto_update = tk.BooleanVar(value=st.get("auto_update", True))
        self.show_preview = tk.BooleanVar(value=st.get("show_preview", True))
        self.suffixes = tk.BooleanVar(value=st.get("suffixes", False))
        self.spelling = tk.BooleanVar(value=st.get("spelling", False))
        self.in_names = tk.BooleanVar(value=st.get("in_names", False))
        self.view = tk.StringVar(value=st.get("view", "snips"))

        # --- the search box (full width, like a search tool should be)
        bar = ttk.Frame(self.root, padding=(6, 6, 6, 3))
        bar.pack(fill="x")
        self.query = tk.StringVar()
        self.entry = RtlEntry(bar, textvariable=self.query, font=(fam, 13))
        self.entry.pack(fill="x", ipady=2)
        self.entry.bind("<Return>", lambda e: self.do_search())
        self.entry.bind("<Down>", lambda e: self._focus_results())
        self.entry.bind("<Escape>", lambda e: self.query.set(""))
        self.query.trace_add("write", self._on_typing)

        # --- one slim row of options
        opts = ttk.Frame(self.root, padding=(6, 0, 6, 4))
        opts.pack(fill="x")
        labels = [lbl for _, lbl in MODE_LABELS]
        self.mode_box = ttk.Combobox(opts, state="readonly", width=20, justify="right",
                                     values=labels)
        self.mode_box.set(dict(MODE_LABELS).get(self.mode.get(), labels[0]))
        self.mode_box.pack(side="right")
        self.mode_box.bind("<<ComboboxSelected>>", self._mode_picked)
        self.near_frame = ttk.Frame(opts)
        self.near_frame.pack(side="right", padx=(0, 6))
        ttk.Label(self.near_frame, text="עד").pack(side="right")
        self.gap_spin = ttk.Spinbox(self.near_frame, from_=0, to=500, width=4,
                                    textvariable=self.gap, justify="center",
                                    command=self._options_changed)
        self.gap_spin.pack(side="right", padx=3)
        self.gap_spin.bind("<KeyRelease>", lambda e: self._options_changed())
        ttk.Label(self.near_frame, text="מילים ביניהן").pack(side="right")
        ttk.Checkbutton(self.near_frame, text="לפי הסדר", variable=self.ordered,
                        command=self._options_changed).pack(side="right", padx=(0, 10))

        self.type_filter = ttk.Combobox(opts, state="readonly", width=12, justify="right",
                                        values=[ALL_TYPES] + list(TYPE_GROUPS))
        self.type_filter.current(0)
        self.type_filter.pack(side="left")
        self.type_filter.bind("<<ComboboxSelected>>", lambda e: self._options_changed())
        ttk.Button(opts, text="…", width=3, command=self.pick_place).pack(side="left", padx=(6, 2))
        self.place = ttk.Combobox(opts, state="readonly", width=20, justify="right")
        self.place.pack(side="left")
        self.place.bind("<<ComboboxSelected>>", self._place_picked)
        ttk.Label(opts, text="חפש ב:").pack(side="left", padx=(8, 3))

        # --- what else counts as a match
        more = ttk.Frame(self.root, padding=(6, 0, 6, 4))
        more.pack(fill="x")
        for text, var in (("אותיות שימוש (ו,ה,ב,כ,ל,מ,ש)", self.prefixes),
                          ("סיומות (ספר ← ספרים, ספרו)", self.suffixes),
                          ("כתיב מלא/חסר", self.spelling),
                          ("גם בשמות קבצים", self.in_names)):
            ttk.Checkbutton(more, text=text, variable=var,
                            command=self._options_changed).pack(side="right", padx=(0, 14))

        # --- status bar
        status = ttk.Frame(self.root, padding=(8, 3))
        status.pack(fill="x", side="bottom")
        self.status = ttk.Label(status, anchor="e")
        self.status.pack(side="right", fill="x", expand=True)
        self.progress = ttk.Progressbar(status, length=200, mode="determinate")
        self.cancel_btn = ttk.Button(status, text="עצור עדכון", command=self.cancel_index)

        # --- results + preview
        self.panes = ttk.PanedWindow(self.root, orient="vertical")
        self.panes.pack(fill="both", expand=True, padx=6)
        res_frame = ttk.Frame(self.panes)
        cols = ("modified", "size", "hits", "folder", "name")
        self.tree = ttk.Treeview(res_frame, columns=cols, show="headings", selectmode="browse")
        # Only the location column stretches, so the file name (rightmost)
        # always stays visible, even in a narrow window.
        heads = {"name": ("שם", 260, 110), "folder": ("מיקום", 180, 50),
                 "hits": ("התאמות", 60, 50), "size": ("גודל", 75, 60),
                 "modified": ("תאריך שינוי", 130, 100)}
        for c in cols:
            title, w, mw = heads[c]
            self.tree.heading(c, text=title, anchor="e", command=lambda c=c: self.sort_by(c))
            self.tree.column(c, width=w, minwidth=mw, anchor="e", stretch=False)
        self.tree.bind("<Configure>", self._fit_columns)
        for group, color in TYPE_COLORS.items():
            self.tree.tag_configure(group, foreground=color)
        ysb = ttk.Scrollbar(res_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        ysb.pack(side="left", fill="y")
        self.tree.pack(side="right", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.tree.bind("<Double-1>", lambda e: self.open_selected())
        self.tree.bind("<Return>", lambda e: self.open_selected())
        self.tree.bind("<Button-3>", self.on_right_click)
        self.hint = ttk.Label(res_frame, foreground="#777777", justify="center",
                              font=(fam, 11))
        self.panes.add(res_frame, weight=3)

        self.snip_frame = ttk.Frame(self.panes)
        head = ttk.Frame(self.snip_frame)
        head.pack(fill="x", pady=(3, 1))
        for value, text in (("snips", "קטעים"), ("doc", "המסמך המלא"),
                            ("all", "כל התוצאות")):
            ttk.Radiobutton(head, text=text, value=value, variable=self.view,
                            style="Toolbutton", command=self._view_changed).pack(side="right")
        self.nav = ttk.Frame(head)
        self.nav.pack(side="left")
        ttk.Button(self.nav, text="הבא ▼", width=7,
                   command=lambda: self._goto(self.nav_i + 1)).pack(side="left")
        ttk.Button(self.nav, text="▲ הקודם", width=8,
                   command=lambda: self._goto(self.nav_i - 1)).pack(side="left")
        self.nav_label = ttk.Label(self.nav, width=9, anchor="center")
        self.nav_label.pack(side="left")
        self.snip_title = ttk.Label(head, anchor="e", foreground="#555555")
        self.snip_title.pack(side="right", fill="x", expand=True, padx=8)
        self.snip = tk.Text(self.snip_frame, wrap="word", height=9, padx=8, pady=6,
                            font=(fam, 11), relief="flat", background="#fbfbf8")
        sb = ttk.Scrollbar(self.snip_frame, orient="vertical", command=self.snip.yview)
        self.snip.configure(yscrollcommand=sb.set)
        sb.pack(side="left", fill="y")
        self.snip.pack(side="right", fill="both", expand=True)
        # lines with highlights are wrapped by us (_wrap_segments); plain
        # paragraphs are wrapped by Tk
        self.font_norm = tkfont.Font(family=fam, size=11)
        self.font_bold = tkfont.Font(family=fam, size=11, weight="bold")
        self.snip.configure(wrap="none")   # every line is laid out by us
        self.snip.tag_configure("p", justify="right", font=self.font_norm,
                                lmargin1=4, rmargin=4, spacing1=2)
        self.snip.tag_configure("pl", justify="left", font=self.font_norm,
                                lmargin1=4, rmargin=4, spacing1=2)
        self.snip.tag_configure("linesel", background="#cfe3ff")
        self.line_text = {}                # line number -> its text, for copying
        self._sel = None
        for seq in ("<Button-1>", "<B1-Motion>", "<Shift-Button-1>"):
            self.snip.bind(seq, self._sel_mouse)
        for seq in ("<Double-Button-1>", "<Triple-Button-1>"):
            self.snip.bind(seq, lambda e: "break")
        self.snip.bind("<Button-3>", self._snip_menu)
        self.snip.bind("<Control-KeyPress>", self._snip_ctrl)
        self.snip.tag_configure("gap", font=(fam, 4))
        self.snip.bind("<Configure>", self._on_snip_resize)
        self.snip.tag_configure("hit", background="#ffe066", font=self.font_bold)
        self.snip.tag_configure("sep", foreground="#999999", justify="center")
        self.snip.tag_configure("cur", background="#ff9f1a")
        self.snip.tag_raise("hit", "linesel")
        self.snip.tag_raise("cur", "hit")
        self.snip.tag_configure("file", justify="right", foreground="#1a4fa0",
                                font=self.font_bold, spacing1=8)
        self.snip.tag_bind("file", "<Enter>", lambda e: self.snip.configure(cursor="hand2"))
        self.snip.tag_bind("file", "<Leave>", lambda e: self.snip.configure(cursor=""))
        self.nav_i, self.nav_tags, self._measure = 0, [], {}
        self.root.bind("<F4>", lambda e: self._goto(self.nav_i + 1))
        self.snip.configure(state="disabled")
        if self.show_preview.get():
            self.panes.add(self.snip_frame, weight=3)

        self.root.bind("<Control-KeyPress>", lambda e: self._focus_entry()
                       if ctrl_key(e) == "f" else None)
        self.root.bind("<F3>", lambda e: self._focus_entry())
        self.root.bind("<F5>", lambda e: self.update_index())
        self._mode_picked()
        self.entry.focus_set()

    def _build_menu(self):
        m = tk.Menu(self.root)
        f = tk.Menu(m, tearoff=0)
        f.add_command(label="פתח במקום שנמצא", accelerator="Enter", command=self.open_selected)
        f.add_command(label="פתח מההתחלה", command=lambda: self.open_selected(plain=True))
        f.add_command(label="פתח את התיקייה", command=lambda: self.open_selected(True))
        f.add_command(label="העתק נתיב", command=self.copy_path)
        f.add_separator()
        f.add_command(label="יציאה", command=self.on_close)
        m.add_cascade(label="קובץ", menu=f)

        s = tk.Menu(m, tearoff=0)
        for value, label in MODE_LABELS:
            s.add_radiobutton(label=label, value=value, variable=self.mode,
                              command=self._mode_from_menu)
        s.add_separator()
        s.add_checkbutton(label="לפי סדר המילים", variable=self.ordered,
                          command=self._options_changed)
        s.add_checkbutton(label="גם עם אותיות שימוש (והבכלמש)", variable=self.prefixes,
                          command=self._options_changed)
        s.add_checkbutton(label="גם עם סיומות (ספרים, ספרו)", variable=self.suffixes,
                          command=self._options_changed)
        s.add_checkbutton(label="כתיב מלא/חסר", variable=self.spelling,
                          command=self._options_changed)
        s.add_checkbutton(label="גם בשמות קבצים", variable=self.in_names,
                          command=self._options_changed)
        m.add_cascade(label="חיפוש", menu=s)

        d = tk.Menu(m, tearoff=0)
        d.add_command(label="ניהול תיקיות…", command=self.manage_folders)
        d.add_command(label="הוסף תיקייה…", command=self.add_folder)
        d.add_command(label="הוסף את כל המחשב", command=self.add_whole_computer)
        d.add_command(label="הוסף את מחברות OneNote", command=self.add_onenote)
        d.add_separator()
        d.add_command(label="עדכן את המאגר עכשיו", accelerator="F5", command=self.update_index)
        d.add_checkbutton(label="עדכן אוטומטית בכל פתיחה", variable=self.auto_update)
        d.add_command(label="קבצים שלא נקראו…", command=self.show_errors)
        m.add_cascade(label="תיקיות", menu=d)

        v = tk.Menu(m, tearoff=0)
        v.add_checkbutton(label="הצג את אזור התצוגה", variable=self.show_preview,
                          command=self._toggle_preview)
        v.add_separator()
        for value, text in (("snips", "קטעים מהקובץ"), ("doc", "המסמך המלא"),
                            ("all", "כל התוצאות ברצף")):
            v.add_radiobutton(label=text, value=value, variable=self.view,
                              command=self._view_changed)
        m.add_cascade(label="תצוגה", menu=v)

        h = tk.Menu(m, tearoff=0)
        h.add_command(label="איך מחפשים", accelerator="F1", command=self.show_help)
        h.add_command(label="אודות", command=lambda: messagebox.showinfo(
            APP_NAME, f"{APP_NAME} {__version__}\nחיפוש בתוך קבצים, במחשב בלבד.\n\n"
                      f"המאגר נשמר ב:\n{self.dir}"))
        m.add_cascade(label="עזרה", menu=h)
        self.root.configure(menu=m)
        self.root.bind("<F1>", lambda e: self.show_help())

    def _fit_columns(self, event):
        """Share the list's width between the columns so that none is cut
        off: the three narrow ones keep their size, name and location share
        the rest."""
        fixed = {"hits": 60, "size": 75, "modified": 130}
        rest = max(160, event.width - sum(fixed.values()) - 4)
        name = max(110, int(rest * 0.45))
        for col, w in fixed.items():
            self.tree.column(col, width=w)
        self.tree.column("name", width=name)
        self.tree.column("folder", width=max(50, rest - name))

    def _say(self, text):
        """Show a message in the status line."""
        self.status_text = text
        self.status.configure(text=screen(text))

    status_text = ""

    # ---------------- small UI helpers
    def _focus_entry(self):
        self.entry.focus_set()
        self.entry.select_range(0, "end")

    def _focus_results(self):
        kids = self.tree.get_children()
        if kids:
            self.tree.focus_set()
            if not self.tree.selection():
                self.tree.selection_set(kids[0])
                self.tree.focus(kids[0])

    def _gap(self):
        try:
            return max(0, min(500, int(self.gap.get())))
        except ValueError:
            return 5

    def _mode_picked(self, _e=None):
        label = self.mode_box.get()
        self.mode.set(next(v for v, lbl in MODE_LABELS if lbl == label))
        self._sync_mode()

    def _mode_from_menu(self):
        self.mode_box.set(dict(MODE_LABELS)[self.mode.get()])
        self._sync_mode()

    def _sync_mode(self):
        near = self.mode.get() == se.MODE_NEAR
        for w in self.near_frame.winfo_children():
            try:
                w.configure(state="normal" if near else "disabled")
            except tk.TclError:
                pass
        self._options_changed()

    def _options_changed(self):
        if self.query.get().strip():
            self.do_search(quiet=True)

    def _on_typing(self, *_):
        if self.typing_job:
            self.root.after_cancel(self.typing_job)
        text = self.query.get().strip()
        if len(text) < 2:
            self._drop_running_search()   # its results must not come back
            if not text:
                self._show_hint()
            return
        self.typing_job = self.root.after(350, lambda: self.do_search(quiet=True))

    def _drop_running_search(self):
        self.search_seq += 1
        old = getattr(self, "search_con", None)
        if old is not None:
            try:
                old.interrupt()
            except Exception:  # noqa: BLE001 - already closed
                pass

    def _toggle_preview(self):
        if self.show_preview.get():
            self.panes.add(self.snip_frame, weight=3)
            self.on_select()
        else:
            self.panes.forget(self.snip_frame)

    def _show_hint(self, text=None):
        """Message in the middle of the empty results list."""
        self.tree.delete(*self.tree.get_children())
        self.results = []
        self._clear_snip()
        if text is None:
            n = self.con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            roots = [p for _, p in self.folder_rows()]
            where = "החיפוש נעשה ב: " + " , ".join(roots[:4]) + (" …" if len(roots) > 4 else "")
            text = ("הקלידו מילים לחיפוש בתוך הקבצים\n\n" + where if n else
                    "המאגר ריק.\nבתפריט \"תיקיות\" אפשר להוסיף תיקייה או את כל המחשב.")
            self._say(f"{n:,} קבצים במאגר")
        self.hint.configure(text=screen(text))
        self.hint.place(relx=0.5, rely=0.4, anchor="center")

    # ---------------- folders
    def folder_rows(self):
        return self.con.execute("SELECT id, path FROM folders ORDER BY path").fetchall()

    def refresh_folders(self):
        roots = [p for _, p in self.folder_rows()]
        self.recent_places = [p for p in self.recent_places
                              if any((p + os.sep).lower().startswith(
                                  r.rstrip("\\/").lower() + os.sep) for r in roots)
                              and p not in roots]
        current = self.place.get()
        values = [ALL_PLACES] + roots + self.recent_places
        low = [r.lower() for r in roots]
        if any(c.lower() not in low for c in computer_roots()):
            values.append(ADD_COMPUTER)  # the whole computer is not in the index yet
        self.place.configure(values=values)
        self.place.set(current if current in values else ALL_PLACES)
        if not self.query.get().strip():
            self._show_hint()
        if self.folders_win and self.folders_win.winfo_exists():
            self._fill_folders_win()

    def _place_picked(self, _e=None):
        if self.place.get() == ADD_COMPUTER:
            self.place.set(ALL_PLACES)
            self.add_whole_computer()
        else:
            self._options_changed()

    def pick_place(self):
        """Choose any folder to focus the search on."""
        path = filedialog.askdirectory(title="באיזו תיקייה לחפש?")
        if not path:
            return
        path = os.path.normpath(path)
        roots = [p for _, p in self.folder_rows()]
        inside = any((path + os.sep).lower().startswith(r.rstrip("\\/").lower() + os.sep)
                     for r in roots)
        if not inside:
            if messagebox.askyesno(APP_NAME, "התיקייה הזו עדיין לא במאגר.\n"
                                             f"{path}\n\nלהוסיף אותה ולקרוא את הקבצים שבה?"):
                self._add(path)
            else:
                return
        if path not in roots and path not in self.recent_places:
            self.recent_places.insert(0, path)
        self.refresh_folders()
        self.place.set(path)
        self._options_changed()

    def _add(self, path):
        """Add one folder (now, or when the running update ends)."""
        return bool(self._add_many([path], tell=True))

    def _add_many(self, paths, tell=False):
        """Add folders to the index. While an update is running they wait
        for it to end, because the update works with the list of folders it
        started with. Returns the folders that were added (or queued)."""
        if self.index_thread and self.index_thread.is_alive():
            self.pending_adds += [p for p in paths if p not in self.pending_adds]
            self._say("התיקייה תתווסף כשהעדכון הנוכחי יסתיים.")
            return list(paths)
        added = []
        for path in paths:
            msg = add_folder(self.con, path)
            if msg is None:
                added.append(path)
            elif tell:
                messagebox.showinfo(APP_NAME, msg)
        self.refresh_folders()
        if added:
            self.update_index()
        return added

    def add_folder(self):
        path = filedialog.askdirectory(title="בחר תיקייה להוספה למאגר")
        if path:
            self._add(path)

    def add_whole_computer(self):
        roots = computer_roots()
        if not messagebox.askyesno(
                APP_NAME,
                "להוסיף למאגר את כל המחשב?\n\n" + "   ".join(roots) + "\n\n"
                "הקריאה הראשונה של כל הקבצים יכולה לקחת זמן רב (אפילו שעות),\n"
                "והמאגר יתפוס מקום בדיסק. אפשר לחפש כבר תוך כדי הקריאה,\n"
                "ואפשר לעצור ולהמשיך בפעם אחרת.\n"
                "תיקיות המערכת של Windows, התוכנות המותקנות, AppData ותיקיות\n"
                "מוסתרות מדולגות. את מחברות OneNote מוסיפים בנפרד, בתפריט \"תיקיות\"."):
            return
        self._add_many(roots)  # folders already inside are merged

    def add_onenote(self):
        folders = onenote_folders()
        if not folders:
            messagebox.showinfo(APP_NAME, (
                "לא נמצאו במחשב הזה קבצים של OneNote.\n\n"
                "התוכנה קוראת קובצי מחברת (‎.one) שנמצאים במחשב. מחברות ששמורות רק\n"
                "ב-OneDrive מגיעות למחשב דרך הגיבוי האוטומטי של OneNote למחשב\n"
                "(בתוכנת OneNote: קובץ ← אפשרויות ← שמירה וגיבוי).\n"
                "אם המחברות שלך בתיקייה אחרת, אפשר להוסיף אותה ב\"הוסף תיקייה…\"."))
            return
        known = {os.path.normcase(p) for _, p in self.folder_rows()}
        new = [f for f in folders if os.path.normcase(f) not in known]
        added = self._add_many(new)
        if added:
            messagebox.showinfo(APP_NAME, "נוספו למאגר:\n\n" + "\n".join(added) + (
                "\n\nמחברות ששמורות ב-OneDrive נקראות מהגיבוי האוטומטי של OneNote,\n"
                "ולכן שינויים מהימים האחרונים עשויים להופיע רק אחרי הגיבוי הבא."))
        elif new:
            messagebox.showinfo(APP_NAME, "התיקיות האלה כבר כלולות בתיקייה אחרת שבמאגר:\n\n"
                                + "\n".join(new))
        else:
            messagebox.showinfo(APP_NAME, "מחברות OneNote כבר נמצאות במאגר:\n\n"
                                + "\n".join(folders))

    def welcome(self):
        if self.folder_rows():
            return
        win = tk.Toplevel(self.root)
        win.title(f"ברוכים הבאים ל{APP_NAME}")
        win.transient(self.root)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=18)
        frm.pack()
        ttk.Label(frm, justify="right", anchor="e", text=(
            "כדי לחפש בתוך הקבצים, התוכנה צריכה קודם לקרוא אותם.\n"
            "היכן לחפש?")).pack(fill="x", pady=(0, 12))

        def go(fn):
            win.destroy()
            fn()

        ttk.Button(frm, text="בכל המחשב", width=34,
                   command=lambda: go(self.add_whole_computer)).pack(pady=3)
        ttk.Button(frm, text="בתיקייה שאבחר (מהיר יותר)", width=34,
                   command=lambda: go(self.add_folder)).pack(pady=3)
        ttk.Button(frm, text="אחר כך", width=34, command=win.destroy).pack(pady=3)
        ttk.Label(frm, foreground="gray", justify="right", anchor="e", text=(
            "אפשר לשנות בכל רגע בתפריט \"תיקיות\".")).pack(fill="x", pady=(10, 0))
        win.grab_set()

    def manage_folders(self):
        if self.folders_win and self.folders_win.winfo_exists():
            self.folders_win.lift()
            return
        win = self.folders_win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} – תיקיות במאגר")
        win.geometry("640x360")
        win.transient(self.root)
        side = ttk.Frame(win, padding=8)
        side.pack(side="left", fill="y")
        for text, cmd in (("הוסף תיקייה…", self.add_folder),
                          ("הוסף את כל המחשב", self.add_whole_computer),
                          ("הסר מהמאגר", self.remove_folder),
                          ("קרא מחדש", self.rebuild_folder),
                          ("עדכן את המאגר", self.update_index)):
            ttk.Button(side, text=text, width=20, command=cmd).pack(pady=2)
        ttk.Button(side, text="סגור", width=20, command=win.destroy).pack(side="bottom")
        self.folders = ttk.Treeview(win, columns=("count", "path"), show="headings",
                                    selectmode="browse")
        self.folders.heading("path", text="תיקייה", anchor="e")
        self.folders.heading("count", text="קבצים", anchor="e")
        self.folders.column("path", anchor="e", width=340)
        self.folders.column("count", anchor="e", width=70, stretch=False)
        self.folders.pack(fill="both", expand=True, padx=(0, 8), pady=8)
        self._fill_folders_win()

    def _fill_folders_win(self):
        self.folders.delete(*self.folders.get_children())
        counts = dict(self.con.execute("SELECT folder_id, COUNT(*) FROM files GROUP BY folder_id"))
        for fid, path in self.folder_rows():
            self.folders.insert("", "end", iid=str(fid),
                                values=(f"{counts.get(fid, 0):,}", path))

    def selected_folder(self):
        sel = self.folders.selection()
        if not sel:
            messagebox.showinfo(APP_NAME, "בחרו קודם תיקייה מהרשימה.", parent=self.folders_win)
            return None
        return int(sel[0]), self.folders.set(sel[0], "path")

    def remove_folder(self):
        if self.busy():
            return
        f = self.selected_folder()
        if f and messagebox.askyesno(
                APP_NAME, f"להסיר את התיקייה מהמאגר?\n{f[1]}\n\n(הקבצים עצמם לא יימחקו)",
                parent=self.folders_win):
            remove_folder(self.con, f[0])
            self.refresh_folders()
            if self.query.get().strip():
                self.do_search(quiet=True)

    def rebuild_folder(self):
        if self.busy():
            return
        f = self.selected_folder()
        if f and messagebox.askyesno(APP_NAME, f"לקרוא מחדש את כל הקבצים בתיקייה?\n{f[1]}",
                                     parent=self.folders_win):
            self.con.execute("UPDATE files SET mtime=-1 WHERE folder_id=?", (f[0],))
            self.con.commit()
            self.update_index([f[0]])

    # ---------------- indexing
    def busy(self):
        if self.index_thread and self.index_thread.is_alive():
            messagebox.showinfo(APP_NAME, "המאגר מתעדכן כרגע. המתינו לסיום או עצרו את העדכון.")
            return True
        return False

    def update_index(self, folder_ids=None, retry_errors=False):
        if self.index_thread and self.index_thread.is_alive():
            self.rerun_pending = True  # run again when the current update ends
            return
        if not self.folder_rows():
            return
        self.cancel_event.clear()
        self.progress.pack(side="left", padx=4)
        self.cancel_btn.pack(side="left")
        self.progress.configure(value=0, maximum=1)

        def progress(**kw):
            self.msgs.put(("progress", kw))

        def work():
            try:
                res = Indexer(self.db_path, progress, self.cancel_event).run(
                    folder_ids, retry_errors=retry_errors)
                self.msgs.put(("done", res))
            except Exception as e:  # noqa: BLE001 - show any failure to the user
                self.msgs.put(("error", str(e)))

        self.index_thread = threading.Thread(target=work, daemon=True)
        self.index_thread.start()

    def cancel_index(self):
        self.rerun_pending = False
        self.cancel_event.set()
        self._say("עוצר…")

    def poll(self):
        last_progress = None
        try:
            while True:
                kind, data = self.msgs.get_nowait()
                if kind == "progress":
                    last_progress = data
                elif kind == "done":
                    last_progress = None
                    self.progress.pack_forget()
                    self.cancel_btn.pack_forget()
                    self.refresh_folders()
                    if data.get("cancelled"):
                        msg = ("העדכון נעצר. אפשר להמשיך אותו בתפריט \"תיקיות\" ← "
                               "\"עדכן את המאגר עכשיו\" (F5).")
                    else:
                        msg = f"המאגר מעודכן: {data.get('indexed', 0):,} קבצים נקראו"
                        if data.get("removed"):
                            msg += f", {data['removed']:,} קבצים שנמחקו מהדיסק הוסרו"
                        if data.get("errors"):
                            msg += f", {data['errors']:,} לא נקראו"
                        if data.get("cloud"):
                            msg += f" | {data['cloud']:,} קבצים בענן בלבד (OneDrive) דולגו"
                        if data.get("offline"):
                            msg += " | לא נמצאו (כונן מנותק?): " + ", ".join(data["offline"])
                    self._say(msg)
                    again, self.rerun_pending = self.rerun_pending, False
                    waiting, self.pending_adds = self.pending_adds, []
                    if data.get("cancelled"):
                        self.pending_adds = waiting      # keep them for the next update
                    elif waiting:
                        if not self._add_many(waiting) and again:
                            self.update_index()
                    elif again:
                        self.update_index()
                    elif self.query.get().strip() and (data.get("indexed") or data.get("removed")):
                        # show what changed, and stay on the file being viewed
                        r = self.selected_result()
                        self._keep_path = r.path if r else None
                        self.do_search(quiet=True)
                elif kind == "error":
                    last_progress = None
                    self.progress.pack_forget()
                    self.cancel_btn.pack_forget()
                    messagebox.showerror(APP_NAME, f"שגיאה בעדכון המאגר:\n{data}")
                elif kind == "search":
                    self.show_results(*data)
                elif kind == "note":
                    self._say(data)
                elif kind == "open_error":
                    messagebox.showerror(APP_NAME, data)
        except queue.Empty:
            pass
        if last_progress and not self.cancel_event.is_set():
            kw = last_progress
            if kw.get("phase") == "scan":
                self.progress.configure(mode="indeterminate")
                self.progress.step(5)
                self.index_note = f"סורק תיקיות… {kw.get('found', 0):,} קבצים"
            else:
                self.progress.configure(mode="determinate", maximum=max(1, kw["total"]),
                                        value=kw["done"])
                self.index_note = f"קורא קבצים {kw['done']:,} / {kw['total']:,}"
            # while results are on screen, keep their count visible too
            if self.results:
                self._say(f"{self.result_note}   |   {self.index_note}")
            else:
                self._say(self.index_note)
        self.root.after(150, self.poll)

    def show_errors(self):
        rows = self.con.execute(
            "SELECT path, error FROM files WHERE error IS NOT NULL ORDER BY path").fetchall()
        win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} – קבצים שלא נקראו ({len(rows):,})")
        win.geometry("900x420")
        tv = ttk.Treeview(win, columns=("err", "path"), show="headings")
        tv.heading("path", text="קובץ", anchor="e")
        tv.heading("err", text="סיבה", anchor="e")
        tv.column("path", width=560, anchor="e")
        tv.column("err", width=300, anchor="e")
        for i, (path, err) in enumerate(rows):
            tv.insert("", "end", iid=str(i), values=(err, path))
        tv.bind("<Double-1>", lambda e: tv.selection() and open_path(
            tv.set(tv.selection()[0], "path"), select=True))
        bar = ttk.Frame(win, padding=6)
        bar.pack(fill="x", side="bottom")

        def retry():
            win.destroy()
            self.update_index(retry_errors=True)

        ttk.Button(bar, text="נסה לקרוא אותם שוב", command=retry).pack(side="right")
        ttk.Button(bar, text="סגור", command=win.destroy).pack(side="left")
        tv.pack(fill="both", expand=True)

    # ---------------- searching
    def do_search(self, quiet=False):
        """quiet=True: called while typing; never pops up a message box."""
        if self.typing_job:
            self.root.after_cancel(self.typing_job)
            self.typing_job = None
        text = self.query.get().strip()
        if not text:
            return
        if not self.folder_rows():
            if not quiet:
                self.welcome()
            return
        place = self.place.get()
        params = dict(mode=self.mode.get(), gap=self._gap(), ordered=self.ordered.get(),
                      strip_prefixes=self.prefixes.get(), suffixes=self.suffixes.get(),
                      spelling=self.spelling.get(), in_names=self.in_names.get(),
                      exts=TYPE_GROUPS.get(self.type_filter.get()),
                      path_prefix="" if place == ALL_PLACES else place)
        self.search_seq += 1
        seq = self.search_seq
        self.root.after(500, lambda: self._say("מחפש…")
                        if seq == self.search_seq and seq != self.shown_seq else None)
        old = getattr(self, "search_con", None)
        if old is not None:
            try:
                old.interrupt()  # stop the previous (now outdated) search
            except Exception:  # noqa: BLE001 - already closed
                pass

        def work():
            t0 = time.time()
            try:
                con = self.search_con = connect(self.db_path)
                try:
                    res = se.run_search(con, text, **params)
                finally:
                    con.close()
                self.msgs.put(("search", (seq, res, None, time.time() - t0)))
            except sqlite3.OperationalError:
                if seq == self.search_seq:  # not just an interrupted old search
                    self.msgs.put(("search", (seq, None, "שגיאה בקריאת המאגר", 0)))
            except se.QueryError as e:
                self.msgs.put(("search", (seq, None, str(e), 0)))
            except Exception as e:  # noqa: BLE001
                self.msgs.put(("search", (seq, None, f"שגיאה: {e}", 0)))

        threading.Thread(target=work, daemon=True).start()

    def show_results(self, seq, res, err, elapsed):
        if seq != self.search_seq:
            return  # an older search; a newer one is on its way
        self.shown_seq = seq
        if err:
            self._show_hint(err)
            self._say(err)
            return
        results, query, missing = res
        if missing:
            msg = "לא נמצא באף קובץ: " + ", ".join(missing)
            self._show_hint(msg)
            self._say(msg)
            return
        if not results:
            tip = "לא נמצאו קבצים מתאימים."
            limits = []
            if self.type_filter.get() != ALL_TYPES:
                limits.append(f"סוג הקובץ: {self.type_filter.get()}")
            if self.place.get() != ALL_PLACES:
                limits.append(f"חפש ב: {self.place.get()}")
            if limits:
                tip += "\nהחיפוש מוגבל כרגע ל: " + " , ".join(limits)
            if self.mode.get() == se.MODE_NEAR:
                tip += "\nאפשר להגדיל את מספר המילים שביניהן, או לבחור \"בכל מקום בקובץ\"."
            elif self.mode.get() == se.MODE_PHRASE:
                tip += "\nאפשר לנסות \"מילים קרובות\" או \"בכל מקום בקובץ\"."
            self._show_hint(tip)
            self._say("0 קבצים")
            return
        self.hint.place_forget()
        self.tree.delete(*self.tree.get_children())
        self._clear_snip()
        self.results = results
        self.current_query = query
        self._fill_tree()
        self.result_note = f"{len(results):,} קבצים"
        total = sum(len(r.matches) for r in results if r.matches)
        if total:
            self.result_note = f"{total:,} תוצאות ב-{len(results):,} קבצים"
        self._all_for = None
        if len(results) >= se.MAX_RESULTS:
            self.result_note += " (מוצגים הראשונים בלבד, כדאי לצמצם את החיפוש)"
        self._say(self.result_note)
        keep, self._keep_path = self._keep_path, None
        row = next((str(i) for i, r in enumerate(results) if r.path == keep), "0")
        self.tree.selection_set(row)
        self.tree.focus(row)
        self.tree.see(row)

    result_note = ""
    _keep_path = None
    shown_seq = 0
    index_note = ""

    def sort_by(self, col):
        if not self.results:
            return
        key = {"name": lambda r: os.path.basename(r.path).lower(),
               "folder": lambda r: r.path.lower(),
               "hits": lambda r: len(r.matches or ()),
               "size": lambda r: r.size,
               "modified": lambda r: r.mtime}[col]
        rev = getattr(self, "_sort_state", None) == (col, False)
        self._sort_state = (col, rev)
        current = self.selected_result()
        self.results.sort(key=key, reverse=rev)
        self._all_for = None
        self.tree.delete(*self.tree.get_children())
        self._fill_tree()
        if current is not None:
            row = str(self.results.index(current))
            self.tree.selection_set(row)
            self.tree.see(row)

    def _fill_tree(self):
        group_of = {ext: g for g, exts in TYPE_GROUPS.items() if g in TYPE_COLORS
                    for ext in exts}
        for i, r in enumerate(self.results):
            folder, name = os.path.split(r.path)
            hits = "" if r.matches is None else "שם" if r.name_match else len(r.matches)
            tag = group_of.get(os.path.splitext(name)[1].lower(), "")
            self.tree.insert("", "end", iid=str(i), tags=(tag,), values=(
                time.strftime("%d/%m/%Y %H:%M", time.localtime(r.mtime)),
                human_size(r.size), hits, screen_path(folder), screen(name)))

    def selected_result(self):
        sel = self.tree.selection()
        return self.results[int(sel[0])] if sel and self.results else None

    def _clear_snip(self):
        self.snip.configure(state="normal")
        self.snip.delete("1.0", "end")
        self.snip.configure(state="disabled")
        self.snip_title.configure(text="")
        self.nav_label.configure(text="")
        self._all_for = None

    # ---------------- the preview area
    def _view_changed(self):
        self._all_for = None
        self.on_select()

    def on_select(self, _event=None):
        r = self.selected_result()
        if not r or not self.show_preview.get():
            return
        view = self.view.get()
        self.snip_title.configure(text=screen_path(r.path))
        if view == "all":
            if getattr(self, "_all_for", None) is not self.results:
                self._render_all()
            return
        if r.matches is None:  # "anywhere in file" mode: find the words in this file now
            r.matches = se.file_matches(self.con, self.current_query, r.file_id)
            self.tree.set(self.tree.selection()[0], "hits", len(r.matches))
        text, starts, ends = load_file_text(self.con, r.file_id)
        self._begin_render()
        if view == "doc":
            self._render_doc(r, text, starts, ends)
        else:
            self._render_snippets(r, text, starts, ends)
        self.snip.configure(state="disabled")
        self._goto(0)

    def _begin_render(self):
        self.snip.configure(state="normal")
        self.snip.delete("1.0", "end")
        for t in self.nav_tags:
            self.snip.tag_delete(t)
        self.nav_tags, self.nav_i = [], 0
        self.line_text, self._sel = {}, None
        self.width = max(200, self.snip.winfo_width() - 40)

    def _insert_lines(self, s, hls, base_tags=None):
        """Add a paragraph: wrapped to the width of the pane, every line in
        correct reading order, with the highlights in `hls`."""
        rtl = is_rtl_paragraph(s)
        if base_tags is None:
            base_tags = ("p",) if rtl else ("pl",)
        for logical, ranges in self._wrap_lines(s, hls, self.width):
            self._put_line(logical, ranges, rtl, base_tags)

    def _put_line(self, logical, ranges, rtl, base_tags):
        """One line on screen. The text is put in screen order by us and
        marked so that Windows draws it exactly so (see bidi.py)."""
        logical = strip_controls(logical)
        visual, order = to_visual(logical, rtl)
        tag_at = {}
        for a, b, tags in ranges:
            for i in range(a, b):
                tag_at[i] = tags
        line_no = int(self.snip.index("end-1c").split(".")[0])
        k, n = 0, len(visual)
        while k < n:
            tags = tag_at.get(order[k], ())
            j = k + 1
            while j < n and tag_at.get(order[j], ()) == tags:
                j += 1
            self.snip.insert("end", LRO + visual[k:j] + PDF, base_tags + tags)
            k = j
        self.snip.insert("end", "\n", base_tags)
        self.line_text[line_no] = logical

    def _note(self, text, tag="sep"):
        """A line of ours (not from the document), e.g. a separator."""
        self.snip.insert("end", screen(text) + "\n", tag)

    def _render_snippets(self, r, text, starts, ends):
        if r.name_match and not r.matches:
            self._note("הקובץ נמצא לפי שמו.")
            for para in text[:1500].replace("\f", "\n").strip().split("\n"):
                if para.strip():
                    self._insert_lines(_ONE_LINE_RE.sub(" ", para), [])
            return
        snippets = se.make_snippets(text, starts, ends, r.matches)
        for n, (s, hls) in enumerate(snippets):
            if n:
                self.snip.insert("end", "• • •\n", "sep")
            s = _ONE_LINE_RE.sub(" ", s)
            self._insert_lines(s, hls)
            self.snip.insert("end", "\n", "gap")
        if len(r.matches) >= se.MAX_MATCHES_PER_FILE or len(snippets) >= 60:
            self._note("(מוצגות ההתאמות הראשונות בלבד)")

    DOC_LIMIT = 400_000   # characters of one document shown in the full view

    def _render_doc(self, r, text, starts, ends):
        """The whole document, every match highlighted, with next/previous."""
        hls = []
        for k, m in enumerate(r.matches):
            for j, p in enumerate(m):
                hls.append((starts[p], ends[p], f"m{k}" if j == 0 else None))
        hls.sort(key=lambda h: h[0])
        cut = len(text) > self.DOC_LIMIT
        text = text[:self.DOC_LIMIT].replace("\f", "\n")  # page breaks
        i, pos, blank = 0, 0, False
        for para in text.split("\n"):
            a, b = pos, pos + len(para)
            pos = b + 1
            mine = []
            while i < len(hls) and hls[i][0] < b:
                if hls[i][0] >= a and hls[i][1] <= b:
                    mine.append((hls[i][0] - a, hls[i][1] - a, hls[i][2]))
                i += 1
            para = para.replace("\t", " ").replace("\r", " ")   # same length: keeps positions
            if not para.strip():
                if not blank:
                    self.snip.insert("end", "\n", "gap")
                blank = True
                continue
            blank = False
            if mine:
                self._insert_lines(para, mine)
            else:
                self._insert_lines(para, [])
        if cut:
            self._note("(המסמך ארוך. מוצגת רק תחילתו. לחיצה כפולה על הקובץ ברשימה "
                       "פותחת את כולו)")
        self.nav_tags = [f"m{k}" for k in range(len(r.matches))
                         if self.snip.tag_ranges(f"m{k}")]

    def _render_all(self, max_files=80, per_file=3):
        """Passages from all the result files, one after the other."""
        self._all_for = self.results
        self._begin_render()
        shown = 0
        for i, r in enumerate(self.results):
            if shown >= max_files:
                break
            if r.matches is None:
                r.matches = se.file_matches(self.con, self.current_query, r.file_id)
            if not r.matches:
                continue
            text, starts, ends = load_file_text(self.con, r.file_id)
            tag = f"f{i}"
            self.nav_tags.append(tag)
            name = os.path.basename(r.path)
            self._put_line(name, [], is_rtl_paragraph(name), ("file", tag))
            self.snip.tag_bind(tag, "<Button-1>", lambda e, i=i: self._pick_result(i))
            self.snip.tag_bind(tag, "<Double-1>", lambda e, i=i: (
                self._pick_result(i), self.open_selected()))
            for s, hls in se.make_snippets(text, starts, ends, r.matches, limit=per_file):
                s = _ONE_LINE_RE.sub(" ", s)
                self._insert_lines(s, hls)
            shown += 1
        if shown < sum(1 for r in self.results if r.matches is None or r.matches):
            self._note(f"(מוצגים {shown} הקבצים הראשונים)")
        self.snip.configure(state="disabled")
        self._goto(0, show=False)

    def _pick_result(self, i):
        self.tree.selection_set(str(i))
        self.tree.see(str(i))

    def _goto(self, i, show=True):
        """Jump to match number i (wraps around)."""
        n = len(self.nav_tags)
        self.snip.tag_remove("cur", "1.0", "end")
        if not n:
            self.nav_label.configure(text="")
            return
        self.nav_i = i % n
        rng = self.snip.tag_ranges(self.nav_tags[self.nav_i])
        if rng and show:
            if self.view.get() != "all":
                self.snip.tag_add("cur", rng[0], rng[1])
                self.snip.tag_raise("cur")
            self.snip.see(rng[0])
        self.nav_label.configure(text=f"{self.nav_i + 1} / {n}")

    def _wrap_lines(self, s, hls, width):
        """Break a paragraph into lines that fit `width`.
        hls: (start, end) or (start, end, extra_tag) of the highlights.
        Returns [(line_text, [(start, end, tags)])], positions within the line."""
        tokens, pos = [], 0   # (text, tags), split into words
        for h in sorted(hls, key=lambda h: h[0]):
            a, b = h[0], h[1]
            if a < pos:
                continue
            tokens += [(w, ()) for w in _WORDS_RE.findall(s[pos:a])]
            extra = h[2] if len(h) > 2 and h[2] else None
            tokens.append((s[a:b], ("hit", extra) if extra else ("hit",)))
            pos = b
        tokens += [(w, ()) for w in _WORDS_RE.findall(s[pos:])]
        # a "word" wider than the pane (a long link, text without spaces)
        # is cut into pieces that fit
        limit = max(20, int(width / max(1, self.font_norm.measure("מ"))) - 2)
        if any(len(t) > limit for t, _ in tokens):
            tokens = [(t[i:i + limit], tags) for t, tags in tokens
                      for i in range(0, len(t), limit)]
        lines, cur, cur_w = [], [], 0
        cache = self._measure
        for text, tags in tokens:
            if tags:
                w = self.font_bold.measure(text)
            else:
                w = cache.get(text)
                if w is None:
                    w = cache[text] = self.font_norm.measure(text)
            if cur and cur_w + w > width:
                lines.append(cur)
                cur, cur_w = [], 0
            cur.append((text, tags))
            cur_w += w
        if cur:
            lines.append(cur)
        if len(cache) > 200_000:
            cache.clear()
        out = []
        for line in lines:
            text, ranges, at = "", [], 0
            for piece, tags in line:
                if tags:
                    ranges.append((at, at + len(piece), tags))
                text += piece
                at += len(piece)
            stripped = text.rstrip()
            out.append((stripped, [(a, min(b, len(stripped)), t) for a, b, t in ranges
                                   if a < len(stripped)]))
        return out

    # -- selecting and copying (by whole lines)
    def _line_at(self, event):
        return int(self.snip.index(f"@{event.x},{event.y}").split(".")[0])

    def _sel_mouse(self, event):
        """Select whole lines. A partial selection cannot be drawn correctly
        in Hebrew by Tk, so selection goes line by line."""
        self.snip.focus_set()
        line = self._line_at(event)
        dragging = event.type == tk.EventType.Motion or (int(event.state) & 0x1)
        if dragging and self._sel:
            self._sel = (self._sel[0], line)
        elif line in self.line_text:
            self._sel = (line, line)
        else:
            self._sel = None
        self._show_sel()
        return "break"

    def _show_sel(self):
        self.snip.tag_remove("linesel", "1.0", "end")
        if self._sel:
            lo, hi = sorted(self._sel)
            self.snip.tag_add("linesel", f"{lo}.0", f"{hi + 1}.0")

    def _copy_lines(self, lo, hi):
        lines = [self.line_text[i] for i in range(lo, hi + 1) if i in self.line_text]
        if lines:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))

    def copy_selection(self):
        if self._sel:
            self._copy_lines(*sorted(self._sel))

    def copy_all_text(self):
        if self.line_text:
            self._copy_lines(min(self.line_text), max(self.line_text))

    def _snip_ctrl(self, event):
        key = ctrl_key(event)
        if key == "c":
            self.copy_selection()
        elif key == "a" and self.line_text:
            self._sel = (min(self.line_text), max(self.line_text))
            self._show_sel()
        else:
            return None
        return "break"

    def _snip_menu(self, event):
        line = self._line_at(event)
        if line in self.line_text and not (
                self._sel and min(self._sel) <= line <= max(self._sel)):
            self._sel = (line, line)
            self._show_sel()
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="העתק את השורות המסומנות", command=self.copy_selection,
                      state="normal" if self._sel else "disabled")
        m.add_command(label="העתק את כל הטקסט שבתצוגה", command=self.copy_all_text)
        m.tk_popup(event.x_root, event.y_root)
        return "break"

    def _on_snip_resize(self, event):
        if abs(event.width - getattr(self, "_snip_w", 0)) < 30:
            return
        self._snip_w = event.width
        if getattr(self, "_resize_job", None):
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(250, self.on_select)

    def open_selected(self, folder=False, plain=False):
        """Open the selected file. By default it opens at the place that was
        found (the match being viewed, or the first one)."""
        r = self.selected_result()
        if not r:
            return
        if folder or plain:
            open_path(r.path, select=folder)
            return
        if r.matches is None:
            r.matches = se.file_matches(self.con, self.current_query, r.file_id)
        match = None
        if r.matches:
            k = 0
            if self.view.get() == "doc" and self.nav_tags and self.show_preview.get():
                k = int(self.nav_tags[self.nav_i][1:])
            match = r.matches[min(k, len(r.matches) - 1)]
        path, file_id = r.path, r.file_id

        def work():
            try:
                con = connect(self.db_path)
                try:
                    text, starts, ends = load_file_text(con, file_id)
                finally:
                    con.close()
                note = opener.open_at(path, text, starts, ends, match)
                if note:
                    self.msgs.put(("note", note))
            except OSError as e:
                self.msgs.put(("open_error", "לא ניתן לפתוח את הקובץ. ייתכן שהוא נמחק או "
                               f"הועבר למקום אחר.\n\n{path}\n\n({e})"))

        threading.Thread(target=work, daemon=True).start()

    def on_right_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="פתח במקום שנמצא", command=self.open_selected)
        m.add_command(label="פתח מההתחלה", command=lambda: self.open_selected(plain=True))
        m.add_command(label="פתח את התיקייה", command=lambda: self.open_selected(True))
        m.add_command(label="העתק נתיב", command=self.copy_path)
        m.add_command(label="חפש רק בתיקייה הזו", command=self.focus_on_folder)
        m.tk_popup(event.x_root, event.y_root)

    def focus_on_folder(self):
        r = self.selected_result()
        if r:
            path = os.path.dirname(r.path)
            if path not in self.recent_places:
                self.recent_places.insert(0, path)
            self.refresh_folders()
            self.place.set(path)
            self._options_changed()

    def copy_path(self):
        r = self.selected_result()
        if r:
            self.root.clipboard_clear()
            self.root.clipboard_append(r.path)

    def show_help(self):
        win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} {__version__} – עזרה")
        win.transient(self.root)
        text = tk.Text(win, width=78, height=30, wrap="none", padx=14, pady=10,
                       font=self.font_norm, relief="flat", background="#fbfbf8")
        text.tag_configure("r", justify="right")
        for line in HELP_TEXT.strip().split("\n"):
            text.insert("end", screen(line) + "\n", "r")
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)
        ttk.Button(win, text="סגור", command=win.destroy).pack(pady=6)
        win.bind("<Escape>", lambda e: win.destroy())

    def on_close(self):
        self.cancel_event.set()
        self._save_settings()
        if self.index_thread and self.index_thread.is_alive():
            self.index_thread.join(timeout=5)
        self.root.destroy()


def main():
    if not single_instance():
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo(APP_NAME, f"{APP_NAME} כבר פתוח.")
        return
    root = tk.Tk()
    App(root)
    root.mainloop()
