"""Tests for the privacy filter."""
from workforce_agent.privacy import PrivacyFilter, is_sensitive_text


def test_sensitive_password_thai_and_english():
    assert is_sensitive_text("Login — Password")
    assert is_sensitive_text("กรอกรหัสผ่าน")
    assert is_sensitive_text("OTP verification")
    assert is_sensitive_text("บัตรเครดิต")


def test_normal_titles_not_sensitive():
    assert not is_sensitive_text(" Invoice #1234 — Mango ERP ")
    assert not is_sensitive_text("Report.docx — Word")


def test_deny_app_blocked():
    flt = PrivacyFilter(["TeamViewer.exe"])
    assert not flt.allow_event({"app": "teamviewer.exe", "window_title": "TeamViewer"})
    assert flt.allow_event({"app": "excel.exe", "window_title": "Budget.xlsx"})


def test_sensitive_window_blocked_even_if_app_allowed():
    flt = PrivacyFilter([])
    ev = {"app": "chrome.exe", "window_title": "Sign in — Password required"}
    assert not flt.allow_event(ev)


def test_scrub_title():
    assert PrivacyFilter.scrub_title("anything") == "anything"
    assert PrivacyFilter.scrub_title("password reset") == "[redacted]"