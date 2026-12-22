"""
Background import / export engine for any model in ``transfer_registry``.

The Celery tasks in ``products.tasks`` are thin wrappers around ``run_export`` / ``run_import`` so the
logic can be unit-tested (and run eagerly) without a worker.  Progress, totals and row errors are written
to a ``ProductTransferJob`` after every chunk, which is what the admin progress page polls.
"""
import csv
import io
import logging
from pathlib import Path

import tablib
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.cache import cache
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone
from import_export.formats import base_formats
from import_export.results import RowResult

from .transfer_registry import get_config

logger = logging.getLogger(__name__)

FORMATS = {'csv': base_formats.CSV, 'xlsx': base_formats.XLSX, 'json': base_formats.JSON}
EXPORT_CHUNK = 500
IMPORT_CHUNK = 100
MAX_STORED_ERRORS = 500
MAX_UPLOAD_BYTES = getattr(settings, 'PRODUCT_TRANSFER_MAX_UPLOAD_MB', 25) * 1024 * 1024
RETENTION_DAYS = getattr(settings, 'PRODUCT_TRANSFER_RETENTION_DAYS', 7)


class JobCancelled(Exception):
    pass


def transfer_storage():
    """Private (never served by the web server) storage for uploads and results; shared by web + worker."""
    root = getattr(settings, 'PRODUCT_TRANSFER_DIR', Path(settings.BASE_DIR) / 'var' / 'product_transfers')
    return FileSystemStorage(location=str(root), base_url=None)


def get_format(name):
    cls = FORMATS.get((name or '').lower())
    if cls is None:
        raise ValueError(f'Unsupported format: {name!r}')
    return cls()


PROGRESS_KEY = 'product-transfer-progress:{}'
PROGRESS_FIELDS = ('processed_rows', 'total_rows', 'totals', 'errors', 'error_count')


def live_progress(job_id):
    """Progress written by a running job that hasn't hit the database yet (see _flush)."""
    return cache.get(PROGRESS_KEY.format(job_id)) or {}


def _flush(job, **fields):
    """Persist progress.

    Dry-runs and all-or-nothing imports run inside one long transaction; writing the job row there would
    both hide progress from the polling page (uncommitted) and lock the row so "Cancel" would hang.
    So progress always goes to the cache, and to the DB only when we are not inside a transaction.
    """
    for k, v in fields.items():
        setattr(job, k, v)
    progress = {k: getattr(job, k) for k in PROGRESS_FIELDS}
    cache.set(PROGRESS_KEY.format(job.pk), progress, 3600)
    if not connection.in_atomic_block:
        job.save(update_fields=list(fields))


def _check_cancel(job):
    from .models import ProductTransferJob
    status = ProductTransferJob.objects.filter(pk=job.pk).values_list('status', flat=True).first()
    if status == ProductTransferJob.STATUS_CANCELLED:
        raise JobCancelled()


def job_config(job):
    return get_config((job.options or {}).get('model'))


def _notify(job):
    try:
        from notifications.models import AdminNotification
        ok = job.status == job.STATUS_SUCCESS
        label = job.get_kind_display().lower() + (' dry run' if job.dry_run else '')
        config = job_config(job)
        app_label, model_name = config.key.split('.')
        AdminNotification.objects.create(
            title=f'{config.noun.capitalize()} {label} {"finished" if ok else job.get_status_display().lower()}',
            message=job.message[:500] or f'Job #{job.pk}',
            notification_type=config.notification_type,
            priority='low' if ok else 'high',
            link=reverse(f'admin:{app_label}_{model_name}_transfer_job', args=[job.pk]),
        )
    except Exception:  # a notification must never fail the job
        logger.debug('Could not create transfer notification', exc_info=True)


# ─────────────────────────────────────────────────────────────────────────────
# EXPORT
# ─────────────────────────────────────────────────────────────────────────────

def run_export(job):
    from django.apps import apps

    opts = job.options or {}
    config = job_config(job)
    resource = config.resource_class()
    selected = [f for f in (opts.get('fields') or []) if f in resource.fields] or None

    qs = apps.get_model(config.key).objects.order_by('pk')
    if config.select_related:
        qs = qs.select_related(*config.select_related)
    if config.prefetch_related:
        qs = qs.prefetch_related(*config.prefetch_related)
    ids = opts.get('ids')
    if ids is not None:
        qs = qs.filter(pk__in=ids)
        pks = sorted(ids)
    else:
        pks = list(qs.values_list('pk', flat=True))

    _flush(job, total_rows=len(pks), processed_rows=0)

    dataset = None
    for start in range(0, len(pks), EXPORT_CHUNK):
        _check_cancel(job)
        chunk = qs.filter(pk__in=pks[start:start + EXPORT_CHUNK])
        part = resource.export(queryset=chunk, export_fields=selected)
        if dataset is None:
            dataset = part
        else:
            for row in part:
                dataset.append(row)
        _flush(job, processed_rows=min(start + EXPORT_CHUNK, len(pks)))

    if dataset is None:  # nothing matched – still give a valid file with headers
        dataset = tablib.Dataset(headers=resource.get_export_headers(selected_fields=selected))

    fmt = get_format(job.file_format)
    payload = fmt.export_data(dataset)
    if isinstance(payload, str):
        payload = payload.encode('utf-8-sig' if job.file_format == 'csv' else 'utf-8')
    stamp = timezone.localtime().strftime('%Y%m%d-%H%M%S')
    job.result_file.save(f'{config.noun.replace(" ", "-")}-{stamp}.{job.file_format}', ContentFile(payload), save=False)
    return {'exported': len(pks)}, f'Exported {len(pks):,} {config.noun} to {job.file_format.upper()}.'


# ─────────────────────────────────────────────────────────────────────────────
# IMPORT
# ─────────────────────────────────────────────────────────────────────────────

def _load_dataset(job):
    fmt = get_format(job.file_format)
    with job.source_file.open('rb') as fh:
        raw = fh.read()
    if fmt.is_binary():
        return fmt.create_dataset(raw)
    text = raw.decode('utf-8-sig', errors='replace')
    return fmt.create_dataset(text)


def _friendly(exc):
    """Short, human message for a row failure (drops DB 'DETAIL:' dumps and decimal internals)."""
    text = str(exc)
    if 'ConversionSyntax' in text or 'InvalidOperation' in text:
        return 'Not a valid number'
    first = text.splitlines()[0] if text else type(exc).__name__
    if 'violates not-null constraint' in first:
        col = first.split('"')[1] if first.count('"') >= 2 else 'a required column'
        return f'Missing required value for {col.replace("_id", "")}'
    if 'duplicate key' in first:
        return 'Duplicate value (already used by another record)'
    return first[:300]


def _row_errors(result, offset):
    """Flatten a Result's row failures into [{row, field, message}] (row = spreadsheet row, header is row 1)."""
    found = []
    for err_row in result.error_rows:
        for e in err_row.errors:
            found.append({'row': offset + err_row.number + 1, 'field': '', 'message': _friendly(e.error)})
    for inv in result.invalid_rows:
        for field, msgs in inv.error_dict.items():
            found.append({'row': offset + inv.number + 1,
                          'field': '' if field == '__all__' else field,
                          'message': '; '.join(str(m) for m in msgs)[:300]})
    for base in result.base_errors:
        found.append({'row': 0, 'field': '', 'message': str(base.error)[:300]})
    return found


def _import_chunk(resource, headers, rows, offset):
    """Import ``rows``; if the chunk blew up, retry row-by-row so one bad row can't take 99 good ones with it."""
    chunk = tablib.Dataset(*rows, headers=headers)
    result = resource.import_data(chunk, dry_run=False, use_transactions=True, raise_errors=False)
    if not result.has_errors():
        return dict(result.totals), _row_errors(result, offset)

    totals = {k: 0 for k in result.totals}
    errors = []
    for i, row in enumerate(rows):
        single = resource.import_data(tablib.Dataset(row, headers=headers), dry_run=False,
                                      use_transactions=True, raise_errors=False)
        for k, v in single.totals.items():
            totals[k] += v
        errors.extend(_row_errors(single, offset + i))
    return totals, errors


def _error_report(headers, rows_by_number, errors):
    """CSV of just the failed rows + the reason, ready to fix and re-upload."""
    by_row = {}
    for e in errors:
        by_row.setdefault(e['row'], []).append((f"{e['field']}: " if e['field'] else '') + e['message'])
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(headers) + ['import_error'])
    for rownum in sorted(by_row):
        values = rows_by_number.get(rownum)
        if values is not None:
            writer.writerow([('' if v is None else v) for v in values] + [' | '.join(by_row[rownum])])
    return buf.getvalue().encode('utf-8-sig')


def run_import(job):
    config = job_config(job)
    if not config.can_import:
        raise ValueError(f'Importing {config.noun} is not supported.')
    opts = job.options or {}
    on_error = opts.get('on_error', 'skip')  # 'skip' bad rows | 'abort' and roll everything back
    dataset = _load_dataset(job)
    headers = list(dataset.headers or [])
    if not headers:
        raise ValueError('The file has no header row.')
    if config.header_aliases:  # hand-written sheets: "Car Name" -> "car"
        normalised = [str(h or '').strip().lower().replace(' ', '_') for h in headers]
        headers = [config.header_aliases.get(h, h) for h in normalised]
        if len(set(headers)) != len(headers):
            raise ValueError('Two columns mean the same thing: ' + ', '.join(headers))
    present = {str(h).lower() for h in headers}
    for alternatives in config.required_columns:
        if not present.intersection(alternatives):
            wanted = ' or '.join(f"'{c}'" for c in alternatives)
            raise ValueError(f'The file must contain a {wanted} column – it is used to match existing records.')

    rows = [tuple(r) for r in dataset]
    total = len(rows)
    _flush(job, total_rows=total, processed_rows=0)

    resource = config.resource_class()
    resource.skip_images = job.dry_run or bool(opts.get('skip_images'))

    totals = {}
    errors = []          # capped copy shown on the job page
    every_error = []     # complete list, used for the failed-rows file
    all_error_count = 0

    atomic_scope = job.dry_run or on_error == 'abort'
    ctx = transaction.atomic() if atomic_scope else _null_ctx()
    with ctx:
        for start in range(0, total, IMPORT_CHUNK):
            _check_cancel(job)
            chunk_totals, chunk_errors = _import_chunk(resource, headers, rows[start:start + IMPORT_CHUNK], start)
            for k, v in chunk_totals.items():
                totals[k] = totals.get(k, 0) + v
            all_error_count += len(chunk_errors)
            every_error.extend(chunk_errors)
            errors.extend(chunk_errors[:max(0, MAX_STORED_ERRORS - len(errors))])
            _flush(job, processed_rows=min(start + IMPORT_CHUNK, total), totals=totals,
                   errors=errors, error_count=all_error_count)
        if atomic_scope and (job.dry_run or all_error_count):
            transaction.set_rollback(True)

    if every_error:
        rows_by_number = {i + 2: r for i, r in enumerate(rows)}  # spreadsheet row numbers (header = row 1)
        job.result_file.save('failed-rows.csv', ContentFile(_error_report(headers, rows_by_number, every_error)),
                             save=False)

    changed = totals.get('new', 0) + totals.get('update', 0)
    if job.dry_run:
        msg = (f'Dry run: {totals.get("new", 0):,} would be created, {totals.get("update", 0):,} updated, '
               f'{totals.get("skip", 0):,} unchanged, {all_error_count:,} problem row(s). Nothing was saved.')
    elif on_error == 'abort' and all_error_count:
        msg = f'Import aborted and rolled back: {all_error_count:,} problem row(s). Nothing was saved.'
    else:
        msg = (f'Imported: {totals.get("new", 0):,} created, {changed - totals.get("new", 0):,} updated, '
               f'{totals.get("skip", 0):,} unchanged, {all_error_count:,} skipped with errors.')
    return totals, msg


class _null_ctx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Entry point shared by both tasks
# ─────────────────────────────────────────────────────────────────────────────

def execute_job(job_id, task_id=''):
    from .models import ProductTransferJob

    job = ProductTransferJob.objects.get(pk=job_id)
    if job.status == job.STATUS_CANCELLED:
        return job
    _flush(job, status=job.STATUS_RUNNING, started_at=timezone.now(), celery_task_id=task_id or job.celery_task_id)
    try:
        runner = run_export if job.kind == job.KIND_EXPORT else run_import
        totals, message = runner(job)
        aborted = (job.kind == job.KIND_IMPORT and not job.dry_run
                   and (job.options or {}).get('on_error') == 'abort' and job.error_count)
        job.status = job.STATUS_FAILED if aborted else job.STATUS_SUCCESS
        job.message = message
        if job.kind == job.KIND_EXPORT:
            job.totals = totals
    except JobCancelled:
        job.status, job.message = job.STATUS_CANCELLED, 'Cancelled – no changes were saved for the unfinished part.'
    except Exception as exc:  # noqa: BLE001 – surface everything on the job page
        logger.exception('Transfer job %s failed', job_id)
        job.status = job.STATUS_FAILED
        job.message = f'{type(exc).__name__}: {exc}'[:500]
    job.finished_at = timezone.now()
    job.save()
    _notify(job)
    return job


def purge_old_jobs(days=None):
    """Delete finished jobs (and their files) older than the retention window."""
    from datetime import timedelta
    from .models import ProductTransferJob

    cutoff = timezone.now() - timedelta(days=days or RETENTION_DAYS)
    stale = ProductTransferJob.objects.filter(created_at__lt=cutoff).exclude(
        status__in=ProductTransferJob.ACTIVE_STATUSES)
    n = 0
    for job in stale:
        for f in (job.source_file, job.result_file):
            shared = f and ProductTransferJob.objects.exclude(pk=job.pk).filter(source_file=f.name).exists()
            if f and not shared:  # a confirmed import reuses its dry run's upload
                f.delete(save=False)
        job.delete()
        n += 1
    return n
