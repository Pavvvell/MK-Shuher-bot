"""Approval must equal the worker's Telegram text byte for byte."""
import unittest
from unittest.mock import patch
from agent_fixture import Harness
from approved_messages import TAB

class ApprovedMessages(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.h=Harness();self.r=self.h.runtime()
        self.h.store.client.data['Доручення']=self.h.store.client.data['Доручення'][:1]
        self.h.store.client.data['Заявки'][0]+=['Характеристики','Коментар','Пріоритет']
        self.h.store.client.data['Закупка'][0]+=['Коментар']
    async def asyncTearDown(self):self.h.close()
    def sent(self,uid):return [p for m,p,_ in self.h.sent if m=='sendMessage' and p['chat_id']==uid]
    async def request(self):
        values={'Проєкт':'Тестовий проєкт','Найменування':'Гайки та лист',
            'Характеристики':'RFH М4, оцинкована сталь — 36 шт.\nRFH М5 — 4 шт.\nRFH М6 — 24 шт.\nСТЭФ 4×500×1000 мм — 1 лист.',
            'Кількість':'1','Од. вим.':'набір','Пріоритет':'Терміново',
            'Коментар':'Спочатку різання; заміна лише якщо немає потрібного розміру. https://example.com/item?a=1&b=2'}
        return await self.r.prepare_record('Заявки',[{'name':k,'value':v} for k,v in values.items()],[],[],[456])
    async def test_procurement_exact_preview_and_preserved_conditions(self):
        d=await self.request();preview=self.sent(123)[-1]['text']
        self.assertEqual(preview,d['preview']);self.assertEqual(self.sent(456),[])
        await self.r.confirm(d['draft_id'],True)
        self.assertEqual(self.sent(456)[0]['text'],preview)
        self.assertNotIn('parse_mode',self.sent(456)[0])
        headers,rows=self.h.store.read_table('Закупка');comment=rows[-1][headers.index('Коментар')]
        self.assertIn('RFH М4',comment);self.assertIn('https://example.com',comment)
        await self.r.confirm(d['draft_id'],True)
        self.assertEqual(len(self.sent(456)),1)
    async def test_cancel_delivers_nothing(self):
        d=await self.request();await self.r.confirm(d['draft_id'],False)
        self.assertEqual(self.sent(456),[])
        self.assertNotIn(TAB,self.h.store.titles())
    async def test_new_purchaser_not_added_after_approval(self):
        d=await self.request();self.h.store.grant(789,'Закупка','write',123)
        await self.r.confirm(d['draft_id'],True)
        self.assertEqual(self.sent(789),[]);self.assertEqual(len(self.sent(456)),1)
    async def test_revoked_purchaser_prevents_record_and_send(self):
        d=await self.request();self.h.store.grant(456,'Закупка','none',123)
        with self.assertRaises(ValueError):await self.r.confirm(d['draft_id'],True)
        self.assertEqual(self.sent(456),[]);self.assertEqual(len(self.h.store.client.data['Заявки']),2)
    async def test_failed_procurement_can_retry_exact_frozen_message(self):
        d=await self.request();self.h.failed.add(456)
        result=await self.r.confirm(d['draft_id'],True)
        self.assertEqual(result['notification']['failed'],[456])
        self.h.failed.clear()
        self.r=self.h.runtime()  # new callback/runtime, no in-memory original
        await self.r.confirm(d['draft_id'],True)
        self.assertEqual(self.sent(456)[0]['text'],d['preview'])
        self.assertEqual(len(self.h.store.client.data['Заявки']),3)
    async def test_task_retry_after_new_draft_uses_original_text(self):
        d=await self.r.prepare_record('Доручення',[{'name':'Завдання','value':'Перевірити 4 позиції:\nМ4 — 36, М5 — 4, М6 — 24; лист 4×500×1000.'},{'name':'Виконавець','value':'Yuriy'}],[],[])
        self.assertEqual(self.sent(123)[-1]['text'],d['preview'])
        self.h.failed.add(456);await self.r.confirm(d['draft_id'],True)
        await self.r.prepare_record('Доручення',[{'name':'Завдання','value':'Інше завдання'},{'name':'Виконавець','value':'Sergey'}],[],[])
        self.h.failed.clear()
        with patch('app.task_notice',side_effect=AssertionError('Must not rebuild approved text')):
            await self.h.app.sync_task_notifications()
        self.assertEqual(self.sent(456)[0]['text'],d['preview'])
    async def test_oversized_preview_rejected_without_truncation(self):
        with self.assertRaises(ValueError):
            await self.r.prepare_record('Доручення',[{'name':'Завдання','value':'😀'*1800},{'name':'Виконавець','value':'Yuriy'}],[],[])
        self.assertEqual(self.h.store.get_pending(123),None)
    async def test_legacy_draft_requires_new_visible_approval(self):
        d=await self.request();p=self.h.store.get_pending(123)['payload'];p.pop('notices')
        self.h.store.save_pending(123,'Заявки',p)
        with self.assertRaises(ValueError):await self.r.confirm(d['draft_id'],True)
        self.assertEqual(self.sent(456),[])

if __name__=='__main__':unittest.main()
