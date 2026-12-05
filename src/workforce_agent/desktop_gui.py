"""Employee desktop app: Thai consent window + tray icon + "my data" window.

Start with `workforce-agent app` or the windowed `WorkforceAgent.exe`.
tkinter owns the main thread; the tray icon (pystray) runs detached and
sends its menu clicks through a queue that tkinter polls.
"""
from __future__ import annotations

import queue
import sys
from pathlib import Path

from .desktop import (APP_NAME, CONSENT_TITLE, AgentController,
                      actions_option_text, consent_body)

DEFAULT_CONFIG = """\
poll_interval_sec: 2
heartbeat_sec: 60
retention_days: 30
deny_apps: [TeamViewer.exe, AnyDesk.exe, Discord.exe, Steam.exe, LINE.exe]
machine_id: ""
ingest_url: ""
capture_browser_url: true
allow_apps: [chrome.exe, msedge.exe, excel.exe]
record_poll_ms: 100
"""

FONT = ("Tahoma", 10)
FONT_BOLD = ("Tahoma", 12, "bold")
# Consolas has no Thai glyphs; Tahoma covers Thai + Latin on Windows
FONT_TEXT = ("Tahoma", 10)


def ensure_config(base_dir: Path) -> Path:
    path = base_dir / "config.yaml"
    if not path.exists():
        base_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_CONFIG, encoding="utf-8")
    return path


# ---------------------------------------------------------------- windows

def consent_window(root, retention_days: int, allow_apps: list[str],
                   actions_default: bool = False):
    """Modal consent dialog. Returns (accepted: bool, actions: bool)."""
    import tkinter as tk

    result = {"accepted": False, "actions": False}
    win = tk.Toplevel(root)
    win.title(CONSENT_TITLE)
    win.resizable(False, False)
    win.attributes("-topmost", True)

    tk.Label(win, text=CONSENT_TITLE, font=FONT_BOLD).pack(
        anchor="w", padx=16, pady=(14, 6))
    tk.Label(win, text=consent_body(retention_days), font=FONT,
             justify="left").pack(anchor="w", padx=16)

    actions_var = tk.BooleanVar(value=actions_default)
    tk.Checkbutton(win, text=actions_option_text(allow_apps), variable=actions_var,
                   font=FONT, wraplength=560, justify="left").pack(
        anchor="w", padx=12, pady=(6, 4))
    tk.Label(win, text="ไม่ให้ความยินยอมก็ไม่มีผลต่อการทำงานหรือการประเมินของคุณ",
             font=FONT, fg="#555").pack(anchor="w", padx=16)

    btns = tk.Frame(win)
    btns.pack(fill="x", padx=16, pady=14)

    def accept():
        result.update(accepted=True, actions=bool(actions_var.get()))
        win.destroy()

    tk.Button(btns, text="ไม่ยินยอม", font=FONT, width=14,
              command=win.destroy).pack(side="right", padx=(8, 0))
    tk.Button(btns, text="ยินยอม", font=FONT, width=14, bg="#1f6feb", fg="white",
              command=accept).pack(side="right")

    win.protocol("WM_DELETE_WINDOW", win.destroy)
    win.grab_set()
    root.wait_window(win)
    return result["accepted"], result["actions"]


def my_data_window(root, ctl: AgentController) -> None:
    import tkinter as tk
    from tkinter import messagebox

    win = tk.Toplevel(root)
    win.title(f"{APP_NAME} — ข้อมูลของฉัน")
    text = tk.Text(win, width=100, height=30, font=FONT_TEXT)
    text.pack(fill="both", expand=True, padx=8, pady=8)

    def refresh():
        text.config(state="normal")
        text.delete("1.0", "end")
        text.insert("1.0", ctl.my_data_summary())
        text.config(state="disabled")

    def delete_all():
        if messagebox.askyesno(APP_NAME, "ลบข้อมูลทั้งหมดที่เก็บในเครื่องนี้?",
                               parent=win):
            n = ctl.delete_my_data()
            messagebox.showinfo(APP_NAME, f"ลบแล้ว {n} ไฟล์", parent=win)
            refresh()

    def open_folder():
        import os
        import subprocess
        if sys.platform == "win32":
            os.startfile(str(ctl.base_dir))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(ctl.base_dir)])

    bar = tk.Frame(win)
    bar.pack(fill="x", padx=8, pady=(0, 8))
    tk.Button(bar, text="รีเฟรช", font=FONT, command=refresh).pack(side="left")
    tk.Button(bar, text="เปิดโฟลเดอร์ข้อมูล", font=FONT,
              command=open_folder).pack(side="left", padx=6)
    tk.Button(bar, text="ลบข้อมูลทั้งหมดของฉัน", font=FONT, fg="#b00",
              command=delete_all).pack(side="right")
    refresh()


# ---------------------------------------------------------------- tray

class Tray:
    def __init__(self, ctl: AgentController, commands: "queue.Queue"):
        import pystray

        self.ctl = ctl
        self.q = commands
        item = pystray.MenuItem
        self.icon = pystray.Icon(
            "workforce-agent", self._image("gray"), APP_NAME,
            pystray.Menu(
                item(lambda _: self.ctl.state_label(), None, enabled=False),
                pystray.Menu.SEPARATOR,
                item("หยุดชั่วคราว 15 นาที", self._send("pause15")),
                item("หยุดชั่วคราว 1 ชั่วโมง", self._send("pause60")),
                item("หยุดจนกว่าจะกดบันทึกต่อ", self._send("pause")),
                item("บันทึกต่อ", self._send("resume")),
                pystray.Menu.SEPARATOR,
                item("ดูข้อมูลของฉัน", self._send("mydata"), default=True),
                item("ถอนความยินยอม", self._send("revoke")),
                item("ออกจากโปรแกรม", self._send("quit")),
            ))

    def _send(self, cmd):
        return lambda icon, item: self.q.put(cmd)

    @staticmethod
    def _image(color):
        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse((6, 6, 58, 58), fill=color,
                                    outline="white", width=4)
        return img

    def refresh(self):
        state = self.ctl.state()
        self.icon.icon = self._image("#d32f2f" if state == "recording" else "gray")
        try:
            self.icon.title = f"{APP_NAME}: {self.ctl.state_label()}"
        except Exception:   # some backends (Linux xorg) cannot set non-Latin titles
            pass
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def start(self):
        self.icon.run_detached()

    def stop(self):
        self.icon.stop()


# ---------------------------------------------------------------- main

def run_app(base_dir: Path, config_path: Path | None = None,
            simulate: bool = False) -> int:
    import tkinter as tk
    from tkinter import messagebox

    from .config import load_config

    cfg = load_config(config_path or ensure_config(base_dir))
    collector = action_source = None
    if simulate:
        from .action_source import MockActionSource
        from .mock_collector import MockCollector
        collector, action_source = MockCollector(), MockActionSource()
    ctl = AgentController(base_dir, cfg, collector, action_source)

    root = tk.Tk()
    root.withdraw()
    root.title(APP_NAME)

    if not ctl.consent.has_consent():
        accepted, actions = consent_window(root, cfg.retention_days, cfg.allow_apps)
        if not accepted:
            messagebox.showinfo(APP_NAME, "ไม่ได้เก็บข้อมูลใดๆ ปิดโปรแกรมแล้ว")
            root.destroy()
            return 0
        ctl.grant(actions=actions)

    ctl.start()
    commands: queue.Queue = queue.Queue()
    tray = Tray(ctl, commands)
    tray.start()

    def poll():
        try:
            while True:
                cmd = commands.get_nowait()
                if cmd == "pause15":
                    ctl.pause(15)
                elif cmd == "pause60":
                    ctl.pause(60)
                elif cmd == "pause":
                    ctl.pause(None)
                elif cmd == "resume":
                    ctl.resume()
                elif cmd == "mydata":
                    my_data_window(root, ctl)
                elif cmd == "revoke":
                    if messagebox.askyesno(
                            APP_NAME, "ถอนความยินยอมและหยุดเก็บข้อมูลทันที?\n"
                            "(ข้อมูลที่เก็บแล้วลบได้จาก \"ดูข้อมูลของฉัน\")"):
                        ctl.revoke()
                        messagebox.showinfo(APP_NAME, "ถอนความยินยอมแล้ว — หยุดเก็บข้อมูล")
                elif cmd == "quit":
                    ctl.stop()
                    tray.stop()
                    root.destroy()
                    return
        except queue.Empty:
            pass
        tray.refresh()
        root.after(500, poll)

    root.after(500, poll)
    root.mainloop()
    ctl.stop()
    return 0
