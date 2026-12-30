from pathlib import Path
import shutil
import subprocess

import imageio_ffmpeg
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "output"
FRAME_DIR = OUT_DIR / "frames"
FINAL = ROOT.parent / "hatim-technologies-15s-promo.mp4"
HTML = ROOT / "index.html"
MUSIC = ROOT / "assets" / "promo-bed.wav"
FPS = 30
DURATION = 15
WIDTH = 1080
HEIGHT = 1440


def main() -> None:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    FRAME_DIR.mkdir(parents=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            executable_path=r"C:\Users\Hp\AppData\Local\ms-playwright\chromium-1260\chrome-win64\chrome.exe",
        )
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
        page.goto(HTML.as_uri(), wait_until="networkidle")
        page.wait_for_function("document.body.dataset.ready === '1'")
        total = FPS * DURATION
        for index in range(total):
            page.evaluate("(t) => window.seekPromo(t)", index / FPS)
            page.screenshot(
                path=str(FRAME_DIR / f"frame_{index:04d}.jpg"),
                type="jpeg",
                quality=92,
            )
        browser.close()

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    silent = OUT_DIR / "silent.mp4"
    subprocess.run(
        [
            ffmpeg, "-y",
            "-framerate", str(FPS),
            "-i", str(FRAME_DIR / "frame_%04d.jpg"),
            "-vf", "scale=in_range=full:out_range=tv,format=yuv420p",
            "-c:v", "libx264",
            "-crf", "17",
            "-preset", "slow",
            "-pix_fmt", "yuv420p",
            "-an",
            str(silent),
        ],
        check=True,
    )
    subprocess.run(
        [
            ffmpeg, "-y",
            "-i", str(silent),
            "-i", str(MUSIC),
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            "-movflags", "+faststart",
            str(FINAL),
        ],
        check=True,
    )
    print(f"wrote {FINAL}")


if __name__ == "__main__":
    main()
