"""
Управление фоновыми задачами обработки меню.

Зачем: обработка PDF занимает минуты (GPT-4o на каждую страницу + паузы).
Синхронный запрос висел бы и мог оборваться по таймауту. Здесь работа уходит
в фоновый поток, а фронт опрашивает прогресс через /progress/<job_id>.

Хранилище в памяти (dict) — для MVP с одним-двумя одновременными
пользователями достаточно. Для масштабирования заменить на Redis.
"""
import threading
import time
import traceback


# job_id -> состояние
_jobs = {}
_lock = threading.Lock()


def create_job(job_id):
    """Регистрирует новую задачу в статусе 'queued'."""
    with _lock:
        _jobs[job_id] = {
            'status': 'queued',      # queued | running | done | error
            'stage': 'Подготовка',   # человекочитаемая стадия
            'current': 0,            # текущая страница
            'total': 0,              # всего страниц
            'items_count': 0,
            'photos_count': 0,
            'error': None,
            'started_at': time.time(),
        }


def update_job(job_id, **kwargs):
    """Обновляет поля задачи (стадия, прогресс и т.п.)."""
    with _lock:
        if job_id in _jobs:
            _jobs[job_id].update(kwargs)


def get_job(job_id):
    """Возвращает копию состояния задачи или None."""
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def run_in_background(job_id, target_fn, *args, **kwargs):
    """
    Запускает target_fn в отдельном потоке.
    target_fn должна принимать (job_id, *args) и сама звать update_job.
    """
    def _wrapper():
        try:
            update_job(job_id, status='running')
            target_fn(job_id, *args, **kwargs)
            update_job(job_id, status='done', stage='Готово')
        except Exception as e:
            traceback.print_exc()
            update_job(job_id, status='error', error=str(e),
                       stage='Ошибка')

    t = threading.Thread(target=_wrapper, daemon=True)
    t.start()
    return t


def cleanup_old_jobs(max_age_seconds=3600):
    """Удаляет задачи старше часа — чтобы словарь не рос бесконечно."""
    now = time.time()
    with _lock:
        stale = [jid for jid, j in _jobs.items()
                 if now - j.get('started_at', now) > max_age_seconds]
        for jid in stale:
            del _jobs[jid]
