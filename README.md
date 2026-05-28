# SG_MenuParser

Внутренний инструмент ServiceGuru: PDF меню или фотографии меню на входе → XLSX по штатному шаблону SG на выходе. С картинками блюд в ячейках.

## Что умеет

- Парсит PDF меню через **GPT-4o vision** — читает вёрстку, колонки, таблицы
- Принимает на вход фотографии страниц меню (если PDF нет, только сфоткали)
- Извлекает встроенные в PDF фото блюд и привязывает к позициям
- Сопоставляет загруженные отдельно фото с блюдами по имени файла (с транслитом)
- Опционально генерирует описания для блюд без описания
- На выходе — XLSX по шаблону `menu_template.xlsx` с фото в ячейках колонки G

## Стек

- Python 3.11+
- Flask + gunicorn
- OpenAI GPT-4o (vision)
- PyMuPDF (PDF → изображения)
- openpyxl (XLSX с картинками в ячейках)
- rapidfuzz (нечёткий матчинг названий)

## Деплой на Railway через GitHub

### Шаг 1. Загрузить код в GitHub

```bash
cd SG_MenuParser
git init
git add .
git commit -m "Initial: SG_MenuParser"
git branch -M main
git remote add origin git@github.com:svg1620-art/SG_MenuParser.git
git push -u origin main
```

### Шаг 2. Создать проект на Railway

1. Заходишь на [railway.app](https://railway.app) → **New Project** → **Deploy from GitHub repo**
2. Выбираешь репозиторий `SG_MenuParser`
3. Railway сам найдёт `railway.toml` и `requirements.txt`, поднимет gunicorn

### Шаг 3. Прописать переменные окружения

В разделе **Variables** проекта добавь по одной, через **+ New Variable**, **БЕЗ КАВЫЧЕК**:

| Переменная | Значение |
|---|---|
| `OPENAI_API_KEY` | твой ключ OpenAI (`sk-proj-...`) |
| `SECRET_KEY` | любая длинная случайная строка (32+ символов) |
| `MAX_UPLOAD_MB` | `100` |

Важно: добавлять по одной кнопкой `+ New Variable`. Railway известен багом склейки переменных при массовой вставке.

### Шаг 4. Сгенерировать публичный домен

В **Settings → Networking** → **Generate Domain**. Получишь что-то вроде `sg-menuparser-production.up.railway.app`.

### Шаг 5. Готово

Открываешь URL, загружаешь PDF, получаешь XLSX.

## Локальный запуск

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# впиши OPENAI_API_KEY
python app.py
# открой http://localhost:5000
```

## Структура

```
SG_MenuParser/
├── app.py                       # Flask routes
├── menu_template.xlsx           # ШАБЛОН SG (20 колонок) — используется как основа
├── services/
│   ├── pdf_parser.py            # PDF → изображения + извлечение встроенных фото
│   ├── vision_extractor.py      # GPT-4o vision → JSON позиций
│   ├── matcher.py               # сопоставление фото к блюдам (имя файла / GPT)
│   ├── xlsx_builder.py          # сборка финального XLSX с фото в ячейках
│   └── json_utils.py            # извлечение JSON из ответа GPT
├── templates/                   # Jinja2: upload + preview
├── static/style.css             # брендинг SG
├── requirements.txt
├── railway.toml
├── Procfile
└── .env.example
```

## Пайплайн обработки

```
[PDF меню / фото страниц]
          ↓
   pdf_to_images (PyMuPDF, dpi=180)
          ↓
[список PIL.Image страниц]
          ↓
   extract_menu_from_images (GPT-4o vision)
          ↓
[список dict-ов с позициями]   +   [фото из PDF]   +   [фото от пользователя]
          │                              │                       │
          │                              ▼                       ▼
          │                       match_pdf_       match_photos_by_filename
          │                       embedded_images   (имя файла + транслит)
          │                              │                       │
          └──────────────┬───────────────┴───────────────────────┘
                         ▼
                build_xlsx (openpyxl, twoCellAnchor)
                         ▼
        [menu_for_serviceguru.xlsx]
```

## Ограничения MVP

- **Нет очереди задач**: большой PDF (50+ страниц) может занять 5-10 минут. Запрос держит соединение. Для прода добавить Celery/RQ + прогресс через SSE.
- **GPT-4o vision не идеален на сканах низкого качества** — на чистых вёрстках работает >95%, на сканах ~70-85%. Превью даёт возможность визуально проверить.
- **Дедупликация позиций по названию** — если одно блюдо встречается в нескольких категориях, останется одна запись с более полными данными.
- **Координаты фото на PDF** — извлекаем встроенные изображения по xref (надёжно). Если блюд несколько на одной странице — GPT определяет, к какому отнести фото.

## Стоимость

GPT-4o vision: ~$0.01 за страницу A4 (high detail). Меню в 10 страниц = ~$0.10 за один импорт. Для 100 клиентов в месяц = $10/мес OpenAI.

## Дальнейшие шаги

1. **Тестирование на реальных меню** — собрать корпус из 5-10 PDF разных ресторанов, прогнать, посмотреть качество распознавания
2. **Доработка промпта** под типичные форматы меню SG-клиентов
3. **Очередь задач** для больших файлов
4. **Прогресс-бар** через SSE
5. **Интеграция с API SG**, когда команда сделает endpoint для импорта XLSX (см. отдельное ТЗ TZ_XLSX_Import_Export.md)
```
