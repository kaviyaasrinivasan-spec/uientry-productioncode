import os
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
# from webdriver_manager.chrome import ChromeDriverManager  <-- Removed to avoid hangs
from config import HEADLESS, WINDOW_SIZE, SCREENSHOT_DIR
import time

SCREENSHOT_DIR = os.path.join(os.path.dirname(__file__), "screenshots")
os.makedirs(SCREENSHOT_DIR, exist_ok=True)

def build_driver():
    print("DEBUG: build_driver() called (using Selenium Manager)")
    opts = Options()
    if HEADLESS:
        opts.add_argument("--headless=new")
    opts.add_argument(f"--window-size={WINDOW_SIZE}")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage") # Critical for Linux servers
    opts.add_argument("--remote-debugging-port=9222") # Often helps debug/stability
    opts.add_argument("--disable-extensions")
    opts.add_argument("--disable-blink-features=AutomationControlled") 
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    opts.add_experimental_option("detach", True)  # Keep browser open after script exits
    opts.set_capability("pageLoadStrategy", "eager")
    
    # print("DEBUG: Installing ChromeDriverManager...") 
    # service = Service(ChromeDriverManager().install())
    
    print("DEBUG: Initializing webdriver.Chrome (Selenium Manager)...")
    # Selenium 4.6+ handles driver automatically if service is not provided or simple
    driver = webdriver.Chrome(options=opts)
    
    print("DEBUG: build_driver() finished")
    return driver

def ss(driver, name, prefix=None):
    """Save screenshot with optional file prefix."""
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    if prefix:
        fname = f"{prefix}_{name}"
    else:
        fname = name
    path = os.path.join(SCREENSHOT_DIR, fname)
    driver.save_screenshot(path)
    print(f"📸 {path}")
    return path

def click_js(driver, el):
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
    driver.execute_script("arguments[0].click();", el)
