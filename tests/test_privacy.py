"""Tests for the privacy filter."""
from workforce_agent.privacy import PrivacyFilter, is_sensitive_text


def test_sensitive_password_thai_and_english():
    assert is_sensitive_text("Login — Password")
    assert is_sensitive_text("กรอกรหัสผ่าน")
    assert is_sensitive_text("OTP verification")
    assert is_sensitive_text("บัตรเครดิต")


def test_normal_titles_not_sensitive():
    assert not is_sensitive_text(" Invoice #1234 — Demo ERP ")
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

# ---------------------------------------------------------------- PII scrub

from workforce_agent.privacy import scrub_pii  # noqa: E402

VALID_TH_ID = "1103700012346"   # synthetic, checksum-valid


def test_scrub_pii_masks_and_keeps_context():
    assert scrub_pii("ลูกค้า 1103700012346 - CRM") == "ลูกค้า <TH_ID> - CRM"
    assert scrub_pii("ลูกค้า 1-1037-00012-34-6") == "ลูกค้า <TH_ID>"
    assert scrub_pii("mail somchai@example.co.th now") == "mail <EMAIL> now"
    assert scrub_pii("โทร 081-234-5678") == "โทร <PHONE>"
    assert scrub_pii("card 4111 1111 1111 1111") == "card <CARD>"
    # ordinary numbers stay (context the miner needs)
    for keep in ("Budget 2027.xlsx - Excel", "Invoice #1234567890",
                 "อนุมัติลา นายสมชาย - HR", "PO 1103700012345"):
        assert scrub_pii(keep) == keep


def test_recorder_scrubs_element_names():
    from workforce_agent.recorder import sanitize_action
    rec = sanitize_action({"kind": "click", "app": "chrome.exe", "window_title": "x",
                           "element": {"name": "Customer 1103700012346"}})
    assert rec["element"]["name"] == "Customer <TH_ID>"
