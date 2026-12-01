#!/usr/bin/env python3
"""
Land Map Area Calculator
------------------------
Load a land-map PDF, calibrate its scale from the printed scale bar, trace an
irregular plot boundary by clicking points, and get the area in sq ft, sq m,
acre, Bigha, Kattha, Dhur, Dhurki and Decimal (Dismil).

Lengths of segments are shown in Kadi (100 Kadi = 66 ft) with feet in brackets.
A live preview line follows the cursor so you can check each point before clicking.

Requirements:  pip install pymupdf pillow
Run:           python land_map_area_calculator.py

Works fully offline. Results are ESTIMATES, not legal land records.
"""

import math
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

try:
    import pymupdf as fitz  # PyMuPDF (new name)
except ImportError:
    try:
        import fitz  # PyMuPDF (old name)
    except ImportError:  # pragma: no cover
        raise SystemExit("PyMuPDF is missing. Install it with:  python3 -m pip install pymupdf")
from PIL import Image, ImageTk

DISCLAIMER = ("Estimate only - based on user-clicked points and scale calibration. "
              "Not a legal land record or certified survey.")

SQFT_PER_SQM = 10.763910416709722
SQFT_PER_ACRE = 43560.0
SQFT_PER_DECIMAL = 435.6          # 1 Decimal = 1/100 acre
FT_PER_HATH = 66.0 / 44.0         # 66 feet = 44 hath  ->  1 hath = 1.5 ft
FT_PER_KADI = 66.0 / 100.0        # 100 Kadi = 66 feet -> 1 Kadi = 0.66 ft
# DEFAULT_LAGI_HATH = 5.5         # 1 lagi = 5.5 hath = 8.25 ft -> 1 dhur = 68.0625 sq ft
DEFAULT_LAGI_HATH = 6.0           # 1 lagi = 6.0 hath = 9.00 ft -> 1 dhur = 81.0000 sq ft
DHUR_PER_KATTHA = 20
DHURKI_PER_DHUR = 20
DHURKI_PER_BIGHA = 8000
DHURKI_PER_KATTHA = 400
KATTHA_PER_BIGHA = 20
FT_PER_M = 3.280839895013123

MODE_CAL, MODE_TRACE = "calibrate", "trace"


def shoelace_area(pts):
    """Absolute polygon area for ordered points (auto-closed)."""
    n = len(pts)
    s = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def perimeter(pts):
    n = len(pts)
    return sum(math.dist(pts[i], pts[(i + 1) % n]) for i in range(n))


class PageState:
    """Per-page calibration and boundary points (stored in PDF point space)."""
    def __init__(self):
        self.cal_pts = []         # up to 2 points
        self.pts_per_unit = None  # PDF points per real-world unit
        self.unit = "feet"
        self.poly = []


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Land Map Area Calculator")
        self.geometry("1280x800")
        self.minsize(900, 600)

        self.doc = None
        self.page_no = 0
        self.states = {}
        self.zoom = 1.0
        self.off_x = 0.0
        self.off_y = 0.0
        self.photo = None
        self._press = None
        self._last = (0, 0)
        self._pan_only = False
        self._dragging = False
        self._resize_job = None
        self._mouse = None
        self.search_var = tk.StringVar()
        self.search_term = ""
        self.matches = []        # list of (page_no, fitz.Rect)
        self.match_idx = -1
        self.mode = tk.StringVar(value=MODE_CAL)
        self.disclaimer_ack = False

        self._build_ui()
        self._bind_events()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        top = ttk.Frame(self, padding=4)
        top.pack(side=tk.TOP, fill=tk.X)
        ttk.Button(top, text="Open PDF...", command=self.open_pdf).pack(side=tk.LEFT)
        ttk.Button(top, text="◀ Prev", command=lambda: self.change_page(-1)).pack(side=tk.LEFT, padx=(10, 0))
        self.page_lbl = ttk.Label(top, text="Page - / -", width=12, anchor="center")
        self.page_lbl.pack(side=tk.LEFT)
        ttk.Button(top, text="Next ▶", command=lambda: self.change_page(1)).pack(side=tk.LEFT)
        ttk.Button(top, text="Zoom +", command=lambda: self.zoom_at_center(1.25)).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Button(top, text="Zoom -", command=lambda: self.zoom_at_center(0.8)).pack(side=tk.LEFT)
        ttk.Button(top, text="Reset (100%)", command=self.reset_zoom).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(top, text="Fit page", command=self.fit_page).pack(side=tk.LEFT)
        self.zoom_lbl = ttk.Label(top, text="")
        self.zoom_lbl.pack(side=tk.LEFT, padx=10)

        # --- Search row
        sb = ttk.Frame(self, padding=(4, 0, 4, 4))
        sb.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(sb, text="Search PDF:").pack(side=tk.LEFT)
        self.search_entry = ttk.Entry(sb, textvariable=self.search_var, width=28)
        self.search_entry.pack(side=tk.LEFT, padx=4)
        self.search_entry.bind("<Return>", self._search_enter)
        self.search_entry.bind("<Shift-Return>", lambda e: self._search_enter(step=-1))
        self.search_entry.bind("<Escape>", lambda e: self.clear_search())
        ttk.Button(sb, text="Find", command=self.run_search).pack(side=tk.LEFT)
        ttk.Button(sb, text="◀", width=3, command=lambda: self.step_match(-1)).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(sb, text="▶", width=3, command=lambda: self.step_match(1)).pack(side=tk.LEFT)
        ttk.Button(sb, text="Clear", command=self.clear_search).pack(side=tk.LEFT, padx=(6, 0))
        self.search_lbl = ttk.Label(sb, text="")
        self.search_lbl.pack(side=tk.LEFT, padx=10)

        self.status = ttk.Label(self, text="", anchor="w", relief="sunken", padding=3)
        self.status.pack(side=tk.BOTTOM, fill=tk.X)

        body = ttk.Frame(self)
        body.pack(fill=tk.BOTH, expand=True)

        side = ttk.Frame(body, padding=8, width=330)
        side.pack(side=tk.RIGHT, fill=tk.Y)
        side.pack_propagate(False)

        self.canvas = tk.Canvas(body, bg="#5a5a5a", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # --- Mode
        mf = ttk.LabelFrame(side, text="1. Click mode", padding=6)
        mf.pack(fill=tk.X)
        ttk.Radiobutton(mf, text="Calibrate scale (2 clicks on scale bar)",
                        variable=self.mode, value=MODE_CAL, command=self._update_status).pack(anchor="w")
        ttk.Radiobutton(mf, text="Trace plot boundary",
                        variable=self.mode, value=MODE_TRACE, command=self._update_status).pack(anchor="w")

        # --- Calibration
        cf = ttk.LabelFrame(side, text="2. Scale calibration", padding=6)
        cf.pack(fill=tk.X, pady=6)
        row = ttk.Frame(cf)
        row.pack(fill=tk.X)
        ttk.Label(row, text="Real distance:").pack(side=tk.LEFT)
        self.dist_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.dist_var, width=9).pack(side=tk.LEFT, padx=4)
        self.unit_var = tk.StringVar(value="feet")
        ttk.Combobox(row, textvariable=self.unit_var, values=["feet", "metres"],
                     width=8, state="readonly").pack(side=tk.LEFT)
        ttk.Button(cf, text="Set scale", command=self.set_scale).pack(fill=tk.X, pady=(6, 0))
        ttk.Button(cf, text="Clear calibration points", command=self.clear_calibration).pack(fill=tk.X, pady=(3, 0))
        self.cal_lbl = ttk.Label(cf, text="Scale: not set", wraplength=290, foreground="#b00020")
        self.cal_lbl.pack(anchor="w", pady=(6, 0))

        # --- Boundary
        bf = ttk.LabelFrame(side, text="3. Boundary points", padding=6)
        bf.pack(fill=tk.X)
        self.pts_lbl = ttk.Label(bf, text="Points: 0")
        self.pts_lbl.pack(anchor="w")
        r = ttk.Frame(bf)
        r.pack(fill=tk.X, pady=3)
        ttk.Button(r, text="Undo last (Ctrl+Z)", command=self.undo_point).pack(side=tk.LEFT, expand=True, fill=tk.X)
        ttk.Button(r, text="Clear all", command=self.clear_points).pack(side=tk.LEFT, expand=True, fill=tk.X, padx=(4, 0))
        kr = ttk.Frame(bf)
        kr.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(kr, text="1 Lagi = ").pack(side=tk.LEFT)
        self.lagi_var = tk.StringVar(value=str(DEFAULT_LAGI_HATH))
        ttk.Entry(kr, textvariable=self.lagi_var, width=9).pack(side=tk.LEFT)
        ttk.Label(kr, text=" Hath").pack(side=tk.LEFT)
        ttk.Label(bf, text="1 Lagi x 1 Lagi = 1 Dhur; 20 Dhur = 1 Kattha;\n66 ft = 44 Hath (1 Hath = 1.5 ft).\n"
                           "100 Kadi = 66 ft (1 Kadi = 0.66 ft).\n"
                           "Examples: 5.5 Hath -> 1 Kattha = 1361.25 sq ft;\n4 Hath -> 1 Kattha = 720 sq ft.",
                  foreground="#555").pack(anchor="w")

        ttk.Button(side, text="CALCULATE AREA", command=self.calculate).pack(fill=tk.X, pady=8, ipady=6)

        # --- Results
        rf = ttk.LabelFrame(side, text="Results", padding=6)
        rf.pack(fill=tk.BOTH, expand=True)
        self.result = tk.Text(rf, height=12, width=34, state="disabled", font=("Consolas", 10),
                              bg="#f7f7f7", relief="flat")
        self.result.pack(fill=tk.BOTH, expand=True)
        ttk.Label(side, text=DISCLAIMER, wraplength=300, foreground="#b00020").pack(anchor="w", pady=(6, 0))

        # Menu bar (works even if toolbar buttons fail to draw on old Tk)
        menubar = tk.Menu(self)
        filem = tk.Menu(menubar, tearoff=0)
        filem.add_command(label="Open PDF...", accelerator="Cmd/Ctrl+O", command=self.open_pdf)
        filem.add_command(label="Fit page", command=self.fit_page)
        filem.add_separator()
        filem.add_command(label="Quit", command=self.destroy)
        menubar.add_cascade(label="File", menu=filem)
        self.config(menu=menubar)
        self.bind("<Control-o>", lambda e: self.open_pdf())
        self.bind("<Command-o>", lambda e: self.open_pdf())

        self._update_status()

    def _bind_events(self):
        c = self.canvas
        c.bind("<ButtonPress-1>", self._on_press)
        c.bind("<B1-Motion>", self._on_motion)
        c.bind("<ButtonRelease-1>", self._on_release)
        for b in (2, 3):  # middle / right button always pans
            c.bind(f"<ButtonPress-{b}>", self._on_press)
            c.bind(f"<B{b}-Motion>", self._on_motion)
            c.bind(f"<ButtonRelease-{b}>", lambda e: self._end_press(False))
        c.bind("<MouseWheel>", self._on_wheel)
        c.bind("<Button-4>", lambda e: self._wheel_zoom(e, 1.15))
        c.bind("<Button-5>", lambda e: self._wheel_zoom(e, 1 / 1.15))
        c.bind("<Configure>", self._on_resize)
        c.bind("<Motion>", self._on_hover)
        c.bind("<Leave>", self._on_leave)
        self.bind("<Control-f>", lambda e: self.focus_search())
        self.bind("<Command-f>", lambda e: self.focus_search())
        self.bind("<Control-z>", lambda e: self.undo_point())
        self.bind("<Escape>", lambda e: None)

    # --------------------------------------------------------------- state
    @property
    def state(self):
        return self.states.setdefault(self.page_no, PageState())

    def _update_status(self):
        if not self.doc:
            msg = "Open a land-map PDF to begin."
        elif self.mode.get() == MODE_CAL:
            msg = ("CALIBRATE: click the two ends of a known segment of the scale bar, "
                   "enter its real length, then press 'Set scale'.")
        else:
            msg = ("TRACE: click boundary points in order around the plot (last point auto-connects "
                   "to the first). Wheel = zoom, drag = pan.")
        self.status.config(text=msg)

    def _update_labels(self):
        if self.doc:
            self.page_lbl.config(text=f"Page {self.page_no + 1} / {len(self.doc)}")
        self.zoom_lbl.config(text=f"Zoom {self.zoom * 100:.0f}%")
        self.pts_lbl.config(text=f"Points: {len(self.state.poly)}")
        s = self.state
        if s.pts_per_unit:
            self.cal_lbl.config(text=f"Scale set ✓  (unit: {s.unit})", foreground="#1b7a1b")
        else:
            n = len(s.cal_pts)
            self.cal_lbl.config(text=f"Scale: not set ({n}/2 calibration points clicked)", foreground="#b00020")

    # ------------------------------------------------------------ PDF I/O
    def open_pdf(self):
        path = filedialog.askopenfilename(title="Select land-map PDF",
                                          filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")])
        if not path:
            return
        try:
            doc = fitz.open(path)
        except Exception as e:
            messagebox.showerror("Cannot open PDF", f"The file could not be read as a PDF.\n\n{e}")
            return
        if doc.needs_pass:
            pw = _ask_password(self)
            if pw is None or not doc.authenticate(pw):
                messagebox.showerror("Encrypted PDF", "Incorrect password or no password supplied.")
                doc.close()
                return
        if len(doc) == 0:
            messagebox.showerror("Empty PDF", "This PDF has no pages.")
            doc.close()
            return
        try:
            doc[0].get_pixmap(matrix=fitz.Matrix(0.1, 0.1))  # sanity check render
        except Exception as e:
            messagebox.showerror("Unreadable PDF", f"The first page could not be rendered.\n\n{e}")
            doc.close()
            return
        if self.doc:
            self.doc.close()
        self.doc, self.page_no, self.states = doc, 0, {}
        self.matches, self.match_idx, self.search_term = [], -1, ""
        self.search_lbl.config(text="")
        self.title(f"Land Map Area Calculator - {path.split('/')[-1].split(chr(92))[-1]}")
        self._set_result("")
        self.after(50, self.fit_page)
        self._update_status()

    def change_page(self, d):
        if not self.doc:
            return
        n = self.page_no + d
        if 0 <= n < len(self.doc):
            self.page_no = n
            self.unit_var.set(self.state.unit)
            self._set_result("")
            self.fit_page()

    # ------------------------------------------------------- view control
    def _page(self):
        return self.doc[self.page_no]

    def fit_page(self):
        if not self.doc:
            return
        self.update_idletasks()
        r = self._page().rect
        cw, ch = max(self.canvas.winfo_width(), 50), max(self.canvas.winfo_height(), 50)
        self.zoom = min(cw / r.width, ch / r.height) * 0.97
        self.off_x = (cw - r.width * self.zoom) / 2
        self.off_y = (ch - r.height * self.zoom) / 2
        self.redraw()

    def reset_zoom(self):
        if self.doc:
            self._zoom_to(1.0, self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2)

    def zoom_at_center(self, f):
        self._zoom_to(self.zoom * f, self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2)

    def _zoom_to(self, new_z, cx, cy):
        if not self.doc:
            return
        new_z = max(0.05, min(new_z, 30.0))
        k = new_z / self.zoom
        self.off_x = cx - (cx - self.off_x) * k
        self.off_y = cy - (cy - self.off_y) * k
        self.zoom = new_z
        self.redraw()

    def _on_wheel(self, e):
        self._wheel_zoom(e, 1.15 if e.delta > 0 else 1 / 1.15)

    def _wheel_zoom(self, e, f):
        self._mouse = (e.x, e.y)
        self._zoom_to(self.zoom * f, e.x, e.y)

    def _on_resize(self, _e):
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(80, self.redraw)

    # ------------------------------------------------------------- search
    def focus_search(self):
        self.search_entry.focus_set()
        self.search_entry.select_range(0, tk.END)

    def _search_enter(self, _e=None, step=1):
        term = self.search_var.get().strip()
        if term and term == self.search_term and self.matches:
            self.step_match(step)
        else:
            self.run_search()
        return "break"

    def run_search(self):
        """Search all pages for the text and jump to the first match."""
        if not self.doc:
            messagebox.showinfo("No PDF", "Open a PDF first.")
            return
        term = self.search_var.get().strip()
        self.matches, self.match_idx, self.search_term = [], -1, term
        if not term:
            self.search_lbl.config(text="")
            self.redraw()
            return
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            for i in range(len(self.doc)):
                for r in self.doc[i].search_for(term):  # case-insensitive
                    self.matches.append((i, r))
        finally:
            self.config(cursor="")
        if not self.matches:
            has_text = any(self.doc[i].get_text("text").strip() for i in range(len(self.doc)))
            if has_text:
                self.search_lbl.config(text="No matches")
            else:
                self.search_lbl.config(text="No text layer (scanned image?)")
            self.redraw()
            return
        # start from the first match on or after the current page
        self.match_idx = next((k for k, (pg, _r) in enumerate(self.matches) if pg >= self.page_no), 0)
        self.goto_match()

    def step_match(self, d):
        if not self.doc or not self.matches:
            return
        self.match_idx = (self.match_idx + d) % len(self.matches)
        self.goto_match()

    def goto_match(self):
        pg, r = self.matches[self.match_idx]
        if pg != self.page_no:
            self.page_no = pg
            self.unit_var.set(self.state.unit)
            self._set_result("")
        self.update_idletasks()
        cw, ch = max(self.canvas.winfo_width(), 50), max(self.canvas.winfo_height(), 50)
        self.zoom = min(max(self.zoom, 1.5), 30.0)
        self.off_x = cw / 2 - (r.x0 + r.x1) / 2 * self.zoom
        self.off_y = ch / 2 - (r.y0 + r.y1) / 2 * self.zoom
        self.search_lbl.config(text=f"{self.match_idx + 1} / {len(self.matches)}  (page {pg + 1})")
        self.redraw()

    def clear_search(self):
        self.search_var.set("")
        self.search_term = ""
        self.matches, self.match_idx = [], -1
        self.search_lbl.config(text="")
        if self.doc:
            self.redraw()

    # ------------------------------------------------------ live preview
    def _unit_abbr(self):
        return "ft" if self.state.unit == "feet" else "m"

    def _len_text(self, d_pts):
        """Format a PDF-point distance as Kadi (and feet). Needs scale to be set."""
        s = self.state
        real = d_pts / s.pts_per_unit
        ft = real if s.unit == "feet" else real * FT_PER_M
        return f"{ft / FT_PER_KADI:,.1f} Kadi ({ft:,.1f} ft)"

    def _on_hover(self, e):
        self._mouse = (e.x, e.y)
        self._draw_preview()

    def _on_leave(self, _e):
        self._mouse = None
        self.canvas.delete("preview")

    def _draw_preview(self):
        """Rubber-band line from the last placed point to the cursor."""
        c = self.canvas
        c.delete("preview")
        if not self.doc or not self._mouse or self._dragging:
            return
        mx, my = self._mouse
        p = self.to_pdf(mx, my)
        if not self._page().rect.contains(fitz.Point(*p)):
            return

        s = self.state
        cal = self.mode.get() == MODE_CAL
        color = "#e00000" if cal else "#ff8c00"

        anchor = None
        if cal and len(s.cal_pts) == 1:
            anchor = s.cal_pts[0]
        elif not cal and s.poly:
            anchor = s.poly[-1]

        # ring at the cursor = exact point that will be placed
        c.create_oval(mx - 6, my - 6, mx + 6, my + 6, outline=color, width=1, tags="preview")
        if anchor is None:
            return

        ax, ay = self.to_canvas(anchor)
        c.create_line(ax, ay, mx, my, fill=color, width=2, dash=(4, 3), tags="preview")

        # faint closing guide back to the first point
        if not cal and len(s.poly) >= 2:
            fx, fy = self.to_canvas(s.poly[0])
            c.create_line(mx, my, fx, fy, fill="#888888", width=1, dash=(2, 4), tags="preview")

        d_pts = math.dist(anchor, p)
        if s.pts_per_unit and not cal:
            text = self._len_text(d_pts)
        else:
            text = f"{d_pts:.1f} pdf-pt"
        t = c.create_text(mx + 14, my + 14, text=text, anchor="nw", fill=color,
                          font=("Segoe UI", 9, "bold"), tags="preview")
        bx = c.bbox(t)
        if bx:
            bg = c.create_rectangle(bx[0] - 2, bx[1] - 1, bx[2] + 2, bx[3] + 1,
                                    fill="white", outline=color, tags="preview")
            c.tag_lower(bg, t)

    # coordinate transforms
    def to_canvas(self, p):
        return p[0] * self.zoom + self.off_x, p[1] * self.zoom + self.off_y

    def to_pdf(self, x, y):
        return (x - self.off_x) / self.zoom, (y - self.off_y) / self.zoom

    # ------------------------------------------------------------ drawing
    def redraw(self):
        c = self.canvas
        c.delete("all")
        self._resize_job = None
        if not self.doc:
            c.create_text(c.winfo_width() / 2, c.winfo_height() / 2, fill="white",
                          font=("Segoe UI", 14), text="Click 'Open PDF...' to load a land map")
            self._update_labels()
            return
        w, h = c.winfo_width(), c.winfo_height()
        page = self._page()
        vis = fitz.Rect(*self.to_pdf(0, 0), *self.to_pdf(w, h)) & page.rect
        if not vis.is_empty and vis.width > 0 and vis.height > 0:
            try:
                pix = page.get_pixmap(matrix=fitz.Matrix(self.zoom, self.zoom), clip=vis, alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                self.photo = ImageTk.PhotoImage(img)
                ir = pix.irect
                c.create_image(self.off_x + ir[0], self.off_y + ir[1],
                               image=self.photo, anchor="nw")
            except Exception as e:  # keep the app alive on odd pages
                c.create_text(10, 10, anchor="nw", fill="red", text=f"Render error: {e}")
                print("Render error:", e)
        self._draw_overlay()
        self._draw_preview()
        self._update_labels()

    def _draw_overlay(self):
        c, s = self.canvas, self.state
        # Search matches (outline only, so the map text underneath stays readable)
        for i, (pg, r) in enumerate(self.matches):
            if pg != self.page_no:
                continue
            x0, y0 = self.to_canvas((r.x0, r.y0))
            x1, y1 = self.to_canvas((r.x1, r.y1))
            cur = (i == self.match_idx)
            c.create_rectangle(x0 - 2, y0 - 2, x1 + 2, y1 + 2,
                               outline="#ff2d95" if cur else "#ffb800",
                               width=3 if cur else 2)
        # Calibration
        cp = [self.to_canvas(p) for p in s.cal_pts]
        if len(cp) == 2:
            c.create_line(*cp[0], *cp[1], fill="#e00000", width=2)
            mx, my = (cp[0][0] + cp[1][0]) / 2, (cp[0][1] + cp[1][1]) / 2
            c.create_text(mx, my - 12, text="scale segment", fill="#e00000", font=("Segoe UI", 9, "bold"))
        for x, y in cp:
            c.create_oval(x - 5, y - 5, x + 5, y + 5, outline="#e00000", width=2)
            c.create_line(x - 9, y, x + 9, y, fill="#e00000")
            c.create_line(x, y - 9, x, y + 9, fill="#e00000")
        # Boundary
        pp = [self.to_canvas(p) for p in s.poly]
        if len(pp) >= 2:
            flat = [v for pt in pp for v in pt]
            c.create_line(*flat, fill="#0050ff", width=2)
            if len(pp) >= 3:
                c.create_line(*pp[-1], *pp[0], fill="#0050ff", width=2, dash=(6, 4))
        r = 3 if len(pp) > 40 else 4
        for i, (x, y) in enumerate(pp):
            col = "#00a000" if i == 0 else "#0050ff"
            c.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="white")
        if len(pp) <= 30:
            for i, (x, y) in enumerate(pp, 1):
                c.create_text(x + 8, y - 8, text=str(i), fill="#0050ff", font=("Segoe UI", 8, "bold"))

        # Segment length labels in Kadi (only when scale is set and not too crowded)
        n = len(s.poly)
        if s.pts_per_unit and 2 <= n <= 30:
            for i in range(n if n >= 3 else 1):
                a, b = s.poly[i], s.poly[(i + 1) % n]
                (ax, ay), (bx_, by_) = self.to_canvas(a), self.to_canvas(b)
                c.create_text((ax + bx_) / 2, (ay + by_) / 2 - 10,
                              text=self._len_text(math.dist(a, b)), fill="#003399",
                              font=("Segoe UI", 8))

    # ------------------------------------------------------- mouse input
    def _on_press(self, e):
        self._press = (e.x, e.y)
        self._last = (e.x, e.y)
        self._dragging = False
        self._pan_only = e.num in (2, 3)

    def _on_motion(self, e):
        if not self._press:
            return
        if not self._dragging and math.dist(self._press, (e.x, e.y)) > 4:
            self._dragging = True
        if self._dragging:
            self.off_x += e.x - self._last[0]
            self.off_y += e.y - self._last[1]
            self.redraw()
        self._last = (e.x, e.y)

    def _on_release(self, e):
        self._end_press(not self._dragging and not self._pan_only, e)

    def _end_press(self, is_click, e=None):
        self._press = None
        if is_click and e is not None:
            self._handle_click(e.x, e.y)
        self._dragging = False

    def _handle_click(self, x, y):
        if not self.doc:
            messagebox.showinfo("No PDF", "Please open a PDF first.")
            return
        p = self.to_pdf(x, y)
        if not self._page().rect.contains(fitz.Point(*p)):
            return
        s = self.state
        if self.mode.get() == MODE_CAL:
            if len(s.cal_pts) >= 2:
                s.cal_pts = []
            s.cal_pts.append(p)
            s.pts_per_unit = None  # must re-set after new points
        else:
            s.poly.append(p)
        self._mouse = (x, y)
        self.redraw()

    # ------------------------------------------------------------ actions
    def set_scale(self):
        if not self.doc:
            return messagebox.showwarning("No PDF", "Open a PDF first.")
        s = self.state
        if len(s.cal_pts) != 2:
            return messagebox.showwarning("Calibration", "Click exactly two points on the scale bar "
                                          "(Calibrate mode) first.")
        try:
            real = float(self.dist_var.get().strip())
        except ValueError:
            return messagebox.showwarning("Calibration", "Enter the real distance as a number, e.g. 50.")
        if real <= 0 or not math.isfinite(real):
            return messagebox.showwarning("Calibration", "The real distance must be greater than zero.")
        d = math.dist(*s.cal_pts)
        if d < 1e-6:
            return messagebox.showwarning("Calibration", "The two scale points are identical. "
                                          "Click two different points.")
        s.pts_per_unit = d / real
        s.unit = self.unit_var.get()
        self.mode.set(MODE_TRACE)
        self._update_status()
        self.redraw()

    def clear_calibration(self):
        s = self.state
        s.cal_pts, s.pts_per_unit = [], None
        self.redraw()

    def undo_point(self):
        if self.doc and self.state.poly:
            self.state.poly.pop()
            self.redraw()

    def clear_points(self):
        if self.doc and self.state.poly:
            if messagebox.askyesno("Clear points", "Remove all boundary points on this page?"):
                self.state.poly.clear()
                self._set_result("")
                self.redraw()

    def calculate(self):
        if not self.doc:
            return messagebox.showwarning("No PDF", "Open a PDF first.")
        s = self.state
        if not s.pts_per_unit:
            return messagebox.showwarning("Scale missing", "Calibrate the scale first: click two points on the "
                                          "scale bar, enter the distance and press 'Set scale'.")
        if len(s.poly) < 3:
            return messagebox.showwarning("Not enough points", "Click at least 3 boundary points.")
        try:
            lagi_hath = float(self.lagi_var.get().strip())
            if lagi_hath <= 0 or not math.isfinite(lagi_hath):
                raise ValueError
        except ValueError:
            return messagebox.showwarning("Lagi size", "Enter a valid positive number of Hath for 1 Lagi.")
        lagi_ft = lagi_hath * FT_PER_HATH
        dhur_sqft = lagi_ft ** 2                      # 1 Lagi x 1 Lagi = 1 Dhur
        kattha_sqft = dhur_sqft * DHUR_PER_KATTHA     # 20 Dhur = 1 Kattha

        real_pts = [(x / s.pts_per_unit, y / s.pts_per_unit) for x, y in s.poly]
        area_u = shoelace_area(real_pts)
        per_u = perimeter(real_pts)
        if area_u <= 0:
            return messagebox.showwarning("Degenerate shape", "The points enclose no area (all in a line?). "
                                          "Adjust the boundary points.")
        if s.unit == "feet":
            sqft, per_ft = area_u, per_u
        else:
            sqft, per_ft = area_u * SQFT_PER_SQM, per_u * FT_PER_M

        sqm = sqft / SQFT_PER_SQM
        acre = sqft / SQFT_PER_ACRE
        decimal = sqft / SQFT_PER_DECIMAL
        kattha = sqft / kattha_sqft
        bigha = kattha / KATTHA_PER_BIGHA

        # Whole-number split: 20 Dhurki = 1 Dhur, 20 Dhur = 1 Kattha, 20 Kattha = 1 Bigha
        total_dhurki = round(sqft / dhur_sqft * DHURKI_PER_DHUR)
        b_int, rem = divmod(total_dhurki, DHURKI_PER_BIGHA)
        k_int, rem = divmod(rem, DHURKI_PER_KATTHA)
        d_int, dk_int = divmod(rem, DHURKI_PER_DHUR)

        lines = [
            f"Boundary points : {len(s.poly)}",
            "",
            f"Square feet  : {sqft:,.2f}",
            f"Square metres: {sqm:,.2f}",
            f"Acres        : {acre:,.4f}",
            f"Dismil       : {decimal:,.3f}",
            "Bigha-Kattha-Dhur-Dhurki:",
            f" {b_int} Bigha {k_int} Kattha {d_int} Dhur {dk_int} Dhurki",
            f"Bigha        : {bigha:,.4f}",
            "",
            f"Perimeter    : {per_ft:,.2f} ft",
            f"             : {per_ft / FT_PER_M:,.2f} m",
            f"             : {per_ft / FT_PER_KADI:,.2f} Kadi",
            "",
            f"1 Lagi = {lagi_hath:g} Hath = {lagi_ft:g} ft",
            f"1 Dhur = {dhur_sqft:,.4f} sq ft",
            f"1 Kattha = {kattha_sqft:,.4f} sq ft",
            "ESTIMATE - not a legal document",
        ]
        self._set_result("\n".join(lines))
        if not self.disclaimer_ack:
            self.disclaimer_ack = True
            messagebox.showinfo("Please note", DISCLAIMER)

    def _set_result(self, text):
        self.result.config(state="normal")
        self.result.delete("1.0", tk.END)
        self.result.insert("1.0", text)
        self.result.config(state="disabled")


def _ask_password(parent):
    win = tk.Toplevel(parent)
    win.title("Password required")
    win.transient(parent)
    win.grab_set()
    ttk.Label(win, text="This PDF is password-protected:").pack(padx=12, pady=(12, 4))
    var = tk.StringVar()
    ent = ttk.Entry(win, textvariable=var, show="*", width=28)
    ent.pack(padx=12)
    ent.focus_set()
    out = {"v": None}

    def ok(_e=None):
        out["v"] = var.get()
        win.destroy()
    ent.bind("<Return>", ok)
    ttk.Button(win, text="OK", command=ok).pack(pady=10)
    parent.wait_window(win)
    return out["v"]


if __name__ == "__main__":
    app = App()
    print("Tk version:", tk.TkVersion)
    if tk.TkVersion < 8.6:
        messagebox.showwarning(
            "Old Tk detected",
            f"This Python uses an old Tk ({tk.TkVersion}) that may draw a blank "
            "window on macOS.\nInstall Python from python.org and run the app with it.")
    app.mainloop()