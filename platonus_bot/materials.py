"""UMKD PDF adapter for the runnable project shipped in the uploaded archive.
Endpoints and file types checked against the public v7 frontend on 2026-10-05.
Authenticated real-file delivery still needs verification on the user's host.
Default period: academic year 2026-2027, autumn term 1; override via .env.
"""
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
        if not isinstance(row, dict) or not positive_id(row.get('id')):
            raise PlatonusError('УМКД v7: у раздела отсутствует идентификатор.')
        file_type = positive_id(row['id'])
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
    """Download through token-authenticated REST, not a browser-only URL.

    /rest/api/file/{token} is used by normal anchor/iframe navigation in the
    browser; it can require a servlet cookie even while REST login is valid.
    FileService.downloadFile uses /rest/file/downloadFile/{id}/-1 with the
    Angular auth interceptor. Use that API for this bot as well.
    """
    if item['kind'] == 'section':
        # Individual sections are generated by a legacy servlet and are a
        # different document type. Don't pretend that API login establishes
        # a servlet session by requesting the public /login page.
        raise PlatonusError('Отдельные разделы доступны на сайте. Для PDF всего предмета выбери «Полный УМКД».')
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
        if force:
            for item in items:
                self.storage.delete_setting(self._umkd_cache_key(period, f'sections:{item["umkd_id"]}'))
        return items, note

    async def _subject_documents(self, records, key):
        selected = [item for item in records if subject_key(item['subject']) == key]
        if not selected:
            raise PlatonusError('Предмет не найден в выбранном семестре. Обнови /umkd.')
        documents = [item for item in selected if item['kind'] == 'complete']
        unique = {item['id']:item for item in documents}
        notes = [] if documents else ['Полный PDF в записях выбранного семестра не найден. Проверь период и публикацию на сайте.']
        return selected, list(unique.values()), notes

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
                + ('Выбери предмет и скачай полный PDF УМКД.' if subjects else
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
                     f'Полных PDF: {len(documents)}']
            tutors = sorted({item['tutor'] for item in selected if item['tutor']})
            if tutors:
                lines.append('Преподаватель: ' + h(', '.join(tutors)))
            rows = []
            for i, item in enumerate(documents[page*8:page*8+8], start=page*8+1):
                kind = 'Полный УМКД (PDF)' if item['kind'] == 'complete' else 'Раздел'
                lines.append(f'\n{i}. <b>{h(item["name"][:160])}</b>\n{kind}')
                rows.append([button(f'⬇️ {i}. {item["name"][:46]}', f'u:file7:{key}:{item["id"]}')])
            if not documents:
                lines.append('\nПолный PDF не найден в текущем семестре.')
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
            await self._reply(update, '\n'.join(lines + notes + ['', freshness]), keyboard(rows))
        except PlatonusError as exc:
            await self._reply(update, f'⚠️ {h(exc)}', keyboard([[self._umkd_site()]]))

    async def _umkd_zip(self, update, context, selected, warnings=()):
        if not selected:
            return await self._reply(update, 'Нет опубликованных файлов для скачивания.', keyboard([[self._umkd_site()]]))
        if len(selected) > 40:
            return await self._reply(update, 'Больше 40 документов/разделов. Скачивай по одному или используй сайт.',
                                     keyboard([[self._umkd_site()]]))
        await self._reply(update, '📦 Собираю документы УМКД. Это может занять несколько минут.')
        archive, failed = io.BytesIO(), list(warnings)
        count, total = 0, 0
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as out:
            for i, item in enumerate(selected, start=1):
                try:
                    content = await download_v7(self.platonus, item)
                    if total + len(content) > LIMIT:
                        failed.append(item['name'] + ' — превышен общий лимит 45 МБ')
                        continue
                    total += len(content)
                    out.writestr(f'{i:02d}_{safe_filename(item["name"])}', content)
                    count += 1
                except PlatonusError as exc:
                    failed.append(item['name'] + ' — ' + str(exc))
                if i % 5 == 0 and i < len(selected):
                    await self._reply(update, f'УМКД: обработано {i} из {len(selected)} документов.')
            if failed:
                out.writestr('NOT_DOWNLOADED.txt', '\n'.join(failed))
        if not count or archive.tell() > LIMIT:
            return await self._reply(update, 'Не удалось собрать ZIP до 45 МБ. Скачай документы по одному или на сайте.',
                                     keyboard([[self._umkd_site()]]))
        archive.seek(0)
        year, term = await self._umkd_period()
        await context.bot.send_document(update.effective_chat.id, document=archive,
            filename=('UMKD_all' if len({x['subject'] for x in selected}) > 1 else safe_filename(selected[0]['subject'])) + f'_{year}-{year+1}_semester{term}.zip',
            caption=f'Скачано {count} из {len(selected)} документов/разделов. ' + period_label((year,term)) +
                    (' ⚠️ Архив неполный: подробности в NOT_DOWNLOADED.txt.' if failed else ''))
