"""PDF → PNG страницы. Без OCR, страницы как есть, GPT-4o сам разберёт вёрстку."""
import base64
import io

import fitz
from PIL import Image


def pdf_to_images(pdf_path, dpi=180):
    """Рендерит все страницы PDF в PIL Image-ы. dpi=180 — баланс качества/размера."""
    doc = fitz.open(pdf_path)
    images = []
    zoom = dpi / 72
    matrix = fitz.Matrix(zoom, zoom)
    for page in doc:
        pix = page.get_pixmap(matrix=matrix)
        img = Image.open(io.BytesIO(pix.tobytes('png')))
        images.append(img)
    doc.close()
    return images


def image_to_base64(img, max_dim=2000, quality=85):
    """PIL Image → base64 для OpenAI API."""
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
    if img.mode != 'RGB':
        img = img.convert('RGB')
    buf = io.BytesIO()
    img.save(buf, format='JPEG', quality=quality)
    return base64.b64encode(buf.getvalue()).decode('utf-8')


def load_image(path):
    """Загружает любую картинку с диска как PIL Image."""
    return Image.open(path)


def extract_images_from_pdf(pdf_path, min_size=100):
    """
    Извлекает встроенные изображения из PDF (более надёжно, чем vision-координаты).

    Returns: список dict-ов
      {page_index, image: PIL.Image, bbox: (x0, y0, x1, y1) на странице в pt}

    Фильтрует мелкие декоративные элементы (меньше min_size px по любому измерению).
    """
    doc = fitz.open(pdf_path)
    results = []

    for page_idx, page in enumerate(doc):
        # get_images() даёт все изображения на странице
        for img_info in page.get_images(full=True):
            xref = img_info[0]
            try:
                base = doc.extract_image(xref)
                img_bytes = base['image']
                pil_img = Image.open(io.BytesIO(img_bytes))

                # Отсекаем мелочь (иконки, разделители)
                if min(pil_img.size) < min_size:
                    continue

                # Координаты на странице — нужны для сопоставления с позицией
                bboxes = page.get_image_rects(xref)
                bbox = bboxes[0] if bboxes else None

                results.append({
                    'page_index': page_idx,
                    'image': pil_img,
                    'bbox': (bbox.x0, bbox.y0, bbox.x1, bbox.y1) if bbox else None,
                    'xref': xref,
                })
            except Exception as e:
                print(f'Не извлёк xref={xref} стр.{page_idx}: {e}')
                continue

    doc.close()
    return results
