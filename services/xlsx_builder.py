"""
Сборка XLSX по шаблону SG: 20 колонок, картинки в ячейках колонки G "изображение".

Используем twoCellAnchor — универсальный формат, который читают все программы
(Excel, Numbers, Google Sheets, любые парсеры).
"""
import io
import tempfile
from copy import copy
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.spreadsheet_drawing import (
    TwoCellAnchor, AnchorMarker,
)
from openpyxl.utils import get_column_letter
from PIL import Image as PILImage


# Колонки в порядке шаблона
COLUMNS = [
    'id', 'категория', 'путь к подкатегории', 'тип', 'название',
    'r-keeper', 'изображение', 'описание',
    'порция1', 'цена1', 'порция2', 'цена2', 'порция3', 'цена3',
    'единица измерения', 'приборы', 'время приготовления',
    'страна производитель', 'крепость', 'ингредиенты'
]

# Колонка для фото — G (7-я, 0-based = 6)
IMAGE_COL_IDX_1BASED = 7
IMAGE_COL_IDX_0BASED = 6

# Размер картинки в файле — ресайз перед вставкой
PHOTO_TARGET_SIZE = (140, 100)
ROW_HEIGHT_WITH_PHOTO = 110
ROW_HEIGHT_DEFAULT = 18


def _fmt(value):
    if value is None or value == '':
        return ''
    return value if not isinstance(value, (int, float)) else value


def _resize_photo_for_xlsx(pil_img, target_size=PHOTO_TARGET_SIZE):
    """Уменьшает фото перед вставкой в ячейку."""
    img = pil_img.copy()
    if img.mode != 'RGB':
        img = img.convert('RGB')
    img.thumbnail(target_size, PILImage.LANCZOS)
    return img


def build_xlsx(items, photos_by_index, template_path, output_path,
               start_id=1):
    """
    Собирает XLSX по шаблону.

    Args:
        items: список dict-ов с позициями меню (от vision_extractor)
        photos_by_index: {index_в_items: PIL.Image} — фото к позициям
        template_path: путь к menu_template.xlsx (для копии стилей и ширин колонок)
        output_path: куда сохранить результат
        start_id: с какого ID нумеровать (1 для новых клиентов)
    """
    photos_by_index = photos_by_index or {}

    # Открываем шаблон — он содержит правильные ширины колонок и заголовки
    wb = load_workbook(template_path)
    ws = wb.active

    tmp_dir = Path(tempfile.mkdtemp(prefix='xlsx_photos_'))

    written = 0
    for idx, item in enumerate(items):
        name = (item.get('name') or '').strip()
        if not name:
            continue

        row = 2 + written  # данные с 2-й строки (1-я — заголовки)
        written += 1
        row_id = start_id + written - 1

        photo = photos_by_index.get(idx)

        if photo:
            ws.row_dimensions[row].height = ROW_HEIGHT_WITH_PHOTO
        else:
            ws.row_dimensions[row].height = ROW_HEIGHT_DEFAULT

        # Текстовые поля по порядку колонок
        values = {
            'id': str(row_id),
            'категория': (item.get('category') or 'Без категории').strip(),
            'путь к подкатегории': (item.get('subcategory') or '').strip(),
            'тип': 'наименование',
            'название': name,
            'r-keeper': '',
            # 'изображение' — отдельно, через add_image
            'описание': _format_description(item.get('description')),
            'порция1': item.get('portion1') or '',
            'цена1': item.get('price1') if item.get('price1') is not None else '',
            'порция2': item.get('portion2') or '',
            'цена2': item.get('price2') if item.get('price2') is not None else '',
            'порция3': item.get('portion3') or '',
            'цена3': item.get('price3') if item.get('price3') is not None else '',
            'единица измерения': item.get('unit') or '',
            'приборы': '',
            'время приготовления': item.get('cooking_time') or '',
            'страна производитель': item.get('country') or '',
            'крепость': item.get('strength') or '',
            'ингредиенты': item.get('ingredients') or '',
        }

        for col_idx, col_name in enumerate(COLUMNS, start=1):
            if col_name == 'изображение':
                continue  # картинка добавляется отдельно
            ws.cell(row=row, column=col_idx, value=values[col_name])

        # Картинка в ячейку — twoCellAnchor (универсальный)
        if photo:
            resized = _resize_photo_for_xlsx(photo)
            photo_path = tmp_dir / f'photo_{idx}.jpeg'
            resized.save(photo_path, 'JPEG', quality=88)

            xl_img = XLImage(str(photo_path))
            col_0 = IMAGE_COL_IDX_0BASED
            row_0 = row - 1
            xl_img.anchor = TwoCellAnchor(
                editAs='oneCell',
                _from=AnchorMarker(col=col_0, colOff=0,
                                    row=row_0, rowOff=0),
                to=AnchorMarker(col=col_0 + 1, colOff=0,
                                row=row_0 + 1, rowOff=0),
            )
            ws.add_image(xl_img)

    wb.save(output_path)
    return output_path, written


def _format_description(desc):
    if not desc:
        return ''
    desc = str(desc).strip()
    if desc.startswith('<'):
        return desc
    return f'<p>{desc}</p>'
