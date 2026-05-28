"""
Сопоставление фото с позициями меню.

Два сценария:
1. Фото были встроены в PDF — сопоставляем по координатам (ближайший текст блюда)
2. Фото загружены отдельно (картинки от пользователя) — GPT определяет блюдо на фото
"""
import os
import re

from openai import OpenAI
from rapidfuzz import fuzz

from .pdf_parser import image_to_base64

client = OpenAI(api_key=os.getenv('OPENAI_API_KEY'))


CYR_TO_LAT = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'e',
    'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm',
    'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
    'ф': 'f', 'х': 'h', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'sch',
    'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
}


def transliterate(text):
    return ''.join(CYR_TO_LAT.get(ch, ch) for ch in (text or '').lower())


def normalize(text):
    if not text:
        return ''
    text = text.lower().strip()
    text = re.split(r'[/|]', text)[0].strip()
    text = re.sub(r'[^\w\s\-]', ' ', text, flags=re.UNICODE)
    return re.sub(r'\s+', ' ', text).strip()


def best_score(query, candidates):
    """Лучший score, комбинируем token_sort + partial_ratio."""
    best = (None, 0)
    for c in candidates:
        s = max(fuzz.token_sort_ratio(query, c), fuzz.partial_ratio(query, c))
        if s > best[1]:
            best = (c, s)
    return best


def match_photos_by_filename(photo_filenames, items, threshold=85):
    """
    Матчит фото к позициям по имени файла. Пробует и кириллицу, и транслит.
    Возвращает {index_позиции_в_items: filename}.
    """
    photo_norm = {}
    for fname in photo_filenames:
        stem = re.sub(r'\.[^.]+$', '', fname)
        stem = re.sub(r'[_\-]+', ' ', stem)
        n = normalize(stem)
        if n:
            photo_norm[n] = fname

    matches = {}
    used = set()
    for idx, item in enumerate(items):
        name = normalize(item.get('name', ''))
        if not name:
            continue
        available = [n for n in photo_norm if photo_norm[n] not in used]
        if not available:
            break
        # Пробуем оригинал + транслит
        best = (None, 0)
        for variant in [name, transliterate(name)]:
            m, s = best_score(variant, available)
            if s > best[1]:
                best = (m, s)
        if best[0] and best[1] >= threshold:
            matches[idx] = photo_norm[best[0]]
            used.add(photo_norm[best[0]])
    return matches


def identify_dish_on_photo(pil_img, candidate_names, model='gpt-4o'):
    """
    Для одного фото — GPT определяет, какое из блюд candidate_names на нём.
    Возвращает индекс кандидата (0-based) или None.
    """
    if not candidate_names:
        return None

    numbered = '\n'.join(f'{i}. {n}' for i, n in enumerate(candidate_names))
    prompt = (f"На фото — блюдо из меню ресторана. "
              f"Какое именно из этого списка?\n\n{numbered}\n\n"
              "Ответь СТРОГО одним числом — индексом блюда из списка. "
              "Если ни одно не подходит — ответь -1.")

    b64 = image_to_base64(pil_img)
    resp = client.chat.completions.create(
        model=model,
        messages=[{
            'role': 'user',
            'content': [
                {'type': 'text', 'text': prompt},
                {'type': 'image_url',
                 'image_url': {'url': f'data:image/jpeg;base64,{b64}',
                               'detail': 'low'}}
            ]
        }],
        max_tokens=10,
        temperature=0.0,
    )
    text = resp.choices[0].message.content.strip()
    m = re.search(r'-?\d+', text)
    if not m:
        return None
    idx = int(m.group())
    if idx < 0 or idx >= len(candidate_names):
        return None
    return idx


def match_pdf_embedded_images_to_items(pdf_images, items):
    """
    Сопоставляет извлечённые из PDF картинки с позициями меню.

    Стратегия: для каждой картинки смотрим, на какой странице она была,
    и берём позиции с той же страницы (поле _page_index в item).
    Если их несколько — GPT-4o определяет блюдо по фото.

    Returns: {index_позиции: PIL.Image}
    """
    matches = {}
    used_xrefs = set()

    for pdf_img in pdf_images:
        if pdf_img.get('xref') in used_xrefs:
            continue
        page_idx = pdf_img['page_index']
        candidates_idx = [i for i, it in enumerate(items)
                          if it.get('_page_index') == page_idx
                          and i not in matches]
        if not candidates_idx:
            continue

        if len(candidates_idx) == 1:
            matches[candidates_idx[0]] = pdf_img['image']
            used_xrefs.add(pdf_img['xref'])
            continue

        # Несколько кандидатов на странице — спрашиваем GPT
        candidate_names = [items[i]['name'] for i in candidates_idx]
        chosen = identify_dish_on_photo(pdf_img['image'], candidate_names)
        if chosen is not None:
            matches[candidates_idx[chosen]] = pdf_img['image']
            used_xrefs.add(pdf_img['xref'])

    return matches
