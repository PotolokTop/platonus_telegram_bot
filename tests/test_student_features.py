from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from datetime import date,datetime,timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch,Mock
from zoneinfo import ZoneInfo

import httpx

from platonus_bot.application import BotRuntime,build_application
from platonus_bot.config import Config
from platonus_bot.materials import parse_sections,parse_records,download_v7,selected_period,_read_bytes,subject_key
from platonus_bot.models import DaySchedule,Lesson,WeekSchedule
from platonus_bot.platonus import PlatonusClient,PlatonusError
from platonus_bot.storage import Storage
from platonus_bot.student_features import reminder_candidates,calendar_bytes

ZONE=ZoneInfo('Asia/Almaty')
DAY=date(2026,10,5)
LESSON=Lesson(1,0,'08:30','09:20','Математика',tutor='Преподаватель',auditory='301')
PDF=b'%PDF-1.7\nfixture\n%%EOF'


def make_config(path):
    return Config('https://test.invalid','login','password','123:TEST',123,None,
                  'Asia/Almaty',60,'ru',1,path,30,True)


class ReminderTests(unittest.TestCase):
    def test_all_three_thresholds(self):
        schedule=DaySchedule(DAY,1,(LESSON,))
        for minute,lead in [(15,15),(20,10),(25,5)]:
            result=reminder_candidates(schedule,datetime(2026,10,5,8,minute,30,tzinfo=ZONE))
            self.assertEqual([x[1] for x in result],[lead])

    def test_no_old_reminders_or_started_lesson(self):
        s=DaySchedule(DAY,1,(LESSON,))
        for minute in (16,22,29,30,31):
            self.assertEqual(reminder_candidates(s,datetime(2026,10,5,8,minute,tzinfo=ZONE)),[])

    def test_sunday_ignored(self):
        s=DaySchedule(date(2026,10,4),1,(LESSON,))
        self.assertEqual(reminder_candidates(s,datetime(2026,10,4,8,15,tzinfo=ZONE)),[])

    def test_invalid_time_ignored(self):
        s=DaySchedule(DAY,1,(Lesson(1,0,'bad','09:20','Физика'),))
        self.assertEqual(reminder_candidates(s,datetime(2026,10,5,8,15,tzinfo=ZONE)),[])

    def test_changed_start_has_new_identity(self):
        s=DaySchedule(DAY,1,(LESSON,))
        a=reminder_candidates(s,datetime(2026,10,5,8,15,tzinfo=ZONE))[0][0]
        s=DaySchedule(DAY,1,(Lesson(1,0,'08:35','09:20','Математика'),))
        b=reminder_candidates(s,datetime(2026,10,5,8,20,tzinfo=ZONE))[0][0]
        self.assertNotEqual(a,b)

    def test_storage_survives_restart_and_prunes(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'bot.db'
            store=Storage(path);store.mark_reminder_sent(123,'id',DAY);store.close()
            store=Storage(path)
            self.assertTrue(store.reminder_sent(123,'id'))
            self.assertFalse(store.reminder_sent(124,'id'))
            store.prune_reminders(DAY+timedelta(days=15))
            self.assertFalse(store.reminder_sent(123,'id'));store.close()

    def test_calendar_utc_alarms_sunday_and_folding(self):
        lesson=Lesson(1,0,'08:30','09:20','Математика, '+ 'Ж'*90)
        s=WeekSchedule(DAY,1,{1:(lesson,),7:(LESSON,)})
        data=calendar_bytes(s,ZONE)
        self.assertEqual(data.count(b'BEGIN:VEVENT'),1)
        self.assertIn(b'DTSTART:20261005T033000Z',data)
        self.assertEqual(data.count(b'BEGIN:VALARM'),3)
        self.assertTrue(all(len(x)<=75 for x in data.split(b'\r\n')))
        self.assertIn('Математика\\,'.encode(),data)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def client(self,handler):
        c=PlatonusClient('https://test.invalid','l','p',transport=httpx.MockTransport(handler))
        c._token='fixture-token'
        self.addAsyncCleanup(c.close)
        return c

    def test_current_period_and_record_ids(self):
        with patch.dict('os.environ',{'PLATONUS_UMKD_YEAR':'2026-2027','PLATONUS_UMKD_TERM':'1'}):
            self.assertEqual(selected_period(),(2026,1))
        records=parse_records({'records':[{'umkdID':1,'fileId':7,'cryptFileId':'opaque/key','subjectName':'Физика'}]},(2026,1))
        self.assertEqual(records[0]['file_id'],'opaque/key')
        self.assertTrue(records[0]['name'].endswith('.pdf'))

    async def test_numeric_file_downloads_pdf_through_file_service(self):
        paths=[]
        def handler(req):
            paths.append(req.url.path)
            self.assertEqual(req.headers['token'],'fixture-token')
            return httpx.Response(200,content=PDF,headers={'content-type':'application/pdf'})
        c=await self.client(handler)
        data=await download_v7(c,{'kind':'complete','file_id':7})
        self.assertEqual(data,PDF)
        self.assertEqual(paths,['/rest/file/downloadFile/7/-1'])

    async def test_opaque_and_numeric_file_ids_use_file_service(self):
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            return httpx.Response(200,content=PDF)
        c=await self.client(handler)
        await download_v7(c,{'kind':'complete','file_id':'opaque'})
        await download_v7(c,{'kind':'complete','file_id':7})
        self.assertEqual(calls,['/rest/file/downloadFile/opaque/-1','/rest/file/downloadFile/7/-1'])

    async def test_section_uses_the_student_download_route(self):
        def handler(request):
            self.assertEqual(request.url.path, '/downloadPdfUmkd')
            self.assertEqual(dict(request.url.params), {'umkdid': '42', 'fileTypeID': '9'})
            self.assertEqual(request.headers['token'], 'fixture-token')
            return httpx.Response(200, content=PDF, headers={'content-type': 'application/pdf'})

        client = await self.client(handler)
        record = {'subject': 'Физика', 'tutor': '', 'umkd_id': 42}
        sections = parse_sections(
            [{'id': 77, 'fileTypeID': 9, 'nameru': 'Практика'}], record, (2026, 1), 'ru',
        )
        self.assertEqual(await download_v7(client, sections[0]), PDF)

    async def test_pdf_html_json_nonpdf_and_empty_validation(self):
        for data,ctype in [(b'<html>login</html>','text/html'),(b'{"error":"bad"}','application/json'),(b'not pdf','application/octet-stream'),(b'','application/pdf')]:
            c=await self.client(lambda req: httpx.Response(200,content=data,headers={'content-type':ctype}))
            with self.assertRaises(PlatonusError):await download_v7(c,{'kind':'complete','file_id':'opaque'})

    async def test_same_origin_redirect_and_foreign_block(self):
        paths=[]
        def handler(req):
            paths.append(req.url.path)
            if len(paths)==1:return httpx.Response(302,headers={'location':'/document'})
            return httpx.Response(200,content=PDF)
        c=await self.client(handler)
        self.assertEqual(await download_v7(c,{'kind':'complete','file_id':'opaque'}),PDF)
        c=await self.client(lambda req:httpx.Response(302,headers={'location':'https://other.invalid/file'}))
        with self.assertRaises(PlatonusError):await download_v7(c,{'kind':'complete','file_id':'opaque'})

    async def test_401_reauth_then_download(self):
        hits=[]
        def handler(req):
            hits.append(req.url.path)
            if req.url.path=='/rest/api/login':return httpx.Response(200,json={'auth_token':'new','login_status':'success'})
            if len(hits)==1:return httpx.Response(401)
            self.assertEqual(req.headers['token'],'new')
            return httpx.Response(200,content=PDF)
        c=await self.client(handler)
        self.assertEqual(await download_v7(c,{'kind':'complete','file_id':'opaque'}),PDF)
        self.assertIn('/rest/api/login',hits)

    async def test_size_limit(self):
        c=await self.client(lambda req:httpx.Response(200,content=b'x'*20))
        with self.assertRaises(PlatonusError):await _read_bytes(c,'/file',limit=10)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.runtime=BotRuntime(make_config(Path(self.tmp.name)/'bot.db'))
        self.now=datetime(2026,10,5,8,15,20,tzinfo=ZONE)
        self.runtime._now=lambda:self.now
        self.runtime.platonus.current_academic_period=AsyncMock(return_value=(2026,1))
        self.runtime.platonus.get_day_schedule=AsyncMock(return_value=DaySchedule(DAY,1,(LESSON,)))
        self.context=SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(),send_document=AsyncMock(),send_chat_action=AsyncMock()),args=[],job=None)
        self.update=SimpleNamespace(effective_chat=SimpleNamespace(id=123,type='private'),
                                    effective_message=SimpleNamespace(reply_text=AsyncMock()),callback_query=None)

    async def asyncTearDown(self):
        await self.runtime.platonus.close();self.runtime.storage.close();self.tmp.cleanup()

    async def test_reminder_no_duplicates_three_stages(self):
        for minute in (15,20,25):
            self.now=self.now.replace(minute=minute)
            await self.runtime.scheduled_lessons(self.context)
            await self.runtime.scheduled_lessons(self.context)
        self.assertEqual(self.context.bot.send_message.await_count,3)
        self.assertIn('301',self.context.bot.send_message.call_args.kwargs['text'])

    async def test_failed_delivery_retries(self):
        self.context.bot.send_message.side_effect=[RuntimeError('temporary'),None]
        with self.assertLogs('platonus_bot.student_features',level='ERROR'):
            await self.runtime.scheduled_lessons(self.context)
        await self.runtime.scheduled_lessons(self.context)
        self.assertEqual(self.context.bot.send_message.await_count,2)

    async def test_disabled_no_reminders(self):
        self.runtime.storage.set_setting('lesson_reminders','off')
        await self.runtime.scheduled_lessons(self.context)
        self.context.bot.send_message.assert_not_awaited()

    async def test_sunday_does_not_fetch_or_send(self):
        self.now=self.now.replace(day=4)
        await self.runtime.scheduled_lessons(self.context)
        self.runtime.platonus.get_day_schedule.assert_not_awaited()
        self.context.bot.send_message.assert_not_awaited()

    async def test_daily_skips_sunday_target_but_sends_monday(self):
        with patch('platonus_bot.application.datetime') as dt:
            dt.now.return_value=datetime(2026,10,3,18,tzinfo=ZONE)
            self.context.job=SimpleNamespace(data={'target':'tomorrow'})
            await self.runtime.scheduled_day(self.context)
            self.context.bot.send_message.assert_not_awaited()
            dt.now.return_value=datetime(2026,10,4,18,tzinfo=ZONE)
            await self.runtime.scheduled_day(self.context)
            self.context.bot.send_message.assert_awaited_once()

    async def test_schedule_changed_notifies_once(self):
        await self.runtime._feature_day(DAY,self.context.bot)
        self.now+=timedelta(minutes=6)
        self.runtime.platonus.get_day_schedule.return_value=DaySchedule(DAY,1,())
        await self.runtime._feature_day(DAY,self.context.bot)
        await self.runtime._feature_day(DAY,self.context.bot)
        self.context.bot.send_message.assert_awaited_once()
        self.assertIn('изменилось',self.context.bot.send_message.call_args.kwargs['text'])

    async def test_umkd_callback_downloads_real_bytes(self):
        payload={'records':[{'umkdID':0,'fileId':7,'subjectName':'Физика','fileName':'test.pdf'}]}
        self.runtime.platonus._request_json=AsyncMock(return_value=payload)
        item=parse_records(payload,(2026,1))[0]
        query=SimpleNamespace(data=f'u:file7:{subject_key("Физика")}:{item["id"]}',answer=AsyncMock())
        self.update.callback_query=query
        with patch('platonus_bot.materials.download_v7',new_callable=AsyncMock,return_value=PDF):
            await self.runtime.callback(self.update,self.context)
        kwargs=self.context.bot.send_document.call_args.kwargs
        self.assertEqual(kwargs['document'].getvalue(),PDF)
        self.assertEqual(kwargs['filename'],'test.pdf')

    async def test_subject_without_full_pdf_has_sections(self):
        record = {'umkdID': 42, 'subjectName': 'Физика'}
        sections = [{'id': 9, 'nameru': 'Материалы для контроля'}]
        r = self.runtime
        r.platonus._request_json = AsyncMock(side_effect=[{'records': [record]}, sections])
        records, _ = await r._materials()
        _, documents, warnings = await r._subject_documents(records, subject_key('Физика'))
        self.assertEqual(warnings, [])
        self.assertEqual([item['name'] for item in documents], ['Материалы для контроля.pdf'])

    async def test_large_zip_splits_without_skipping_pdfs(self):
        items = [{'subject': 'Физика', 'name': f'{index}.pdf'} for index in range(3)]
        content = PDF + b'x' * 30000
        with patch('platonus_bot.materials.LIMIT', 320 * 1024), patch(
            'platonus_bot.materials.download_v7', new_callable=AsyncMock, return_value=content,
        ):
            await self.runtime._umkd_zip(self.update, self.context, items)
        calls = self.context.bot.send_document.await_args_list
        self.assertEqual(len(calls), 2)
        names = []
        for call in calls:
            with zipfile.ZipFile(call.kwargs['document']) as archive:
                names.extend(archive.namelist())
        self.assertEqual(len(names), 3)

    async def test_foreign_chat_cannot_download(self):
        self.update.effective_chat.id=456
        self.update.callback_query=SimpleNamespace(data='u:home:0',answer=AsyncMock())
        self.runtime.platonus._request_json=AsyncMock()
        await self.runtime.callback(self.update,self.context)
        self.runtime.platonus._request_json.assert_not_awaited()

    async def test_partial_zip_reports_missing(self):
        items=[{'subject':'Физика','name':'one.pdf'},{'subject':'Алгебра','name':'two.pdf'}]
        with patch('platonus_bot.materials.download_v7',new_callable=AsyncMock,side_effect=[PDF,PlatonusError('HTTP 404')]):
            await self.runtime._umkd_zip(self.update,self.context,items)
        kwargs=self.context.bot.send_document.call_args.kwargs
        with zipfile.ZipFile(kwargs['document']) as archive:
            self.assertIn('NOT_DOWNLOADED.txt',archive.namelist())
        self.assertIn('неполный',kwargs['caption'])

    async def test_post_init_registers_reminder_job_and_commands(self):
        app=SimpleNamespace(bot=SimpleNamespace(set_my_commands=AsyncMock()),job_queue=Mock())
        await self.runtime.post_init(app)
        names=[c.kwargs.get('name') for c in app.job_queue.run_repeating.call_args_list]
        self.assertIn('lesson_reminders',names)
        commands=[x.command for x in app.bot.set_my_commands.call_args.args[0]]
        self.assertIn('umkd',commands)

    async def test_next_and_export_commands(self):
        await self.runtime.next_lesson(self.update,self.context)
        self.assertIn('Математика',self.update.effective_message.reply_text.call_args.args[0])
        self.runtime.platonus.get_week_schedule=AsyncMock(return_value=WeekSchedule(DAY,1,{1:(LESSON,)}))
        await self.runtime.export_calendar(self.update,self.context)
        self.assertTrue(self.context.bot.send_document.call_args.kwargs['filename'].endswith('.ics'))
