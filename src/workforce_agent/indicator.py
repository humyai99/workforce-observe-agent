"""Visible recording indicator (system tray on Windows).

Recording must always be visible to the person being recorded. On Windows
with `pystray` + `Pillow` installed this shows a tray icon with
Pause 15 min / Pause 1 hour / Resume / Stop. Without them it falls back to a
console banner (the .exe is built with --console, so a window stays open).
"""
from __future__ import annotations

import threading


class ConsoleIndicator:
    def __init__(self, pause_ctl):
        self.pause_ctl = pause_ctl
        self.stopped = False

    def start(self) -> None:
        print("=" * 60)
        print(" ● RECORDING ACTIONS — กำลังบันทึกขั้นตอนการทำงาน")
        print("   pause:  workforce-agent pause --minutes 15")
        print("   resume: workforce-agent resume    stop: Ctrl+C")
        print("=" * 60)

    def update(self, paused: bool) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True


class TrayIndicator:
    def __init__(self, pause_ctl):
        import pystray  # noqa: F401  (ImportError -> caller falls back)
        from PIL import Image, ImageDraw  # noqa: F401

        self.pause_ctl = pause_ctl
        self.stopped = False
        self._icon = None
        self._paused = None

    @staticmethod
    def _image(color):
        from PIL import Image, ImageDraw

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse((8, 8, 56, 56), fill=color)
        return img

    def start(self) -> None:
        import pystray

        def pause(minutes):
            return lambda icon, item: self.pause_ctl.pause(minutes)

        def stop(icon, item):
            self.stopped = True
            icon.stop()

        menu = pystray.Menu(
            pystray.MenuItem("Pause 15 min", pause(15)),
            pystray.MenuItem("Pause 1 hour", pause(60)),
            pystray.MenuItem("Resume", lambda icon, item: self.pause_ctl.resume()),
            pystray.MenuItem("Stop recording", stop),
        )
        self._icon = pystray.Icon("workforce-agent", self._image("red"),
                                  "Workforce agent: RECORDING", menu)
        threading.Thread(target=self._icon.run, daemon=True).start()

    def update(self, paused: bool) -> None:
        if self._icon is None or paused == self._paused:
            return
        self._paused = paused
        self._icon.icon = self._image("gray" if paused else "red")
        self._icon.title = ("Workforce agent: PAUSED" if paused
                            else "Workforce agent: RECORDING")

    def stop(self) -> None:
        if self._icon is not None:
            self._icon.stop()


def make_indicator(pause_ctl, prefer_tray: bool = True):
    if prefer_tray:
        try:
            return TrayIndicator(pause_ctl)
        except ImportError:
            pass
    return ConsoleIndicator(pause_ctl)
