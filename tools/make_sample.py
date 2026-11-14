"""Generate a sample 'scanned' PDF for trying the app.

    python tools/make_sample.py sample_scan.pdf
"""
import sys

import cv2
import numpy as np
import pymupdf


def fake_scan(seed: int, gray: bool = False) -> np.ndarray:
    rng = np.random.default_rng(seed)
    h, w = 2339, 1654  # A4 @ 200 dpi
    img = np.full((h, w, 3), (246, 243, 236), np.uint8)
    img = cv2.add(img, rng.integers(0, 8, (h, w, 3), dtype=np.uint8))  # paper grain
    font = cv2.FONT_HERSHEY_SIMPLEX
    cv2.putText(img, "CONG TY TNHH ROBOTICS", (180, 250), font, 2.2, (25, 25, 25), 5, cv2.LINE_AA)
    cv2.putText(img, "BIEN BAN NGHIEM THU", (420, 400), font, 1.8, (25, 25, 25), 4, cv2.LINE_AA)
    for i in range(14):
        cv2.putText(img, f"Dong noi dung so {i + 1}: thong so ky thuat, ghi chu va so lieu do {123 + i * 7}",
                    (150, 560 + i * 70), font, 1.0, (40, 40, 40), 2, cv2.LINE_AA)
    # red stamp
    cv2.circle(img, (1250, 1850), 160, (200, 30, 30), 8, cv2.LINE_AA)
    cv2.circle(img, (1250, 1850), 120, (200, 30, 30), 3, cv2.LINE_AA)
    cv2.putText(img, "DA DUYET", (1105, 1870), font, 1.5, (200, 30, 30), 4, cv2.LINE_AA)
    # signature scribble
    pts = np.array([[300 + t * 4, 1900 + int(40 * np.sin(t / 6.0))] for t in range(120)], np.int32)
    cv2.polylines(img, [pts], False, (20, 40, 120), 4, cv2.LINE_AA)
    # dirt spots / punch holes
    cv2.circle(img, (80, 700), 28, (60, 60, 60), -1, cv2.LINE_AA)
    cv2.circle(img, (80, 1600), 28, (60, 60, 60), -1, cv2.LINE_AA)
    cv2.ellipse(img, (900, 2150), (70, 25), 20, 0, 360, (120, 110, 95), -1, cv2.LINE_AA)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    if gray:
        img = cv2.cvtColor(cv2.cvtColor(img, cv2.COLOR_RGB2GRAY), cv2.COLOR_GRAY2RGB)
    return img


def main(out="sample_scan.pdf"):
    doc = pymupdf.open()
    for i, gray in enumerate((False, True)):
        img = fake_scan(i, gray)
        page = doc.new_page(width=595, height=842)
        if gray:
            ok, buf = cv2.imencode(".png", cv2.cvtColor(img, cv2.COLOR_RGB2GRAY))
        else:
            ok, buf = cv2.imencode(".jpg", cv2.cvtColor(img, cv2.COLOR_RGB2BGR),
                                   [cv2.IMWRITE_JPEG_QUALITY, 90])
        page.insert_image(page.rect, stream=buf.tobytes())
        # invisible OCR-like text layer
        page.insert_text((65, 90), "CONG TY TNHH ROBOTICS", fontsize=20, render_mode=3)
        page.insert_text((450, 675), "DA DUYET", fontsize=12, render_mode=3)
    # a normal (vector) page -> handled in render mode
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Trang vector (khong phai anh scan)", fontsize=18)
    page.draw_rect(pymupdf.Rect(72, 150, 300, 300), color=(0, 0, 1), fill=(0.8, 0.9, 1))
    doc.save(out, deflate=True)
    print("wrote", out)


if __name__ == "__main__":
    main(*sys.argv[1:])
