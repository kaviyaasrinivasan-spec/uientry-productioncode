# consignment_form.py - v9.7
# Change: After entering Consignment No and moving focus (TAB), check ONLY the "Create" button.
# If the button (given CSS selector) is present, return Duplicate immediately:
#   - Stop further processing
#   - Do NOT add any field failures
#   - No need to check Consignment No conversion/locking

import re
import time
from typing import Tuple, Optional, Dict, List, Callable

from difflib import SequenceMatcher
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select
from selenium.common.exceptions import (
    TimeoutException,
    StaleElementReferenceException,
    ElementNotInteractableException,
    NoAlertPresentException,
)

from driver_utils import ss  # screenshot helper
from pdf_upload_helper import upload_pdf_attachment  # PDF attachment upload
import config

IMMEDIATE_CHECK_THRESHOLD = 0.70
FUZZY_THRESHOLD = IMMEDIATE_CHECK_THRESHOLD

LAST_ALERT_ACCEPTED = False
FIELD_AUDIT: List[Dict] = []

# Branches that need to click "Get Rate" button instead of entering rate manually
RATE_FETCH_BRANCHES = {"BILAKALAGUDUR", "POTTANERI", "ATHIPATTU"}

SPINNER_SELECTORS = [
    ".blockUI", ".blockMsg", ".blockOverlay",
    ".loading", ".spinner", ".overlay", "#loading",
    ".ui-autocomplete-loading", ".modal-backdrop.show",
]

# ---------- similarity ----------
def similarity_ratio(a: str, b: str) -> float:
    try:
        return SequenceMatcher(None, (a or "").strip().lower(), (b or "").strip().lower()).ratio()
    except Exception:
        return 0.0

def fuzzy_ok(json_val: str, erp_val: str, threshold: float = FUZZY_THRESHOLD) -> bool:
    if not json_val or not erp_val:
        return False
    if json_val.strip().casefold() == erp_val.strip().casefold():
        return True
    if json_val.strip().casefold() in erp_val.strip().casefold():
        return True
    return similarity_ratio(json_val, erp_val) >= threshold

# ---------- wait helpers ----------
def _jq_active(driver) -> int:
    try:
        return int(driver.execute_script("return (window.jQuery && jQuery.active) ? jQuery.active : 0;"))
    except Exception:
        return 0

def _spinners_present(driver) -> int:
    try:
        return int(driver.execute_script(
            "return Array.from(document.querySelectorAll(arguments[0])).filter(el=>el.offsetParent!==null).length;",
            ", ".join(SPINNER_SELECTORS)
        ))
    except Exception:
        try:
            return int(driver.execute_script(
                "return document.querySelectorAll('.loading,.spinner,.ui-autocomplete-loading,.modal-backdrop.show').length;"
            ))
        except Exception:
            return 0

def wait_for_idle_fast(driver, total_timeout: float = 4.0, quiet_time: float = 0.30, poll: float = 0.08) -> bool:
    end = time.time() + total_timeout
    stable_until = None
    while time.time() < end:
        try:
            ready = driver.execute_script("return document.readyState;") == "complete"
        except Exception:
            ready = True
        active = _jq_active(driver)
        spinners = _spinners_present(driver)
        if ready and active == 0 and spinners == 0:
            if stable_until is None:
                stable_until = time.time() + quiet_time
            if time.time() >= stable_until:
                return True
        else:
            stable_until = None
        time.sleep(poll)
    return False

def wait_until_value(driver, locator: Tuple[str,str], expected: str, timeout: float = 6.0, casefold: bool = True) -> bool:
    exp = (expected or "")
    if casefold:
        exp = exp.casefold()
    end = time.time() + timeout
    while time.time() < end:
        try:
            el = driver.find_element(*locator)
            val = (el.get_attribute("value") or "")
            if (val.casefold() if casefold else val) == exp:
                return True
        except Exception:
            pass
        time.sleep(0.10)
    return False

# ---------- safe click/type ----------
def _retry(f, tries=2, pause=0.3, exceptions=(StaleElementReferenceException,)):
    last = None
    for _ in range(tries):
        try:
            return f()
        except exceptions as e:
            last = e
            time.sleep(pause)
    if last:
        raise last

def safe_click(driver, locator: Tuple[str,str], timeout: float = 18):
    def _action():
        el = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable(locator))
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
        try:
            el.click()
        except Exception:
            driver.execute_script("arguments[0].click();", el)
        return True
    _retry(_action)
    wait_for_idle_fast(driver)
    return True

def safe_type(driver, locator: Tuple[str,str], text: str, timeout: float = 12, tab_after: bool = False, clear: bool = True):
    def _action():
        el = WebDriverWait(driver, timeout).until(EC.presence_of_element_located(locator))
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
        if clear:
            try:
                el.send_keys(Keys.CONTROL, "a"); el.send_keys(Keys.DELETE)
            except Exception:
                try:
                    el.clear()
                except Exception:
                    driver.execute_script("arguments[0].value='';", el)
        try:
            el.send_keys(text)
        except Exception:
            driver.execute_script("arguments[0].value=arguments[1];", el, text)
            driver.execute_script("arguments[0].dispatchEvent(new Event('input',{bubbles:true}));", el)
            driver.execute_script("arguments[0].dispatchEvent(new Event('change',{bubbles:true}));", el)
        if tab_after:
            try:
                el.send_keys(Keys.TAB)
            except Exception:
                pass
        return True
    _retry(_action)
    wait_until_value(driver, locator, text, timeout=3.0)
    wait_for_idle_fast(driver)

def set_dropdown_option(driver, locator, value):
    """Simple helper to set dropdown value by visible text or value."""
    if not value: return
    try:
        el = WebDriverWait(driver, 5).until(EC.element_to_be_clickable(locator))
        select = Select(el)
        try:
            select.select_by_visible_text(value)
        except:
            try:
                select.select_by_value(value)
            except:
                 driver.execute_script("arguments[0].value = arguments[1]; arguments[0].dispatchEvent(new Event('change'));", el, value)
    except Exception:
        raise

def fast_type(driver, locator: Tuple[str,str], text: str, timeout: float = 8, clear: bool = True, blur: bool = False):
    el = WebDriverWait(driver, timeout).until(EC.presence_of_element_located(locator))
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
    if clear:
        try:
            el.send_keys(Keys.CONTROL, "a"); el.send_keys(Keys.DELETE)
        except Exception:
            try:
                el.clear()
            except Exception:
                driver.execute_script("arguments[0].value='';", el)
    try:
        el.send_keys(text)
    except Exception:
        driver.execute_script("arguments[0].value=arguments[1];", el, text)
        driver.execute_script("arguments[0].dispatchEvent(new Event('input',{bubbles:true}));", el)
        driver.execute_script("arguments[0].dispatchEvent(new Event('change',{bubbles:true}));", el)
    if blur:
        try:
            el.send_keys(Keys.TAB)
        except Exception:
            pass
    time.sleep(0.05)

def js_set_select_and_fire(driver, locator: Tuple[str,str], value: str):
    el = WebDriverWait(driver, 12).until(EC.presence_of_element_located(locator))
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
    driver.execute_script("arguments[0].value=arguments[1]; arguments[0].dispatchEvent(new Event('change',{bubbles:true}));", el, value)
    wait_for_idle_fast(driver)

# ---------- popups ----------
def _accept_alert_if_any(driver, timeout=2) -> bool:
    global LAST_ALERT_ACCEPTED
    try:
        WebDriverWait(driver, timeout).until(EC.alert_is_present())
        alert = driver.switch_to.alert
        try:
            alert_text = alert.text
        except Exception:
            alert_text = "<no text>"
        print(f"⚠️ Alert present: {alert_text!r} - accepting")
        try:
            alert.accept()
        except Exception:
            try:
                alert.dismiss()
            except Exception:
                pass
        time.sleep(0.18)
        wait_for_idle_fast(driver)
        LAST_ALERT_ACCEPTED = True
        return True
    except (TimeoutException, NoAlertPresentException):
        return False
    except Exception:
        return False

def _close_any_popup(driver, timeout=2) -> bool:
    if _accept_alert_if_any(driver, timeout=timeout):
        return True
    btn_selectors = [
        # SweetAlert v1 (swal-overlay) - user-reported popup
        (By.CSS_SELECTOR, "body > div.swal-overlay.swal-overlay--show-modal > div > div.swal-footer > div > button"),
        (By.CSS_SELECTOR, ".swal-overlay .swal-button"),
        (By.CSS_SELECTOR, ".swal-modal .swal-button"),
        (By.ID, "btn-ok"),
        (By.XPATH, "//button[normalize-space()='OK']"),
        (By.XPATH, "//button[normalize-space()='Ok']"),
        (By.CSS_SELECTOR, ".swal2-confirm"),
        (By.XPATH, "//div[contains(@class,'modal')]//button[normalize-space()='OK']"),
    ]
    for how, what in btn_selectors:
        try:
            btn = WebDriverWait(driver, timeout).until(EC.element_to_be_clickable((how, what)))
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
            try:
                btn.click()
            except Exception:
                driver.execute_script("arguments[0].click();", btn)
            time.sleep(0.15)
            print(f"✅ Popup closed with selector: {how}={what}")
            wait_for_idle_fast(driver)
            return True
        except TimeoutException:
            continue
        except Exception as e:
            print(f"⚠️ Error closing popup: {e}")
            continue
    return False


def _is_swal_popup_visible(driver, timeout=1.5) -> bool:
    """Check if a SweetAlert (v1 or v2) popup is currently visible."""
    swal_selectors = [
        "body > div.swal-overlay.swal-overlay--show-modal",
        ".swal-overlay.swal-overlay--show-modal",
        ".swal-modal",
        ".swal2-popup.swal2-show",
    ]
    for sel in swal_selectors:
        try:
            el = driver.find_element(By.CSS_SELECTOR, sel)
            if el.is_displayed():
                txt = (el.text or "").strip()
                print(f"🔔 Swal popup detected: {txt!r}")
                return True
        except Exception:
            continue
    return False


def handle_swal_popup_then_discard(driver, prefix: Optional[str] = None) -> bool:
    """
    If a swal popup is visible:
      1. Click the swal OK button
      2. If #btn-ok is present, click it too
      3. Click the Discard button
    Returns True if a popup was found and handled (entry should be discarded/skipped).
    Returns False if no swal popup was found (normal flow continues).
    """
    if not _is_swal_popup_visible(driver, timeout=1.5):
        return False

    print("⚠️ Swal popup detected during entry! Starting popup-discard flow...")
    try:
        ss(driver, "swal_popup_detected.png", prefix=prefix)
    except Exception:
        pass

    # Step 1: Click swal OK button
    swal_ok_selectors = [
        "body > div.swal-overlay.swal-overlay--show-modal > div > div.swal-footer > div > button",
        ".swal-overlay .swal-button",
        ".swal-modal .swal-button",
        ".swal2-confirm",
    ]
    swal_clicked = False
    for sel in swal_ok_selectors:
        try:
            btn = WebDriverWait(driver, 3).until(EC.element_to_be_clickable((By.CSS_SELECTOR, sel)))
            try:
                btn.click()
            except Exception:
                driver.execute_script("arguments[0].click();", btn)
            print(f"✅ Swal OK button clicked: {sel}")
            swal_clicked = True
            time.sleep(0.5)
            wait_for_idle_fast(driver, total_timeout=2.0)
            break
        except Exception:
            continue

    if not swal_clicked:
        # Try JS close as fallback
        try:
            driver.execute_script(
                "var btn = document.querySelector('.swal-button, .swal2-confirm');"
                "if(btn) btn.click();"
            )
            print("✅ Swal OK closed via JS fallback.")
            time.sleep(0.5)
            wait_for_idle_fast(driver, total_timeout=2.0)
            swal_clicked = True
        except Exception as e:
            print(f"⚠️ Swal OK JS fallback failed: {e}")

    # Step 2: Check and click #btn-ok if present
    try:
        btn_ok = WebDriverWait(driver, 2).until(EC.element_to_be_clickable((By.ID, "btn-ok")))
        try:
            btn_ok.click()
        except Exception:
            driver.execute_script("arguments[0].click();", btn_ok)
        print("✅ #btn-ok clicked.")
        time.sleep(0.4)
        wait_for_idle_fast(driver, total_timeout=2.0)
    except Exception:
        pass  # #btn-ok not present, that's ok

    # Step 3: Click the Discard button
    DISCARD_CSS = (
        "#frmMain > section.content-header > "
        "div.row.customRow.custR > "
        "div.col-12.col-sm-12.col-md-4.col-lg-4.col-xl-4.col4 > "
        "div > div:nth-child(2) > div > a"
    )
    discard_clicked = False
    try:
        discard_btn = WebDriverWait(driver, 5).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, DISCARD_CSS))
        )
        try:
            discard_btn.click()
        except Exception:
            driver.execute_script("arguments[0].click();", discard_btn)
        print("✅ Discard button clicked after popup.")
        discard_clicked = True
        time.sleep(1.0)
        wait_for_idle_fast(driver, total_timeout=3.0)
    except Exception as e:
        print(f"⚠️ Discard button click failed: {e}")
        # JS fallback
        try:
            driver.execute_script(f'document.querySelector("{DISCARD_CSS}").click()')
            print("✅ Discard clicked via JS fallback.")
            discard_clicked = True
            time.sleep(1.0)
            wait_for_idle_fast(driver, total_timeout=3.0)
        except Exception as je:
            print(f"⚠️ Discard JS fallback also failed: {je}")

    try:
        ss(driver, "swal_after_discard.png", prefix=prefix)
    except Exception:
        pass

    return True  # Popup was handled, entry was discarded

def _popup_text(driver) -> str:
    # Aggressive search for any visible popup text
    selectors = [
        ".swal2-popup", ".swal2-modal", ".swal-modal", 
        ".swal-overlay--show-modal", ".modal.show", ".modal-dialog"
    ]
    for sel in selectors:
        try:
            elements = driver.find_elements(By.CSS_SELECTOR, sel)
            for el in elements:
                if el.is_displayed():
                    t = (el.text or "").strip()
                    if t: return t
        except:
            pass
    return ""

def handle_known_alerts_after_rate(driver, prefix: Optional[str] = None) -> bool:
    wait_for_idle_fast(driver, total_timeout=0.6)
    txt = _popup_text(driver) or ""
    if txt:
        print(f"🔎 Rate popup detected text: {txt!r}")
    
    lower_txt = txt.lower()

    # 1. E-WayBill Date Error (User Request)
    if "expiry date should greater than vdate" in lower_txt:
        print("⚠️ E-WayBill Expiry Date error detected!")
        _push_audit("E-WayBill ValidUpto", "(Valid Date)", "(popup)", False, 0.0, "popup", note="expiry date error")
        _close_any_popup(driver, timeout=4)
        return True

    # 2. No Rate Contract
    if "no rate contract" in lower_txt:
        try: ss(driver, "rate_contract_alert.png", prefix=prefix)
        except Exception: pass
        closed = _close_any_popup(driver, timeout=4)
        if closed:
            print("✅ 'No Rate Contract defined' popup closed.")
        else:
            print("⚠️ Could not close 'No Rate Contract defined' popup via known selectors.")
        return True

    if _close_any_popup(driver, timeout=1):
        print("ℹ️ Post-rate generic popup closed.")
        return True
    return False

# ---------- read ----------
def read_ui_value(driver, locator: Tuple[str,str]) -> str:
    try:
        el = driver.find_element(*locator)
    except Exception:
        return ""
    try:
        tag = el.tag_name.lower()
    except Exception:
        tag = ""
    if tag == "select":
        try:
            sel_txt = driver.execute_script("const s=arguments[0];return s.options[s.selectedIndex]?.text||'';", el)
            if sel_txt and str(sel_txt).strip():
                return str(sel_txt).strip()
        except Exception:
            pass
    try:
        val = (el.get_attribute("value") or "").strip()
        if val:
            return val
    except Exception:
        pass
    try:
        txt = (el.text or "").strip()
        if txt:
            return txt
    except Exception:
        pass
    try:
        txt2 = driver.execute_script("return arguments[0].textContent||'';", el)
        return (txt2 or "").strip()
    except Exception:
        return ""

# ---------- numeric/date ----------
def _clean_number_text(s: str) -> Optional[str]:
    if s is None:
        return None
    s = str(s).strip()
    if not s:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", s)
    if cleaned.count(".") > 1:
        parts = cleaned.split(".")
        cleaned = parts[0] + "." + "".join(parts[1:])
    if cleaned in ("", ".", "-", "-.", "-0"):
        return None
    return cleaned

def numeric_equal(a: str, b: str, abs_tol: float = 0.01, rel_tol: float = 0.001) -> bool:
    ca = _clean_number_text(a); cb = _clean_number_text(b)
    if not ca or not cb:
        return False
    try:
        fa = float(ca); fb = float(cb)
    except Exception:
        return False
    if abs(fa - fb) <= abs_tol:
        return True
    denom = max(abs(fa), abs(fb), 1.0)
    return abs(fa - fb) / denom <= rel_tol

def _parse_date_parts(s: str):
    if not s:
        return None
    parts = re.findall(r"\d+", s)
    if len(parts) >= 3:
        d, m, y = parts[0], parts[1], parts[2]
        if len(y) == 2:
            y = "20" + y
        d = d.zfill(2); m = m.zfill(2); y = y.zfill(4)
        return (d, m, y)
    return None

def _date_equal(a: str, b: str) -> bool:
    pa = _parse_date_parts(a or "")
    pb = _parse_date_parts(b or "")
    if pa and pb:
        return pa == pb
    na = re.sub(r"\D", "", (a or ""))
    nb = re.sub(r"\D", "", (b or ""))
    return na == nb

# ---------- audit ----------
def _push_audit(field_label: str, expected: str, ui_val: str, ok: bool, score: float, mode: str, note: str = ""):
    # Use '(null)' for empty/None expected values to distinguish from string 'None'
    expected_display = str(expected) if (expected is not None and str(expected).strip()) else "(null)"
    FIELD_AUDIT.append({
        "Field": field_label,
        "Expected": expected_display,
        "UI": str(ui_val or ""),
        "OK": bool(ok),
        "Score": round(score if score is not None else 0.0, 3),
        "Mode": mode,
        "Note": note or "",
    })

def _print_audit_summary():
    # Optional fields that should not be shown in audit
    OPTIONAL_FIELDS = {"Payment Terms", "Mode", "Consignee Email"}
    
    # Filter out optional fields from display
    display_audit = [r for r in FIELD_AUDIT if r["Field"] not in OPTIONAL_FIELDS]
    
    print("\n================= FIELD ENTRY AUDIT (DB vs ERP UI) =================")
    if not display_audit:
        print("No audit entries.")
        return
    header = f"{'Field':<24} {'OK':<3} {'Score':<5}  {'Mode':<8}  Expected  |  UI"
    print(header)
    print("-" * len(header))
    for r in display_audit:
        print(f"{r['Field']:<24} {('✔' if r['OK'] else '✖'):<3} {str(r['Score']):<5}  {r['Mode']:<8}  {r['Expected']}  |  {r['UI']}")
        if r.get("Note"):
            print(f"{'':<24}     note: {r['Note']}")
    failed = [r for r in display_audit if not r["OK"]]
    print("-" * len(header))
    if failed:
        print(f"❌ Result: {len(failed)} field(s) failed 70% rule / empty mismatch.")
    else:
        print("✅ Result: all fields passed (>=70% / numeric/date OK).")
    print("====================================================================\n")

# ---------- checks ----------
def _immediate_check(driver, field_label: str, locator: Tuple[str,str], expected: str, verify_mode: str = "equals") -> bool:
    wait_for_idle_fast(driver, total_timeout=2.0)
    ui_val = read_ui_value(driver, locator)
    print(f"⏱ Immediate check for {field_label}: expected={expected!r}, ui_val={ui_val!r}")

    # Case 1: Extraction is NULL, Empty, or the literal string "None"
    is_missing = expected is None or not str(expected).strip() or str(expected).strip().lower() == "none"
    
    if is_missing:
        _push_audit(field_label, expected, ui_val, False, 0.0, verify_mode, note="UI empty")
        return False

    # Case 2: Extraction exists but UI remains empty
    if not ui_val:
        _push_audit(field_label, expected, ui_val, False, 0.0, verify_mode, note="not persisted (ERP doesn't have this value)")
        return False

    if verify_mode == "equals" and numeric_equal(expected, ui_val, abs_tol=0.01, rel_tol=0.001):
        _push_audit(field_label, expected, ui_val, True, 1.0, verify_mode, note="numeric~= OK")
        return True

    if verify_mode == "date":
        if _date_equal(expected, ui_val):
            _push_audit(field_label, expected, ui_val, True, 1.0, "date", note="date normalized OK")
            return True
        score = similarity_ratio(expected, ui_val)
        _push_audit(field_label, expected, ui_val, False, score, "date", note="date mismatch")
        return False

    if verify_mode == "contains":
        if expected.casefold() in ui_val.casefold():
            _push_audit(field_label, expected, ui_val, True, 1.0, "contains", note="substring OK")
            return True
        score = similarity_ratio(expected, ui_val)
        ok = score >= IMMEDIATE_CHECK_THRESHOLD
        _push_audit(field_label, expected, ui_val, ok, score, "contains", note=("fuzzy OK" if ok else "fuzzy<0.70"))
        return ok

    score = similarity_ratio(expected, ui_val)
    ok = score >= IMMEDIATE_CHECK_THRESHOLD or expected.strip().casefold() == ui_val.strip().casefold()
    _push_audit(field_label, expected, ui_val, ok, score, "equals", note=("fuzzy OK" if ok else "fuzzy<0.70"))
    return ok

def _persist_check(driver, field_label: str, locator: Tuple[str,str], expected: str, verify_mode: str = "equals") -> bool:
    wait_for_idle_fast(driver, total_timeout=1.0)
    time.sleep(0.15)
    ui_val = read_ui_value(driver, locator)
    
    if not ui_val:
        # Distinguish between UI empty (because extraction was missing) and Not Persisted (because ERP cleared it)
        is_missing = expected is None or not str(expected).strip() or str(expected).strip().lower() == "none"
        
        if is_missing:
            _push_audit(field_label, expected, ui_val, False, 0.0, verify_mode, note="UI empty")
        else:
            _push_audit(field_label, expected, ui_val, False, 0.0, verify_mode, note="not persisted (ERP doesn't have this value)")
        print(f"❌ Persist check failed for {field_label}: cleared after blur.")
        return False

    if verify_mode == "date" and _date_equal(expected, ui_val):
        return True
    if verify_mode == "contains" and expected.casefold() in ui_val.casefold():
        return True
    if numeric_equal(expected, ui_val, abs_tol=0.01, rel_tol=0.001):
        return True
    if expected.strip().casefold() == ui_val.strip().casefold():
        return True
    if similarity_ratio(expected, ui_val) >= IMMEDIATE_CHECK_THRESHOLD:
        return True

    _push_audit(field_label, expected, ui_val, False, similarity_ratio(expected, ui_val), verify_mode, note="not persisted (mismatch after blur)")
    print(f"❌ Persist mismatch for {field_label}: '{ui_val}'")
    return False

# ---------- robust autocomplete ----------
def _ensure_dropdown_and_pick(driver, field_label: str, locator: Tuple[str,str], value: str, verify_mode: str, max_attempts: int = 2) -> bool:
    value = (value or "").strip()
    if not value:
        return False

    for attempt in range(1, max_attempts + 1):
        try:
            el = WebDriverWait(driver, 8).until(EC.presence_of_element_located(locator))
        except Exception:
            time.sleep(0.2)
            continue

        try:
            el.click()
        except Exception:
            driver.execute_script("arguments[0].click();", el)
        try:
            el.send_keys(Keys.CONTROL, "a"); el.send_keys(Keys.DELETE)
        except Exception:
            try:
                el.clear()
            except Exception:
                driver.execute_script("arguments[0].value='';", el)

        try:
            el.send_keys(value)
        except Exception:
            driver.execute_script("arguments[0].value=arguments[1];", el, value)
            driver.execute_script("arguments[0].dispatchEvent(new Event('input',{bubbles:true}));", el)

        wait_for_idle_fast(driver, total_timeout=0.8)

        options = []
        try:
            WebDriverWait(driver, 2.0).until(EC.presence_of_all_elements_located((By.CSS_SELECTOR, "ul.ui-autocomplete li")))
            options = driver.find_elements(By.CSS_SELECTOR, "ul.ui-autocomplete li")
        except TimeoutException:
            options = []

        picked = False
        if options:
            target_up = value.upper()
            def _txt(opt):
                try:
                    return (opt.text or "").strip()
                except Exception:
                    return ""
            for opt in options:
                if (_txt(opt).strip().upper() == target_up):
                    try:
                        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", opt)
                        opt.click()
                    except Exception:
                        driver.execute_script("arguments[0].click();", opt)
                    picked = True
                    break
            if not picked:
                for opt in options:
                    if target_up in _txt(opt).strip().upper():
                        try:
                            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", opt)
                            opt.click()
                        except Exception:
                            driver.execute_script("arguments[0].click();", opt)
                        picked = True
                        break
            if not picked:
                opt = options[0]
                try:
                    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", opt)
                    opt.click()
                except Exception:
                    driver.execute_script("arguments[0].click();", opt)
                picked = True
        else:
            try:
                el.send_keys(Keys.ARROW_DOWN); el.send_keys(Keys.ENTER)
                picked = True
            except Exception:
                pass

        try:
            el.send_keys(Keys.TAB)
        except Exception:
            pass
        wait_for_idle_fast(driver, total_timeout=0.9)

        ui_val = read_ui_value(driver, locator)
        ok = False
        if verify_mode == "date":
            ok = _date_equal(value, ui_val)
        elif verify_mode == "contains":
            ok = bool(value and ui_val and value.casefold() in ui_val.casefold())
        elif numeric_equal(value, ui_val, abs_tol=0.01, rel_tol=0.001):
            ok = True
        else:
            ok = bool(value and ui_val and (value.strip().casefold() == ui_val.strip().casefold()
                                            or similarity_ratio(value, ui_val) >= IMMEDIATE_CHECK_THRESHOLD))
        if ok:
            return True

        time.sleep(0.2)

    return False

def set_autocomplete_and_move(driver, field_label: str, locator: Tuple[str,str], value: str, verify_mode: str) -> bool:
    ok = _ensure_dropdown_and_pick(driver, field_label, locator, value, verify_mode, max_attempts=2)
    return ok

def try_set_with_retry(setter: Callable[[], bool], driver, field_label: str, locator: Tuple[str,str], expected: str, verify_mode: str = "equals", prefix: Optional[str] = None) -> bool:
    try:
        ok = setter()
    except Exception as e:
        print(f"⚠️ Setter for {field_label} raised: {e}")
        ok = False

    ok_now = _immediate_check(driver, field_label, locator, expected, verify_mode=verify_mode)
    if ok and ok_now:
        return True

    print(f"↻ {field_label}: first immediate check failed - retrying once.")
    try:
        ok = setter()
    except Exception as e:
        print(f"⚠️ Retry setter for {field_label} raised: {e}")

    wait_for_idle_fast(driver, total_timeout=1.5)
    ok2 = _immediate_check(driver, field_label, locator, expected, verify_mode=verify_mode)
    if ok2:
        print(f"✅ {field_label} passed on retry.")
        return True

    print(f"❌ {field_label} failed after retry.")
    try:
        if prefix:
            ss(driver, f"{prefix}_{field_label}_failed_after_retry.png", prefix=prefix)
    except Exception:
        pass
    return False

# ---------- flexible JSON lookup ----------
def _get_json_value(data: dict, candidate_keys: List[str]) -> Optional[str]:
    if not data:
        return None
    for k in candidate_keys:
        if k in data and str(data.get(k)).strip():
            return str(data.get(k)).strip()
    def _norm(s: str) -> str:
        return re.sub(r"[^A-Za-z0-9]", "", (s or "")).lower()
    norm_map = {_norm(k): k for k in data.keys()}
    for k in candidate_keys:
        nk = _norm(k)
        if nk in norm_map:
            v = data.get(norm_map[nk])
            if v is not None and str(v).strip():
                return str(v).strip()
    return None

# ---------- helpers for Content Name text ----------
def _normalize_base_from_json(content_name: str) -> Optional[str]:
    if not content_name:
        return None
    s = str(content_name).strip().upper()
    if "OPC" in s:
        return "OPC"
    if "PPC" in s:
        return "PPC"
    m = re.search(r"[A-Z]+", s)
    if m:
        return m.group(0)
    return None

def _normalize_goods_type_from_json(goods_type: str) -> Optional[str]:
    if not goods_type:
        return None
    gt = str(goods_type).strip().upper()
    if gt in ("BAG", "BULK", "PAPER"):
        return gt
    toks = set(re.split(r"[^A-Z0-9]+", gt))
    if "PAPER" in toks:
        return "PAPER"
    if "BULK" in toks or gt in ("BULKS", "BULK LOAD", "BULKLOAD"):
        return "BULK"
    if "BAG" in toks or gt in ("BAGS", "BAG(S)"):
        return "BAG"
    return gt

def compute_final_content_string_from_json(content_name_raw: str, goods_type_raw: str) -> Optional[str]:
    base = _normalize_base_from_json(content_name_raw)
    label = _normalize_goods_type_from_json(goods_type_raw)
    if not base or not label:
        return None
    if base == "OPC" and label == "PAPER":
        label = "BAG"
    return f"{base} {label}"

# ---------- duplicate detection inputs ----------
_CREATE_BTN_CSS = (
    "body > div.wrapper > div.content-wrapper > section.content-header > div > "
    "div.col-12.col-sm-12.col-md-4.col-lg-4.col-xl-4.col4 > div > div:nth-child(2) > "
    "div:nth-child(1) > a"
)

def _element_present(driver, css: str, timeout: float = 0.8) -> bool:
    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, css))
        )
        return True
    except Exception:
        return False

# ---------- Get Rate button click and read for specific branches ----------
def _click_get_rate_and_read(driver, prefix: Optional[str] = None) -> Tuple[str, bool]:
    """
    Clicks the 'Get Rate' button and reads the rate value from CNM_RATE field.
    Returns: (rate_value, is_valid)
    - is_valid = True if rate is non-zero and non-empty
    """
    RATE_LOC = (By.XPATH, "//*[@id='CNM_RATE']")
    GET_RATE_BTN = (By.ID, "btnGetRate")  # Adjust this selector if different
    
    try:
        # Click Get Rate button
        safe_click(driver, GET_RATE_BTN)
        print("✅ Clicked 'Get Rate' button.")
        ss(driver, "26_get_rate_clicked.png", prefix=prefix)
        
        # Wait for rate to populate
        wait_for_idle_fast(driver, total_timeout=3.0)
        time.sleep(0.5)  # Extra wait for value to populate
        
        # Handle any popups that may appear
        handle_known_alerts_after_rate(driver, prefix=prefix)
        
        # Read the rate value
        rate_val = read_ui_value(driver, RATE_LOC)
        print(f"📊 Rate value read from UI: '{rate_val}'")
        
        # Check if rate is valid (not 0, not empty, not null)
        if not rate_val or rate_val.strip() == "":
            print("❌ Rate is empty/null.")
            return "", False
        
        # Clean and check for zero
        cleaned = _clean_number_text(rate_val)
        if cleaned is None:
            print("❌ Rate could not be parsed as number.")
            return rate_val, False
        
        try:
            rate_float = float(cleaned)
            if rate_float == 0 or rate_float <= 0:
                print(f"❌ Rate is zero or negative: {rate_float}")
                return rate_val, False
        except ValueError:
            print(f"❌ Rate is not a valid number: {cleaned}")
            return rate_val, False
        
        print(f"✅ Valid rate fetched: {rate_val}")
        return rate_val, True
        
    except Exception as e:
        print(f"❌ Error clicking Get Rate or reading value: {e}")
        ss(driver, "26_get_rate_error.png", prefix=prefix)
        return "", False

# ---------- Billing At Helper ----------
def ensure_billing_at(driver, branch_name, prefix=None):
    """
    Ensures the 'At' field is set to the correct branch name.
    Aggressively clears 'HEAD OFFICE' and selects from dropdown.
    """
    if not branch_name:
        return
    
    print(f"🏢 Ensuring 'At' field is set to: '{branch_name}'")
    # UPDATED: Using ID provided by user
    AT_LOC = (By.ID, "CNM_TOPAY_BRN_NAME")
    
    try:
        # A. Find and focus the field
        el = WebDriverWait(driver, 5).until(EC.presence_of_element_located(AT_LOC))
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
        
        # B. Aggressive clear
        driver.execute_script("arguments[0].value = '';", el)
        el.click()
        time.sleep(0.2)
        el.send_keys(Keys.CONTROL, "a")
        el.send_keys(Keys.DELETE)
        time.sleep(0.3)
        
        # C. Type branch name
        el.send_keys(branch_name)
        time.sleep(1.2)
        
        # D. Handle dropdown
        try:
            WebDriverWait(driver, 2.5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, "ul.ui-autocomplete")))
            options = driver.find_elements(By.CSS_SELECTOR, "ul.ui-autocomplete li")
            if options:
                clicked = False
                for opt in options:
                    if branch_name.upper() in opt.text.strip().upper():
                        print(f"   ✅ Dropdown selection: '{opt.text}'")
                        driver.execute_script("arguments[0].click();", opt)
                        clicked = True
                        break
                if not clicked:
                    driver.execute_script("arguments[0].click();", options[0])
            else:
                el.send_keys(Keys.ENTER)
        except:
            el.send_keys(Keys.ENTER)
        
        time.sleep(0.3)
        el.send_keys(Keys.TAB)
        
        # E. Final JS Force-Set for safety
        driver.execute_script("arguments[0].value = arguments[1];", el, branch_name)
        driver.execute_script("arguments[0].dispatchEvent(new Event('change', { bubbles: true }));", el)
        
        print(f"✅ 'At' field set check: '{el.get_attribute('value')}'")
        if prefix:
            ss(driver, "billing_at_ensure.png", prefix=prefix)
            
    except Exception as e:
        print(f"⚠️ Error in ensure_billing_at: {e}")

def force_fix_billing_at(driver, branch_name):
    """Fast JS-only fix for the 'At' field to prevent ERP reverts."""
    if not branch_name: return
    try:
        # Check current value before fixing to avoid redundant events
        script = """
        var el = document.querySelector("#CNM_TOPAY_BRN_NAME");
        if(el) {
            var val = el.value || "";
            if(val.toUpperCase() !== arguments[0].toUpperCase()) {
                el.value = arguments[0];
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
                return true;
            }
        }
        return false;
        """
        changed = driver.execute_script(script, branch_name)
        if changed:
            print(f"🔥 ERP Overwrite Detected! Force-fixed 'At' field back to: '{branch_name}'")
    except:
        pass

# ---------- submission ----------
def _final_submit(driver, prefix: Optional[str] = None):
    """
    Returns: (submitted: bool, error: str|None, popup_discarded: bool)
    - popup_discarded=True means a swal popup appeared, entry was discarded, next entry should be processed.
    """
    try:
        safe_click(driver, (By.XPATH, "//*[@id='btnSubmit']"))
        wait_for_idle_fast(driver)
        print("✅ Submit button clicked successfully.")
        ss(driver, "28_submit_clicked.png", prefix=prefix)

        # --- Check for swal popup immediately after submit click ---
        time.sleep(0.8)  # Short wait for popup to appear
        if _is_swal_popup_visible(driver, timeout=2.0):
            print("⚠️ Swal popup appeared after Submit! Handling popup-discard flow...")
            popup_handled = handle_swal_popup_then_discard(driver, prefix=prefix)
            if popup_handled:
                print("🔄 Popup handled and Discarded. Entry will be retried/skipped.")
                return False, "Swal popup triggered - entry discarded", True

        try:
            WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.XPATH, "//*[contains(text(),'Successfully') or contains(text(),'successfully') or contains(text(),'Saved')]"))
            )
            print("🎉 Submission successful - success message detected.")
            return True, None, False
        except TimeoutException:
            print("⚠️ No success message found after submit - trying DLVTYPE fix...")
            
            # --- Check for swal popup before DLVTYPE retry ---
            if _is_swal_popup_visible(driver, timeout=1.0):
                print("⚠️ Swal popup appeared before DLVTYPE retry! Handling...")
                popup_handled = handle_swal_popup_then_discard(driver, prefix=prefix)
                if popup_handled:
                    return False, "Swal popup triggered - entry discarded", True

            # --- RETRY: Set CNM_DLVTYPE = 'direct' and try again ---
            try:
                dlvtype_loc = (By.CSS_SELECTOR, "#CNM_DLVTYPE")
                safe_type(driver, dlvtype_loc, "direct", tab_after=True, clear=True)
                print("✅ Set CNM_DLVTYPE = 'direct' and pressed Tab")
                ss(driver, "29_dlvtype_set.png", prefix=prefix)
                wait_for_idle_fast(driver)
                
                # Retry submit
                safe_click(driver, (By.XPATH, "//*[@id='btnSubmit']"))
                wait_for_idle_fast(driver)
                print("🔄 Retry Submit clicked...")
                ss(driver, "30_retry_submit.png", prefix=prefix)

                # Check for swal popup after retry submit
                time.sleep(0.8)
                if _is_swal_popup_visible(driver, timeout=2.0):
                    print("⚠️ Swal popup appeared after Retry Submit! Handling...")
                    popup_handled = handle_swal_popup_then_discard(driver, prefix=prefix)
                    if popup_handled:
                        return False, "Swal popup triggered on retry - entry discarded", True
                
                try:
                    WebDriverWait(driver, 10).until(
                        EC.presence_of_element_located((By.XPATH, "//*[contains(text(),'Successfully') or contains(text(),'successfully') or contains(text(),'Saved')]"))
                    )
                    print("🎉 Retry submission successful - success message detected.")
                    return True, None, False
                except TimeoutException:
                    print("❌ Retry also failed - no success message.")
                    ss(driver, "31_retry_failed.png", prefix=prefix)
            except Exception as retry_err:
                print(f"⚠️ DLVTYPE retry failed: {retry_err}")
                ss(driver, "29_dlvtype_retry_error.png", prefix=prefix)
            
            # Check for error popup
            try:
                error_popup = driver.find_element(By.XPATH, "//*[contains(text(),'error') or contains(text(),'Error') or contains(text(),'failed')]")
                if error_popup.is_displayed():
                    err_text = (error_popup.text or "").strip() or "Unknown error"
                    print(f"❌ Error popup detected - submission failed: {err_text}")
                    ss(driver, "32_submit_error_detected.png", prefix=prefix)
                    return False, err_text, False
            except Exception:
                pass
            ss(driver, "32_submit_no_success.png", prefix=prefix)
            return False, "No success message after Submit (including retry)", False
    except Exception as e:
        print(f"❌ Failed to click Submit button: {e}")
        ss(driver, "28_submit_failed.png", prefix=prefix)
        return False, f"Submit click error: {e}", False

def create_new_consignee(driver, data: Dict, prefix: Optional[str] = None) -> Tuple[bool, str]:
    """
    Automates the creation of a new consignee when it's missing in the ERP.
    Returns: (success, message)
    """
    try:
        print("🚀 Starting Consignee Creation Flow...")
        
        # 0. Exit iframe if inside one
        driver.switch_to.default_content()
        
        # 1. Navigate to LoadModule
        driver.get(f"{config.BASE_URL}Settings/LoadModule")
        wait_for_idle_fast(driver)
        
        # 2. Click module icon (Tile)
        # Simplified selector - some versions might hide the -sm/-xs versions
        print("🖱️ Clicking Booking Operation Tile...")
        TILE_SELECTOR = "div.content-wrapper section.content div.row a[href*='LoadModule'] img.img-rounded"
        try:
            tile_el = WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.CSS_SELECTOR, TILE_SELECTOR)))
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", tile_el)
            driver.execute_script("arguments[0].click();", tile_el)
        except Exception as te:
            print(f"⚠️ Tile click failed with primary selector: {te}. Trying fallback...")
            # Fallback to the exact path provided by user if primary fails
            fallback_path = "body > div.wrapper > div.content-wrapper > div > section > div > a:nth-child(1) > div > div:nth-child(1) > img.img-rounded"
            driver.execute_script(f"document.querySelector('{fallback_path}').click();")
        
        wait_for_idle_fast(driver)
        
        # 3. Click Master menu (li:nth-child(2))
        print("📂 Opening Master menu...")
        MASTER_MENU_CSS = "#side-menu > li:nth-child(2) > a"
        try:
            master_el = WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.CSS_SELECTOR, MASTER_MENU_CSS)))
            driver.execute_script("arguments[0].click();", master_el)
        except:
            driver.execute_script("document.querySelector('#side-menu > li:nth-child(2) > a').click();")
            
        wait_for_idle_fast(driver, total_timeout=1.0)
        
        # 4. Click Consignee menu (child of active Master)
        print("👤 Selecting Consignee menu...")
        # Targeted selection for the second link in the expanded list
        CONSIGNEE_MENU_JS = "document.querySelector('#side-menu li.treeview.active ul.treeview-menu li:nth-child(2) a').click();"
        try:
            driver.execute_script(CONSIGNEE_MENU_JS)
        except:
            # Fallback if treeview class is different
            driver.execute_script("document.querySelectorAll('#side-menu li ul li a').forEach(a => { if(a.innerText.trim()=='Consignee') a.click(); });")
        
        wait_for_idle_fast(driver)
        
        # 5. Fill Consignee Form
        # Check if we need to switch to an iframe for the master screen
        try:
            WebDriverWait(driver, 5).until(EC.presence_of_element_located((By.ID, "CNE_NAME")))
        except:
            iframes = driver.find_elements(By.TAG_NAME, "iframe")
            if iframes:
                driver.switch_to.frame(iframes[0])
                print("🔄 Switched to iframe for Consignee Creation")

        # GST Type: Unregistered
        print("📝 Setting GST Type to 'Unregistered'...")
        GST_CONTAINER_CSS = "#frmMain > section.content > div > div > div > div:nth-child(2) > div:nth-child(1) > div > div.col-lg-6.col-md-6.col-sm-12.col-xs-12"
        try:
            # 1. Click the container path provided by the user (helps open/focus the field)
            try:
                container_el = driver.find_element(By.CSS_SELECTOR, GST_CONTAINER_CSS)
                driver.execute_script("arguments[0].click();", container_el)
                time.sleep(0.3)
            except:
                pass

            # 2. Try to set via JS by finding the option that matches "Unregistered"
            # This is more robust than just setting value='Unregistered' as the value might be a ID
            sel_js = """
                var select = document.querySelector("#CNE_GSTTYPE");
                if (select) {
                    var options = Array.from(select.options);
                    var target = options.find(opt => opt.text.trim().toLowerCase() === 'unregistered');
                    if (target) {
                        select.value = target.value;
                        select.dispatchEvent(new Event('change', { bubbles: true }));
                        return true;
                    }
                }
                return false;
            """
            success = driver.execute_script(sel_js)
            if success:
                print("✅ GST Type set to Unregistered via targeted JS.")
            else:
                # Fallback to standard helper
                set_dropdown_option(driver, (By.ID, "CNE_GSTTYPE"), "Unregistered")
        except Exception as e:
            print(f"⚠️ Failed to set GST Type: {e}")
        
        # Name
        consignee_name = (data.get("Consignee") or "").strip()
        safe_type(driver, (By.ID, "CNE_NAME"), consignee_name)
        
        # Address
        address = (data.get("Delivery Address") or data.get("Address") or "").strip()
        safe_type(driver, (By.ID, "CNE_ADDRESS"), address)
        
        # State
        state = (data.get("DeliveryaddressState") or data.get("Delivery address State") or data.get("State") or "").strip()
        if state:
            safe_type(driver, (By.ID, "CNE_STA_CODE"), state, tab_after=True)
            
        # Submit
        print("💾 Clicking Consignee Submit button...")
        safe_click(driver, (By.ID, "btnSubmit"))
        
        # Wait for any success message or redirect
        time.sleep(2)
        wait_for_idle_fast(driver)
        
        # --- Check for Truncation Error (User Screenshot) ---
        txt = _popup_text(driver)
        lower_txt = txt.lower()
        
        # Check for error keywords
        error_keywords = ["truncated", "conversion failed", "error", "invalid", "failed", "blank", "mandatory"]
        is_error = any(kw in lower_txt for kw in error_keywords)
        
        # Check for success keywords
        success_keywords = ["successfully", "saved", "updated", "created"]
        is_success = any(kw in lower_txt for kw in success_keywords)

        if txt:
            print(f"🔔 Consignee Master Popup Detected: {txt!r}")
            if is_error and not is_success:
                print(f"❌ Master Screen Popup Error detected: {txt!r}")
                ss(driver, "consignee_master_popup_error.png", prefix=prefix)
                _close_any_popup(driver, timeout=4)
                print("✅ Dismissed Master Screen error popup.")
                return False, txt
            elif is_success:
                print(f"✅ Master Screen Success: {txt!r}")
                _close_any_popup(driver, timeout=4)
                return True, "Created"
            else:
                # Ambiguous popup - assume failure if it looks like an error
                print(f"⚠️ Ambiguous popup in Master screen: {txt!r} - assuming failure.")
                return False, txt

        # If no popup found after 2s, check if we are still on the form page
        # (Success usually closes the modal or redirects)
        try:
            submit_btn = driver.find_element(By.ID, "btnSubmit")
            if submit_btn.is_displayed():
                print("⚠️ Submit button still visible and no popup - might have failed silently.")
                return False, "Submit failed silently (form still open)"
        except:
            pass

        print("✅ Consignee creation process finished (assumed success).")
        ss(driver, "consignee_created_result.png", prefix=prefix)
        return True, "Finished"
    except Exception as e:
        print(f"❌ Error during Consignee creation: {e}")
        ss(driver, "consignee_creation_failed.png", prefix=prefix)
        return False, str(e)

# ---------- main filler ----------
def fill_consignment_form(driver, data, prefix: Optional[str] = None, pdf_path: Optional[str] = None) -> Dict:
    """
    Returns:
      {
        "all_ok": bool,
        "failed_fields": [...],
        "submit": {"submitted": bool, "error": str|None},
        "duplicate": bool,
        "duplicate_info": {"reason": str} | None
      }
    """
    global LAST_ALERT_ACCEPTED, FIELD_AUDIT
    LAST_ALERT_ACCEPTED = False
    FIELD_AUDIT = []
    
    # Extract Invoice No early for specialized logic (e.g. 64-series rate check)
    invoice_no = (data.get("Invoice No") or "").strip()

    wait = WebDriverWait(driver, 20)
    wait_for_idle_fast(driver, total_timeout=6.0)

    branch = (data.get("Branch") or data.get("branch") or "").strip().upper()

    # >>> NEW: Handle 'At' field BEFORE anything else (User request) <<<
    if branch:
        ensure_billing_at(driver, branch, prefix=prefix)

    try:
        LOC = {
            "Branch": (By.ID, "CNM_BRN_CODE"),
            "Consignment No": (By.ID, "CNM_VNOSEQ"),
            "Date": (By.ID, "CNM_VDATE"),
            "Source": (By.ID, "CNM_FROM_STN_NAME"),
            "Destination": (By.ID, "CNM_TO_STN_NAME"),
            "Vehicle": (By.ID, "CNM_VEHICLENO"),
            "E-Way Bill No": (By.ID, "CNM_EWAYBILLNO"),
            "Consignor": (By.ID, "CNM_CNR_NAME"),
            "GST Type": (By.ID, "CNM_CNE_REGTYPE"),
            "Consignee": (By.ID, "CNM_CNE_NAME"),
            "Delivery Address": (By.ID, "CNM_DLV_ADDRESS"),
            "Billing At": (By.ID, "CNM_TOPAY_BRN_NAME"),
            "Rate": (By.XPATH, "//*[@id='CNM_RATE']"),
        }

        # ---------- Collision Retry Pre-Check ----------
        # If ConsignmentSuffix is present, we must click 'Create' before anything else.
        col_suffix = (data.get("ConsignmentSuffix") or "").strip()
        if col_suffix:
            print(f"🔄 Collision Retry detected! Suffix: '{col_suffix}'")
            print("🔘 Clicking 'Create' button before Branch selection...")
            try:
                # Use a more reliable ID selector instead of brittle CSS path
                try:
                    driver.execute_script("document.getElementById('btnCreate').click()")
                except:
                    driver.execute_script("document.querySelector('a[id=\"btnCreate\"]').click()")
                time.sleep(3) # Wait for UI to reset/ready
                print("✅ 'Create' button clicked (Pre-Branch).")
                
                # RE-ENSURE 'At' after Create click
                if branch:
                    ensure_billing_at(driver, branch, prefix=prefix)
            except Exception as btn_err:
                print(f"⚠️ Failed to click 'Create' button: {btn_err}")

        # ---------- Branch (Explicit Selection per Log) ----------
        if branch:
            print(f"🏢 Typing Branch '{branch}' into form...")
            try:
                driver.execute_script('document.querySelector("#CNM_BRN_CODE").click()')
                wait_for_idle_fast(driver, total_timeout=0.5)
            except Exception as e:
                print(f"⚠️ Failed to click Branch via JS: {e}")

            branch_ok = try_set_with_retry(lambda: set_autocomplete_and_move(driver, "Branch", LOC["Branch"], branch, "equals"),
                                           driver, "Branch", LOC["Branch"], branch, verify_mode="equals", prefix=prefix)
            
            if not branch_ok:
                print(f"⚠️ Branch '{branch}' failed standard selection. Attempting 50% partial fallback...")
                try:
                    half_len = max(3, len(branch) // 2)
                    term = branch[:half_len]
                    print(f"🔄 Typing partial '{term}'...")
                    el = WebDriverWait(driver, 10).until(EC.presence_of_element_located(LOC["Branch"]))
                    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
                    
                    try: el.send_keys(Keys.CONTROL, "a"); el.send_keys(Keys.DELETE)
                    except: el.clear()
                    
                    el.send_keys(term)
                    time.sleep(0.5)
                    el.send_keys(Keys.ENTER)
                    time.sleep(0.5)
                    el.send_keys(Keys.TAB)
                    wait_for_idle_fast(driver)
                    
                    branch_ok = _immediate_check(driver, "Branch", LOC["Branch"], branch, verify_mode="equals")
                    if branch_ok: print(f"✅ Branch fallback succeeded with '{term}'!")
                    else: print(f"❌ Branch fallback failed with '{term}'.")
                except Exception as fb_err:
                    print(f"⚠️ Branch fallback error: {fb_err}")

            ss(driver, "07b_branch_filled_in_form.png", prefix=prefix)
            _persist_check(driver, "Branch", LOC["Branch"], branch, "equals")
        
        # ---------- Consignment No: type + TAB ----------
        cons_no = (data.get("ConsignmentNo") or "").strip()
        suffix = (data.get("ConsignmentSuffix") or "").strip()
        if suffix:
            try:
                print(f"⌨️ Entering Suffix '{suffix}' into #CNM_VNOSUFFIX")
                driver.execute_script(f"document.querySelector('#CNM_VNOSUFFIX').value = '{suffix}'")
                time.sleep(0.5)
            except Exception as suffix_err:
                print(f"⚠️ Failed to handle suffix entry: {suffix_err}")

        safe_type(driver, LOC["Consignment No"], cons_no, tab_after=True, clear=True)
        wait_for_idle_fast(driver, total_timeout=1.2)
        
        # >>> DUPLICATE CHECK <<<
        create_btn_present = _element_present(driver, _CREATE_BTN_CSS, timeout=0.8)
        if create_btn_present:
            print("🟠 DUPLICATE detected: Create button present right after Consignment No TAB.")
            ui_vehicle = ""
            ui_invoice_found = False
            try:
                ui_vehicle = read_ui_value(driver, LOC["Vehicle"])
                db_inv_no = (data.get('Invoice No') or '').strip()
                if db_inv_no:
                    body_text = driver.find_element(By.TAG_NAME, "body").text
                    if db_inv_no in body_text: ui_invoice_found = True
            except Exception: pass

            FIELD_AUDIT = []
            return {
                "all_ok": False,
                "failed_fields": [],
                "submit": {"submitted": False, "error": "Duplicate detected"},
                "duplicate": True,
                "duplicate_info": {
                    "reason": "Create button present after Consignment No",
                    "ui_vehicle": ui_vehicle,
                    "ui_invoice_found": ui_invoice_found
                }
            }

        try_set_with_retry(lambda: (safe_type(driver, LOC["Consignment No"], cons_no, tab_after=True, clear=True) or True),
                           driver, "Consignment No", LOC["Consignment No"], cons_no, verify_mode="equals", prefix=prefix)
        _persist_check(driver, "Consignment No", LOC["Consignment No"], cons_no, "equals")

        # ---------- Date ----------
        cons_date = (data.get("Date") or "").strip()
        try:
            el = wait.until(EC.presence_of_element_located(LOC["Date"]))
            driver.execute_script("try{arguments[0].removeAttribute('readonly')}catch(e){}", el)
        except Exception: pass
        try_set_with_retry(lambda: (safe_type(driver, LOC["Date"], cons_date, tab_after=True, clear=True) or True),
                           driver, "Date", LOC["Date"], cons_date, verify_mode="date", prefix=prefix)
        _persist_check(driver, "Date", LOC["Date"], cons_date, "date")

        # ---------- Source (autocomplete) ----------
        source_val = (data.get("Source") or "").strip()
        try_set_with_retry(lambda: set_autocomplete_and_move(driver, "Source", LOC["Source"], source_val, "equals"),
                           driver, "Source", LOC["Source"], source_val, verify_mode="equals", prefix=prefix)
        _persist_check(driver, "Source", LOC["Source"], source_val, "equals")
        
        # User: "erp la source fill panni odane automatic ah at filed la head office fill aagiruthu"
        # Wait for auto-fill to happen
        print("⏳ Waiting for ERP to auto-fill 'At' field...")
        time.sleep(1.5)

        # ---------- Billing At (IMMEDIATELY after Source) ----------
        if branch:
            ensure_billing_at(driver, branch, prefix=prefix)

        # ---------- Destination (autocomplete) ----------
        dest_val = (data.get("Destination") or "").strip()
        try_set_with_retry(lambda: set_autocomplete_and_move(driver, "Destination", LOC["Destination"], dest_val, "equals"),
                           driver, "Destination", LOC["Destination"], dest_val, "equals", prefix=prefix)
        _persist_check(driver, "Destination", LOC["Destination"], dest_val, "equals")

        # --- Aggressive Lock 'At' field ---
        force_fix_billing_at(driver, branch)

        # --- Re-verify 'At' field AFTER Destination ---
        if branch:
            force_fix_billing_at(driver, branch)

        # --- ERP auto-fill safety: check if Source got cleared ---
        current_source = read_ui_value(driver, LOC["Source"])
        if source_val and not current_source:
            print(f"🔥 ERP Overwrite Detected! Source field was cleared. Re-typing '{source_val}'...")
            try_set_with_retry(lambda: set_autocomplete_and_move(driver, "Source", LOC["Source"], source_val, "equals"),
                               driver, "Source (Retry)", LOC["Source"], source_val, verify_mode="equals", prefix=prefix)
            _persist_check(driver, "Source", LOC["Source"], source_val, "equals")

        # ---------- Vehicle (autocomplete) ----------
        vehicle_val = (data.get("Vehicle") or "").strip()
        try_set_with_retry(lambda: set_autocomplete_and_move(driver, "Vehicle", LOC["Vehicle"], vehicle_val, "equals"),
                           driver, "Vehicle", LOC["Vehicle"], vehicle_val, "equals", prefix=prefix)
        ss(driver, "12_vehicle_filled.png", prefix=prefix)
        _persist_check(driver, "Vehicle", LOC["Vehicle"], vehicle_val, "equals")

        # ---------- E-Way Bill No (header) ----------
        eway_val_header = _get_json_value(data, ["EWayBillNo","EwayBillNo","E-Way Bill No","E-Way Bill NO"]) or ""
        try_set_with_retry(lambda: (safe_type(driver, LOC["E-Way Bill No"], eway_val_header, tab_after=True, clear=True) or True),
                           driver, "E-Way Bill No", LOC["E-Way Bill No"], eway_val_header, verify_mode="contains", prefix=prefix)
        ss(driver, "13_ewaybill_filled.png", prefix=prefix)
        _persist_check(driver, "E-Way Bill No", LOC["E-Way Bill No"], eway_val_header, "contains")

        # ---------- Consignor ----------
        consignor_val = (data.get("Consignor") or "").strip()
        try_set_with_retry(lambda: set_autocomplete_and_move(driver, "Consignor", LOC["Consignor"], consignor_val, "contains"),
                           driver, "Consignor", LOC["Consignor"], consignor_val, "contains", prefix=prefix)
        ss(driver, "15_consignor_filled.png", prefix=prefix)
        _persist_check(driver, "Consignor", LOC["Consignor"], consignor_val, "contains")
        force_fix_billing_at(driver, branch)

        # ---------- GST Type & Consignee (Sequential Check: Unregistered -> Registered, 3 attempts each) ----------
        consignee_val = (data.get("Consignee") or "").strip()
        consignee_ok = False

        if not consignee_val:
            _push_audit("Consignee", "Any Value", "(empty)", False, 0.0, "equals", note="Missing value")
            print("❌ Consignee value is missing in data.")
        
        for gst_type in ["Unregistered", "Registered"]:
            print(f"🔄 Trying GST Type '{gst_type}' for Consignee selection...")
            js_set_select_and_fire(driver, LOC["GST Type"], gst_type)
            wait_for_idle_fast(driver, total_timeout=0.6)
            
            # Helper to try consignee 3 times
            def set_consignee_3_times():
                # We use _ensure_dropdown_and_pick directly with max_attempts=3
                return _ensure_dropdown_and_pick(driver, "Consignee", LOC["Consignee"], consignee_val, "equals", max_attempts=3)

            # try_set_with_retry already does 2 attempts. If we want exactly 3, 
            # we should just use _ensure_dropdown_and_pick(max_attempts=3) and then _immediate_check.
            # However, for consistency with the codebase, I'll pass max_attempts=3 to the underlying pick.
            consignee_ok = try_set_with_retry(
                lambda: _ensure_dropdown_and_pick(driver, "Consignee", LOC["Consignee"], consignee_val, "equals", max_attempts=3),
                driver, "Consignee", LOC["Consignee"], consignee_val, "equals", prefix=prefix
            )
            
            if consignee_ok:
                print(f"✅ Consignee selection succeeded with '{gst_type}' GST Type.")
                _push_audit("GSTType", gst_type, gst_type, True, 1.0, "select", note=f"Succeeded with {gst_type}")
                break
            else:
                print(f"⚠️ Consignee failed with '{gst_type}' after 3 main attempts.")
        
        if not consignee_ok:
            print("❌ Consignee selection failed with both Unregistered and Registered GST Types.")
            # >>> NEW: Consignee Creation Flow <<<
            print("🛠️ Triggering Automatic Consignee Creation...")
            created, msg = create_new_consignee(driver, data, prefix=prefix)
            if created:
                return {
                    "all_ok": False,
                    "consignee_created": True,
                    "submit": {"submitted": False, "msg": msg}
                }
            else:
                print(f"❌ Consignee creation failed: {msg}")
                return {
                    "all_ok": False,
                    "consignee_created": False,
                    "submit": {"submitted": False, "error": msg}
                }

        ss(driver, "18_consignee_filled.png", prefix=prefix)
        _persist_check(driver, "Consignee", LOC["Consignee"], consignee_val, "equals")
        force_fix_billing_at(driver, branch)
        
        # Check for "Consignee Email alert" popup
        try:
            popup_text_el = WebDriverWait(driver, 2).until(
                EC.presence_of_element_located((By.XPATH, "//*[contains(text(),'Consignee Email alert') or contains(text(),'Email id is blank')]"))
            )
            if popup_text_el.is_displayed():
                print("⚠️ Consignee Email alert popup detected!")
                ss(driver, "18b_consignee_email_popup.png", prefix=prefix)
                consignee_email_error = True
                # Click OK to dismiss
                try:
                    ok_btn = driver.find_element(By.XPATH, "//button[normalize-space()='OK']")
                    ok_btn.click()
                    print("✅ Dismissed Consignee Email popup by clicking OK")
                except Exception:
                    try:
                        driver.find_element(By.CSS_SELECTOR, ".swal2-confirm").click()
                    except Exception:
                        pass
                wait_for_idle_fast(driver)
                # Add to failed fields - report under 'Consignee' label for UI highlighting
                _push_audit("Consignee", consignee_val, "(popup)", False, 0.0, "popup", 
                           note="consignee email error")
        except TimeoutException:
            pass  # No popup - continue normally
        except Exception as popup_err:
            print(f"⚠️ Error checking Consignee Email popup: {popup_err}")

        # move focus into Delivery Address
        try:
            safe_click(driver, LOC["Delivery Address"])
        except Exception:
            pass
        wait_for_idle_fast(driver)

        # ---------- Delivery Address ----------
        delivery_val = (data.get("Delivery Address") or "").strip()
        def set_delivery():
            el = WebDriverWait(driver, 10).until(EC.element_to_be_clickable(LOC["Delivery Address"]))
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
            try:
                el.click()
            except Exception:
                driver.execute_script("arguments[0].click();", el)
            try:
                el.send_keys(Keys.CONTROL, "a"); el.send_keys(Keys.DELETE)
            except Exception:
                try:
                    el.clear()
                except Exception:
                    driver.execute_script("arguments[0].value='';", el)
            try:
                el.send_keys(delivery_val)
            except Exception:
                driver.execute_script("arguments[0].value=arguments[1];", el, delivery_val)
        try_set_with_retry(set_delivery, driver, "Delivery Address", LOC["Delivery Address"], delivery_val, verify_mode="equals", prefix=prefix)
        ss(driver, "19_deliveryaddress_filled.png", prefix=prefix)
        _persist_check(driver, "Delivery Address", LOC["Delivery Address"], delivery_val, "equals")

        # ---------- Payment Terms & Mode (OPTIONAL FIELDS) ----------
        # These fields are in the middle section, before the Item grid.
        # NOTE: These are optional - if they fail to set, we don't mark as Failed.
        
        # 1. Payment Terms (Optional)
        pay_terms_val = (data.get("Payment Terms") or "TO BB").strip()
        PAY_TERM_LOC = (By.ID, "CNM_PAY_TERMS") 
        try:
            if len(driver.find_elements(*PAY_TERM_LOC)) == 0:
                 PAY_TERM_LOC = (By.XPATH, "//*[@id='CNM_PAY_TERMS']")
            
            # Try to set but don't validate - it's optional
            set_dropdown_option(driver, PAY_TERM_LOC, pay_terms_val)
            ss(driver, "16_payment_terms_filled.png", prefix=prefix)
            print(f"✅ Payment Terms set to: {pay_terms_val}")
        except Exception as e:
            print(f"ℹ️ Payment Terms not set (optional field): {e}")

        # 2. Mode (Optional)
        mode_val = (data.get("Mode") or "ROAD").strip().upper()
        MODE_LOC = (By.ID, "CNM_MODE")
        try:
            if len(driver.find_elements(*MODE_LOC)) == 0:
                 MODE_LOC = (By.XPATH, "//*[@id='CNM_MODE']")
            
            # Try to set but don't validate - it's optional
            set_dropdown_option(driver, MODE_LOC, mode_val)
            ss(driver, "17_mode_filled.png", prefix=prefix)
            print(f"✅ Mode set to: {mode_val}")
        except Exception as e:
            print(f"ℹ️ Mode not set (optional field): {e}")

        # Note: 'At' field is now handled immediately after Source (earlier in the flow)

        try:
            safe_click(driver, (By.ID, "btnAddItem"))
            wait_for_idle_fast(driver)
            force_fix_billing_at(driver, branch)
            ss(driver, "21_additem_clicked.png", prefix=prefix)
        except Exception:
            pass

        # Invoice No
        inv_no = (data.get('Invoice No') or '').strip()
        try_set_with_retry(lambda: (safe_type(driver, (By.XPATH, "//*[@id='InvcNo']"), inv_no, clear=True) or True),
                           driver, "Invoice No", (By.XPATH, "//*[@id='InvcNo']"), inv_no, verify_mode="equals", prefix=prefix)

        # Content Name robust
        cn_raw = (data.get("ContentName") or data.get("Content Name") or "").strip()
        if branch == "POTTANERI":
            final_cn = cn_raw
        else:
            gt_raw = (data.get("GoodsType") or data.get("Goods Type") or "").strip()
            final_cn = compute_final_content_string_from_json(cn_raw, gt_raw)

        if final_cn:
            CN_LOC = (By.XPATH, "//*[@id='Name' and (self::input or self::textarea) or @id='Name']")
            def set_cn():
                return _ensure_dropdown_and_pick(driver, "ContentName", CN_LOC, final_cn, "equals", max_attempts=6)
            try_set_with_retry(set_cn, driver, "ContentName", CN_LOC, final_cn, verify_mode="equals", prefix=prefix)
            _persist_check(driver, "ContentName", CN_LOC, final_cn, "equals")
            try: ss(driver, "22_insertitem_contentname.png", prefix=prefix)
            except Exception: pass

        # Actual Weight
        aw_raw = (data.get('ActualWeight') or '').strip()
        try_set_with_retry(lambda: (safe_type(driver, (By.XPATH, "//*[@id='Actual']"), aw_raw, clear=True) or True),
                           driver, "ActualWeight", (By.XPATH, "//*[@id='Actual']"), aw_raw, verify_mode="equals", prefix=prefix)

        # E-WayBill ValidUpto
        evu = (data.get('E-WayBill ValidUpto') or '').strip()
        try_set_with_retry(lambda: (safe_type(driver, (By.XPATH, "//*[@id='EwayBillExpDate']"), evu, clear=True) or True),
                           driver, "E-WayBill ValidUpto", (By.XPATH, "//*[@id='EwayBillExpDate']"), evu, verify_mode="date", prefix=prefix)

        # Invoice Date
        invd = (data.get('Invoice Date') or '').strip()
        try_set_with_retry(lambda: (safe_type(driver, (By.XPATH, "//*[@id='InvcDate']"), invd, clear=True) or True),
                           driver, "Invoice Date", (By.XPATH, "//*[@id='InvcDate']"), invd, verify_mode="date", prefix=prefix)

        # E-Way Bill Date
        ebd = (data.get('E-Way Bill Date') or '').strip()
        try_set_with_retry(lambda: (safe_type(driver, (By.XPATH, "//*[@id='EwayBillDate']"), ebd, clear=True) or True),
                           driver, "E-Way Bill Date", (By.XPATH, "//*[@id='EwayBillDate']"), ebd, verify_mode="date", prefix=prefix)

        # E-Way Bill No (INSIDE modal)
        ebn = _get_json_value(data, ["E-Way Bill NO","E-Way Bill No","EwayBillNo","EWayBillNo"]) or ""
        try_set_with_retry(lambda: (safe_type(driver, (By.XPATH, "//*[@id='EwayBillNo']"), ebn, clear=True) or True),
                           driver, "E-Way Bill No", (By.XPATH, "//*[@id='EwayBillNo']"), ebn, verify_mode="contains", prefix=prefix)

        ss(driver, "22_insertitem_filled.png", prefix=prefix)

        # Insert + close item modal
        try:
            safe_click(driver, (By.XPATH, "//*[@id='btnInsert']"))
            ss(driver, "24_addinvoice_clicked.png", prefix=prefix)
        except Exception:
            pass
        try:
            safe_click(driver, (By.XPATH, "//*[@id='frvclose']"))
            wait_for_idle_fast(driver)
            ss(driver, "25_insertitem_closed.png", prefix=prefix)
        except Exception:
            pass

        # Rate (+persist) - HYBRID LOGIC
        fetched_rate = None
        rate_not_available = False
        
        # 1. Check for Manual/Human Rate in Data (Priority)
        manual_rate_val = (data.get("Get Rate") or "").strip()
        
        # Use manual rate if it exists and is not just "0" (unless you specifically want to force 0)
        # Assuming finding "0" in JSON means "no data", but if user types 0 literally, maybe we should respect it?
        # For now, let's assume non-empty string is a valid manual override.
        if manual_rate_val and not invoice_no.startswith("64"):
            print(f"ℹ️ Manual Rate found in data: '{manual_rate_val}'. Typing directly (Skipping Auto-Fetch).")
            try_set_with_retry(lambda: (safe_type(driver, (By.XPATH, "//*[@id='CNM_RATE']"), manual_rate_val, tab_after=True, clear=True) or True),
                               driver, "Get Rate", (By.XPATH, "//*[@id='CNM_RATE']"), manual_rate_val, verify_mode="equals", prefix=prefix)
            force_fix_billing_at(driver, branch)
            ss(driver, "27_rate_manual_filled.png", prefix=prefix)
            _persist_check(driver, "Get Rate", (By.XPATH, "//*[@id='CNM_RATE']"), manual_rate_val, "equals")
            
        # 2. If NO Manual Rate OR if Invoice starts with '64' (Force Auto-Fetch), use Auto-Fetch
        elif (branch and branch.upper() in RATE_FETCH_BRANCHES) or (invoice_no and invoice_no.startswith("64")):
            
            if invoice_no and invoice_no.startswith("64"):
                print(f"🔹 Invoice '{invoice_no}' starts with '64' -> Forcing Get Rate click.")
            else:
                print(f"🔄 Branch '{branch}' requires Get Rate button click.")
            
            fetched_rate_val, rate_valid = _click_get_rate_and_read(driver, prefix=prefix)
            fetched_rate = fetched_rate_val
            
            # Special Handling for 64-series Invoice: Accept ANY value
            if invoice_no and invoice_no.startswith("64"):
                print(f"✅ Auto-accepting rate '{fetched_rate_val}' for 64-series Invoice.")
                ss(driver, "27_rate_fetched_64_series.png", prefix=prefix)
                _push_audit("Get Rate", "(Get Rate - 64*)", fetched_rate_val or "(empty)", True, 1.0, "get_rate", 
                           note="Auto-accepted (64-series Invoice)")
                fetched_rate = fetched_rate_val
                rate_not_available = False 
            else:
                # Standard Logic: Fail if 0 or Empty
                if not rate_valid:
                    if branch and branch.upper() == "ATHIPATTU":
                        print(f"⚠️ Rate not available for ATHIPATTU. Setting rate to '0' as requested.")
                        # Force type 0 for Athipattu
                        safe_type(driver, (By.XPATH, "//*[@id='CNM_RATE']"), "0", tab_after=True, clear=True)
                        _push_audit("Get Rate", "(Get Rate)", "0", True, 1.0, "get_rate", 
                                   note="Forced 0 for Athipattu (Rate not found)")
                        rate_not_available = False
                        fetched_rate = "0"
                        ss(driver, "27_rate_athipattu_forced_0.png", prefix=prefix)
                    else:
                        print(f"❌ Rate not available for branch '{branch}'. UI shown: '{fetched_rate_val}'. Returning failure.")
                        rate_not_available = True
                        _push_audit("Get Rate", "(Get Rate)", fetched_rate_val or "(empty)", False, 0.0, "get_rate", 
                                   note="Rate not available in ERP (0 or empty)")
                        ss(driver, "27_rate_not_available.png", prefix=prefix)
                        # This will cause 'all_ok' to be False downstream, preventing submit
                else:
                    # Valid rate obtained
                    ss(driver, "27_rate_fetched.png", prefix=prefix)
                    _push_audit("Get Rate", "(Get Rate)", fetched_rate_val, True, 1.0, "get_rate", 
                               note="Rate fetched successfully")
                               
        # 3. Else: No Manual Rate AND No Auto-Fetch Branch -> Missing Data
        else:
             print("ℹ️ Skipping Rate field (value missing in data & not auto-fetch branch).")
             # If strictly required, we should fail here?
             # For now, keeping old behavior: leave empty (unless it's mandatory, which usually it is)
             # But if it's mandatory, the validation audit will catch it if we add it to audit?
             # Currently standard flow added:
             # rate_val = (data.get("Get Rate") or "").strip()
             # if not rate_val: print...
             # So we are good. If it's empty, form likely fails later or ERP complains.

        try:
            handle_known_alerts_after_rate(driver, prefix=prefix)
        except Exception:
            pass

        # --- FINAL SAFETY CHECK ---
        # User requested: "ne last ella entryum pottu mudikum bothukoda oru vaati check pannu source la enna erukunu ok va"
        # We explicitly verify Source and Branch one last time before deciding to submit.
        print("🔍 Performing final safety check on critical fields before submit...")
        _immediate_check(driver, "Branch Final Check", LOC["Branch"], branch, verify_mode="equals")
        _immediate_check(driver, "Source Final Check", LOC["Source"], source_val, verify_mode="equals")

        _print_audit_summary()

        # Build failed list from audit
        # Modification: Only count as failed if NO entry for this field was OK.
        # i.e. If we retried and succeeded, ignore the previous failures.
        passed_field_names = {r["Field"] for r in FIELD_AUDIT if r.get("OK")}
        
        # Optional fields that should never cause a failure
        OPTIONAL_FIELDS = {"Payment Terms", "Mode", "Consignee Email"}
        
        failed: List[Dict] = []
        for r in FIELD_AUDIT:
            field_name = r["Field"]
            note = (r.get("Note") or "").lower()

            # Skip optional fields entirely
            if field_name in OPTIONAL_FIELDS:
                continue
                
            if r.get("OK"):
                continue
            
            # SPECIAL CASE: If it's a critical popup error, we MUST fail even if selection passed earlier
            is_popup_error = any(msg in note for msg in ["consignee email error", "expiry date error"])
            
            # If this field eventually passed, skip this failure record (UNLESS it's a post-success popup error)
            if field_name in passed_field_names and not is_popup_error:
                continue

            reason = "Does not match invoice"
            mode = (r.get("Mode") or "").lower()
            if "missing value" in note:
                reason = "Missing value"
            elif "ui empty" in note:
                reason = "UI field empty"
            elif "not persisted" in note:
                if r["Field"] == "Get Rate":
                    reason = "Rate mismatch"
                else:
                    reason = "ERP doesn't have this value"
            elif "date" in mode and "mismatch" in note:
                reason = "Wrong date format / mismatch"
            elif "fuzzy" in note and "0.70" in note:
                # User request: "leave this only condition only (Low similarity <70%) for branch"
                # Interpreted as: Ignore Low Similarity error for Branch.
                if r["Field"] == "Branch":
                    print(f"⚠️ Branch '{r['UI']}' has low similarity (<70%) to '{r['Expected']}' but ignoring failure as requested.")
                    continue
                reason = "Low similarity (<70%)"
            elif "rate not available" in note:
                reason = "Rate not available in ERP"
            elif "consignee email error" in note:
                reason = "Consignee email error in ERP"
                # User wants the field to be reported as "Consignee"
                # We used "Consignee Email" internally to avoid dedupe masking, now switch back.
                failed.append({"Field": "Consignee", "Reason": reason})
                continue # Skip the default append
            failed.append({"Field": r["Field"], "Reason": reason})
        # dedupe
        uniq, seen = [], set()
        for f in failed:
            t = (f["Field"], f["Reason"])
            if t in seen: continue
            uniq.append(f); seen.add(t)
        failed_fields = uniq

        # If rate_not_available, return with ALL failed fields plus Rate error
        if rate_not_available:
            # Add Rate error to the existing failed_fields list
            rate_error = {"Field": "Get Rate", "Reason": "Rate not available in ERP (0 or empty)"}
            all_failed = failed_fields + [rate_error]
            return {
                "all_ok": False,
                "failed_fields": all_failed,
                "submit": {"submitted": False, "error": "Rate not available in ERP"},
                "duplicate": False,
                "duplicate_info": None,
                "rate_not_available": True,
                "fetched_rate": fetched_rate
            }

        all_ok = len(failed_fields) == 0
        submit_result = {"submitted": False, "error": None}
        popup_discarded = False
        if all_ok:
            force_fix_billing_at(driver, branch) # Final lock before submit
            ok, err, popup_discarded = _final_submit(driver, prefix=prefix)
            submit_result["submitted"] = ok
            submit_result["error"] = err

            # If a swal popup triggered and entry was discarded, return immediately
            if popup_discarded:
                print("🔄 Entry discarded due to swal popup. Marking as 'popup_discarded' for retry.")
                return {
                    "all_ok": False,
                    "failed_fields": [],
                    "submit": {"submitted": False, "error": "Swal popup triggered - entry discarded"},
                    "duplicate": False,
                    "duplicate_info": None,
                    "rate_not_available": False,
                    "fetched_rate": fetched_rate,
                    "popup_discarded": True,
                }
            
            # If submitted successfully and PDF path is provided, try uploading attachment
            if ok and pdf_path:
                print(f"📄 Submission OK - Attempting to upload PDF attachment: {pdf_path}")
                pdf_ok, pdf_err = upload_pdf_attachment(driver, pdf_path, prefix=prefix)
                if pdf_ok:
                    print("✅ PDF Attachment uploaded successfully.")
                else:
                    print(f"⚠️ PDF Attachment upload failed: {pdf_err}")
                    # Note: We don't fail the main submission if attachment fails, just log it.
        else:
            submit_result["submitted"] = False
            submit_result["error"] = "One or more fields failed validation"

        return {
            "all_ok": all_ok,
            "failed_fields": failed_fields,
            "submit": submit_result,
            "duplicate": False,
            "duplicate_info": None,
            "rate_not_available": False,
            "fetched_rate": fetched_rate,
            "popup_discarded": False,
        }

    except Exception as e:
        print(f"❌ Error in fill_consignment_form: {e}")
        ss(driver, "fill_consignment_form_exception.png", prefix=prefix)
        return {
            "all_ok": False,
            "failed_fields": [{"Field": "Flow", "Reason": f"Exception: {e}"}],
            "submit": {"submitted": False, "error": f"Exception: {e}"},
            "duplicate": False,
            "duplicate_info": None
        }


__all__ = ["fill_consignment_form"]
