"""
Helper function to upload PDF attachment after successful form submission.
"""
import os
import time
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from driver_utils import ss

def upload_pdf_attachment(driver, pdf_path, prefix=None):
    """
    Upload PDF as attachment after successful form submission.
    
    Args:
        driver: Selenium WebDriver instance
        pdf_path: Full path to the PDF file to upload
        prefix: Optional prefix for screenshots
        
    Returns:
        tuple: (success: bool, error_message: str or None)
    """
    try:
        # Check if PDF file exists
        if not os.path.exists(pdf_path):
            print(f"⚠️ PDF file not found: {pdf_path}")
            return False, f"PDF file not found: {pdf_path}"
        
        print(f"📎 Starting PDF upload: {os.path.basename(pdf_path)}")
        
        # Step 1: Click "More" button
        more_btn_selector = "body > div.wrapper > div.content-wrapper > section.content-header > div > div.col-12.col-sm-12.col-md-4.col-lg-4.col-xl-4.col4 > div > div:nth-child(2) > div:nth-child(2) > div > div.btn-group > div > button"
        try:
            more_btn = WebDriverWait(driver, 10).until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, more_btn_selector))
            )
            more_btn.click()
            print("✅ Clicked 'More' button")
            time.sleep(0.5)
            ss(driver, "pdf_01_more_clicked.png", prefix=prefix)
        except Exception as e:
            print(f"❌ Failed to click 'More' button: {e}")
            return False, f"Failed to click 'More' button: {e}"
        
        # Step 2: Click "Attachment" option
        attachment_selector = "body > div.wrapper > div.content-wrapper > section.content-header > div > div.col-12.col-sm-12.col-md-4.col-lg-4.col-xl-4.col4 > div > div:nth-child(2) > div:nth-child(2) > div > div.btn-group > div > ul > li:nth-child(5) > a"
        try:
            attachment_link = WebDriverWait(driver, 5).until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, attachment_selector))
            )
            attachment_link.click()
            print("✅ Clicked 'Attachment' option")
            time.sleep(1)
            ss(driver, "pdf_02_attachment_clicked.png", prefix=prefix)
        except Exception as e:
            print(f"❌ Failed to click 'Attachment': {e}")
            return False, f"Failed to click 'Attachment': {e}"
        
        # Step 3: Wait for attachment popup and upload file
        # Check if file already exists in table (by name)
        current_files = []
        try:
            rows = driver.find_elements(By.CSS_SELECTOR, "#tblAttachment tbody tr td:nth-child(2)") # Assuming Name is 2nd col
            current_files = [r.text.strip() for r in rows]
            print(f"DEBUG: Current files in table: {current_files}")
        except:
            pass

        target_filename = os.path.basename(pdf_path)
        
        # If already present, skip everything
        if any(target_filename in f for f in current_files):
             print(f"⚠️ File '{target_filename}' already uploaded. Skipping.")
             return True, None

        try:
            file_input = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "#FileUpload"))
            )
            
            file_input.send_keys(pdf_path)
            print(f"✅ Selected file: {target_filename}")
            time.sleep(2.0) # Wait for auto-upload
            ss(driver, "pdf_03_file_selected.png", prefix=prefix)
            
            # Check if appeared automatically
            new_rows = driver.find_elements(By.CSS_SELECTOR, "#tblAttachment tbody tr td:nth-child(2)")
            new_files = [r.text.strip() for r in new_rows]
            
            if any(target_filename in f for f in new_files):
                 print("ℹ️ File appeared in table automatically - Skipping 'Add' button click.")
            else:
                # Step 4: Click "Add" button ONLY if not found
                add_btn = WebDriverWait(driver, 5).until(
                    EC.element_to_be_clickable((By.CSS_SELECTOR, "#btnSaveFile"))
                )
                add_btn.click()
                print("✅ Clicked 'Add' button")
                time.sleep(1)
                ss(driver, "pdf_04_add_clicked.png", prefix=prefix)

        except Exception as e:
            print(f"❌ Failed to select file or click add: {e}")
            return False, f"Failed to select/add file: {e}"
        
        # Step 5: Close the attachment popup
        try:
            close_btn = WebDriverWait(driver, 5).until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, "#attachmentPopUp > div > div > div > button"))
            )
            close_btn.click()
            print("✅ Closed attachment popup")
            time.sleep(0.5)
            ss(driver, "pdf_05_popup_closed.png", prefix=prefix)
        except Exception as e:
            print(f"⚠️ Failed to close popup (might have auto-closed): {e}")
            # Not critical, continue
        
        print(f"🎉 PDF uploaded successfully: {os.path.basename(pdf_path)}")
        return True, None
        
    except Exception as e:
        print(f"❌ Error during PDF upload: {e}")
        try:
            ss(driver, "pdf_upload_error.png", prefix=prefix)
        except:
            pass
        return False, str(e)
