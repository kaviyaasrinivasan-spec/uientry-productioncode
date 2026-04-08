#!/usr/bin/env python3 
# -*- coding: utf-8 -*-
"""
main.py - DB loop with Duplicate handling and branch fallback.
Added feature:
- If the DB value for Branch is "ARAKONAM", try selecting "ARAKONAM" first and,
  if that fails, retry with "ARAKKONAM".

Other behaviour unchanged.
"""
import os
import json
import random
from time import sleep

from datetime import datetime, timezone as UTC
import traceback

import psycopg2
from psycopg2 import pool, extras

from driver_utils import build_driver
from login_page import login
from branch_page import select_branch
from operations_page import open_operations
from consignment_page import open_consignment_page
from consignment_form import fill_consignment_form
import config

DB_CONFIG = {
    'dbname': 'workboosterprod',
    'user': 'sql_developer',
    'password': 'Dev@123',
    'host': '103.14.123.44',
    'port': 5432,
}
TABLE_NAME = 'workboosterprod.doc_processing_log'
JSON_COLUMN = 'extracted_json'

SCREENSHOT_DIR = os.path.join(os.path.dirname(__file__), "screenshots")
os.makedirs(SCREENSHOT_DIR, exist_ok=True)

connection_pool = None
try:
    connection_pool = psycopg2.pool.SimpleConnectionPool(1, 10, **DB_CONFIG)
    print("✅ Connected to Remote PostgreSQL")
    print(f"DEBUG: Using TABLE_NAME = '{TABLE_NAME}'")
except Exception as e:
    print("❌ Database Connection Error:", e)
    raise

def get_conn():
    return connection_pool.getconn()

def release_conn(conn):
    return connection_pool.putconn(conn)

def get_table_columns(conn):
    schema = 'public'
    table = TABLE_NAME
    if '.' in TABLE_NAME:
        schema, table = TABLE_NAME.split('.', 1)

    with conn.cursor() as cur:
        cur.execute("""
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = %s AND table_schema = %s;
        """, (table, schema))
        return {r[0] for r in cur.fetchall()}

def parse_final_data(value):
    if not value:
        return {}
    try:
        if isinstance(value, (bytes, bytearray)):
            value = value.decode('utf-8', errors='ignore')
        if isinstance(value, str):
            txt = value.strip()
            if txt.startswith('"') and txt.endswith('"'):
                txt = txt[1:-1]
            txt = txt.replace('\\"', '"').replace("''", "'")
            data = json.loads(txt)
        elif isinstance(value, dict):
            data = value
        else:
            return {}
        if isinstance(data, dict):
            if "final_data" in data and isinstance(data["final_data"], dict):
                return data["final_data"]
            return data
    except Exception as e:
        print(f"⚠️ JSON parse error in parse_final_data(): {e}")
        return {}
    return {}

def update_json_column(conn, doc_id, new_json_obj, column_name=None):
    if not column_name:
        column_name = JSON_COLUMN
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE {TABLE_NAME} SET {column_name} = %s WHERE doc_id = %s;",
            (extras.Json(new_json_obj), doc_id),
        )
        conn.commit()

def claim_one_row(conn):
    with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
        # Normal Mode: Claim pending row
        sql = f"""
        WITH cte AS (
            SELECT doc_id, erp_entry_status AS prev_erp_entry_status
            FROM {TABLE_NAME}
            WHERE UPPER(data_extraction_status) = 'COMPLETED'
              AND UPPER(erp_entry_status) IN ('NOT STARTED','IN PROGRESS','FIXED')
            ORDER BY uploaded_on ASC
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        )
        UPDATE {TABLE_NAME}
        SET erp_entry_status = 'In Progress',
            updated_at = now(),
            erp_entry_start_time = now(),
            erp_entry_end_time = NULL
        FROM cte
        WHERE {TABLE_NAME}.doc_id = cte.doc_id
        RETURNING
            {TABLE_NAME}.doc_id,
            {TABLE_NAME}.doc_file_name,
            cte.prev_erp_entry_status,
            {TABLE_NAME}.extracted_json,
            {TABLE_NAME}.corrected_json,
            {TABLE_NAME}.saved_path;
        """
        cur.execute(sql)
        row = cur.fetchone()
        conn.commit()
        return row

def set_erp_status(conn, doc_id, status, note=None):
    cols = get_table_columns(conn)
    use_note = 'erp_note' in cols
    with conn.cursor() as cur:
        if use_note:
            note_text = f"\n[{datetime.now(UTC).isoformat()}] {note or status}"
            cur.execute(f"""
                UPDATE {TABLE_NAME}
                SET erp_entry_status = %s,
                    updated_at = now(),
                    erp_entry_end_time = now(),
                    erp_note = COALESCE(erp_note, '') || %s
                WHERE doc_id = %s;
            """, (status, note_text, doc_id))
        else:
            cur.execute(f"""
                UPDATE {TABLE_NAME}
                SET erp_entry_status = %s,
                    updated_at = now(),
                    erp_entry_end_time = now()
                WHERE doc_id = %s;
            """, (status, doc_id))
        conn.commit()

def update_overall_status(conn, doc_id, status_value="Completed"):
    try:
        cols = get_table_columns(conn)
        if 'overall_status' not in cols:
            print("ℹ️ 'overall_status' column not present - skipping overall_status.")
            return False
        with conn.cursor() as cur:
            cur.execute(f"""
                UPDATE {TABLE_NAME}
                SET overall_status = %s,
                    updated_at = now()
                WHERE doc_id = %s;
            """, (status_value, doc_id))
            conn.commit()
        print(f"✅ overall_status set to '{status_value}' for doc_id={doc_id}")
        return True
    except Exception as e:
        print(f"⚠️ Failed to update overall_status for doc_id={doc_id}: {e}")
        return False

# -------------------------
# New helper: mark missing required fields and fail
# -------------------------
def _mark_missing_and_fail(conn, doc_id, parsed_json, missing_fields, target_col=None):
    """
    Writes ValidationStatus with FailedFields (Reason = 'Data not found in ERP'),
    updates JSON column, sets erp_entry_status = 'Failed' and overall_status = 'Failed'.
    """
    try:
        if not isinstance(parsed_json, dict):
            parsed_json = parsed_json or {}

        failed_fields = []
        for f in missing_fields:
            failed_fields.append({"Field": f, "Reason": "Data not found in ERP"})

        validation_status_obj = {
            "FailedFields": failed_fields,
            "SubmitResult": {"Submitted": False, "ErrorText": "Required data missing in DB JSON"}
        }
        parsed_json["ValidationStatus"] = validation_status_obj

        update_json_column(conn, doc_id, parsed_json, column_name=target_col)
        set_erp_status(conn, doc_id, "Failed", note="Required data missing in DB JSON: " + ", ".join(missing_fields))
        try:
            update_overall_status(conn, doc_id, status_value="Failed")
        except Exception:
            pass
        print(f"🛑 doc_id {doc_id} marked Failed due to missing fields: {missing_fields}")
    except Exception as e:
        print(f"⚠️ _mark_missing_and_fail failed for doc_id={doc_id}: {e}")

# -------------------------
# Branch selection helper with fallback for ARAKONAM -> ARAKKONAM
# -------------------------
def attempt_select_branch_with_fallback(driver, branch):
    """
    Tries to select the branch using the provided select_branch(driver, branch).
    If the branch equals 'ARAKONAM' (case-insensitive) and the first attempt fails
    (returns False or raises Exception), retry once with 'ARAKKONAM'.
    Returns (True, None) on success, (False, error_reason) on failure.
    """
    normalized = (branch or "").strip()
    if not normalized:
        return False, "Branch name is empty"

    tried = []
    last_error = None
    
    # First attempt: original value
    try:
        tried.append(normalized)
        result = select_branch(driver, normalized)
        # If select_branch returns explicit False, treat as failure and proceed to fallback
        if result is False:
            print(f"⚠️ select_branch returned False for '{normalized}'")
            raise RuntimeError("select_branch returned False")
        # If select_branch returns None or True or anything else, assume success.
        print(f"✅ select_branch succeeded for '{normalized}'")
        return True, None
    except Exception as e:
        last_error = str(e)
        print(f"⚠️ select_branch attempt failed for '{normalized}': {e}")

    # Fallback rule: if original was ARAKONAM, try ARAKKONAM
    try:
        if normalized.upper() == "ARAKONAM":
            fallback = "ARAKKONAM"
            tried.append(fallback)
            try:
                result2 = select_branch(driver, fallback)
                if result2 is False:
                    print(f"⚠️ select_branch returned False for fallback '{fallback}'")
                    raise RuntimeError("select_branch returned False for fallback")
                print(f"✅ select_branch succeeded for fallback '{fallback}'")
                return True, None
            except Exception as e2:
                last_error = str(e2)
                print(f"⚠️ select_branch fallback attempt failed for '{fallback}': {e2}")
    except Exception:
        # Defensive: any unexpected error shouldn't bubble out
        pass

    print(f"❌ All select_branch attempts failed. Tried: {tried}")
    return False, last_error

# -------------------------
# Field Extractors (existing)
# -------------------------
# ... (omitted here since your original code already defines helper extractors) ...
# In this file we rely on parse_final_data and the flow implemented below.

def process_row_with_driver(driver, row, conn):
    """
    Process a claimed DB row using Selenium driver. If required fields are missing
    in the JSON that came from DB, mark the doc as Failed (and write ValidationStatus).
    """
    try:
        raw_extracted = row.get('extracted_json')
        raw_corrected = row.get('corrected_json')
        prev_erp_status = (row.get('prev_erp_entry_status') or '').strip().upper()

        # If corrected_json exists and is not empty, use it. Otherwise use extracted_json.
        has_corrected = raw_corrected and str(raw_corrected).strip() not in ('', '{}', 'null')
        used_corrected = has_corrected
        
        json_source = raw_corrected if used_corrected else raw_extracted
        print(f"{'📘 Using corrected_json' if used_corrected else '📗 Using extracted_json'} for processing.")

        target_col = 'corrected_json' if used_corrected else JSON_COLUMN
        data = parse_final_data(json_source)

        # ---------- Check required fields ----------
        # Add required fields here. If you want to require more fields, append to this list.
        REQUIRED_FIELDS = ["Branch"]
        missing = []
        for fld in REQUIRED_FIELDS:
            val = data.get(fld) if isinstance(data, dict) else None
            # try lowercase key fallback
            if (not val) and isinstance(data, dict):
                val = data.get(fld.lower())
            if val is None or (isinstance(val, str) and not val.strip()):
                missing.append(fld)

        if missing:
            doc_id = row["doc_id"]
            parsed_json = data or {}
            _mark_missing_and_fail(conn, doc_id, parsed_json, missing, target_col=target_col)
            return False, f"Missing required fields: {missing}"

        branch = (data.get("Branch") or data.get("branch") or "").strip()
        if not branch:
            # Redundant safety: previously handled by missing list, but keep for safety
            doc_id = row["doc_id"]
            parsed_json = data or {}
            _mark_missing_and_fail(conn, doc_id, parsed_json, ["Branch"], target_col=target_col)
            return False, "Missing Branch"

        # ---------- Normal driver flow ----------
        # Use attempt_select_branch_with_fallback instead of direct select_branch
        # branch_ok, branch_error = attempt_select_branch_with_fallback(driver, branch)
        # if not branch_ok:
        #     # If branch selection failed even after fallback, mark validation fail and return
        #     doc_id = row["doc_id"]
        #     parsed_json = data or {}
        #     # Use the specific error reason from branch selection
        #     error_reason = branch_error or f"Branch not found (attempted: {branch})"
        #     try:
        #         failed_fields = [{"Field": "Branch", "Reason": error_reason}]
        #         validation_status_obj = {
        #             "FailedFields": failed_fields,
        #             "SubmitResult": {"Submitted": False, "ErrorText": error_reason}
        #         }
        #         parsed_json["ValidationStatus"] = validation_status_obj
        #         update_json_column(conn, doc_id, parsed_json)
        #     except Exception as je:
        #         print(f"⚠️ Failed to update JSON column after branch select failure for doc_id={doc_id}: {je}")

        #     try:
        #         set_erp_status(conn, doc_id, "Failed", note=f"Branch selection failed: {error_reason}")
        #     except Exception as e:
        #         print(f"⚠️ Failed to set ERP status after branch select failure for doc_id={doc_id}: {e}")
        #     try:
        #         update_overall_status(conn, doc_id, status_value="Failed")
        #     except Exception:
        #         pass
        #     return False, "Branch selection failed"

        # TEST MODE: Stop here
        # print("🛑 TEST MODE: Branch selected. Stopping processing for this row.")
        # return True, "Branch test done"

        # continue with rest of workflow
        # open_operations(driver)
        # open_consignment_page(driver)

        fname = row.get('doc_file_name') or f"doc_{row.get('doc_id')}"
        prefix = os.path.splitext(os.path.basename(fname))[0]
        doc_id = row.get("doc_id")

        # Resolve PDF Path for attachment upload
        pdf_path = None
        saved_path = row.get('saved_path')
        if saved_path:
            filename = os.path.basename(saved_path)
            # 1. Production Path
            prod_path = f"/root/boostentry_pdf/{filename}"
            # 2. Local Path (sibling directory)
            local_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "boostentry_pdf", filename))
            # 3. Direct DB path
            
            if os.path.exists(prod_path):
                pdf_path = prod_path
                print(f"📄 Found PDF at Production path: {pdf_path}")
            elif os.path.exists(local_path):
                pdf_path = local_path
                print(f"📄 Found PDF at Local path: {pdf_path}")
            elif os.path.exists(saved_path):
                pdf_path = saved_path
                print(f"📄 Found PDF at DB path: {pdf_path}")
            else:
                print(f"⚠️ PDF file not found for attachment: {filename} (checked /root/boostentry_pdf and local)")

        result = fill_consignment_form(driver, data=data, prefix=prefix, pdf_path=pdf_path)

        # ----- Consignee Created: Reset and retry -----
        if result.get("consignee_created"):
            print(f"✅ Consignee created automatically for doc_id={doc_id}. Marking as 'Not Started' for immediate retry.")
            try:
                set_erp_status(conn, doc_id, "Not Started", 
                              note="Consignee was missing and has been created automatically. Retrying entry.")
                print(f"✅ doc_id={doc_id} reset to 'Not Started'.")
            except Exception as e:
                print(f"⚠️ Failed to reset status for doc_id={doc_id}: {e}")
            return True, "Consignee Created"

        if result.get("consignee_created") is False:
            print(f"❌ Consignee creation failed for doc_id={doc_id}. Marking as Failed.")
            # User request: simplified error for UI
            err_msg = "Consignee master error"
            try:
                # Update JSON so the error shows in UI
                new_json = dict(data)
                validation_status_obj = {
                    "FailedFields": [{"Field": "Consignee", "Reason": err_msg}],
                    "SubmitResult": {"Submitted": False, "ErrorText": err_msg}
                }
                new_json["ValidationStatus"] = validation_status_obj
                update_json_column(conn, doc_id, new_json, column_name=target_col)
                
                set_erp_status(conn, doc_id, "Failed", 
                              note=f"Consignee creation failed: {err_msg}")
                update_overall_status(conn, doc_id, status_value="Failed")
                print(f"✅ doc_id={doc_id} marked as 'Failed' with ValidationStatus update.")
            except Exception as e:
                print(f"⚠️ Failed to update status/JSON for doc_id={doc_id}: {e}")
            return False, "Consignee creation failed"

        # ----- Swal Popup Discarded: mark as Failed for human review -----
        # Popup means data issue (e.g. EWaybill date wrong) - needs human to fix & set 'Fixed' status
        if result.get("popup_discarded"):
            print(f"⚠️ Swal popup triggered for doc_id={doc_id}. Marking as 'Failed' for human review.")
            try:
                set_erp_status(conn, doc_id, "Failed",
                               note="Swal popup triggered during submit (EWaybill/date error). Please correct the date in corrected_json and set status to 'Fixed' to retry.")
                print(f"✅ doc_id={doc_id} marked as 'Failed' - awaiting human review.")
            except Exception as e:
                print(f"⚠️ Failed to set Failed status for doc_id={doc_id}: {e}")
            try:
                update_overall_status(conn, doc_id, status_value="Failed")
            except Exception:
                pass
            return True, "Popup discarded - marked Failed for human review"

        # ----- Duplicate: short-circuit -----
        if result.get("duplicate"):
            duplicate_info = result.get("duplicate_info") or {}
            
            # --- Advanced Duplicate Handling ---
            # Extract UI info captured during duplicate detection
            ui_vehicle = (duplicate_info.get("ui_vehicle") or "").strip().upper()
            ui_invoice_found = bool(duplicate_info.get("ui_invoice_found"))
            
            # Extract DB info
            db_vehicle = (data.get("Vehicle") or "").strip().upper()
            # Invoice matching was done in consignment_form via page text search, output is ui_invoice_found boolean
            
            print(f"🔎 ADVANCED DUPLICATE CHECK:")
            print(f"   UI Vehicle: '{ui_vehicle}' | DB Vehicle: '{db_vehicle}'")
            print(f"   UI Invoice Found: {ui_invoice_found}")

            # Logic: Match = True Duplicate; Mismatch = Collision (Retry with Suffix)
            # Match condition: Vehicle matches AND Invoice matches (or invoice found)
            # Relaxed match: If Vehicle matches, it's very likely the same shipment. 
            # If Vehicle differs, definitely different shipment.
            # User requirement: "if not any one values different means it will add the alphabet"
            # So: If (Vehicle DIFFERENT) OR (Invoice NOT FOUND) -> COLLISION -> Suffix & Retry.
            # Else (Vehicle SAME and Invoice FOUND) -> TRUE DUPLICATE -> Stop.
            
            is_match = (ui_vehicle == db_vehicle) and ui_invoice_found
            
            if not is_match:
                # COLLISION -> Suffix & Retry
                print("⚠️ Duplicate detected but MISMATCH in Vehicle/Invoice -> ID Collision.")
                print("🔄 Action: Appending random suffix to Consignment No and resetting to 'Not Started'.")
                
                try:
                    old_cons_no = (data.get("ConsignmentNo") or "").strip()
                    suffix = random.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
                    # User change: Don't append suffix to No, store it separately.
                    # new_cons_no = f"{old_cons_no}{suffix}" 
                    
                    # Clone data to update
                    new_json = dict(data)
                    new_json["ConsignmentSuffix"] = suffix
                    # new_json["ConsignmentNo"] = new_cons_no # Keep original

                    # Update ValidationStatus to explain action
                    validation_status_obj = {
                        "FailedFields": [],
                        "SubmitResult": {"Submitted": False, "ErrorText": "Collision Retry"},
                        "Duplicate": {"Detected": True, "Action": "Suffix Retry", "OldNo": old_cons_no, "Suffix": suffix}
                    }
                    new_json["ValidationStatus"] = validation_status_obj
                    
                    update_json_column(conn, doc_id, new_json, column_name=target_col)
                    print(f"🗃️ Updated JSON with ConsignmentSuffix: {suffix}")
                    
                    # User request: "before entry it need to press this... then enter the char"
                    # This implies the click happens IN THE FORM FILLER (next run), not here.
                    # Removed 'Create' click from here.

                    # Reset status to Not Started
                    set_erp_status(conn, doc_id, "Not Started", 
                                  note=f"Collision detected ({old_cons_no}). Retry with suffix '{suffix}'.")
                    print(f"✅ doc_id {doc_id} reset to 'Not Started' for retry.")
                    
                    return True, "Collision Not Started"
                    
                except Exception as suffix_err:
                    print(f"❌ Failed to handle collision retry: {suffix_err}")
                    # Fallthrough to standard duplicate marking if handling fails
            
            else:
                print("✅ Duplicate detected and MATCH confirmed (Same Vehicle & Invoice).")
                print("🛑 Marking as TRUE DUPLICATE.")

            # --- Standard Duplicate Marking (True Duplicate) ---
            validation_status_obj = {
                "FailedFields": [],
                "SubmitResult": {"Submitted": False, "ErrorText": "Duplicate detected"},
                "Duplicate": {"Detected": True, **duplicate_info}
            }
            try:
                parsed_json = parse_final_data(json_source)
                if not isinstance(parsed_json, dict):
                    parsed_json = {}
                parsed_json["ValidationStatus"] = validation_status_obj
                update_json_column(conn, doc_id, parsed_json, column_name=target_col)
                print(f"🗃️ Duplicate ValidationStatus saved for doc_id={doc_id}")
            except Exception as je:
                print(f"⚠️ Failed to update JSON for duplicate doc_id={doc_id}: {je}")

            # set erp_entry_status = Duplicate
            try:
                set_erp_status(conn, doc_id, "Duplicate",
                               note=f"Duplicate detected after Consignment No: {duplicate_info}")
                print(f"🟠 doc_id {doc_id} marked as Duplicate.")
            except Exception as e:
                print(f"⚠️ Failed to set ERP status 'Duplicate' for doc_id={doc_id}: {e}")

            # Set overall_status = Duplicate (As requested by User)
            try:
                update_overall_status(conn, doc_id, status_value="Duplicate")
            except Exception as e:
                print(f"⚠️ Failed to set overall_status='Duplicate' for doc_id={doc_id}: {e}")

            return True, "Duplicate"

        # ----- Rate not available: short-circuit (for BILAKALAGUDUR/POTTANERI branches) -----
        if result.get("rate_not_available"):
            fetched_rate = result.get("fetched_rate")
            failed_fields = result.get("failed_fields") or []
            validation_status_obj = {
                "FailedFields": failed_fields,
                "SubmitResult": {"Submitted": False, "ErrorText": "Rate not available in ERP (0 or empty)"}
            }
            try:
                parsed_json = parse_final_data(json_source)
                if not isinstance(parsed_json, dict):
                    parsed_json = {}
                parsed_json["ValidationStatus"] = validation_status_obj
                if fetched_rate:
                    parsed_json["FetchedRate"] = fetched_rate
                update_json_column(conn, doc_id, parsed_json, column_name=target_col)
                print(f"🗃️ Rate not available - ValidationStatus saved for doc_id={doc_id}")
            except Exception as je:
                print(f"⚠️ Failed to update JSON for rate_not_available doc_id={doc_id}: {je}")

            # Set erp_entry_status = Failed
            try:
                set_erp_status(conn, doc_id, "Failed",
                               note="Rate not available in ERP (0 or empty)")
                print(f"❌ doc_id {doc_id} marked Failed due to rate not available.")
            except Exception as e:
                print(f"⚠️ Failed to set ERP status Failed for doc_id={doc_id}: {e}")

            # Set overall_status = Failed
            try:
                update_overall_status(conn, doc_id, status_value="Failed")
            except Exception as e:
                print(f"⚠️ Failed to set overall_status='Failed' for doc_id={doc_id}: {e}")

            return True, "Rate not available -> Failed"

        # ----- Normal path -----
        all_ok = bool(result.get("all_ok"))
        submit = result.get("submit") or {}
        submitted = bool(submit.get("submitted"))
        submit_err = submit.get("error")
        failed_fields = result.get("failed_fields") or []

        # Include fetched_rate in JSON if available
        fetched_rate = result.get("fetched_rate")

        validation_status_obj = {
            "FailedFields": failed_fields,
            "SubmitResult": {
                "Submitted": submitted,
                "ErrorText": submit_err or None
            }
        }

        try:
            parsed_json = parse_final_data(json_source)
            if not isinstance(parsed_json, dict):
                parsed_json = {}
            parsed_json["ValidationStatus"] = validation_status_obj
            if fetched_rate:
                parsed_json["FetchedRate"] = fetched_rate
                parsed_json["Get Rate"] = fetched_rate
                parsed_json["Rate"] = fetched_rate
            update_json_column(conn, doc_id, parsed_json, column_name=target_col)
            print(f"🗃️ ValidationStatus saved into {JSON_COLUMN} for doc_id={doc_id}")
        except Exception as je:
            print(f"⚠️ Failed to update JSON column for doc_id={doc_id}: {je}")

        if failed_fields:
            try:
                set_erp_status(conn, doc_id, "Failed",
                               note=f"{len(failed_fields)} field(s) failed validation")
                print(f"❌ doc_id {doc_id} marked Failed due to validation errors.")
            except Exception as e:
                print(f"⚠️ Failed to set ERP status Failed for doc_id={doc_id}: {e}")
            # Also set overall_status = Failed
            try:
                update_overall_status(conn, doc_id, status_value="Failed")
            except Exception as e:
                print(f"⚠️ Failed to set overall_status='Failed' for doc_id={doc_id}: {e}")
            return True, "Validation failed -> Failed status"

        if all_ok and submitted:
            status_to_set = "Completed AHR" if used_corrected else "Completed"
            try:
                set_erp_status(conn, doc_id, status_to_set,
                               note="ERP entry submitted successfully")
                print(f"✅ doc_id {doc_id} processed & submitted successfully. Status = {status_to_set}")
            except Exception as e:
                print(f"⚠️ Failed to set ERP status {status_to_set} for doc_id={doc_id}: {e}")
            try:
                update_overall_status(conn, doc_id, status_value="Completed")
            except Exception as e:
                print(f"⚠️ update_overall_status error for doc_id={doc_id}: {e}")
            return True, status_to_set

        try:
            set_erp_status(conn, doc_id, "In Progress",
                           note=f"Submit failed: {submit_err or 'Unknown error'}")
            print(f"ℹ️ doc_id {doc_id} left as In Progress (submit failed).")
        except Exception as e:
            print(f"⚠️ Failed to set ERP status In Progress for doc_id={doc_id}: {e}")
        return True, "Submit failed"

    except Exception as e:
        tb = traceback.format_exc()
        print(f"❌ process_row_with_driver exception: {e}\n{tb}")
        return False, str(e)

def main_db_process(max_iterations=0):
    print("🚀 Starting DB driven processing loop...")
    conn = None
    driver = None
    try:
        # 1. Open Browser & Login FIRST (with retry)
        while True:
            try:
                print("🌐 Initializing browser and navigating to entry page...")
                if driver:
                    try: driver.quit()
                    except: pass
                driver = build_driver()
                login(driver)
                
                # HARDCODED: Select HEAD OFFICE and go to Consignment Page immediately
                print("🔒 Hardcoding Branch: HEAD OFFICE")
                select_branch(driver, "HEAD OFFICE")
                open_operations(driver)
                open_consignment_page(driver)
                
                print("✅ Browser ready and waiting for data (on Consignment Page).")
                break
            except Exception as e:
                print(f"❌ Initialization failed: {e}")
                print("🔄 Retrying initialization in 5 seconds...")
                sleep(5)


        conn = get_conn()
        iterations = 0
        while True:
            if max_iterations and iterations >= max_iterations:
                break

            try:
                row = claim_one_row(conn)
            except psycopg2.OperationalError as db_err:
                print(f"⚠️ DB Connection lost: {db_err}")
                print("🔄 Attempting to reconnect to Database...")
                try:
                    # 1. Close bad connection if possible
                    try:
                        if conn:
                            conn.close()
                    except: pass
                    
                    # 2. Re-initialize the pool (global)
                    global connection_pool
                    try:
                        if connection_pool:
                            connection_pool.closeall()
                    except: pass
                    
                    # 3. Create new pool
                    connection_pool = psycopg2.pool.SimpleConnectionPool(1, 10, **DB_CONFIG)
                    conn = get_conn()
                    print("✅ Reconnected to Database successfully.")
                    continue  # Retry loop
                except Exception as recon_err:
                    print(f"❌ Reconnection failed: {recon_err}")
                    print("💤 Waiting 10s before next retry...")
                    sleep(10)
                    # Try to get a fresh connection next loop if possible, or fail eventually
                    # We'll just continue to outer loop. If conn is bad, it will fail again.
                    try:
                        conn = get_conn()
                    except: 
                        conn = None
                    continue

            if not row:
                # No data? Rollback to refresh snapshot and wait.
                print("💤 No pending rows found. Waiting 5s...", end='\r')
                
                # DEBUG: Check if rows exist but are locked or just missing
                try:
                    if conn:
                        with conn.cursor() as cur:
                            cur.execute(f"SELECT count(*) FROM {TABLE_NAME} WHERE UPPER(data_extraction_status) = 'COMPLETED' AND UPPER(erp_entry_status) IN ('NOT STARTED','IN PROGRESS','FIXED')")
                            cnt = cur.fetchone()[0]
                            if cnt > 0:
                                print(f"\n⚠️ DEBUG: Found {cnt} matching rows, but claim_one_row returned None. Possible LOCK issue.")
                except Exception as e:
                     # If check fails (e.g. lost connection during idle), we might need to reconnect here too
                    print(f"\n⚠️ DEBUG Check failed: {e}")
                    # Force None to trigger reconnection logic next time if needed, or just warn
                    pass

                if conn:
                    try:
                        conn.rollback()
                    except psycopg2.OperationalError:
                        print("\n⚠️ Connection lost during rollback. Will reconnect next cycle.")
                        # Next cycle 'claim_one_row' will trigger the main try/except handler above
                sleep(5)
                continue

            doc_id = row['doc_id']
            file_name = row.get('doc_file_name') or f"doc_{doc_id}"
            print(f"\n▶️ Claimed doc_id={doc_id}, file={file_name}")

            try:
                # Pass the EXISTING driver
                success, msg = process_row_with_driver(driver, row, conn)
                
                # --- Post-Processing Cleanup ---
                try:
                    # 0. Popup Discarded: no extra cleanup
                    if "Popup discarded" in msg:
                        print("ℹ️ Popup was discarded inside form handler - no extra cleanup needed.")

                    # 1. Consignee Master FAILURE: FULL NAVIGATION RESET (Step Back)
                    elif "Consignee creation failed" in msg:
                        print("⚠️ Consignee Master Problem - Returning to Home for safety (Step Back)...")
                        driver.switch_to.default_content()
                        driver.get(f"{config.BASE_URL}Settings/LoadModule")
                        open_operations(driver)
                        open_consignment_page(driver)
                        print("✅ Returned to Consignment Page.")

                    # 2. Consignee Master SUCCESS: Direct navigation back
                    elif "Consignee Created" in msg:
                        print("✅ Consignee created - Returning to entry form...")
                        driver.switch_to.default_content()
                        open_consignment_page(driver) # Sidebar menu click is enough
                        print("✅ Ready for retry.")

                    # 3. Duplicate or Completed or Collision: JS Clear Button
                    elif success and ("Duplicate" in msg or "Completed" in msg or "Collision" in msg):
                        print("🧹 Status is Duplicate/Completed - Clicking Clear button via JS...")
                        js_clear_selector = "body > div.wrapper > div.content-wrapper > section.content-header > div > div.col-12.col-sm-12.col-md-4.col-lg-4.col-xl-4.col4 > div > div:nth-child(2) > div:nth-child(1) > a"
                        driver.execute_script(f'document.querySelector("{js_clear_selector}").click()')
                        sleep(2)

                    # 3. Failed: JS Discard Button
                    elif not success or ("failed" in msg.lower()):
                        print("🗑️ Status is Failed - Clicking Discard button via JS...")
                        js_failed_btn = "#frmMain > section.content-header > div.row.customRow.custR > div.col-12.col-sm-12.col-md-4.col-lg-4.col-xl-4.col4 > div > div:nth-child(2) > div > a"
                        try:
                            driver.execute_script(f'document.querySelector("{js_failed_btn}").click()')
                            sleep(2)
                        except:
                            # Fallback if specific discard fails
                            js_clear_fallback = "body > div.wrapper > div.content-wrapper > section.content-header > div > div.col-12.col-sm-12.col-md-4.col-lg-4.col-xl-4.col4 > div > div:nth-child(2) > div:nth-child(1) > a"
                            driver.execute_script(f'document.querySelector("{js_clear_fallback}").click()')
                            sleep(2)
                except Exception as cleanup_ex:
                    print(f"⚠️ Cleanup failed: {cleanup_ex}")
                    try: 
                        driver.switch_to.default_content()
                        driver.get(f"{config.BASE_URL}Settings/LoadModule")
                        open_operations(driver)
                        open_consignment_page(driver)
                    except: pass

                except Exception as cleanup_ex:
                    print(f"⚠️ Cleanup failed: {cleanup_ex}")
                    try: 
                        driver.refresh()
                        open_consignment_page(driver)
                    except: pass
                # -------------------------------

                if not success:
                    known_failures = ["Branch selection failed", "Missing", "Rate not available", "Popup discarded", "Consignee creation failed"]
                    is_known_failure = any(kf in msg for kf in known_failures)
                    if is_known_failure:
                        print(f"❌ doc_id {doc_id} failed: {msg} (status already set to Failed)")
                    else:
                        raise Exception(msg)

            except Exception as e:
                tb = traceback.format_exc()
                print(f"❌ doc_id {doc_id} failed during processing: {e}\n{tb}")
                
                 # --- RE-LOGIN LOGIC ON ERROR ---
                # "If that has been closed means it need to open and re enter from login to entry page"
                print("⚠️ Critical error during processing - restarting browser session...")
                try: 
                    driver.quit()
                    driver = None # Force null to trigger re-init loop
                except: pass
                
                # Re-initialize browser loop will happen naturally because 'driver' is inside the loop?
                # No, 'driver' is defined outside. We need to reset it.
                # The main loop checks `if driver:`? No, the login loop is outside the while(rows).
                # We need to loop back to login. 
                # Actually, the logic structure is:
                #   while True (Login Loop) -> break -> while True (Row Loop)
                # To re-login, we need to break the Row Loop and let the outer Login Loop (if it existed) handle it.
                # But currently Login Loop breaks.
                
                # We can implement re-login right here or restructure. 
                # Easiest: Close driver and allow a check at top of Row Loop? 
                # The Row Loop doesn't check driver. 
                # Let's simple break the inner loop (max_iterations check or similar) to restart? 
                # Or calling a "re-login" sequence here.
                
                try:
                    set_erp_status(conn, doc_id, "Failed", note=f"Processing error: {e}")
                except Exception as se:
                    print(f"⚠️ Failed to set erp status after error for doc_id={doc_id}: {se}")
                
                # Force restart of script loop by breaking inner loop if we want to re-login?
                # But the outer loop is just 'main_db_process'.
                # Let's adjust structure to support recovery.
                # For now quick fix: Just re-run the login sequence manually here.
                try:
                     print("🔄 Re-initializing browser session...")
                     if driver: 
                         try: driver.quit()
                         except: pass
                     driver = build_driver()
                     login(driver)
                     print("🔒 Hardcoding Branch: HEAD OFFICE")
                     select_branch(driver, "HEAD OFFICE")
                     open_operations(driver)
                     open_consignment_page(driver)
                     print("✅ Browser re-initialized.")
                except Exception as recovery_ex:
                    print(f"❌ Recovery failed: {recovery_ex}")


            
            # After processing, ensure we are back at the form state if needed?
            # Actually, the form submission usually reloads or clears. 
            # If submission succeeded, we are likely on a fresh form or can just continue.
            # If we navigated away, we might need to reset. 
            # For now, assuming the flow stays on Consignment page or returns to it.
            # To be safe, we can re-ensure we are on the consignment page if needed, 
            # but let's assume standard flow for now.
            
            iterations += 1

    except KeyboardInterrupt:
        print("\n🛑 Stopped by user.")
    except Exception as ex:
        print("DB loop error:", ex)
        traceback.print_exc()
    finally:
        if conn:
            try: release_conn(conn)
            except Exception: pass
        print("ℹ️ Browser window will remain open (auto-close disabled).")
        # if driver: driver.quit()  <-- Disabled as requested

if __name__ == "__main__":
    main_db_process(max_iterations=0)
