# PDF Studio

App desktop (Python · PySide6 · PyMuPDF · OpenCV) để sửa PDF kiểu Acrobat, mạnh nhất với **PDF tạo từ ảnh / scan**.

## Chạy

```bash
bash run.sh                       # lần đầu tự tạo .venv và cài thư viện
bash run.sh a.pdf b.pdf anh.jpg   # mở nhiều file (mỗi file 1 tab; ảnh → PDF mới)
```

- Ubuntu thiếu plugin Qt `xcb`: `sudo apt install libxcb-cursor0`
- OCR cần Tesseract: `sudo apt install tesseract-ocr tesseract-ocr-vie`

## Tính năng

| Nhóm | Tính năng |
|---|---|
| **Xóa đối tượng** | Chọn bằng khung chữ nhật (R), cọ (B), lasso (L) hoặc **tự phát hiện** (D: click/kéo khung chọn đối tượng). Lấp bằng màu nền + vân giấy / inpaint / màu tùy chọn. Del để xóa |
| **Trang** | Chèn trang trắng, chèn trang từ PDF khác (chọn khoảng trang), chèn ảnh thành trang, nhân bản, xoay, xóa, **kéo-thả thumbnail để sắp xếp**, Alt+↑/↓ di chuyển, cắt lề (C), trích trang ra file |
| **Chuyển đổi** | Ảnh → PDF (nhiều ảnh, TIFF nhiều trang, khổ A4/A5/Letter/vừa ảnh, lề), PDF → ảnh PNG/JPG theo DPI, gộp nhiều PDF + ảnh, tách file (mỗi trang / mỗi N trang / theo khoảng) |
| **Tối ưu** | Nén giảm dung lượng (DPI ảnh, chất lượng JPEG, chuyển xám), OCR tiếng Việt/Anh → PDF tìm kiếm & copy được |
| **Chú thích / nội dung** | Chữ tiếng Việt (T), **chèn ảnh / chữ ký / con dấu lên trang (Ctrl+Shift+P hoặc I) — kéo để di chuyển, kéo góc để đổi cỡ**, nền ảnh: giữ nguyên / **xóa nền** (nền giấy, nền xám, vân sọc → trong suốt, chỉnh mức) / **hòa trộn với trang** (Multiply) — đổi được cả sau khi chèn, bút vẽ (P), highlight (G), khung (K), elip (E), mũi tên (A), ghi chú (N). Công cụ Chọn (V): kéo để di chuyển, Del xóa, double-click sửa nội dung |
| **Watermark / số trang** | Watermark chữ (xoay góc, độ mờ) hoặc ảnh, trên/dưới nội dung; đánh số trang theo mẫu `Trang {n}/{N}`, 6 vị trí |
| **Ảnh scan** | Làm thẳng trang nghiêng (deskew tự động), làm trắng nền, thang xám tăng tương phản, trắng đen như máy photo |
| **Bảo mật** | Đặt / bỏ mật khẩu (AES-256), giới hạn quyền in / copy / sửa; mở file có mật khẩu |
| **Khác** | Nhiều tab, hoàn tác/làm lại mọi thao tác (Ctrl+Z / Ctrl+Y), kéo-thả file vào cửa sổ |

## Cách app xóa nội dung

| Loại trang | Cách xóa |
|---|---|
| **Trang scan** (1 ảnh lớn phủ trang, không xoay/crop) — status bar: *Trang scan* | Sửa trực tiếp ảnh gốc ở **độ phân giải gốc**, giữ định dạng (JPEG/1-bit/xám). Chữ, hình vector, logo nhỏ (vd watermark CamScanner) nằm trong vùng xóa cũng bị xóa |
| **Trang PDF thường** — *Trang PDF thường (vector)* | **Redaction thật**: chữ, hình vẽ, điểm ảnh trong vùng bị loại khỏi file (không chỉ che), lấp bằng màu nền |

Chữ / ảnh / watermark / số trang được ghi vào nội dung trang; bút, khung, highlight, ghi chú là **annotation** chuẩn PDF (sửa / xóa được ở các trình đọc khác).

## Phím tắt chính

| Phím | Lệnh | Phím | Lệnh |
|---|---|---|---|
| Ctrl+O | Mở | Ctrl+S / Ctrl+Shift+S | Lưu / Lưu thành |
| Ctrl+Shift+N | Tạo PDF từ ảnh | Ctrl+Shift+M | Gộp file |
| Ctrl+Shift+B | Chèn trang trắng | Ctrl+Shift+I | Chèn trang từ PDF |
| Ctrl+[ / Ctrl+] | Xoay trái / phải | Ctrl+Delete | Xóa trang |
| Ctrl+D | Nhân bản trang | Alt+↑ / Alt+↓ | Di chuyển trang |
| Ctrl+Shift+P | Chèn ảnh vào trang hiện tại | I | Công cụ Ảnh / chữ ký |
| Ctrl+Z / Ctrl+Y | Hoàn tác / làm lại | Del | Xóa vùng chọn / chú thích |
| PgUp / PgDn | Trang trước / sau | Ctrl+lăn, Ctrl+0/1/2 | Zoom, vừa trang, 100%, vừa rộng |

## Cấu trúc mã

```
pdf_eraser/
  model.py      # PdfModel: tài liệu sống + undo snapshot, xóa (native/redaction), trang, chú thích,
                #           watermark, số trang, deskew/enhance, nén, OCR, bảo mật, lưu
  convert.py    # ảnh→PDF, PDF→ảnh, gộp, tách, OCR (tesseract TSV → lớp chữ ẩn)
  imageops.py   # OpenCV: phát hiện đối tượng, lấp nền/inpaint, mask→hình chữ nhật, deskew, enhance
  fonts.py      # font Unicode (Noto Sans) cho tiếng Việt
  canvas.py     # QGraphicsView + các công cụ chuột
  docview.py    # 1 tab: thumbnail kéo-thả + canvas
  dialogs.py    # hộp thoại các công cụ
  mainwindow.py # cửa sổ chính: tab, menu, toolbar, panel thuộc tính
tests/          # pytest: test_model.py (lõi), test_gui.py (GUI offscreen)
tools/          # make_sample.py (PDF scan mẫu), diag.py (chẩn đoán crash)
```

Chạy test: `QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests`
