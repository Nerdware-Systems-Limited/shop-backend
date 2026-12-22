"""
Admin plumbing for background import / export (products, categories, brands, orders, shipping).

Replaces django-import-export's synchronous screens with:
  * an export builder (format, scope: all / current filters / selected rows, column picker)
  * an import wizard (upload -> optional dry run -> confirm) with error policy
  * a live job page (progress, ETA, totals, row errors, downloads, cancel)
  * a history page and blank-template downloads
Everything heavy happens in Celery (``products.tasks.run_product_transfer``).
"""
import logging
from pathlib import Path

import tablib
from django import forms
from django.contrib import admin, messages
from django.contrib.admin.options import IncorrectLookupParameters
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import ProductTransferJob
from .transfer_registry import DEFAULT_KEY, get_config
from .transfers import FORMATS, MAX_UPLOAD_BYTES, get_format, live_progress

logger = logging.getLogger(__name__)

FORMAT_CHOICES = [('xlsx', 'Excel (.xlsx)'), ('csv', 'CSV (.csv)'), ('json', 'JSON (.json)')]
TEMPLATE_DIR = 'admin/transfers/'

def _grouped_fields(config):
    available = list(config.resource_class().get_export_order())
    seen, groups = set(), []
    for title, names in config.field_groups:
        cols = [n for n in names if n in available]
        seen.update(cols)
        if cols:
            groups.append((title, cols))
    rest = [n for n in available if n not in seen]
    if rest:
        groups.append(('Other' if groups else 'Columns', rest))
    return groups


class ExportForm(forms.Form):
    file_format = forms.ChoiceField(choices=FORMAT_CHOICES, initial='xlsx')
    scope = forms.ChoiceField(choices=[('all', 'all'), ('filtered', 'filtered'), ('selected', 'selected')])
    fields = forms.MultipleChoiceField(required=False)

    def __init__(self, config, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['fields'].choices = [(n, n) for n in config.resource_class().get_export_order()]


class ImportForm(forms.Form):
    file = forms.FileField()
    on_error = forms.ChoiceField(choices=[('skip', 'skip'), ('abort', 'abort')], initial='skip')
    dry_run = forms.BooleanField(required=False, initial=True)
    skip_images = forms.BooleanField(required=False)

    def clean_file(self):
        f = self.cleaned_data['file']
        ext = Path(f.name).suffix.lower().lstrip('.')
        if ext not in FORMATS:
            raise forms.ValidationError(f'Unsupported file type ".{ext}". Use .xlsx, .csv or .json.')
        if f.size > MAX_UPLOAD_BYTES:
            raise forms.ValidationError(f'File is {f.size / 1048576:.1f} MB; the limit is {MAX_UPLOAD_BYTES // 1048576} MB.')
        if f.size == 0:
            raise forms.ValidationError('The file is empty.')
        return f


def _humanize(seconds):
    seconds = int(max(0, seconds))
    if seconds < 60:
        return f'{seconds}s'
    m, s = divmod(seconds, 60)
    if m < 60:
        return f'{m}m {s:02d}s'
    h, m = divmod(m, 60)
    return f'{h}h {m:02d}m'


def job_payload(job):
    """JSON-safe snapshot of a job for the polling page, merged with not-yet-committed live progress."""
    if job.is_active:
        for k, v in live_progress(job.pk).items():
            setattr(job, k, v)
    elapsed = job.duration.total_seconds() if job.duration else 0
    rate = job.processed_rows / elapsed if elapsed > 1 and job.processed_rows else 0
    remaining = job.total_rows - job.processed_rows
    eta = _humanize(remaining / rate) if job.status == job.STATUS_RUNNING and rate else ''
    return {
        'id': job.pk, 'kind': job.kind, 'status': job.status, 'status_label': job.get_status_display(),
        'active': job.is_active, 'dry_run': job.dry_run, 'percent': job.percent,
        'processed': job.processed_rows, 'total': job.total_rows,
        'totals': job.totals or {}, 'error_count': job.error_count, 'errors': (job.errors or [])[:100],
        'message': job.message, 'elapsed': _humanize(elapsed) if job.started_at else '',
        'rate': round(rate, 1), 'eta': eta,
        'has_result': bool(job.result_file), 'has_source': bool(job.source_file),
        'can_confirm': job.kind == job.KIND_IMPORT and job.dry_run and job.status == job.STATUS_SUCCESS
                       and bool(job.source_file),
    }


def method_post(view):
    """POST-only view (works on bound methods, unlike the bare decorator on a function-with-self)."""
    def wrapper(self, request, *a, **kw):
        return require_POST(lambda r, *aa, **kk: view(self, r, *aa, **kk))(request, *a, **kw)
    wrapper.__name__ = view.__name__
    return wrapper


class TransferAdminMixin:
    """Mix into a ModelAdmin (before admin.ModelAdmin) whose model is registered in ``transfer_registry``."""

    change_list_template = TEMPLATE_DIR + 'change_list.html'

    @property
    def transfer_config(self):
        return get_config(self.model._meta.label_lower)

    def _jobs(self):
        """This model's jobs only, so permission on one model never exposes another's files."""
        key = self.model._meta.label_lower
        match = Q(options__model=key)
        if key == DEFAULT_KEY:
            match |= Q(options__model__isnull=True)
        return ProductTransferJob.objects.filter(match)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if self.has_export_permission(request):
            name = 'export_selected_in_background'
            description = f'Export selected {self.transfer_config.noun} (background)'
            actions[name] = (type(self).export_selected_in_background, name, description)
        return actions

    # ── permissions ──────────────────────────────────────────────────────────
    def has_export_permission(self, request):
        return self.has_view_permission(request)

    def has_import_permission(self, request):
        return self.transfer_config.can_import and self.has_add_permission(request) and self.has_change_permission(request)

    def _ctx(self, request, title, **extra):
        ctx = dict(
            self.admin_site.each_context(request), opts=self.model._meta, title=title,
            can_import=self.has_import_permission(request), can_export=self.has_export_permission(request),
            noun=self.transfer_config.noun, config=self.transfer_config,
            list_url=self._url('changelist'), history_url=self._url('transfers'),
            export_url=self._url('transfer_export'),
            import_url=self._url('transfer_import') if self.transfer_config.can_import else '',
        )
        ctx.update(extra)
        return ctx

    # ── urls ─────────────────────────────────────────────────────────────────
    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        wrap = self.admin_site.admin_view
        extra = [
            path('transfer/', wrap(self.transfer_history_view), name='%s_%s_transfers' % info),
            path('transfer/export/', wrap(self.transfer_export_view), name='%s_%s_transfer_export' % info),
            path('transfer/import/', wrap(self.transfer_import_view), name='%s_%s_transfer_import' % info),
            path('transfer/template/<str:fmt>/', wrap(self.transfer_template_view),
                 name='%s_%s_transfer_template' % info),
            path('transfer/<int:pk>/', wrap(self.transfer_job_view), name='%s_%s_transfer_job' % info),
            path('transfer/<int:pk>/status/', wrap(self.transfer_status_view),
                 name='%s_%s_transfer_status' % info),
            path('transfer/<int:pk>/download/<str:which>/', wrap(self.transfer_download_view),
                 name='%s_%s_transfer_download' % info),
            path('transfer/<int:pk>/cancel/', wrap(self.transfer_cancel_view),
                 name='%s_%s_transfer_cancel' % info),
            path('transfer/<int:pk>/confirm/', wrap(self.transfer_confirm_view),
                 name='%s_%s_transfer_confirm' % info),
        ]
        return extra + super().get_urls()

    def _url(self, name, *args):
        return reverse(f'admin:{self.model._meta.app_label}_{self.model._meta.model_name}_{name}', args=args)

    # ── changelist integration ───────────────────────────────────────────────
    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context.update(
            can_import=self.has_import_permission(request), can_export=self.has_export_permission(request),
            transfer_active=self._jobs().filter(status__in=ProductTransferJob.ACTIVE_STATUSES).count(),
            transfer_export_url=self._url('transfer_export'), transfer_import_url=self._url('transfer_import'),
            transfer_history_url=self._url('transfers'),
        )
        return super().changelist_view(request, extra_context=extra_context)

    def export_selected_in_background(self, request, queryset):
        ids = ','.join(str(pk) for pk in queryset.values_list('pk', flat=True)[:50000])
        return HttpResponseRedirect(f'{self._url("transfer_export")}?scope=selected&ids={ids}')

    # ── dispatch helper ──────────────────────────────────────────────────────
    def _enqueue(self, request, job):
        from .tasks import run_product_transfer

        def send():
            try:
                res = run_product_transfer.apply_async(args=[job.pk], retry=False)
                ProductTransferJob.objects.filter(pk=job.pk).update(celery_task_id=res.id or '')
            except Exception as exc:  # broker down
                logger.exception('Could not queue transfer job %s', job.pk)
                ProductTransferJob.objects.filter(pk=job.pk).update(
                    status=ProductTransferJob.STATUS_FAILED, finished_at=timezone.now(),
                    message=f'Could not reach the task queue ({type(exc).__name__}). Is Redis/Celery running?')

        transaction.on_commit(send)

    def _new_job(self, request, **kw):
        user = request.user
        kw['options'] = {**(kw.get('options') or {}), 'model': self.model._meta.label_lower}
        return ProductTransferJob.objects.create(
            created_by=user, created_by_name=(user.get_full_name() or user.get_username())[:150], **kw)

    # ── export ───────────────────────────────────────────────────────────────
    def _filtered_ids(self, request):
        """Ids matching the changelist's current filters/search – replayed from the querystring."""
        params = request.GET.copy()
        for k in ('scope', 'ids', '?', ''):
            params.pop(k, None)
        original = request.GET
        request.GET = params
        try:
            cl = self.get_changelist_instance(request)
            return list(cl.get_queryset(request).values_list('pk', flat=True)), bool(params)
        except IncorrectLookupParameters:  # stale/hand-edited filter in the URL: fall back to "no filters"
            request.GET = original.__class__()
            return list(self.model.objects.values_list('pk', flat=True)), False
        finally:
            request.GET = original

    def transfer_export_view(self, request):
        if not self.has_export_permission(request):
            raise PermissionDenied
        config = self.transfer_config
        groups = _grouped_fields(config)
        selected_ids = [int(x) for x in request.GET.get('ids', '').split(',') if x.strip().isdigit()]
        filtered_ids, has_filters = self._filtered_ids(request)
        total_all = self.model.objects.count()

        if request.method == 'POST':
            form = ExportForm(config, request.POST)
            if form.is_valid():
                scope = form.cleaned_data['scope']
                ids = None
                if scope == 'selected':
                    ids = selected_ids
                elif scope == 'filtered':
                    ids = filtered_ids
                if scope != 'all' and not ids:
                    messages.error(request, 'Nothing to export for that scope.')
                else:
                    job = self._new_job(
                        request, kind=ProductTransferJob.KIND_EXPORT, file_format=form.cleaned_data['file_format'],
                        options={'fields': form.cleaned_data['fields'], 'ids': ids, 'scope': scope})
                    self._enqueue(request, job)
                    messages.success(request, 'Export queued – you can leave this page, it keeps running.')
                    return redirect(self._url('transfer_job', job.pk))
            else:
                messages.error(request, 'Please check the export options.')

        default_scope = request.GET.get('scope') or ('filtered' if has_filters else 'all')
        if default_scope == 'selected' and not selected_ids:
            default_scope = 'all'
        return TemplateResponse(request, TEMPLATE_DIR + 'transfer_export.html', self._ctx(
            request, f'Export {config.noun}', groups=groups, formats=FORMAT_CHOICES, default_scope=default_scope,
            counts={'all': total_all, 'filtered': len(filtered_ids), 'selected': len(selected_ids)},
            has_filters=has_filters, selected_ids=','.join(map(str, selected_ids)),
            querystring=request.GET.urlencode()))

    # ── import ───────────────────────────────────────────────────────────────
    def transfer_import_view(self, request):
        if not self.has_import_permission(request):
            raise PermissionDenied
        config = self.transfer_config
        active = self._jobs().filter(
            kind=ProductTransferJob.KIND_IMPORT, status__in=ProductTransferJob.ACTIVE_STATUSES).first()
        form = ImportForm()
        if request.method == 'POST':
            form = ImportForm(request.POST, request.FILES)
            if active:
                messages.error(request, f'Import #{active.pk} is still running – wait for it to finish first.')
            elif form.is_valid():
                upload = form.cleaned_data['file']
                job = self._new_job(
                    request, kind=ProductTransferJob.KIND_IMPORT, original_name=upload.name[:255],
                    file_format=Path(upload.name).suffix.lower().lstrip('.'),
                    dry_run=form.cleaned_data['dry_run'],
                    options={'on_error': form.cleaned_data['on_error'],
                             'skip_images': form.cleaned_data['skip_images']})
                job.source_file.save(Path(upload.name).name, upload, save=True)
                self._enqueue(request, job)
                messages.success(request, 'Import queued – validating in the background.'
                                 if job.dry_run else 'Import queued.')
                return redirect(self._url('transfer_job', job.pk))
        return TemplateResponse(request, TEMPLATE_DIR + 'transfer_import.html', self._ctx(
            request, f'Import {config.noun}', form=form, max_mb=MAX_UPLOAD_BYTES // 1048576,
            active_job=active, active_job_url=self._url('transfer_job', active.pk) if active else '',
            template_urls=[(self._url('transfer_template', v), label) for v, label in FORMAT_CHOICES],
            columns=list(config.resource_class().get_export_order())))

    def transfer_template_view(self, request, fmt):
        if not self.has_import_permission(request):
            raise PermissionDenied
        if fmt not in FORMATS:
            raise Http404
        config = self.transfer_config
        resource = config.resource_class()
        ds = tablib.Dataset(headers=resource.get_export_headers())
        # one worked example row so people see the expected shapes
        ds.append([config.example.get(h, '') for h in ds.headers])
        fobj = get_format(fmt)
        data = fobj.export_data(ds)
        if isinstance(data, str):
            data = data.encode('utf-8-sig' if fmt == 'csv' else 'utf-8')
        resp = HttpResponse(data, content_type=fobj.get_content_type())
        resp['Content-Disposition'] = f'attachment; filename="{config.noun.replace(" ", "-")}-import-template.{fmt}"'
        return resp

    # ── job pages ────────────────────────────────────────────────────────────
    def _job(self, request, pk):
        if not self.has_view_permission(request):
            raise PermissionDenied
        return get_object_or_404(self._jobs(), pk=pk)

    def transfer_job_view(self, request, pk):
        job = self._job(request, pk)
        return TemplateResponse(request, TEMPLATE_DIR + 'transfer_job.html', self._ctx(
            request, f'{job.get_kind_display()} #{job.pk}', job=job, payload=job_payload(job),
            status_url=self._url('transfer_status', job.pk), cancel_url=self._url('transfer_cancel', job.pk),
            confirm_url=self._url('transfer_confirm', job.pk),
            parent_url=self._url('transfer_job', job.parent_id) if job.parent_id else '',
            result_url=self._url('transfer_download', job.pk, 'result'),
            source_url=self._url('transfer_download', job.pk, 'source')))

    def transfer_status_view(self, request, pk):
        return JsonResponse(job_payload(self._job(request, pk)))

    def transfer_history_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        jobs = self._jobs()[:100]
        return TemplateResponse(request, TEMPLATE_DIR + 'transfer_history.html', self._ctx(
            request, 'Import & export history',
            jobs=[(j, self._url('transfer_job', j.pk)) for j in jobs],
            has_active=any(j.is_active for j in jobs)))

    def transfer_download_view(self, request, pk, which):
        job = self._job(request, pk)
        if which == 'source':
            f, name = job.source_file, job.original_name or 'upload'
        elif which == 'result':
            f, name = job.result_file, Path(job.result_file.name).name if job.result_file else ''
        else:
            raise Http404
        if not f or not f.storage.exists(f.name):
            raise Http404('File no longer available (files are purged after a few days).')
        return FileResponse(f.open('rb'), as_attachment=True, filename=name)

    @method_post
    def transfer_cancel_view(self, request, pk):
        job = self._job(request, pk)
        if not (self.has_change_permission(request) and job.is_active):
            raise PermissionDenied
        ProductTransferJob.objects.filter(pk=job.pk).update(
            status=ProductTransferJob.STATUS_CANCELLED, finished_at=timezone.now(),
            message='Cancelled by ' + (request.user.get_username()))
        if job.celery_task_id:
            try:
                from backend.celery import app
                app.control.revoke(job.celery_task_id)  # not terminate: the task stops itself at the next chunk
            except Exception:
                logger.debug('revoke failed', exc_info=True)
        messages.warning(request, 'Cancellation requested.')
        return redirect(self._url('transfer_job', job.pk))

    @method_post
    def transfer_confirm_view(self, request, pk):
        """Turn a successful dry run into the real import, reusing the already-uploaded file."""
        dry = self._job(request, pk)
        if not (self.has_import_permission(request) and dry.dry_run and dry.kind == dry.KIND_IMPORT
                and dry.status == dry.STATUS_SUCCESS and dry.source_file):
            raise PermissionDenied
        if self._jobs().filter(kind=dry.KIND_IMPORT, status__in=ProductTransferJob.ACTIVE_STATUSES).exists():
            messages.error(request, 'Another import is still running.')
            return redirect(self._url('transfer_job', dry.pk))
        job = self._new_job(request, kind=dry.KIND_IMPORT, original_name=dry.original_name,
                            file_format=dry.file_format, dry_run=False, options=dry.options, parent=dry)
        job.source_file.name = dry.source_file.name  # same stored file, no second upload
        job.save(update_fields=['source_file'])
        self._enqueue(request, job)
        messages.success(request, 'Import confirmed and queued.')
        return redirect(self._url('transfer_job', job.pk))
