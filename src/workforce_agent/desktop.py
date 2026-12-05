"""Desktop app controller for employees — consent, recording, pause, my data.

This module holds the logic only (no GUI imports), so it is unit-tested on
any OS. `desktop_gui.py` draws the Thai consent window, the tray icon and
the "my data" window on top of it.

Rules the GUI cannot bypass because they live here:
- nothing is collected until consent is granted in the consent window;
- action recording runs only with the separate action opt-in;
- pause stops BOTH activity and action collection;
- revoke stops every thread immediately and records the revocation;
- the employee can see and delete everything stored on their machine.
"""
from __future__ import annotations

import threading
from pathlib import Path

from .consent import ACTIONS_SCOPE, ConsentManager, DEFAULT_EXCLUSIONS

# ---------------------------------------------------------------- texts

APP_NAME = "Workforce Agent"

CONSENT_TITLE = "ขอความยินยอมเก็บข้อมูลการใช้งานคอมพิวเตอร์"

CONSENT_BODY = """\
โปรแกรมนี้ช่วยศึกษาว่างานไหนทำซ้ำบ่อย เพื่อพัฒนาให้ระบบอัตโนมัติ (AI) ช่วยทำแทน
ข้อมูลใช้เพื่อวิเคราะห์ขั้นตอนงานเท่านั้น ไม่ใช้ประเมินผลงานรายบุคคล

สิ่งที่เก็บ
  • ชื่อโปรแกรมและชื่อหน้าต่างที่ใช้งานอยู่
  • ที่อยู่เว็บ (เฉพาะชื่อเว็บและหน้า ตัดส่วนที่อาจมีข้อมูลส่วนตัวออก)
  • ช่วงเวลาที่ไม่ได้ใช้งานเครื่อง

สิ่งที่ไม่เก็บเด็ดขาด
  • สิ่งที่คุณพิมพ์ รหัสผ่าน รหัส OTP
  • ภาพหน้าจอ เสียง หรือข้อมูลใน clipboard
  • เนื้อหาของไฟล์และเอกสาร

สิทธิ์ของคุณ
  • ไอคอนที่มุมขวาล่างแสดงสถานะตลอดเวลา (แดง = กำลังบันทึก, เทา = หยุดชั่วคราว)
  • หยุดชั่วคราวได้ทุกเมื่อ เช่น ระหว่างทำเรื่องส่วนตัว
  • ดูและลบข้อมูลของคุณเองได้จากเมนู "ดูข้อมูลของฉัน"
  • ถอนความยินยอมได้ทุกเมื่อ โปรแกรมจะหยุดเก็บข้อมูลทันที
  • ข้อมูลถูกลบอัตโนมัติเมื่อครบ {retention} วัน
"""

ACTIONS_OPTION = (
    "อนุญาตให้บันทึกขั้นตอนการทำงานเพิ่มเติม: ปุ่มหรือลิงก์ที่กด และช่องที่กรอก "
    "(เก็บแค่ชื่อช่อง ไม่เก็บสิ่งที่พิมพ์) เฉพาะในโปรแกรม: {apps}"
)


def consent_body(retention_days: int) -> str:
    return CONSENT_BODY.format(retention=retention_days)


def actions_option_text(allow_apps: list[str]) -> str:
    apps = ", ".join(allow_apps) if allow_apps else "ทุกโปรแกรมที่ไม่ได้ถูกยกเว้น"
    return ACTIONS_OPTION.format(apps=apps)


# ---------------------------------------------------------------- controller

class AgentController:
    """Owns consent, pause state and the two collection threads."""

    def __init__(self, base_dir, cfg, collector=None, action_source=None):
        from .recorder import PauseControl

        self.base_dir = Path(base_dir)
        self.cfg = cfg
        self.consent = ConsentManager(self.base_dir)
        self.pause_ctl = PauseControl(self.base_dir)
        self._collector = collector
        self._action_source = action_source
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.errors: list[str] = []

    # -- paths
    @property
    def event_dir(self) -> Path:
        return self.base_dir / "events"

    @property
    def action_dir(self) -> Path:
        return self.base_dir / "actions"

    # -- state
    def state(self) -> str:
        if not self.consent.has_consent():
            return "no_consent"
        if not self.running:
            return "stopped"
        if self.pause_ctl.is_paused():
            return "paused"
        return "recording"

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def state_label(self) -> str:
        return {
            "no_consent": "ยังไม่ได้ให้ความยินยอม — ไม่เก็บข้อมูล",
            "stopped": "หยุดอยู่ — ไม่เก็บข้อมูล",
            "paused": "หยุดชั่วคราว — ไม่เก็บข้อมูล",
            "recording": ("กำลังบันทึก (รวมขั้นตอนการทำงาน)"
                          if self.consent.has_action_consent()
                          else "กำลังบันทึก (เฉพาะโปรแกรมที่ใช้)"),
        }[self.state()]

    # -- consent
    def grant(self, actions: bool) -> dict:
        return self.consent.grant(
            actions=actions,
            exclusions=DEFAULT_EXCLUSIONS,
        )

    def revoke(self) -> None:
        self.stop()
        self.consent.revoke()
        self.pause_ctl.resume()

    # -- pause
    def pause(self, minutes: float | None) -> None:
        self.pause_ctl.pause(minutes)

    def resume(self) -> None:
        self.pause_ctl.resume()

    # -- threads
    def start(self) -> bool:
        """Start collection. Returns False (and starts nothing) without consent."""
        if not self.consent.has_consent() or self.running:
            return False
        self._stop.clear()
        self._threads = [threading.Thread(target=self._activity_loop,
                                          name="activity", daemon=True)]
        if self.consent.has_action_consent():
            self._threads.append(threading.Thread(
                target=self._action_loop, name="actions", daemon=True))
        for t in self._threads:
            t.start()
        return True

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)
        self._threads = []

    def _should_stop(self) -> bool:
        return self._stop.is_set() or not self.consent.has_consent()

    def _activity_loop(self) -> None:
        from .buffer import EventBuffer
        from .cli import collect_loop
        from .privacy import PrivacyFilter

        try:
            collector = self._collector
            if collector is None:
                from .collector import collect_event
                collector = collect_event
            buf = EventBuffer(self.event_dir, self.cfg.heartbeat_sec,
                              self.cfg.retention_days)
            buf.prune()
            collect_loop(self.cfg, collector, PrivacyFilter(self.cfg.deny_apps),
                         buf, stop=self._should_stop,
                         paused=self.pause_ctl.is_paused)
        except Exception as exc:
            self.errors.append(f"activity: {exc}")

    def _action_loop(self) -> None:
        from datetime import datetime, timezone

        from .action_source import run_source_loop
        from .recorder import ActionLog, AppScope, sanitize_action

        try:
            source = self._action_source
            if source is None:
                from .action_source import WindowsActionSource
                from .url_capture import capture_url_for_app
                source = WindowsActionSource(
                    capture_url=(capture_url_for_app
                                 if self.cfg.capture_browser_url else None))
            scope = AppScope(self.cfg.allow_apps, self.cfg.deny_apps)
            log = ActionLog(self.action_dir, self.cfg.retention_days)
            log.prune()

            def on_raw(raw):
                if self.pause_ctl.is_paused() or not self.consent.has_action_consent():
                    return
                rec = sanitize_action(raw, scope)
                if rec is not None:
                    rec["ts"] = datetime.now(timezone.utc).isoformat()
                    rec["machine_id"] = self.cfg.machine_id
                    log.write(rec)

            run_source_loop(source, on_raw, self.cfg.record_poll_ms / 1000.0,
                            stop=self._should_stop)
        except Exception as exc:
            self.errors.append(f"actions: {exc}")

    # -- my data
    def data_files(self) -> list[Path]:
        files: list[Path] = []
        for d, pat in ((self.event_dir, "events_*.jsonl*"),
                       (self.action_dir, "actions_*.jsonl")):
            if d.exists():
                files.extend(sorted(d.glob(pat)))
        return files

    def my_data_summary(self) -> str:
        from .recorder import ActionLog
        from .viewer import format_report, summarize

        events = [p for p in self.data_files() if p.name.startswith("events_")]
        parts = [f"สถานะ: {self.state_label()}", f"ที่เก็บข้อมูล: {self.base_dir}", ""]
        actions = ActionLog(self.action_dir).read() if self.action_dir.exists() else []
        parts.append(f"ขั้นตอนการทำงานที่บันทึก: {len(actions)} รายการ (ล่าสุด 15 รายการ)")
        for a in actions[-15:]:
            el = a.get("element") or {}
            parts.append(f"  {str(a.get('ts', ''))[:19]}  {a.get('kind'):<6} "
                         f"{a.get('app', '')}  \"{el.get('name', '')}\"")
        if actions:
            from .routines import discover, format_report as routine_report
            parts.append("")
            parts.append(routine_report(discover(actions, top=3)))
        parts.append("")
        parts.append("โปรแกรมที่ใช้งาน:")
        if events:
            parts.append(format_report(summarize(events)))
        else:
            parts.append("  ยังไม่มีข้อมูลการใช้โปรแกรม")
        return "\n".join(parts)

    def delete_my_data(self) -> int:
        """Delete every event/action file on this machine. Returns count."""
        n = 0
        for p in self.data_files():
            try:
                p.unlink()
                n += 1
            except OSError as exc:
                self.errors.append(f"delete {p.name}: {exc}")
        return n


__all__ = ["AgentController", "APP_NAME", "CONSENT_TITLE", "consent_body",
           "actions_option_text", "ACTIONS_SCOPE"]
