from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
HTML = ROOT / "index.html"
OUT = ROOT / "output"
OUT.mkdir(exist_ok=True)


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            executable_path=r"C:\Users\Hp\AppData\Local\ms-playwright\chromium-1260\chrome-win64\chrome.exe",
        )
        page = browser.new_page(viewport={"width": 1080, "height": 1440})
        page.goto(HTML.as_uri(), wait_until="networkidle")
        page.wait_for_function("document.body.dataset.ready === '1'")
        for name, time in [
            ("preview-services.png", 2.6),
            ("preview-projects-a.png", 7.5),
            ("preview-projects-b.png", 8.55),
            ("preview-cta.png", 14.2),
        ]:
            page.evaluate("(t) => window.seekPromo(t)", time)
            page.screenshot(path=str(OUT / name))
        browser.close()


if __name__ == "__main__":
    main()
