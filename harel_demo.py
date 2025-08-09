import json
import re
import time
from datetime import datetime
from typing import List, Dict, Optional

# --- Selenium imports ---
# Requires: selenium>=4.34.2, webdriver-manager
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# If you prefer Edge/Firefox, you can adapt the driver init block below.
from webdriver_manager.chrome import ChromeDriverManager

# --- Timezone handling ---
try:
    # Python 3.9+: zoneinfo (no external deps)
    from zoneinfo import ZoneInfo  # type: ignore
    _tz_eastern = ZoneInfo("America/New_York")
except Exception:
    _tz_eastern = None  # Fallback to naive timestamps if zoneinfo is unavailable


BASE_URL = "https://recording.seminoleclerk.org/DuProcessWebInquiry"


def _init_driver(headless: bool = True) -> webdriver.Chrome:
    opts = ChromeOptions()
    if headless:
        opts.add_argument("--headless=new")
    # Stability + speed flags
    opts.add_argument("--disable-gpu")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--window-size=1366,900")
    opts.add_argument("--blink-settings=imagesEnabled=false")
    opts.add_argument("--disable-features=TranslateUI")
    opts.add_argument("--disable-extensions")
    opts.add_argument("--disable-popup-blocking")
    opts.add_argument("--hide-scrollbars")
    opts.add_argument(
        "--user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
    )

    # Create service object instead of passing path directly
    service = Service(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=opts)

    driver.set_page_load_timeout(60)
    driver.implicitly_wait(0)
    return driver

def _accept_terms(driver: webdriver.Chrome, wait: WebDriverWait) -> None:
    """
    On first load, DuProcess sites show a 'Disclaimer' and a button like '- Click to accept terms of usage -'.
    This function clicks it if present. We keep it resilient to minor DOM variations across counties.
    """
    try:
        # Try the explicit button text
        btn = wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, "//button[contains(., 'accept terms') or contains(., 'Accept Terms') or contains(., 'accept usage')]")
            )
        )
        btn.click()
        return
    except Exception:
        pass

    # Some skins render it as a plain link or input
    candidates = driver.find_elements(
        By.XPATH,
        "//a[contains(., 'accept terms') or contains(., 'Accept Terms') or contains(., 'accept usage')]"
        " | //input[@type='button' and contains(@value, 'accept')]"
        " | //div[normalize-space(.)='- Click to accept terms of usage -']",
    )
    if candidates:
        try:
            candidates[0].click()
            return
        except Exception:
            pass

    # Some instances require you to scroll the disclaimer panel then the button becomes enabled
    try:
        # Scroll panel if exists
        panel = driver.find_element(By.XPATH, "//*[contains(., 'Disclaimer') and contains(., 'Official Records')]")
        driver.execute_script("arguments[0].scrollTop = arguments[0].scrollHeight;", panel)
        time.sleep(0.5)
        # Try again
        btn = driver.find_element(By.XPATH, "//button[contains(., 'accept') or contains(., 'Accept')]")
        btn.click()
    except Exception:
        # If nothing is found, site may already be accepted or has no gate on this skin. That's fine.
        pass


def _set_input(wait: WebDriverWait, xpath: str, value: str) -> bool:
    try:
        el = wait.until(EC.presence_of_element_located((By.XPATH, xpath)))
        el.clear()
        el.send_keys(value)
        return True
    except Exception:
        return False


def _click(wait: WebDriverWait, xpath: str) -> bool:
    try:
        el = wait.until(EC.element_to_be_clickable((By.XPATH, xpath)))
        el.click()
        return True
    except Exception:
        return False


def _parse_timestamp(date_text: str) -> Optional[int]:
    """
    Convert a 'File Date' like '01/15/2024' to a UNIX ms timestamp.
    We assume America/New_York midnight for determinism (Seminole County, FL).
    """
    date_text = date_text.strip()
    if not date_text:
        return None
    # Normalize possible formats (mm/dd/yyyy or mm/dd/yy)
    # Try multiple formats safely:
    fmts = ["%m/%d/%Y", "%m/%d/%y"]
    for fmt in fmts:
        try:
            dt = datetime.strptime(date_text, fmt)
            if _tz_eastern:
                dt = dt.replace(tzinfo=_tz_eastern, hour=0, minute=0, second=0, microsecond=0)
                return int(dt.timestamp() * 1000)
            else:
                # Naive fallback
                dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
                return int(dt.timestamp() * 1000)
        except Exception:
            continue
    return None


def _collect_detail_from_dom(html: str) -> Dict[str, Optional[object]]:
    """
    Given the current page_source after clicking a row (detail panel visible),
    pull instrument number, file date, doc type, From Parties, To Parties, and image links.
    We rely on regex with nearby labels to keep robustness across skins.
    """
    # Instrument number / doc type / file date
    # Examples in many DuProcess skins:
    # "Instrument #", "Inst. Type", "File Date"
    def _rx(label):
        # non-greedy capture up to line end or tag break
        return re.compile(rf"{label}\s*[:#]?\s*</?\w*[^>]*>\s*([^<\n\r]+)", re.IGNORECASE)

    data: Dict[str, Optional[object]] = {
        "instrument_number": None,
        "from": [],
        "to": [],
        "record_date": None,
        "doc_type": None,
        "image_links": [],
    }

    # instrument number
    m = re.search(r"Instrument\s*#\s*</?\w*[^>]*>\s*([0-9]{7,})", html, re.IGNORECASE)
    if m:
        try:
            data["instrument_number"] = int(m.group(1))
        except Exception:
            data["instrument_number"] = m.group(1).strip()

    # doc type
    m = re.search(r"(Inst\.?\s*Type|Document\s*Type)\s*</?\w*[^>]*>\s*([^<\n\r]+)", html, re.IGNORECASE)
    if m:
        data["doc_type"] = m.group(2).strip()

    # file date
    m = re.search(r"(File\s*Date|Record\s*Date)\s*</?\w*[^>]*>\s*([0-9]{1,2}/[0-9]{1,2}/[0-9]{2,4})", html, re.IGNORECASE)
    if m:
        data["record_date"] = _parse_timestamp(m.group(2).strip())

    # From Parties
    from_block = re.search(r"From\s*Parties\s*:\s*(.*?)\* \* \*", html, re.IGNORECASE | re.DOTALL)
    if not from_block:
        from_block = re.search(r"From\s*Parties\s*:\s*(.*?)To\s*Parties", html, re.IGNORECASE | re.DOTALL)
    if from_block:
        names = re.findall(r">\s*([A-Z0-9\-,.&' ]{2,})\s*<", from_block.group(1))
        # Normalize names: uppercase, strip, deduplicate preserving order
        seen = set()
        clean = []
        for n in [x.strip().upper() for x in names if x.strip()]:
            if n not in seen:
                seen.add(n)
                clean.append(n)
        data["from"] = clean

    # To Parties
    to_block = re.search(r"To\s*Parties\s*:\s*(.*?)\* \* \*", html, re.IGNORECASE | re.DOTALL)
    if to_block:
        names = re.findall(r">\s*([A-Z0-9\-,.&' ]{2,})\s*<", to_block.group(1))
        seen = set()
        clean = []
        for n in [x.strip().upper() for x in names if x.strip()]:
            if n not in seen:
                seen.add(n)
                clean.append(n)
        data["to"] = clean

    # image links (expire; we just capture whatever is present)
    img_links = re.findall(r'href="([^"]+GetDocumentPage[^"]+)"', html, re.IGNORECASE)
    if not img_links:
        # Some skins put it in an <img src="...GetDocumentPage...">
        img_links = re.findall(r'src="([^"]+GetDocumentPage[^"]+)"', html, re.IGNORECASE)
    # Deduplicate, keep absolute
    unique = []
    for href in img_links:
        # Make absolute if needed
        if href.startswith("/"):
            href = f"{BASE_URL}{href}"
        elif href.startswith("Home/"):
            href = f"{BASE_URL}/{href}"
        if href not in unique:
            unique.append(href)
    data["image_links"] = unique

    return data


def get_records(first_name: str, last_name: str, from_date: str, thru_date: str) -> List[Dict[str, object]]:
    """
    Scrape Seminole County Official Records (DuProcess) by name + date range, and return records in JSON-like dicts.

    Args:
        first_name: first name (e.g., 'ben')
        last_name: last name (e.g., 'smith')
        from_date: 'mm/dd/yyyy' or 'mm/dd/yy'
        thru_date: 'mm/dd/yyyy' or 'mm/dd/yy'

    Returns:
        List of dicts with keys:
            instrument_number (int or str)
            from (List[str])
            to (List[str])
            record_date (int, timestamp in ms)
            doc_type (str)
            image_links (List[str])
    """
    # Basic validation
    if not (last_name or first_name):
        raise ValueError("At least one of first_name or last_name must be provided.")
    if not from_date or not thru_date:
        raise ValueError("Both from_date and thru_date are required in 'mm/dd/yyyy' format.")

    full_name_variants = []
    if first_name and last_name:
        full_name_variants = [f"{first_name} {last_name}".strip(), f"{last_name} {first_name}".strip()]
    else:
        full_name_variants = [f"{first_name}{last_name}".strip()]

    driver = _init_driver(headless=True)
    wait = WebDriverWait(driver, 40)

    results: List[Dict[str, object]] = []

    try:
        driver.get(BASE_URL)
        _accept_terms(driver, wait)

        # Fill criteria: find the "Full Name" input (or the 'Matched Name')
        # We try a couple of label-based XPaths for resilience across skins.
        name_input_xpaths = [
            # Full Name field under "Primary Criteria"
            "//label[contains(normalize-space(.), 'Full Name')]/following::input[1]",
            # Matched Name
            "//label[contains(., 'Matched Name')]/following::input[1]",
            # Single search box "Search All"
            "//label[contains(., 'Search All')]/following::input[1]",
            # Fallback: any text input in Primary Criteria panel
            "//input[@type='text' and (contains(@placeholder, 'Full Name') or contains(@placeholder, 'Name'))]",
        ]

        begin_date_xpaths = [
            "//label[contains(., 'Begin Date')]/following::input[1]",
            "//input[contains(@placeholder, 'Begin Date') or contains(@aria-label, 'Begin Date')]",
        ]
        end_date_xpaths = [
            "//label[contains(., 'End Date')]/following::input[1]",
            "//input[contains(@placeholder, 'End Date') or contains(@aria-label, 'End Date')]",
        ]

        search_button_xpaths = [
            "//button[contains(., 'Search')]",
            "//input[@type='button' and contains(@value, 'Search')]",
            "//a[contains(@class, 'btn') and contains(., 'Search')]",
        ]

        # Try both "first last" and "last first" until results appear
        found_any = False
        for name_val in full_name_variants:
            # Set name
            set_ok = False
            for xp in name_input_xpaths:
                if _set_input(wait, xp, name_val):
                    set_ok = True
                    break

            if not set_ok:
                # Some skins have separate "Grantee" / "Grantor" boxes—fall back to a single "Search All" if present.
                _set_input(wait, "//label[contains(., 'Search All')]/following::input[1]", name_val)

            # Set dates
            for xp in begin_date_xpaths:
                if _set_input(wait, xp, from_date):
                    break
            for xp in end_date_xpaths:
                if _set_input(wait, xp, thru_date):
                    break

            # Click "Search"
            clicked = False
            for xp in search_button_xpaths:
                if _click(wait, xp):
                    clicked = True
                    break
            if not clicked:
                # Some skins auto-search on input; give it a moment
                time.sleep(1.0)

            # Wait for the result grid to show rows
            try:
                # A row often looks like a <tr> with clickable cells OR a div row
                wait.until(
                    EC.presence_of_element_located(
                        (
                            By.XPATH,
                            "//*[contains(@class,'ag-center-cols-container') or contains(@class,'ui-jqgrid-btable') or contains(@id,'result') or contains(., 'Resultset')]"
                        )
                    )
                )
                # Give a moment for rows
                time.sleep(1.2)
            except Exception:
                pass

            # Capture page source and check if any "Instrument Details" can load
            html = driver.page_source
            # Heuristic: if no 'Instrument #' string is present, we might not have results; try the other order
            if re.search(r"Instrument\s*#", html, re.IGNORECASE):
                found_any = True
                break
            # Otherwise, clear search for next attempt if needed
            # Try to click "Clear All"
            _click(wait, "//a[contains(., 'Clear All') or contains(., 'Clear Search') or contains(., 'Clear')]")
            time.sleep(0.3)

        if not found_any:
            # It's still possible results exist but need us to click a row to populate the detail panel.
            # We'll proceed to try click rows dynamically.
            pass

        # Strategy to enumerate rows:
        # In most skins, result rows are in a grid; each row click populates a "Detail Panel".
        # We'll attempt to click up to the first 50 rows (or all if fewer).
        # We find clickable rows by role='row' or by typical grid containers.
        row_xpaths = [
            # ag-Grid rows
            "//*[contains(@class,'ag-center-cols-container')]//*[contains(@class,'ag-row') and contains(@class,'ag-row-level-0')]",
            # jqGrid rows
            "//table[contains(@class,'ui-jqgrid-btable')]//tr[contains(@class,'jqgrow')]",
            # Fallback: any rows under a 'Results' table
            "//table//tr[td]",
            # Generic div rows
            "//*[contains(@class,'result')]//*[self::div or self::tr]",
        ]

        rows = []
        for xp in row_xpaths:
            rows = driver.find_elements(By.XPATH, xp)
            if rows:
                break

        # If still nothing, try expanding any "Results" panel
        if not rows:
            _click(wait, "//*[contains(., 'Results') and (self::a or self::button or self::div)]")
            time.sleep(0.3)
            for xp in row_xpaths:
                rows = driver.find_elements(By.XPATH, xp)
                if rows:
                    break

        max_to_collect = 50
        n = min(len(rows), max_to_collect) if rows else 0

        for idx in range(n):
            try:
                row = rows[idx]
                driver.execute_script("arguments[0].scrollIntoView({block:'center'});", row)
                time.sleep(0.05)
                row.click()
                # Wait a moment for detail to populate
                time.sleep(0.35)
                html = driver.page_source
                parsed = _collect_detail_from_dom(html)

                # Fallbacks: if instrument not found yet, try to read from the clicked row's text
                if not parsed.get("instrument_number"):
                    txt = row.text
                    m = re.search(r"([12][0-9]{6,})", txt)
                    if m:
                        try:
                            parsed["instrument_number"] = int(m.group(1))
                        except Exception:
                            parsed["instrument_number"] = m.group(1)

                # If date missing, try to find a date-looking token in row text
                if not parsed.get("record_date"):
                    m = re.search(r"([01]?\d/[0-3]?\d/[0-9]{2,4})", row.text)
                    if m:
                        ts = _parse_timestamp(m.group(1))
                        if ts:
                            parsed["record_date"] = ts

                # If doc_type missing, try simple capture from row text (words in ALLCAPS typically)
                if not parsed.get("doc_type"):
                    m = re.search(r"\b([A-Z][A-Z/ &-]{3,})\b", row.text)
                    if m:
                        parsed["doc_type"] = m.group(1).strip()

                # Ensure required keys exist
                parsed.setdefault("from", [])
                parsed.setdefault("to", [])
                parsed.setdefault("image_links", [])

                results.append(parsed)
            except Exception:
                # Move on to next row
                continue

        return results

    finally:
        try:
            driver.quit()
        except Exception:
            pass


def runner():
    """
    Simple runner for manual testing. Fill the variables below, or pass CLI args:
      python harel_cohen_dono.py --first ben --last smith --from 01/10/2023 --thru 01/06/2024
    """
    import argparse

    parser = argparse.ArgumentParser(description="Seminole County scraper (Dono assignment)")
    parser.add_argument("--first", dest="first_name", default="")
    parser.add_argument("--last", dest="last_name", default="")
    parser.add_argument("--from", dest="from_date", required=False, default="")
    parser.add_argument("--thru", dest="thru_date", required=False, default="")
    args = parser.parse_args()

    first_name = args.first_name
    last_name = args.last_name
    from_date = args.from_date
    thru_date = args.thru_date

    # Example:
    first_name = 'ben'
    last_name = 'smith'
    from_date = '01/10/2023'
    thru_date = '01/06/2024'

    output = get_records(first_name, last_name, from_date, thru_date)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    runner()
