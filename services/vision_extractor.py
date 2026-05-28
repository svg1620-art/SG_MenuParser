"""
Извлечение структуры меню через GPT-4o vision.
Также определяет координаты фото блюд на странице — для последующей вырезки.
"""
import os
import time
import random

from openai import OpenAI, RateLimitError, APIError

from .json_utils import extract_json_from_text
from .pdf_parser import image_to_base64

client = OpenAI(api_key=os.getenv('OPENAI_API_KEY'))


def _chat_with_retry(max_retries=6, **kwargs):
    """
    Обёртка над client.chat.completions.create с обработкой rate limit (429).
    Экспоненциальная задержка + джиттер. Низкий TPM-лимит аккаунта больше
    не теряет страницы — код ждёт и повторяет.
    """
    delay = 3.0
    for attempt in range(max_retries):
        try:
            return client.chat.completions.create(**kwargs)
        except RateLimitError as e:
            if attempt == max_retries - 1:
                raise
            wait = delay + random.uniform(0, 2)
            print(f'Rate limit, попытка {attempt+1}/{max_retries}, '
                  f'жду {wait:.1f}с...')
            time.sleep(wait)
            delay = min(delay * 2, 60)  # экспонента, но не больше минуты
        except APIError as e:
            # Временные 5xx тоже повторяем
            if attempt == max_retries - 1:
                raise
            wait = delay + random.uniform(0, 2)
            print(f'API error {e}, повтор через {wait:.1f}с...')
            time.sleep(wait)
            delay = min(delay * 2, 60)
    raise RuntimeError('Не удалось выполнить запрос после повторов')


EXTRACTION_PROMPT = """Извлеки ВСЕ позиции меню с этой страницы.

Верни СТРОГО JSON-массив без преамбулы и markdown. Формат каждой позиции:
{
  "name": "точное название как в меню",
  "category": "категория (Салаты, Горячее, Напитки, Десерты, Алкоголь и т.п.)",
  "subcategory": "подкатегория или null",
  "description": "описание блюда или null",
  "ingredients": "ингредиенты через запятую или null",
  "price1": число или null,
  "portion1": "вес или объём первой порции (250 г, 350 мл) или null",
  "price2": число или null,
  "portion2": "вторая порция или null",
  "price3": число или null,
  "portion3": "третья порция или null",
  "unit": "г / мл / шт или null",
  "cooking_time": "минуты или null",
  "country": "страна-производитель (для алкоголя/импорта) или null",
  "strength": "крепость в % (для алкоголя) или null",
  "has_photo_on_page": true / false
}

КРИТИЧНО:
- Извлекай ТОЛЬКО то, что явно видишь. Не придумывай цены, описания, ингредиенты.
- Если поле не указано в меню — null, не пустая строка.
- Цены — только числа без ₽/руб. "590 ₽" → 590.
- Если несколько размеров/цен (S/M/L, 30/35/40см) — price1/price2/price3.
- "has_photo_on_page": true, если рядом с этой позицией в меню есть фотография блюда.
- Если на странице нет меню (обложка, контакты, реклама) — верни [].
"""


def extract_menu_from_image(img, model='gpt-4o'):
    """Одна страница → список позиций."""
    b64 = image_to_base64(img)
    response = _chat_with_retry(
        model=model,
        messages=[{
            'role': 'user',
            'content': [
                {'type': 'text', 'text': EXTRACTION_PROMPT},
                {'type': 'image_url',
                 'image_url': {'url': f'data:image/jpeg;base64,{b64}',
                               'detail': 'high'}}
            ]
        }],
        max_tokens=4000,
        temperature=0.1,
    )
    text = response.choices[0].message.content
    result = extract_json_from_text(text)
    if result is None:
        return []
    if isinstance(result, dict):
        for v in result.values():
            if isinstance(v, list):
                return v
        return []
    return result


def extract_menu_from_images(images, progress_callback=None):
    """Несколько страниц → объединённый список с дедупликацией по названию."""
    all_items = []
    page_indices = []  # на какой странице была каждая позиция
    for i, img in enumerate(images):
        if progress_callback:
            progress_callback(i, len(images))
        try:
            items = extract_menu_from_image(img)
            for item in items:
                item['_page_index'] = i
            all_items.extend(items)
        except Exception as e:
            print(f'Ошибка на странице {i+1}: {e}')
        # Пауза между страницами — не упираться в TPM-лимит аккаунта.
        # На низком тарифе (30k TPM) ~1.5с между запросами держит нас в рамках.
        time.sleep(1.5)

    # Дедупликация — оставляем более полный вариант
    seen = {}
    for item in all_items:
        name = (item.get('name') or '').strip().lower()
        if not name:
            continue
        if name in seen:
            existing_filled = sum(1 for v in seen[name].values()
                                   if v not in (None, ''))
            new_filled = sum(1 for v in item.values() if v not in (None, ''))
            if new_filled > existing_filled:
                seen[name] = item
        else:
            seen[name] = item
    return list(seen.values())


PHOTO_LOCATOR_PROMPT = """На этом изображении страницы меню найди ВСЕ фотографии блюд.

Верни JSON-массив. Для каждой фотографии:
{
  "dish_name": "название блюда, к которому относится это фото (как написано в меню)",
  "bbox": [x0, y0, x1, y1]
}

bbox — координаты прямоугольника фотографии в пикселях относительно левого верхнего угла изображения.
x0, y0 — левый верхний угол; x1, y1 — правый нижний.

КРИТИЧНО:
- Только реальные фотографии блюд. Не логотипы, не иконки, не декоративные элементы.
- Если фото нет — верни [].
- Координаты должны быть точными, чтобы по ним можно было вырезать фото.
"""


def locate_photos_on_page(img, model='gpt-4o'):
    """
    Просит GPT-4o найти координаты фотографий блюд на странице.
    Возвращает список {dish_name, bbox: [x0, y0, x1, y1]}.

    ВАЖНО: GPT-4o не всегда точен в координатах. Этот метод — best effort.
    Для надёжного извлечения фото из PDF лучше использовать прямой парсинг
    встроенных изображений (см. extract_images_from_pdf в pdf_parser).
    """
    b64 = image_to_base64(img)
    response = _chat_with_retry(
        model=model,
        messages=[{
            'role': 'user',
            'content': [
                {'type': 'text', 'text': PHOTO_LOCATOR_PROMPT},
                {'type': 'image_url',
                 'image_url': {'url': f'data:image/jpeg;base64,{b64}',
                               'detail': 'high'}}
            ]
        }],
        max_tokens=2000,
        temperature=0.1,
    )
    result = extract_json_from_text(response.choices[0].message.content)
    if not result:
        return []
    return result if isinstance(result, list) else []


def generate_description(name, category=None):
    """Генерация описания, когда в меню его нет (опц.)."""
    ctx = f'Категория: {category}. ' if category else ''
    prompt = (f"{ctx}Напиши краткое аппетитное описание блюда '{name}' "
              "в 1-2 предложения. Без клише типа 'нежнейший'. "
              "Только текст, без кавычек.")
    resp = _chat_with_retry(
        model='gpt-4o',
        messages=[{'role': 'user', 'content': prompt}],
        max_tokens=200,
        temperature=0.7,
    )
    return f'<p>{resp.choices[0].message.content.strip()}</p>'
