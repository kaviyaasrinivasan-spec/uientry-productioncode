from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from time import sleep
from config import BASE_URL, USERNAME, PASSWORD
from driver_utils import ss, click_js

def handle_password_change(driver):
    """
    Handles the mandatory monthly 'Change Password' screen if it appears.
    Uses 'Booster@2026' for all fields as requested.
    """
    try:
        # Check if the 'Change Password' fields are present
        if not driver.find_elements(By.ID, "USR_OLDPWD"):
            return False
            
        print("??? 'Change Password' screen detected. Handling bypass...")
        pwd_val = "Booster@2026"  # Neenga sonna password
        
        driver.find_element(By.ID, "USR_OLDPWD").clear()
        driver.find_element(By.ID, "USR_OLDPWD").send_keys(pwd_val)
        
        driver.find_element(By.ID, "USR_PWD").clear()
        driver.find_element(By.ID, "USR_PWD").send_keys(pwd_val)
        
        driver.find_element(By.ID, "USR_CPWD").clear()
        driver.find_element(By.ID, "USR_CPWD").send_keys(pwd_val)
        
        submit_btn = driver.find_element(By.ID, "btnSubmit")
        click_js(driver, submit_btn)
        
        print("? Password change bypass submitted.")
        sleep(2)
        return True
    except Exception as e:
        print(f"?? Error during password change bypass: {e}")
        return False

def maybe_handle_already_logged_in_popup(driver):
    try:
        WebDriverWait(driver, 4).until(
            EC.any_of(
                EC.element_to_be_clickable((By.XPATH, "//button[normalize-space()='OK']")),
                EC.element_to_be_clickable((By.CSS_SELECTOR, ".swal2-confirm"))
            )
        )
        try:
            driver.find_element(By.XPATH, "//button[normalize-space()='OK']").click()
        except:
            driver.find_element(By.CSS_SELECTOR, ".swal2-confirm").click()
        print("?? Dismissed 'User Already Login' popup.")
        sleep(0.7)
        return True
    except:
        return False

def login(driver):
    wait = WebDriverWait(driver, 20)
    driver.get(BASE_URL)
    ss(driver, "00_login_page.png")

    # Step 1: Initial Login
    wait.until(EC.presence_of_element_located((By.ID, "UserName"))).clear()
    driver.find_element(By.ID, "UserName").send_keys(USERNAME)
    driver.find_element(By.ID, "Password").clear()
    driver.find_element(By.ID, "Password").send_keys(PASSWORD)
    ss(driver, "01_credentials_typed.png")

    click_js(driver, wait.until(EC.element_to_be_clickable((By.ID, "btnSubmit"))))
    print("? Clicked Sign in")

    # Step 2: Wait to see what UI appears (Success, Popup, or Password Change)
    try:
        WebDriverWait(driver, 10).until(
            EC.any_of(
                EC.presence_of_element_located((By.ID, "Branch")), # Success
                EC.element_to_be_clickable((By.XPATH, "//button[normalize-space()='OK']")), # Popup
                EC.presence_of_element_located((By.ID, "USR_OLDPWD")) # Monthly Password Change
            )
        )
    except:
        pass

    # Step 3: Handle Monthly Password Change if detected
    if handle_password_change(driver):
        print("?? Refreshing and re-logging in after password change...")
        driver.get(BASE_URL)
        
        # Re-type login credentials
        wait.until(EC.presence_of_element_located((By.ID, "UserName"))).clear()
        driver.find_element(By.ID, "UserName").send_keys(USERNAME)
        driver.find_element(By.ID, "Password").clear()
        driver.find_element(By.ID, "Password").send_keys(PASSWORD)
        
        click_js(driver, driver.find_element(By.ID, "btnSubmit"))
        print("?? Retried Login after password change bypass.")

    # Step 4: Handle 'Already Logged In' popup
    if maybe_handle_already_logged_in_popup(driver):
        driver.find_element(By.ID, "UserName").clear()
        driver.find_element(By.ID, "UserName").send_keys(USERNAME)
        driver.find_element(By.ID, "Password").clear()
        driver.find_element(By.ID, "Password").send_keys(PASSWORD)
        click_js(driver, wait.until(EC.element_to_be_clickable((By.ID, "btnSubmit"))))
        print("?? Retried Sign in after 'Already Logged In' popup")
