import os, queue, sys, threading, traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import clipper


class QueueWriter:
    def __init__(self, q):
        self.q = q

    def write(self, s):
        if s:
            self.q.put(s)

    def flush(self):
        pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Clipper - long video to TikTok clips")
        self.geometry("720x560")
        self.q = queue.Queue()
        self.out_dir = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Videos", "clips"))
        self.source = tk.StringVar()
        self.num = tk.IntVar(value=6)
        self.min_len = tk.IntVar(value=30)
        self.max_len = tk.IntVar(value=75)
        self.layout = tk.StringVar(value="crop")
        self.picker = tk.StringVar(value="heuristic")
        self.whisper = tk.StringVar(value="base")
        self.language = tk.StringVar(value="en")

        pad = {"padx": 8, "pady": 4}
        f = ttk.Frame(self)
        f.pack(fill="x", **pad)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="YouTube link or video file:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=self.source).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(f, text="Browse...", command=self.browse_file).grid(row=0, column=2, **pad)

        ttk.Label(f, text="Save clips to:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=self.out_dir).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(f, text="Browse...", command=self.browse_out).grid(row=1, column=2, **pad)

        o = ttk.Frame(self)
        o.pack(fill="x", **pad)
        ttk.Label(o, text="Clips:").grid(row=0, column=0, sticky="e", **pad)
        ttk.Spinbox(o, from_=1, to=30, width=5, textvariable=self.num).grid(row=0, column=1, **pad)
        ttk.Label(o, text="Min sec:").grid(row=0, column=2, sticky="e", **pad)
        ttk.Spinbox(o, from_=10, to=120, width=5, textvariable=self.min_len).grid(row=0, column=3, **pad)
        ttk.Label(o, text="Max sec:").grid(row=0, column=4, sticky="e", **pad)
        ttk.Spinbox(o, from_=15, to=180, width=5, textvariable=self.max_len).grid(row=0, column=5, **pad)

        ttk.Label(o, text="Layout:").grid(row=1, column=0, sticky="e", **pad)
        ttk.Combobox(o, textvariable=self.layout, values=["crop", "blur"], width=10,
                     state="readonly").grid(row=1, column=1, columnspan=2, sticky="w", **pad)
        ttk.Label(o, text="Picker:").grid(row=1, column=3, sticky="e", **pad)
        ttk.Combobox(o, textvariable=self.picker, values=["heuristic", "ollama", "anthropic"],
                     width=10, state="readonly").grid(row=1, column=4, columnspan=2, sticky="w", **pad)
        ttk.Label(o, text="Whisper:").grid(row=2, column=0, sticky="e", **pad)
        ttk.Combobox(o, textvariable=self.whisper,
                     values=["tiny", "base", "small", "medium", "large-v3"], width=10,
                     state="readonly").grid(row=2, column=1, columnspan=2, sticky="w", **pad)
        ttk.Label(o, text="Language:").grid(row=2, column=3, sticky="e", **pad)
        ttk.Combobox(o, textvariable=self.language,
                     values=["en", "auto", "nl", "es", "de", "fr", "pt", "it"], width=10,
                     state="readonly").grid(row=2, column=4, columnspan=2, sticky="w", **pad)

        self.btn = ttk.Button(self, text="Make clips", command=self.start)
        self.btn.pack(pady=6)
        self.bar = ttk.Progressbar(self, mode="indeterminate")
        self.bar.pack(fill="x", padx=8)

        self.log = tk.Text(self, height=14, state="disabled", wrap="word")
        self.log.pack(fill="both", expand=True, **pad)
        self.say("Paste a link or pick a file, then press 'Make clips'.\n"
                 "First run downloads the speech model (needs internet, one time).\n")
        self.after(100, self.pump)

    def say(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def pump(self):
        try:
            while True:
                self.say(self.q.get_nowait())
        except queue.Empty:
            pass
        self.after(100, self.pump)

    def browse_file(self):
        p = filedialog.askopenfilename(filetypes=[("Video", "*.mp4 *.mkv *.mov *.webm *.avi"), ("All", "*.*")])
        if p:
            self.source.set(p)

    def browse_out(self):
        p = filedialog.askdirectory()
        if p:
            self.out_dir.set(p)

    def start(self):
        src = self.source.get().strip().strip('"')
        if not src:
            messagebox.showwarning("Clipper", "Paste a YouTube link or choose a video file first.")
            return
        self.btn.configure(state="disabled")
        self.bar.start(12)
        threading.Thread(target=self.work, args=(src,), daemon=True).start()

    def work(self, src):
        sys.stdout = sys.stderr = QueueWriter(self.q)
        try:
            out = clipper.process(src, self.num.get(), self.min_len.get(), self.max_len.get(),
                                  self.picker.get(), None, self.whisper.get(), self.layout.get(),
                                  self.out_dir.get(), self.language.get())
            if os.name == "nt":
                os.startfile(out)
        except Exception:
            print("\nERROR:\n" + traceback.format_exc())
        finally:
            self.after(0, self.finish)

    def finish(self):
        self.bar.stop()
        self.btn.configure(state="normal")


if __name__ == "__main__":
    App().mainloop()
