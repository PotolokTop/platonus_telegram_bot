"""Student materials and section downloads for the Platonus v7 interface."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import zipfile
from datetime import datetime
from urllib.parse import quote

import httpx
from telegram import InlineKeyboardButton

from .formatters import h
from .platonus import PlatonusError
from .student_utils import safe_filename
from .ui import button, keyboard


LIMIT = 45 * 1024 * 1024
SCHEMA = 5


def subject_key(subject):
    return hashlib.sha256(subject.encode('utf-8')).hexdigest()[:12]


def selected_period(fallback=None):
    raw = os.getenv('PLATONUS_UMKD_YEAR', str(fallback[0]) if fallback else '').strip()
    if not re.fullmatch(r'\d{4}(?:[-–]\d{4})?', raw):
        raise PlatonusError('УМКД: PLATONUS_UMKD_YEAR должен быть 2026 или 2026-2027.')
    years = re.split('[-–]', raw)
    year = int(years[0])
    if not 2000 <= year <= 2100 or (len(years) == 2 and int(years[1]) != year + 1):
        raise PlatonusError('УМКД: некорректный учебный год.')
    term = os.getenv('PLATONUS_UMKD_TERM', str(fallback[1]) if fallback else '').strip()
    if term not in {'1', '2'}:
        raise PlatonusError('УМКД: PLATONUS_UMKD_TERM должен быть 1 (осень) или 2 (весна).')
    return year, int(term)


def period_label(period):
    year, term = period
    season = 'осенний' if term == 1 else 'весенний'
    return f'{year}–{year+1} · {season} семестр ({term})'


def positive_id(value):
    if isinstance(value, bool):
        return 0
    try:
        text = str(value)
        return int(text) if text.isdigit() and int(text) > 0 else 0
    except (ValueError, TypeError):
        return 0


def file_key(item, period):
    raw = json.dumps([period, item['subject'], item['tutor'], item['umkd_id'],
                      item['kind'], item.get('file_id'), item.get('file_type_id')], ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def pdf_name(name):
    name = safe_filename(name)
    return name if name.lower().endswith('.pdf') else name + '.pdf'


def parse_records(payload, period):
    if not isinstance(payload, dict) or not isinstance(payload.get('records'), list):
        raise PlatonusError('УМКД v7: сервер не вернул список records. Возможно, изменился формат API.')
    result, seen = [], set()
    for row in payload['records']:
        if not isinstance(row, dict) or not isinstance(row.get('subjectName'), str) or not row['subjectName'].strip():
            raise PlatonusError('УМКД v7: запись без названия предмета.')
        # A subject without a compiled PDF is still visible and can have sections.
        encrypted = row.get('cryptFileId')
        file_id = encrypted if isinstance(encrypted, str) and encrypted.strip() else positive_id(row.get('fileId'))
        item = {'subject':row['subjectName'].strip(), 'tutor':str(row.get('tutorName') or ''),
                'umkd_id':positive_id(row.get('umkdID')), 'file_id':file_id,
                'numeric_file_id':positive_id(row.get('fileId')),
                'kind':'complete' if file_id else 'unpublished',
                'name':pdf_name(row.get('fileName') or 'УМКД — ' + row['subjectName']),
                'term':str(period[1])}
        item['id'] = file_key(item, period)
        if item['id'] not in seen:
            seen.add(item['id'])
            result.append(item)
    return result


def parse_sections(payload, record, period, language):
    if not isinstance(payload, list):
        raise PlatonusError('УМКД v7: сервер не вернул список разделов документа.')
    result, seen = [], set()
    for row in payload:
        if not isinstance(row, dict):
            raise PlatonusError('УМКД v7: некорректное описание раздела.')
        file_type = positive_id(row.get('fileTypeID')) or positive_id(row.get('id'))
        if not file_type:
            raise PlatonusError('УМКД v7: у раздела отсутствует идентификатор.')
        if file_type in seen:
            continue
        seen.add(file_type)
        name = row.get('name' + language) or row.get('nameru') or row.get('name') or f'Раздел {file_type}'
        item = {'subject':record['subject'], 'tutor':record['tutor'], 'umkd_id':record['umkd_id'],
                'kind':'section', 'file_type_id':file_type, 'name':pdf_name(name), 'term':str(period[1])}
        item['id'] = file_key(item, period)
        result.append(item)
    return result


async def _read_bytes(client, path, *, params=None, limit=LIMIT, document=True):
    """Read bounded bytes, retry expired login, follow only same-origin redirects."""
    base = httpx.URL(client.base_url)
    for attempt in range(2):
        await client.login(force=bool(attempt))
        url = base.join(path)
        request_params = params
        retry_auth = False
        try:
            for hop in range(4):
                async with client._client.stream('GET', url, params=request_params,
                    headers=client._auth_headers(), follow_redirects=False) as response:
                    if response.status_code in {401, 403} and attempt == 0:
                        retry_auth = True
                        break
                    if response.status_code in {301,302,303,307,308}:
                        location = response.headers.get('location')
                        if not location:
                            raise PlatonusError('УМКД: пустое перенаправление при скачивании.')
                        target = response.url.join(location)
                        if (target.scheme,target.host,target.port) != (base.scheme,base.host,base.port):
                            raise PlatonusError('УМКД: файл перенаправлен на другой сайт. Скачай его на сайте Platonus.')
                        url,request_params = target,None
                        continue
                    if response.status_code != 200:
                        raise PlatonusError(f'УМКД: скачивание не выполнено (HTTP {response.status_code}). Обнови /umkd.')
                    if positive_id(response.headers.get('content-length')) > limit:
                        raise PlatonusError('УМКД: файл превышает лимит размера 45 МБ.')
                    content_type = response.headers.get('content-type','').lower()
                    if 'text/html' in content_type or (document and 'application/json' in content_type):
                        raise PlatonusError('УМКД: получена страница входа или ошибка вместо файла.')
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > limit:
                            raise PlatonusError('УМКД: превышен лимит размера ответа.')
                        content.extend(chunk)
                    prefix = bytes(content[:1024]).lstrip(b'\xef\xbb\xbf \r\n\t').lower()
                    if not content or prefix.startswith((b'<!doctype html',b'<html',b'<script',b'{"error')):
                        raise PlatonusError('УМКД: файл пуст или сервер вернул ошибку.')
                    return bytes(content)
            if retry_auth:
                continue
            raise PlatonusError('УМКД: слишком много перенаправлений.')
        except httpx.HTTPError as exc:
            raise PlatonusError('УМКД: ошибка соединения при скачивании. Попробуй позже.') from exc
    raise PlatonusError('УМКД: не удалось подтвердить авторизацию.')


def _checked_file_id(value):
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    if (not isinstance(value, str) or not value.strip() or len(value) > 8192 or
            value in {'.', '..'} or '://' in value or any(ord(c) < 32 for c in value)):
        raise PlatonusError('УМКД: некорректный идентификатор скачивания.')
    return value.strip()


def _require_pdf(content):
    if b'%PDF-' not in content[:1024]:
        raise PlatonusError('УМКД: сервер вернул не PDF. Файл не отправлен.')
    return content


async def download_v7(client, item):
    """Use the same authenticated download routes as the student interface."""
    if item['kind'] == 'section':
        material = positive_id(item.get('umkd_id'))
        file_type = positive_id(item.get('file_type_id'))
        if not material or not file_type:
            raise PlatonusError('Параметры раздела УМКД некорректны. Обнови список.')
        content = await _read_bytes(client, '/downloadPdfUmkd', params={
            'umkdid': material, 'fileTypeID': file_type,
        })
        return _require_pdf(content)
    if item['kind'] != 'complete':
        raise PlatonusError('В выбранном семестре полный PDF этого предмета не опубликован.')
    primary = _checked_file_id(item['file_id'])
    candidates = [primary]
    numeric = positive_id(item.get('numeric_file_id'))
    if numeric and str(numeric) != primary:
        candidates.append(str(numeric))
    errors = []
    for file_id in candidates:
        try:
            content = await _read_bytes(client,
                '/rest/file/downloadFile/' + quote(file_id, safe='') + '/-1')
            return _require_pdf(content)
        except PlatonusError as exc:
            errors.append(str(exc))
    # Do not fall back to unauthenticated browser links. Give one useful
    # error instead of returning HTML or trying to ZIP the wrong responses.
    detail = errors[-1] if errors else 'Сервер не вернул файл.'
    raise PlatonusError('Не удалось получить полный PDF через файловый API. '
                        + detail + ' Нажми «Обновить» и попробуй снова.')


class MaterialsMixin:
    def _umkd_site(self):
        return InlineKeyboardButton('🌐 УМКД на сайте', url=self.config.platonus_base_url + '/v7/#/umkd/main')

    async def _umkd_period(self):
        if os.getenv("PLATONUS_UMKD_YEAR") and os.getenv("PLATONUS_UMKD_TERM"):
            return selected_period()
        cached = self.storage.json_get("umkd_academic_period") or {}
        if cached.get("day") == self._now().date().isoformat():
            return selected_period(cached["period"])
        try:
            period = await self.platonus.current_academic_period()
        except PlatonusError:
            if cached.get("period"):
                return selected_period(cached["period"])
            raise
        self.storage.json_set("umkd_academic_period", {
            "day": self._now().date().isoformat(), "period": period,
        })
        return selected_period(period)

    def _umkd_cache_key(self, period, suffix='records'):
        year, term = period
        return f'umkd_v7_{SCHEMA}:{year}:{term}:{self.config.language_code}:{suffix}'

    def _umkd_cached(self, key):
        cached = self.storage.json_get(key)
        if not isinstance(cached, dict) or cached.get('schema') != SCHEMA:
            return None
        try:
            if not isinstance(cached['items'], list):
                return None
            age = (self._now() - datetime.fromisoformat(cached['at'])).total_seconds()
        except (KeyError, ValueError, TypeError):
            return None
        return cached, 0 <= age < 600

    async def _umkd_load(self, key, loader, force=False):
        entry = self._umkd_cached(key)
        if entry and entry[1] and not force:
            return entry[0]['items'], f'Обновлено: {h(self._local_time(entry[0]["at"]))}'
        try:
            items = await loader()
        except PlatonusError:
            if not entry:
                raise
            return entry[0]['items'], (f'⚠️ Platonus недоступен: сохранённые данные от '
                                       f'{h(self._local_time(entry[0]["at"]))}. Они могут быть устаревшими.')
        at = self._now().isoformat()
        self.storage.json_set(key, {'schema':SCHEMA, 'at':at, 'items':items})
        return items, f'Обновлено: {h(self._local_time(at))}'

    async def _materials(self, force=False):
        period = await self._umkd_period()
        year, term = period
        language = self.config.language_code
        async def load():
            payload = await self.platonus._request_json('GET', f'/rest/umkd/studentRecords/{year}/{term}/{language}')
            return parse_records(payload, period)
        items, note = await self._umkd_load(self._umkd_cache_key(period), load, force)
        self._remember_subjects(item['subject'] for item in items)
        return items, note

    async def _material_documents(self, records, *, force=False):
        period = await self._umkd_period()
        language = self.config.language_code
        documents = {}
        warnings = []
        for record in records:
            if record['kind'] == 'complete':
                documents[record['id']] = record
            umkd_id = record['umkd_id']
            if not umkd_id:
                continue

            async def load_sections():
                payload = await self.platonus._request_json(
                    'GET', f'/rest/student/umkd/{umkd_id}/{language}',
                )
                return parse_sections(payload, record, period, language)

            key = self._umkd_cache_key(period, f'sections:{umkd_id}:{subject_key(record["subject"])}')
            try:
                sections, freshness = await self._umkd_load(key, load_sections, force)
            except PlatonusError:
                warnings.append(f'{record["subject"]}: разделы временно недоступны.')
                continue
            if freshness.startswith('⚠️'):
                warnings.append(f'{record["subject"]}: список разделов взят из копии.')
            documents.update((item['id'], item) for item in sections)
        return list(documents.values()), warnings

    async def _subject_documents(self, records, key):
        selected = [item for item in records if subject_key(item['subject']) == key]
        if not selected:
            raise PlatonusError('Предмет не найден в выбранном семестре. Обнови /umkd.')
        documents, notes = await self._material_documents(selected)
        return selected, documents, notes

    async def umkd(self, update, context):
        if await self._require_owner(update):
            await self._umkd_home(update, context)

    async def _umkd_home(self, update, context, page=0, force=False):
        await self._typing(update, context)
        try:
            records, freshness = await self._materials(force)
            label = period_label(await self._umkd_period())
        except PlatonusError as exc:
            return await self._reply(update, f'⚠️ {h(exc)}', keyboard([[self._umkd_site()]]))
        subjects = sorted({item['subject'] for item in records}, key=str.casefold)
        page = max(0, min(page, max(0,(len(subjects)-1)//10)))
        rows = [[button(f'📘 {s[:52]}', f'u:subject7:{subject_key(s)}:0')]
                for s in subjects[page*10:page*10+10]]
        nav = []
        if page:
            nav.append(button('⬅️', f'u:home:{page-1}'))
        if (page+1)*10 < len(subjects):
            nav.append(button('➡️', f'u:home:{page+1}'))
        if nav:
            rows.append(nav)
        rows.extend([[button('🔄 Обновить', 'u:refresh'), button('🎒 Меню', 'nav:menu')], [self._umkd_site()]])
        text = (f'📚 <b>УМКД · {h(label)}</b>\nПредметов: {len(subjects)}\n'
                + ('Выбери предмет. Внутри — полный УМКД и опубликованные разделы.' if subjects else
                   'В этом учебном году и семестре предметы не найдены.') + '\n\n' + freshness)
        await self._reply(update, text, keyboard(rows))

    async def materials_callback(self, update, context, parts):
        action = parts[1]
        if action in {'home', 'refresh'}:
            return await self._umkd_home(update, context, int(parts[2]) if action == 'home' else 0,
                                         force=action == 'refresh')
        if action not in {'subject7', 'file7', 'zip7'}:
            return await self._reply(update, 'Это кнопка старого раздела УМКД. Открой новый список: /umkd')
        key = parts[2]
        if not re.fullmatch('[0-9a-f]{12}', key):
            raise ValueError('Invalid subject callback')
        if action == 'file7' and not re.fullmatch('[0-9a-f]{20}', parts[3]):
            raise ValueError('Invalid file callback')
        page = int(parts[3]) if action == 'subject7' else 0
        try:
            await self._typing(update, context)
            records, freshness = await self._materials()
            selected, documents, notes = await self._subject_documents(records, key)
            if action == 'file7':
                item = next((item for item in documents if item['id'] == parts[3]), None)
                if not item:
                    raise PlatonusError('Документ больше не найден в выбранном семестре. Обнови /umkd.')
                content = await download_v7(self.platonus, item)
                return await context.bot.send_document(update.effective_chat.id, document=io.BytesIO(content),
                    filename=safe_filename(item['name']), caption=(item['subject'] + '\n' + item['name'])[:950])
            if action == 'zip7':
                return await self._umkd_zip(update, context, documents, notes)
            page = max(0, min(page, max(0,(len(documents)-1)//8)))
            lines = [f'📚 <b>{h(selected[0]["subject"])}</b>', h(period_label(await self._umkd_period())),
                     f'Файлов: {len(documents)}']
            tutors = sorted({item['tutor'] for item in selected if item['tutor']})
            if tutors:
                lines.append('Преподаватель: ' + h(', '.join(tutors)))
            rows = []
            for i, item in enumerate(documents[page*8:page*8+8], start=page*8+1):
                kind = 'Полный УМКД (PDF)' if item['kind'] == 'complete' else 'Раздел'
                lines.append(f'\n{i}. <b>{h(item["name"][:160])}</b>\n{kind}')
                rows.append([button(f'⬇️ {i}. {item["name"][:46]}', f'u:file7:{key}:{item["id"]}')])
            if not documents:
                lines.append('\nОпубликованные файлы не найдены.')
            nav = []
            if page:
                nav.append(button('⬅️', f'u:subject7:{key}:{page-1}'))
            if (page+1)*8 < len(documents):
                nav.append(button('➡️', f'u:subject7:{key}:{page+1}'))
            if nav:
                rows.append(nav)
            if documents:
                rows.append([button('📦 Скачать ZIP', f'u:zip7:{key}')])
            rows.extend([[button('📚 Предметы', 'u:home:0'), button('🔄 Обновить', 'u:refresh')], [self._umkd_site()]])
            await self._reply(update, '\n'.join(lines + [h(note) for note in notes] + ['', freshness]), keyboard(rows))
        except PlatonusError as exc:
            await self._reply(update, f'⚠️ {h(exc)}', keyboard([[self._umkd_site()]]))

    async def _umkd_zip(self, update, context, selected, warnings=()):
        if not selected:
            return await self._reply(update, 'Нет опубликованных файлов для скачивания.', keyboard([[self._umkd_site()]]))
        await self._reply(update, '📦 Собираю учебные материалы. Это может занять несколько минут.')
        year, term = await self._umkd_period()
        chat_id = update.effective_chat.id
        basename = ('UMKD_all' if len({x['subject'] for x in selected}) > 1
                    else safe_filename(selected[0]['subject']))
        basename += f'_{year}-{year+1}_semester{term}'
        failed = list(warnings)
        archive = io.BytesIO()
        out = zipfile.ZipFile(archive, 'w', zipfile.ZIP_STORED)
        total = count = part = part_count = 0
        # Reserve room for the ZIP directory and the list of skipped files.
        payload_limit = LIMIT - 256 * 1024

        async def send_part(final=False):
            nonlocal part
            if final and failed:
                out.writestr('NOT_DOWNLOADED.txt', '\n'.join(failed).encode()[:128 * 1024].decode(errors='ignore'))
            out.close()
            if archive.tell() > LIMIT:
                raise PlatonusError('Архив превысил лимит 45 МБ.')
            archive.seek(0)
            part += 1
            suffix = '' if final and part == 1 else f'_part{part:02d}'
            caption = f'{period_label((year, term))} · {part_count} файлов'
            if suffix:
                caption += f' · часть {part}'
            if final and failed:
                caption += ' · архив неполный: см. NOT_DOWNLOADED.txt'
            await context.bot.send_document(
                chat_id, document=archive, filename=f'{basename}{suffix}.zip', caption=caption,
            )

        try:
            for index, item in enumerate(selected, start=1):
                try:
                    content = await download_v7(self.platonus, item)
                    folder = safe_filename(item['subject'])[:100]
                    name = f'{folder}/{index:02d}_{safe_filename(item["name"])}'
                    size = len(content) + 2 * len(name.encode()) + 100
                    if size > payload_limit:
                        await context.bot.send_document(
                            chat_id, document=io.BytesIO(content),
                            filename=safe_filename(item['name']),
                            caption='Файл отправлен отдельно из-за размера архива.',
                        )
                        count += 1
                        continue
                    if total + size > payload_limit:
                        await send_part()
                        archive = io.BytesIO()
                        out = zipfile.ZipFile(archive, 'w', zipfile.ZIP_STORED)
                        total = part_count = 0
                    out.writestr(name, content)
                    total += size
                    part_count += 1
                    count += 1
                except PlatonusError as exc:
                    failed.append(f'{item["subject"]} · {item["name"]} — {exc}')
                if index % 5 == 0 and index < len(selected):
                    await self._reply(update, f'Материалы: обработано {index} из {len(selected)}.')
            if part_count:
                await send_part(final=True)
            elif not count:
                await self._reply(update, 'Скачать файлы не удалось.', keyboard([[self._umkd_site()]]))
            elif failed:
                await self._reply(update, '⚠️ Некоторые файлы недоступны. Проверь список материалов на сайте.')
        finally:
            out.close()
