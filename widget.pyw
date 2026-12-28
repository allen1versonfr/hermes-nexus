"""AI Usage: a tray icon, a panel, and an optional always-on-top corner view.

Design read: a glanceable utility for one person, in the vault's dark look. ENERGY 1 / RHYTHM 2 / MOTION 1.
- The dot is the vault graph's dot, in the same colors. A hollow dot means that service is out.
- The one large line says what is running out, because that is the question being asked.
- Bars show what is left, so they empty like a battery.
- Segoe UI, because this sits next to the Windows tray.
"""
import ctypes, json, os, queue, threading, time, tkinter as tk
from ctypes import wintypes
from PIL import Image, ImageDraw
import pystray
from sources import LOW, SERVICES, headline, left_text, read, when

REFRESH_SECONDS = 300
SETTINGS = os.path.join(os.environ["LOCALAPPDATA"], "usage-widget", "settings.json")
BG, TRACK, TEXT, MUTED = "#1E1E1E", "#3A3A3A", "#F2F0EB", "#B4B0A8"
FONT = "Segoe UI"


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            return {"corner": False, "where": "se", **json.load(f)}
    except (OSError, ValueError):
        return {"corner": False, "where": "se"}


def work_area():
    r = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)
    return r.left, r.top, r.right, r.bottom


def summary(state):
    """state: {name: (limits, error)}"""
    heads = {n: headline(l) for n, (l, _) in state.items() if l}
    if not heads:
        return "Can't read any service" if len(state) == len(SERVICES) else "Checking your services"
    out = [n for n, h in heads.items() if h.left <= 0]
    low = [n for n, h in heads.items() if 0 < h.left <= LOW]
    join = lambda names, word: f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} {word}."
    parts = ([join(out, "out")] if out else []) + ([join(low, "low")] if low else [])
    return " ".join(parts) or "Nothing is running low."


def tray_image(state):
    """One bar per service, as tall as what is left."""
    img = Image.new("RGBA", (64, 64))
    d = ImageDraw.Draw(img)
    for i, (name, color, _, _) in enumerate(SERVICES):
        x, limits = i * 11, state.get(name, (None, ""))[0]
        d.rectangle((x, 0, x + 7, 63), fill="#6A6A6A")
        if limits:
            h = headline(limits).left
            if h > 0:
                d.rectangle((x, 63 - max(6, int(63 * h)), x + 7, 63), fill=color)
    return img


class App:
    def __init__(self):
        self.state, self.read_at, self.busy = {}, None, False
        self.inbox, self.settings, self.hidden_at = queue.Queue(), load_settings(), 0
        self.root = tk.Tk()
        self.root.withdraw()
        self.px = self.root.winfo_fpixels("1i") / 96
        self.corner_on = tk.BooleanVar(value=self.settings["corner"])
        self.build_panel()
        self.corner = self.window()
        self.tray = pystray.Icon("hermes-nexus", tray_image({}), "Hermes Nexus", pystray.Menu(
            pystray.MenuItem("Show usage", lambda: self.inbox.put(self.toggle_panel), default=True),
            pystray.MenuItem("Keep in corner", lambda: self.inbox.put(self.flip_corner), checked=lambda _: self.settings["corner"]),
            pystray.MenuItem("Refresh now", lambda: self.inbox.put(self.refresh)),
            pystray.MenuItem("Quit", lambda: self.inbox.put(self.quit))))
        self.tray.run_detached()
        self.draw()
        self.pump()
        self.tick()

    def s(self, n):
        return round(n * self.px)

    def window(self):
        w = tk.Toplevel(self.root, bg=BG, highlightthickness=1, highlightbackground=TRACK, highlightcolor=TRACK)
        w.withdraw()
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        return w

    def label(self, parent, text, size=9, color=TEXT, **kw):
        return tk.Label(parent, text=text, bg=BG, fg=color, font=(FONT, size, kw.pop("weight", "normal")), bd=0, padx=0, pady=0, **kw)

    def dot(self, parent, color, out):
        n = self.s(10)
        c = tk.Canvas(parent, width=n + 2, height=n + 2, bg=BG, highlightthickness=0)
        c.create_oval(1, 1, n, n, outline=color, width=self.s(2), fill=BG if out else color)
        return c

    # ---- panel ----
    def build_panel(self):
        self.panel = self.window()
        pad = tk.Frame(self.panel, bg=BG)
        pad.pack(padx=self.s(18), pady=self.s(16))
        self.title = self.label(pad, "", 14, weight="bold", wraplength=self.s(324), justify="left", anchor="w")
        self.title.pack(fill="x")
        self.body = tk.Frame(pad, bg=BG)
        self.body.pack(fill="x", pady=(self.s(4), self.s(14)))
        foot = tk.Frame(pad, bg=BG)
        foot.pack(fill="x")
        focus = dict(highlightthickness=2, highlightbackground=BG, highlightcolor=TEXT, bd=0, relief="flat", font=(FONT, 9), cursor="hand2")
        tk.Checkbutton(foot, text="Keep in corner", variable=self.corner_on, command=self.set_corner, bg=BG, fg=TEXT, selectcolor=BG,
                       activebackground=BG, activeforeground=TEXT, padx=self.s(4), pady=self.s(6), **focus).pack(side="left")
        self.button = tk.Button(foot, text="Refresh", command=self.refresh, bg=TRACK, fg=TEXT, activebackground="#4A4A4A", activeforeground=TEXT,
                                disabledforeground=MUTED, padx=self.s(14), pady=self.s(5), **focus)
        self.button.pack(side="right")
        self.button.bind("<Return>", lambda e: self.button.invoke())
        self.stamp = self.label(foot, "", 8, MUTED)
        self.stamp.pack(side="right", padx=self.s(10))
        self.panel.bind("<Escape>", lambda e: self.hide_panel())
        self.panel.bind("<FocusOut>", lambda e: self.root.after(80, self.hide_if_unfocused))

    def draw_body(self):
        for w in self.body.winfo_children():
            w.destroy()
        for name, color, _, _ in SERVICES:
            limits, error = self.state.get(name, (None, ""))
            head = tk.Frame(self.body, bg=BG)
            head.pack(fill="x", pady=(self.s(14), self.s(3)))
            self.dot(head, color, bool(limits) and headline(limits).left <= 0).pack(side="left", padx=(0, self.s(8)))
            self.label(head, name, 10, weight="bold").pack(side="left")
            if not limits:
                self.label(self.body, error or "Checking...", 9, MUTED, anchor="w", justify="left", wraplength=self.s(300)).pack(fill="x", padx=(self.s(20), 0))
                continue
            for l in limits:
                row = tk.Frame(self.body, bg=BG)
                row.pack(fill="x", padx=(self.s(20), 0), pady=self.s(1))
                row.columnconfigure(3, weight=1)
                self.label(row, l.label, 9, MUTED, width=14, anchor="w").grid(row=0, column=0)
                w, h = self.s(76), self.s(6)
                bar = tk.Canvas(row, width=w, height=h, bg=TRACK, highlightthickness=0)
                if l.left > 0:
                    bar.create_rectangle(0, 0, max(2, round(w * l.left)), h, fill=color, width=0)
                bar.grid(row=0, column=1, padx=(0, self.s(10)))
                self.label(row, left_text(l), 9, weight="bold" if l.left <= LOW else "normal").grid(row=0, column=2, sticky="w")
                if l.resets and l.left < 1:
                    self.label(row, f"resets {when(l.resets)}", 8, MUTED).grid(row=0, column=3, sticky="e", padx=(self.s(10), 0))
                if l.note:
                    self.label(row, l.note, 8, MUTED).grid(row=1, column=1, columnspan=3, sticky="w")

    # ---- corner ----
    def draw_corner(self):
        for w in self.corner.winfo_children():
            w.destroy()
        pad = tk.Frame(self.corner, bg=BG)
        pad.pack(padx=self.s(10), pady=self.s(7))
        pad.columnconfigure(1, weight=1)
        for i, (name, color, _, _) in enumerate(SERVICES):
            limits, error = self.state.get(name, (None, ""))
            h = headline(limits) if limits else None
            self.dot(pad, color, bool(h) and h.left <= 0).grid(row=i, column=0, padx=(0, self.s(7)), pady=self.s(2))
            self.label(pad, name, 9, MUTED).grid(row=i, column=1, sticky="w", padx=(0, self.s(14)))
            text = left_text(h) if h else ("Can't read" if error else "...")
            if h and h.left <= 0 and h.resets:
                text = f"Out until {when(h.resets)}"
            self.label(pad, text, 9, weight="bold" if h and h.left <= LOW else "normal").grid(row=i, column=2, sticky="e")
        self.bind_drag(self.corner)

    def bind_drag(self, w):
        w.bind("<Button-1>", self.drag_start)
        w.bind("<B1-Motion>", self.drag_move)
        w.bind("<ButtonRelease-1>", self.drag_end)
        for c in w.winfo_children():
            self.bind_drag(c)

    def drag_start(self, e):
        self.grab = (e.x_root, e.y_root, self.corner.winfo_x(), self.corner.winfo_y())
        self.moved = False

    def drag_move(self, e):
        dx, dy = e.x_root - self.grab[0], e.y_root - self.grab[1]
        self.moved = self.moved or abs(dx) + abs(dy) > self.s(5)
        if self.moved:
            self.corner.geometry(f"+{self.grab[2] + dx}+{self.grab[3] + dy}")

    def drag_end(self, e):
        if not self.moved:
            return self.toggle_panel()
        l, t, r, b = work_area()
        mid_x = self.corner.winfo_x() + self.corner.winfo_width() / 2
        mid_y = self.corner.winfo_y() + self.corner.winfo_height() / 2
        self.settings["where"] = ("n" if mid_y < (t + b) / 2 else "s") + ("w" if mid_x < (l + r) / 2 else "e")
        self.save()
        self.place(self.corner, self.settings["where"])

    def place(self, w, where):
        w.update_idletasks()
        l, t, r, b = work_area()
        gap, wide, high = self.s(12), w.winfo_reqwidth(), w.winfo_reqheight()
        x = l + gap if "w" in where else r - wide - gap
        if w is self.panel and self.settings["corner"] and self.settings["where"] == "se":
            x -= self.corner.winfo_reqwidth() + gap  # sit beside the corner view, not under it
        y = t + gap if "n" in where else b - high - gap
        w.geometry(f"{wide}x{high}+{x}+{y}")

    # ---- actions ----
    def toggle_panel(self):
        # Clicking the tray icon takes focus first, which already closed the panel.
        if self.panel.winfo_viewable() or time.time() - self.hidden_at < 0.4:
            return self.hide_panel()
        self.place(self.panel, "se")
        self.panel.deiconify()
        self.panel.lift()
        self.panel.focus_force()

    def hide_panel(self):
        if self.panel.winfo_viewable():
            self.panel.withdraw()
            self.hidden_at = time.time()

    def hide_if_unfocused(self):
        if self.root.focus_displayof() is None:
            self.hide_panel()

    def flip_corner(self):
        self.corner_on.set(not self.corner_on.get())
        self.set_corner()

    def set_corner(self):
        self.settings["corner"] = self.corner_on.get()
        self.save()
        self.show_corner()
        if self.panel.winfo_viewable():
            self.place(self.panel, "se")
        self.tray.update_menu()

    def show_corner(self):
        if self.settings["corner"]:
            self.place(self.corner, self.settings["where"])
            self.corner.deiconify()
        else:
            self.corner.withdraw()

    def save(self):
        os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
        with open(SETTINGS, "w", encoding="utf-8") as f:
            json.dump(self.settings, f)

    def quit(self):
        self.tray.stop()
        self.root.destroy()

    # ---- data ----
    def refresh(self):
        if self.busy:
            return
        self.busy = True
        self.button.config(state="disabled", text="Checking")
        threading.Thread(target=self.read_all, daemon=True).start()

    def read_all(self):
        results = {}
        threads = [threading.Thread(target=lambda s=s: results.update({s[0]: read(s)}), daemon=True) for s in SERVICES]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.inbox.put(lambda: self.show_results(results))

    def show_results(self, results):
        self.state, self.read_at, self.busy = results, time.time(), False
        self.button.config(state="normal", text="Refresh")
        self.draw()

    def draw(self):
        self.title.config(text=summary(self.state))
        self.stamp.config(text=f"Checked {when(self.read_at)}" if self.read_at else "")
        self.draw_body()
        self.draw_corner()
        self.show_corner()
        if self.panel.winfo_viewable():
            self.place(self.panel, "se")
        self.tray.icon = tray_image(self.state)
        tip = [f"{n}: {left_text(headline(l)) if l else '?'}" for n, (l, _) in self.state.items()]
        self.tray.title = ("\n".join(tip) or "Hermes Nexus")[:127]  # Windows cuts tooltips at 128

    def tick(self):
        self.refresh()
        self.root.after(REFRESH_SECONDS * 1000, self.tick)

    def pump(self):
        """Tk is single-threaded, so the tray and reader threads hand their work over here."""
        while not self.inbox.empty():
            action = self.inbox.get()
            action()
            if action == self.quit:
                return
        self.root.after(80, self.pump)


if __name__ == "__main__":
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    ctypes.windll.kernel32.CreateMutexW(None, False, "ai-usage-widget")
    if ctypes.windll.kernel32.GetLastError() != 183:  # 183: already running
        App().root.mainloop()
