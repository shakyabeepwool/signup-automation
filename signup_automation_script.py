import os
import random
import re
import string
import time

import requests
from playwright.sync_api import sync_playwright

BASE_URL = os.getenv("BASE_URL", "https://authorized-partner.vercel.app/register")
HEADLESS = os.getenv("HEADLESS", "0") == "1"
PASSWORD = "Test@12345!"
UID = "".join(random.choices(string.ascii_lowercase, k=6))


class MailTm:
    """Disposable mailbox on mail.tm or mail.gw (same API)."""

    def __init__(self, api):
        self.api = api
        self.http = requests.Session()
        self.http.headers["Accept"] = "application/json"
        domains = self._call("get", "/domains")
        if not domains:
            raise RuntimeError("no domains available")
        self.address = f"qa{UID}{random.randint(100, 999)}@{domains[0]['domain']}"
        creds = {"address": self.address, "password": PASSWORD}
        self._call("post", "/accounts", json=creds)
        token = self._call("post", "/token", json=creds)["token"]
        self.http.headers["Authorization"] = f"Bearer {token}"

    def _call(self, method, path, **kwargs):
        response = self.http.request(method, self.api + path, timeout=20, **kwargs)
        response.raise_for_status()
        return response.json()

    def messages(self):
        for item in self._call("get", "/messages"):
            mail = self._call("get", f"/messages/{item['id']}")
            yield f"{mail.get('subject', '')} {mail.get('text', '')}"


class Guerrilla:
    """Disposable mailbox on guerrillamail.com."""

    API = "https://api.guerrillamail.com/ajax.php"

    def __init__(self):
        self.http = requests.Session()
        data = self._call(f="get_email_address")
        self.address, self.sid = data["email_addr"], data["sid_token"]

    def _call(self, **params):
        response = self.http.get(self.API, params=params, timeout=20)
        response.raise_for_status()
        return response.json()

    def messages(self):
        inbox = self._call(f="check_email", seq=0, sid_token=self.sid)
        for item in inbox.get("list", []):
            if "guerrillamail" in item.get("mail_from", ""):
                continue  # welcome mail
            mail = self._call(f="fetch_email", email_id=item["mail_id"], sid_token=self.sid)
            body = re.sub(r"(?s)<style.*?</style>|<[^>]+>", " ", mail.get("mail_body", ""))
            yield f"{mail.get('mail_subject', '')} {body}"


class Inbox:
    """Uses the first mail service that works."""

    def __init__(self):
        services = [
            ("mail.tm", lambda: MailTm("https://api.mail.tm")),
            ("mail.gw", lambda: MailTm("https://api.mail.gw")),
            ("guerrillamail", Guerrilla),
        ]
        for name, create in services:
            try:
                self.box = create()
                self.address = self.box.address
                print("Mail service:", name)
                return
            except Exception as error:
                print(f"{name} unavailable: {error}")
        raise RuntimeError("No temporary mail service is reachable")

    def wait_for_otp(self, timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            try:
                for text in self.box.messages():
                    code = re.search(r"(?<![#\w])\d{6}(?!\w)", text)
                    if code:
                        return code.group()
            except requests.RequestException:
                pass  # slow network, try again
            time.sleep(3)
        raise TimeoutError("No OTP email arrived")


def hint(element):
    """All the text that describes a field, lower-cased."""
    return element.evaluate(
        """e => [...(e.labels || [])].map(l => l.innerText)
              .concat([e.name, e.id, e.placeholder, e.getAttribute('aria-label')])
              .filter(Boolean).join(' ').toLowerCase()"""
    )


def value_for(text, kind, email):
    """Pick test data from the field's description. Order matters."""
    rules = [
        (r"password", PASSWORD),
        # the site already shows https:// in front of this box
        (r"website|url", f"www.qa{UID}.com"),
        (r"e-?mail", email),
        (r"first.?name", "Test"),
        (r"last.?name", "User"),
        (r"phone|mobile|contact", "98" + "".join(random.choices(string.digits, k=8))),
        (r"agency.*name|company", f"QA Agency {UID}"),
        (r"role", "Manager"),
        (r"address", "Kathmandu, Nepal"),
        (r"success|rate|metric", "90"),
        (r"student|number of|years", "50"),
        (r"registration", str(random.randint(100000, 999999))),
        (r"certif", "ICEF Certified Agent"),
        (r"name", "Test User"),
    ]
    for pattern, value in rules:
        if re.search(pattern, text):
            return value
    if kind == "number":
        return "10"
    return "Test data"


def fill_otp(page, inbox):
    boxes = page.locator(
        "input[data-input-otp], input[autocomplete='one-time-code'], "
        "input[maxlength='6'], input[maxlength='1'], input[name*='otp' i]"
    )
    if boxes.count() == 0:
        return False
    print("  waiting for OTP email...")
    code = inbox.wait_for_otp()
    print("  OTP:", code)
    boxes.first.click()
    page.keyboard.type(code, delay=100)
    return True


def fill_text_fields(page, email):
    fields = page.locator(
        "input:not([type=hidden]):not([type=checkbox]):not([type=radio])"
        ":not([type=file]):not([type=submit]):not([aria-hidden=true]), textarea"
    )
    for field in fields.all():
        if not (field.is_visible() and field.is_editable()) or field.input_value():
            continue
        kind = field.get_attribute("type") or "text"
        field.fill(value_for(hint(field), kind, email))
        field.press("Tab")


PLACEHOLDER = re.compile(r"^\s*(select|choose)\b", re.I)
OPTIONS = [
    "[role=option]", "[cmdk-item]", "[role=menuitemcheckbox]", "[role=menuitem]",
    "[data-radix-popper-content-wrapper] label",
    "[data-radix-popper-content-wrapper] button[role=checkbox]",
    "[role=dialog] label", "[role=listbox] li",
    "[data-radix-popper-content-wrapper] div:not(:has(div, input))",
]


def pick_option(page, trigger):
    """Open one dropdown and choose something. True once the placeholder is gone."""
    text = trigger.inner_text().strip()
    placeholder = page.get_by_text(text, exact=True).locator("visible=true")
    before = placeholder.count()

    def chosen():
        page.wait_for_timeout(400)
        return placeholder.count() < before

    def open_list():
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        trigger.click()
        page.wait_for_timeout(800)

    trigger.click()
    page.wait_for_timeout(800)
    for selector in OPTIONS:
        option = page.locator(selector).locator("visible=true")
        if option.count():
            option.first.click(force=True)
            if chosen():
                return True
            open_list()
    # keyboard, then a plain mouse click just under the box
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    if chosen():
        return True
    open_list()
    box = trigger.bounding_box()
    if box:
        page.mouse.click(box["x"] + 40, box["y"] + box["height"] + 25)
        if chosen():
            return True
    open_list()
    return False


def fill_dropdowns(page):
    for select in page.locator("select:not([aria-hidden=true])").all():
        if select.is_visible() and not select.input_value():
            select.select_option(index=1)

    # Custom dropdowns: anything still showing "Select ..." or "Choose ..."
    for _ in range(8):
        pending = page.get_by_text(PLACEHOLDER).locator("visible=true")
        trigger = None
        for item in pending.all():
            if item.evaluate("e => !e.closest('select, label, h1, h2, h3, h4')"):
                trigger = item
                break
        if trigger is None:
            return
        name = trigger.inner_text().strip()
        if pick_option(page, trigger):
            print("  chose an option for:", name)
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        else:
            print("  could not choose an option for:", name)
            with open("dropdown.html", "w", encoding="utf-8") as handle:
                handle.write(page.content())
            print("  saved dropdown.html")
            page.keyboard.press("Escape")
            return


def tick_boxes_and_radios(page):
    boxes = page.locator("button[role=checkbox], input[type=checkbox]:not([aria-hidden=true])")
    for box in boxes.all():
        if box.is_visible() and not box.is_checked():
            box.click(force=True)

    for group in page.locator("[role=radiogroup]").all():
        first = group.locator("[role=radio], input[type=radio]").first
        if first.count():
            first.click(force=True)


def upload_files(page):
    pdf = {"name": "document.pdf", "mimeType": "application/pdf",
           "buffer": b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"}
    for field in page.locator("input[type=file]").all():
        field.set_input_files(pdf)
        page.wait_for_timeout(1500)


def signature(page):
    """Changes whenever the form moves to another step."""
    headings = page.locator("h1:visible, h2:visible, h3:visible").all_inner_texts()
    return page.url + "|" + "|".join(headings)


def submit(page):
    button = page.locator("button:visible:not([role=combobox]):not([role=checkbox])").filter(
        has_text=re.compile(r"^\s*(next|continue|submit|sign ?up|register|verify|complete|finish)", re.I)
    ).last
    before = signature(page)
    button.click(timeout=30000)
    for _ in range(180):  # up to 90 seconds
        page.wait_for_timeout(500)
        if signature(page) != before:
            return True
    return False


def wait_for_form(page, timeout=30000):
    """Wait until the step is drawn and its scripts have had time to attach."""
    try:
        page.locator("input:visible, button[role=checkbox]:visible").first.wait_for(timeout=timeout)
    except Exception:
        return
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass


def open_site(page):
    for attempt in range(1, 5):
        try:
            print(f"Opening {BASE_URL} (try {attempt})")
            page.goto(BASE_URL, wait_until="domcontentloaded")
            page.locator("input:visible, button[role=checkbox]:visible").first.wait_for(timeout=60000)
            return
        except Exception as error:
            print("  site did not load:", str(error).splitlines()[0])
            page.wait_for_timeout(5000)
    raise RuntimeError("The site would not load. Check your internet connection.")


def screenshot(page, path, **kwargs):
    try:
        page.screenshot(path=path, timeout=60000, **kwargs)
        print("Saved", path)
    except Exception as error:
        print(f"Could not save {path}:", str(error).splitlines()[0])


def main():
    inbox = Inbox()
    print("Email:", inbox.address, "| Password:", PASSWORD)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS, slow_mo=150)
        context = browser.new_context(record_video_dir="videos/",
                                      viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page.set_default_timeout(30000)
        page.set_default_navigation_timeout(90000)
        try:
            open_site(page)
            for step in range(1, 12):
                page.wait_for_timeout(1000)
                wait_for_form(page)
                if "/register" not in page.url and step > 1:
                    break
                if page.locator("input:visible, button[role=checkbox]:visible").count() == 0:
                    break
                print(f"Step {step}: {signature(page)}")
                if not fill_otp(page, inbox):
                    fill_text_fields(page, inbox.address)
                    fill_dropdowns(page)
                    tick_boxes_and_radios(page)
                    upload_files(page)
                if not submit(page):
                    errors = page.locator("[role=alert]:visible, p[id$=form-item-message]:visible, "
                                          "[data-sonner-toast]:visible").all_inner_texts()
                    raise RuntimeError(f"Stuck on step {step}. Page errors: {errors}")
            page.wait_for_timeout(3000)
            screenshot(page, "final.png", full_page=True)
            print("Finished at", page.url, "- check final.png to confirm the signup")
        except Exception as error:
            print("FAILED:", error)
            try:
                with open("debug.html", "w", encoding="utf-8") as handle:
                    handle.write(page.content())
            except Exception:
                pass
            screenshot(page, "debug.png")
            raise SystemExit(1)
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    main()
