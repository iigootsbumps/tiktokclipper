import json, os, queue, subprocess, sys, threading, time, traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import clipper

ROOT = os.path.join(os.path.expanduser("~"), "Videos", "Clipper")
LIB = os.path.join(ROOT, "library.json")
BG, PANEL, LINE, SEL = "#ffffff", "#f6f6f8", "#e5e5ea", "#eaf1ff"
FONT = ("Segoe UI", 10)


# ------------------------------------------------------------------ helpers
def load_lib():
    try:
        with open(LIB, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"sources": []}


def save_lib(lib):
    os.makedirs(ROOT, exist_ok=True)
    with open(LIB, "w", encoding="utf-8") as f:
        json.dump(lib, f, indent=1)


def open_path(p):
    if os.name == "nt":
        os.startfile(p)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", p])


def show_in_folder(p):
    p = os.path.normpath(p)
    if os.name == "nt":
        subprocess.Popen(["explorer", f"/select,{p}"])
    else:
        open_path(os.path.dirname(p))


def fmt(t):
    t = int(t)
    return f"{t // 60}:{t % 60:02d}"


class QueueWriter:
    def __init__(self, q):
        self.q = q

    def write(self, s):
        if s:
            self.q.put(s)

    def flush(self):
        pass


# ---------------------------------------------------------------------- app
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Clipper")
        self.geometry("1180x720")
        self.minsize(900, 560)
        self.configure(bg=BG)
        self.lib = load_lib()
        self.expanded = set()
        self.vars = {}
        self.active = None  # ("clip", src, clip) | ("src", src)
        self.imgs = {}
        self.filter = tk.StringVar(value="All")
        self.q = queue.Queue()
        self.logbuf = []
        self.logwin = self.logtext = None
        self.busy = False
        self.status = tk.StringVar(value="Ready. Click Upload New to make clips.")
        ttk.Style(self).configure("TButton", font=FONT, padding=6)
        self.build_ui()
        self.render_list()
        self.render_detail()
        self.after(100, self.pump)

    # ---- layout
    def build_ui(self):
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=24, pady=(18, 8))
        tk.Label(head, text="Content", bg=BG, font=("Segoe UI", 20, "bold")).pack(side="left")
        self.btn_upload = tk.Button(head, text="+  Upload New", bg="#111", fg="white", bd=0,
                                    font=("Segoe UI", 10, "bold"), padx=16, pady=8,
                                    activebackground="#333", activeforeground="white",
                                    command=self.upload_dialog)
        self.btn_upload.pack(side="right")

        tools = tk.Frame(self, bg=BG)
        tools.pack(fill="x", padx=24, pady=(0, 8))
        ttk.Combobox(tools, textvariable=self.filter, values=["All", "Ready", "Posted"],
                     width=9, state="readonly").pack(side="left")
        self.filter.trace_add("write", lambda *_: self.render_list())
        ttk.Button(tools, text="Mark selected as posted",
                   command=self.mark_selected).pack(side="left", padx=(12, 4))
        ttk.Button(tools, text="Delete selected", command=self.delete_selected).pack(side="left", padx=4)
        ttk.Button(tools, text="Open clips folder",
                   command=lambda: (os.makedirs(ROOT, exist_ok=True), open_path(ROOT))).pack(side="right")

        bottom = tk.Frame(self, bg=PANEL)
        bottom.pack(side="bottom", fill="x")
        self.bar = ttk.Progressbar(bottom, mode="indeterminate", length=140)
        self.bar.pack(side="left", padx=12, pady=8)
        tk.Label(bottom, textvariable=self.status, bg=PANEL, anchor="w", font=FONT).pack(
            side="left", fill="x", expand=True)
        ttk.Button(bottom, text="Log", command=self.show_log).pack(side="right", padx=12, pady=4)

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(24, 0))
        self.canvas = tk.Canvas(left, bg=BG, highlightthickness=0)
        sb = ttk.Scrollbar(left, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=BG)
        win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfig(win, width=e.width))
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all(
            "<MouseWheel>", lambda ev: self.canvas.yview_scroll(int(-ev.delta / 120), "units")))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

        self.detail = tk.Frame(body, bg=PANEL, width=340)
        self.detail.grid(row=0, column=1, sticky="nsew", padx=(16, 0))
        self.detail.grid_propagate(False)

    def img(self, path):
        if not path or not os.path.exists(path):
            return None
        if path not in self.imgs:
            try:
                self.imgs[path] = tk.PhotoImage(file=path)
            except tk.TclError:
                return None
        return self.imgs[path]

    # ---- list
    def render_list(self):
        y = self.canvas.yview()[0]
        for w in self.inner.winfo_children():
            w.destroy()
        f = self.filter.get().lower()
        shown = 0
        for s in self.lib["sources"]:
            clips = [c for c in s["clips"] if f == "all" or c["status"] == f]
            if f != "all" and not clips:
                continue
            self.source_row(s)
            shown += 1
            if s["folder"] in self.expanded:
                for c in clips:
                    self.clip_row(s, c)
        if not shown:
            tk.Label(self.inner, bg=BG, fg="#888", font=("Segoe UI", 11), pady=80,
                     text="Nothing here yet.\nClick  Upload New  to turn a long video into clips.").pack()
        self.update_idletasks()
        self.canvas.yview_moveto(y)

    def bind_tree(self, w, cb):
        if getattr(w, "_noclick", False) or isinstance(w, tk.Checkbutton):
            return
        w.bind("<Button-1>", cb, add="+")
        for ch in w.winfo_children():
            self.bind_tree(ch, cb)

    def row_frame(self, active):
        bg = SEL if active else BG
        row = tk.Frame(self.inner, bg=bg)
        row.pack(fill="x")
        tk.Frame(self.inner, bg=LINE, height=1).pack(fill="x")
        row.columnconfigure(3, weight=1)
        return row, bg

    def source_row(self, s):
        active = self.active and self.active[0] == "src" and self.active[1] is s
        row, bg = self.row_frame(active)
        allv = tk.BooleanVar(value=all(self.vars.get(c["id"], tk.BooleanVar()).get() for c in s["clips"]))
        tk.Checkbutton(row, variable=allv, bg=bg, activebackground=bg,
                       command=lambda: self.toggle_all(s, allv.get())).grid(row=0, column=0, padx=(8, 4), pady=10)
        tk.Label(row, bg=bg, width=0, image=self.img(s.get("thumb"))).grid(row=0, column=1, padx=6, pady=8)
        tk.Label(row, text="", bg=bg, width=1).grid(row=0, column=2)
        box = tk.Frame(row, bg=bg)
        box.grid(row=0, column=3, sticky="w", padx=6)
        tk.Label(box, text=s["title"], bg=bg, font=("Segoe UI", 11, "bold"), anchor="w").pack(anchor="w")
        open_ = s["folder"] in self.expanded
        tog = tk.Label(box, text=f"{'▾' if open_ else '▸'}  {len(s['clips'])} clips", bg=bg, fg="#555",
                       font=FONT, cursor="hand2")
        tog._noclick = True
        tog.pack(anchor="w")
        tog.bind("<Button-1>", lambda e: self.toggle_expand(s))
        tk.Label(row, text=s.get("created", ""), bg=bg, fg="#666", font=FONT).grid(row=0, column=5, padx=16)
        self.bind_tree(row, lambda e: self.select(("src", s)))

    def clip_row(self, s, c):
        active = self.active and self.active[0] == "clip" and self.active[2] is c
        row, bg = self.row_frame(active)
        tk.Label(row, bg=bg, width=5).grid(row=0, column=0)
        v = self.vars.setdefault(c["id"], tk.BooleanVar(value=False))
        tk.Checkbutton(row, variable=v, bg=bg, activebackground=bg).grid(row=0, column=1, padx=4)
        tk.Label(row, bg=bg, image=self.img(c.get("thumb"))).grid(row=0, column=2, padx=6, pady=8)
        tk.Label(row, text=c["title"], bg=bg, font=("Segoe UI", 10, "bold"), anchor="w").grid(
            row=0, column=3, sticky="w", padx=6)
        posted = c["status"] == "posted"
        tk.Label(row, text="● " + ("Posted" if posted else "Ready"), bg=bg, font=FONT,
                 fg="#1a9d4a" if posted else "#888").grid(row=0, column=4, padx=14)
        tk.Label(row, text=f"{fmt(c['end'] - c['start'])}  ·  {c.get('created', '')}", bg=bg,
                 fg="#666", font=FONT).grid(row=0, column=5, padx=16)
        self.bind_tree(row, lambda e: self.select(("clip", s, c)))

    def toggle_expand(self, s):
        self.expanded.symmetric_difference_update({s["folder"]})
        self.render_list()

    def toggle_all(self, s, val):
        for c in s["clips"]:
            self.vars.setdefault(c["id"], tk.BooleanVar()).set(val)
        self.render_list()

    def select(self, what):
        self.active = what
        self.render_list()
        self.render_detail()

    # ---- detail panel
    def render_detail(self):
        for w in self.detail.winfo_children():
            w.destroy()
        a = self.active
        if not a:
            tk.Label(self.detail, text="Select a video to see details", bg=PANEL, fg="#aaa",
                     font=("Segoe UI", 12)).place(relx=0.5, rely=0.45, anchor="center")
            return
        pad = {"padx": 16, "pady": 5}
        if a[0] == "src":
            s = a[1]
            tk.Label(self.detail, image=self.img(s.get("thumb")), bg=PANEL).pack(**pad)
            tk.Label(self.detail, text=s["title"], bg=PANEL, font=("Segoe UI", 12, "bold"),
                     wraplength=300, justify="left").pack(anchor="w", **pad)
            tk.Label(self.detail, text=f"{len(s['clips'])} clips", bg=PANEL, fg="#666").pack(anchor="w", padx=16)
            ttk.Button(self.detail, text="Open folder", command=lambda: open_path(s["folder"])).pack(fill="x", **pad)
            ttk.Button(self.detail, text="Delete all clips", command=lambda: self.delete_source(s)).pack(fill="x", **pad)
            return
        _, s, c = a
        tk.Label(self.detail, image=self.img(c.get("thumb_large")), bg=PANEL).pack(pady=(14, 6))
        tv = tk.StringVar(value=c["title"])
        e = ttk.Entry(self.detail, textvariable=tv, font=FONT)
        e.pack(fill="x", **pad)

        def commit(_=None):
            if tv.get().strip() and tv.get() != c["title"]:
                c["title"] = tv.get().strip()
                save_lib(self.lib)
                self.render_list()
        e.bind("<FocusOut>", commit)
        e.bind("<Return>", commit)
        tk.Label(self.detail, bg=PANEL, fg="#666", justify="left",
                 text=f"{fmt(c['start'])} – {fmt(c['end'])} of source  ·  {c['end'] - c['start']:.0f}s").pack(
            anchor="w", padx=16)
        ttk.Button(self.detail, text="▶  Play", command=lambda: open_path(c["file"])).pack(fill="x", **pad)
        ttk.Button(self.detail, text="Show in folder", command=lambda: show_in_folder(c["file"])).pack(fill="x", **pad)
        ttk.Button(self.detail, text="Copy title", command=lambda: self.copy(tv.get())).pack(fill="x", **pad)
        posted = c["status"] == "posted"
        ttk.Button(self.detail, text="Mark as ready" if posted else "Mark as posted",
                   command=lambda: self.set_status_of([c], "ready" if posted else "posted")).pack(fill="x", **pad)
        ttk.Button(self.detail, text="Delete clip", command=lambda: self.delete_clip(s, c)).pack(fill="x", **pad)

    def copy(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status.set("Title copied.")

    # ---- actions
    def selected_clips(self):
        return [(s, c) for s in self.lib["sources"] for c in s["clips"]
                if self.vars.get(c["id"]) and self.vars[c["id"]].get()]

    def set_status_of(self, clips, val):
        for c in clips:
            c["status"] = val
        save_lib(self.lib)
        self.render_list()
        self.render_detail()

    def mark_selected(self):
        sel = self.selected_clips()
        if sel:
            self.set_status_of([c for _, c in sel], "posted")

    def remove_files(self, c):
        for k in ("file", "thumb", "thumb_large"):
            try:
                os.remove(c[k])
            except Exception:
                pass

    def delete_clip(self, s, c):
        if messagebox.askyesno("Delete clip", f"Delete this clip from disk?\n\n{c['title']}"):
            self.remove_files(c)
            s["clips"].remove(c)
            self.after_delete()

    def delete_source(self, s):
        if messagebox.askyesno("Delete", f"Delete all {len(s['clips'])} clips of this video from disk?"):
            for c in s["clips"]:
                self.remove_files(c)
            s["clips"].clear()
            self.after_delete()

    def delete_selected(self):
        sel = self.selected_clips()
        if sel and messagebox.askyesno("Delete", f"Delete {len(sel)} selected clips from disk?"):
            for s, c in sel:
                self.remove_files(c)
                s["clips"].remove(c)
            self.after_delete()

    def after_delete(self):
        self.lib["sources"] = [s for s in self.lib["sources"] if s["clips"]]
        self.active = None
        save_lib(self.lib)
        self.render_list()
        self.render_detail()

    # ---- upload dialog
    def upload_dialog(self):
        if self.busy:
            messagebox.showinfo("Clipper", "A video is still processing. Wait for it to finish.")
            return
        d = tk.Toplevel(self)
        d.title("Upload New")
        d.transient(self)
        d.grab_set()
        d.configure(bg=BG)
        f = ttk.Frame(d, padding=18)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        src = tk.StringVar()
        num, mn, mx = tk.IntVar(value=8), tk.IntVar(value=30), tk.IntVar(value=75)
        layout, picker = tk.StringVar(value="crop"), tk.StringVar(value="heuristic")
        whisper, lang = tk.StringVar(value="base"), tk.StringVar(value="en")

        ttk.Label(f, text="YouTube link or video file").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Entry(f, textvariable=src, width=60).grid(row=1, column=0, columnspan=2, sticky="ew", pady=4)
        ttk.Button(f, text="Browse…", command=lambda: src.set(filedialog.askopenfilename(
            filetypes=[("Video", "*.mp4 *.mkv *.mov *.webm *.avi"), ("All", "*.*")]) or src.get())
                   ).grid(row=1, column=2, padx=(8, 0))
        opts = ttk.Frame(f)
        opts.grid(row=2, column=0, columnspan=3, sticky="w", pady=10)

        def field(r, c, label, widget):
            ttk.Label(opts, text=label).grid(row=r, column=c * 2, sticky="e", padx=(12 if c else 0, 4), pady=3)
            widget.grid(row=r, column=c * 2 + 1, sticky="w")
        field(0, 0, "Clips", ttk.Spinbox(opts, from_=1, to=30, width=5, textvariable=num))
        field(0, 1, "Min sec", ttk.Spinbox(opts, from_=10, to=120, width=5, textvariable=mn))
        field(0, 2, "Max sec", ttk.Spinbox(opts, from_=15, to=180, width=5, textvariable=mx))
        field(1, 0, "Layout", ttk.Combobox(opts, textvariable=layout, values=["crop", "blur"], width=9, state="readonly"))
        field(1, 1, "Picker", ttk.Combobox(opts, textvariable=picker, values=["heuristic", "ollama", "anthropic"],
                                           width=9, state="readonly"))
        field(2, 0, "Whisper", ttk.Combobox(opts, textvariable=whisper,
                                            values=["tiny", "base", "small", "medium", "large-v3"], width=9,
                                            state="readonly"))
        field(2, 1, "Language", ttk.Combobox(opts, textvariable=lang,
                                             values=["en", "auto", "nl", "es", "de", "fr", "pt", "it"], width=9,
                                             state="readonly"))

        def go():
            s = src.get().strip().strip('"')
            if not s:
                messagebox.showwarning("Clipper", "Paste a link or choose a file first.", parent=d)
                return
            d.destroy()
            self.start_job(s, dict(num=num.get(), min=mn.get(), max=mx.get(), picker=picker.get(),
                                   whisper=whisper.get(), layout=layout.get(), language=lang.get()))
        ttk.Button(f, text="Make clips", command=go).grid(row=3, column=0, columnspan=3, sticky="e")

    # ---- job
    def start_job(self, src, o):
        self.busy = True
        self.btn_upload.configure(state="disabled")
        self.bar.start(12)
        self.logbuf.clear()
        self.status.set("Starting…")
        threading.Thread(target=self.work, args=(src, o), daemon=True).start()

    def work(self, src, o):
        sys.stdout = sys.stderr = QueueWriter(self.q)
        entry = err = None
        try:
            entry = clipper.process(src, o["num"], o["min"], o["max"], o["picker"], None,
                                    o["whisper"], o["layout"], ROOT, o["language"])
        except Exception:
            err = traceback.format_exc()
            print("\nERROR:\n" + err)
        self.after(0, self.job_done, entry, err)

    def job_done(self, entry, err):
        self.busy = False
        self.bar.stop()
        self.btn_upload.configure(state="normal")
        if err:
            self.status.set("Something went wrong. Click Log for details.")
            self.show_log()
            return
        stamp = int(time.time() * 1000)
        for i, c in enumerate(entry["clips"]):
            c.update(id=f"{stamp}_{i}", status="ready", created=entry["created"])
        self.lib["sources"] = [x for x in self.lib["sources"] if x["folder"] != entry["folder"]]
        self.lib["sources"].insert(0, entry)
        self.expanded.add(entry["folder"])
        self.active = None
        save_lib(self.lib)
        self.render_list()
        self.render_detail()
        self.status.set(f"Done. {len(entry['clips'])} clips ready.")

    # ---- log
    def pump(self):
        try:
            while True:
                s = self.q.get_nowait()
                self.logbuf.append(s)
                if s.strip():
                    self.status.set(s.strip().splitlines()[-1][:140])
                if self.logtext:
                    self.logtext.insert("end", s)
                    self.logtext.see("end")
        except queue.Empty:
            pass
        self.after(100, self.pump)

    def show_log(self):
        if self.logwin and self.logwin.winfo_exists():
            self.logwin.lift()
            return
        self.logwin = tk.Toplevel(self)
        self.logwin.title("Log")
        self.logwin.geometry("760x420")
        self.logtext = tk.Text(self.logwin, wrap="word", font=("Consolas", 9))
        self.logtext.pack(fill="both", expand=True)
        self.logtext.insert("end", "".join(self.logbuf))
        self.logtext.see("end")
        self.logwin.protocol("WM_DELETE_WINDOW", self.close_log)

    def close_log(self):
        self.logtext = None
        self.logwin.destroy()


if __name__ == "__main__":
    App().mainloop()
