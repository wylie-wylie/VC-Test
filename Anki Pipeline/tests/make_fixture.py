"""Build the small 4-slide fixture lecture used by the tests."""
from __future__ import annotations

import io
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

FIXTURE = Path(__file__).parent / "fixtures" / "renal_fixture.pdf"
W, H = 960, 540  # 16:9 slide in points


def _font(size: int):
    for path in ("/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def build(path: Path = FIXTURE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()

    p = doc.new_page(width=W, height=H)
    p.insert_text((80, 250), "Renal Physiology I", fontsize=44)
    p.insert_text((80, 310), "BME 300 - Lecture 7", fontsize=22)

    p = doc.new_page(width=W, height=H)
    p.insert_text((60, 70), "Functions of the Kidney", fontsize=32)
    lines = [
        "- Regulation of fluid and electrolyte balance",
        "- Excretion of metabolic waste (urea, creatinine)",
        "- Acid-base balance: plasma pH kept at 7.40",
        "- Hormone secretion: renin, erythropoietin, calcitriol",
        "- Normal GFR: 125 mL/min",
    ]
    for i, line in enumerate(lines):
        p.insert_text((70, 140 + i * 48), line, fontsize=22)

    p = doc.new_page(width=W, height=H)
    p.insert_text((60, 60), "The Nephron", fontsize=32)
    p.draw_circle((250, 220), 60, color=(0.7, 0.1, 0.1), width=3)
    p.draw_rect(fitz.Rect(320, 200, 560, 240), color=(0.1, 0.3, 0.7), width=3)
    p.draw_rect(fitz.Rect(560, 200, 600, 440), color=(0.1, 0.5, 0.2), width=3)
    p.draw_rect(fitz.Rect(700, 120, 740, 480), color=(0.4, 0.4, 0.4), width=3)
    p.insert_text((190, 320), "Glomerulus", fontsize=18)
    p.insert_text((340, 190), "Proximal tubule", fontsize=18)
    p.insert_text((610, 430), "Loop of Henle", fontsize=18)
    p.insert_text((750, 300), "Collecting duct", fontsize=18)

    p = doc.new_page(width=W, height=H)
    img = Image.new("RGB", (1600, 900), "white")
    d = ImageDraw.Draw(img)
    d.ellipse((500, 250, 1100, 750), outline=(150, 30, 30), width=8)
    d.ellipse((680, 400, 920, 600), outline=(30, 30, 150), width=8)
    d.text((560, 120), "Bowman's capsule", fill="black", font=_font(64))
    d.text((640, 780), "Podocytes", fill="black", font=_font(64))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    p.insert_image(fitz.Rect(0, 0, W, H), stream=buf.getvalue())

    doc.save(path)
    doc.close()
    return path


if __name__ == "__main__":
    print(build())
