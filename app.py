"""
SG_MenuParser — конвертер PDF/картинок меню в XLSX по шаблону ServiceGuru.

Pipeline:
  1. Пользователь загружает PDF меню + (опц.) отдельные фото блюд
  2. PDF разбирается на страницы → GPT-4o vision извлекает структуру меню
  3. Картинки из PDF извлекаются и матчатся с позициями
  4. Загруженные фото матчатся с позициями по имени файла (с транслитом)
  5. На выходе — XLSX по шаблону menu_template.xlsx с фото в ячейках
"""
import json
import os
import shutil
import uuid
import zipfile
from pathlib import Path

from flask import (Flask, render_template, request, send_file,
                   redirect, url_for, session, jsonify)

from services.pdf_parser import (pdf_to_images, extract_images_from_pdf,
                                   load_image)
from services.vision_extractor import (extract_menu_from_images,
                                         generate_description)
from services.matcher import (match_photos_by_filename,
                                match_pdf_embedded_images_to_items)
from services.xlsx_builder import build_xlsx

app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY', 'dev-key-change-in-prod')

UPLOAD_ROOT = Path(os.getenv('UPLOAD_DIR', './uploads'))
UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)

TEMPLATE_PATH = Path(__file__).parent / 'menu_template.xlsx'
if not TEMPLATE_PATH.exists():
    raise RuntimeError(f'Не найден шаблон XLSX: {TEMPLATE_PATH}')

MAX_UPLOAD_MB = int(os.getenv('MAX_UPLOAD_MB', '100'))
app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_MB * 1024 * 1024

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.bmp', '.gif'}


def get_job_dir():
    if 'job_id' not in session:
        session['job_id'] = uuid.uuid4().hex
    job_dir = UPLOAD_ROOT / session['job_id']
    job_dir.mkdir(parents=True, exist_ok=True)
    return job_dir


@app.route('/')
def index():
    session.pop('job_id', None)
    return render_template('upload.html')


@app.route('/upload', methods=['POST'])
def upload():
    """Приёмка файлов. PDF опционален, картинки опциональны — но хотя бы что-то одно."""
    job_dir = get_job_dir()

    pdf_file = request.files.get('pdf_file')
    photo_files = request.files.getlist('photo_files')
    photos_zip = request.files.get('photos_zip')
    # картинки меню как отдельные изображения (не PDF)
    menu_images = request.files.getlist('menu_images')

    has_pdf = pdf_file and pdf_file.filename
    has_photos = bool([f for f in photo_files if f and f.filename])
    has_zip = photos_zip and photos_zip.filename
    has_menu_images = bool([f for f in menu_images if f and f.filename])

    if not has_pdf and not has_menu_images:
        return jsonify({
            'error': 'Загрузите хотя бы PDF меню или картинки меню'
        }), 400

    # Сохраняем PDF
    if has_pdf:
        pdf_file.save(job_dir / 'menu.pdf')

    # Картинки самого меню (если меню в виде фоток страниц, а не PDF)
    menu_img_dir = job_dir / 'menu_images'
    menu_img_dir.mkdir(exist_ok=True)
    if has_menu_images:
        for i, f in enumerate(menu_images):
            if f and f.filename:
                ext = Path(f.filename).suffix.lower() or '.jpg'
                f.save(menu_img_dir / f'page_{i:03d}{ext}')

    # Фото отдельных блюд (для матчинга по имени файла)
    dish_photo_dir = job_dir / 'dish_photos'
    dish_photo_dir.mkdir(exist_ok=True)

    if has_zip:
        zip_path = job_dir / 'photos.zip'
        photos_zip.save(zip_path)
        try:
            with zipfile.ZipFile(zip_path) as z:
                for name in z.namelist():
                    if name.endswith('/') or name.startswith('__MACOSX'):
                        continue
                    if Path(name).suffix.lower() not in IMAGE_EXTS:
                        continue
                    target = dish_photo_dir / Path(name).name
                    with z.open(name) as src, open(target, 'wb') as dst:
                        shutil.copyfileobj(src, dst)
        except zipfile.BadZipFile:
            return jsonify({'error': 'Неверный ZIP-архив'}), 400

    if has_photos:
        for f in photo_files:
            if f and f.filename:
                f.save(dish_photo_dir / f.filename)

    session['options'] = {
        'generate_descriptions': request.form.get('gen_desc') == 'on',
        'start_id': int(request.form.get('start_id', 1)),
        'use_pdf_embedded_photos': request.form.get('use_embedded_photos') == 'on',
    }

    return redirect(url_for('process_job'))


@app.route('/process')
def process_job():
    """Парсинг → матчинг → XLSX."""
    job_dir = get_job_dir()
    options = session.get('options', {})

    pdf_path = job_dir / 'menu.pdf'
    menu_img_dir = job_dir / 'menu_images'
    dish_photo_dir = job_dir / 'dish_photos'

    # 1. Готовим изображения страниц для vision-парсера
    page_images = []
    if pdf_path.exists():
        page_images = pdf_to_images(pdf_path, dpi=180)
    if menu_img_dir.exists():
        for img_path in sorted(menu_img_dir.glob('*')):
            if img_path.suffix.lower() in IMAGE_EXTS:
                page_images.append(load_image(img_path))

    if not page_images:
        return redirect(url_for('index'))

    # 2. Извлечение структуры через vision
    items = extract_menu_from_images(page_images)
    # Дамп для отладки
    with open(job_dir / 'extracted.json', 'w', encoding='utf-8') as f:
        json.dump(items, f, ensure_ascii=False, indent=2, default=str)

    # 3. Сбор фото — два источника
    photos_by_index = {}

    # 3a. Загруженные пользователем — матчим по имени файла
    if dish_photo_dir.exists():
        photo_files = [p for p in dish_photo_dir.glob('*')
                       if p.suffix.lower() in IMAGE_EXTS]
        if photo_files:
            photo_names = [p.name for p in photo_files]
            matches = match_photos_by_filename(photo_names, items)
            for idx, fname in matches.items():
                photos_by_index[idx] = load_image(dish_photo_dir / fname)

    # 3b. Встроенные в PDF (опционально)
    if options.get('use_pdf_embedded_photos') and pdf_path.exists():
        pdf_imgs = extract_images_from_pdf(pdf_path)
        embedded_matches = match_pdf_embedded_images_to_items(pdf_imgs, items)
        for idx, pil_img in embedded_matches.items():
            if idx not in photos_by_index:
                photos_by_index[idx] = pil_img

    # 4. Генерация описаний для пустых (опция)
    if options.get('generate_descriptions'):
        for item in items:
            if not item.get('description') and item.get('name'):
                try:
                    item['description'] = generate_description(
                        item['name'], category=item.get('category')
                    )
                except Exception as e:
                    print(f'Не сгенерировал описание для {item["name"]}: {e}')

    # 5. Сборка XLSX
    output_path = job_dir / 'menu_output.xlsx'
    build_xlsx(
        items=items,
        photos_by_index=photos_by_index,
        template_path=TEMPLATE_PATH,
        output_path=output_path,
        start_id=options.get('start_id', 1),
    )

    session['result'] = {
        'items_count': len(items),
        'photos_count': len(photos_by_index),
        'pages_count': len(page_images),
    }
    return redirect(url_for('preview'))


@app.route('/preview')
def preview():
    job_dir = get_job_dir()
    out = job_dir / 'menu_output.xlsx'
    if not out.exists():
        return redirect(url_for('index'))

    # Читаем что собрали для предпросмотра
    try:
        with open(job_dir / 'extracted.json', encoding='utf-8') as f:
            items = json.load(f)
    except Exception:
        items = []

    return render_template(
        'preview.html',
        items=items[:50],
        total=len(items),
        result=session.get('result', {}),
    )


@app.route('/download')
def download():
    job_dir = get_job_dir()
    out = job_dir / 'menu_output.xlsx'
    if not out.exists():
        return redirect(url_for('index'))
    return send_file(
        out,
        as_attachment=True,
        download_name='menu_for_serviceguru.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


@app.route('/health')
def health():
    return {'status': 'ok'}, 200


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', 5000)), debug=True)
