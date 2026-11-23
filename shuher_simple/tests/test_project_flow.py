import unittest
from unittest.mock import patch
from agent_fixture import Harness
from projects import canonical_project


class ProjectFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):self.h=Harness()
    async def asyncTearDown(self):self.h.close()

    def messages(self,uid):
        return [p for m,p,_ in self.h.sent if m=='sendMessage' and p['chat_id']==uid]

    async def click(self,data,uid=123):
        await self.h.app.handle_callback({'update_id':90,'callback_query':{
            'id':'q','from':{'id':uid,'first_name':'Owner'},'data':data,
            'message':{'message_id':5,'chat':{'id':uid,'type':'private'}}}})

    async def test_owner_creates_immediately_one_message_no_draft(self):
        r=self.h.runtime()
        result=await r.prepare_project_request('Хорні','')
        self.assertTrue(result['approved'])
        self.assertEqual(canonical_project(self.h.store,'Хорні'),'Хорні')
        self.assertIsNone(self.h.store.get_pending(123))
        self.assertEqual([p['text'] for p in self.messages(123)],['Створено проєкт «Хорні».'])
        self.assertTrue(r.ui_presented)
        await self.h.runtime(event=2).prepare_project_request(' хорні ','')
        headers,rows=self.h.store.read_table('Проєкти')
        self.assertEqual(sum(row[headers.index('Назва проєкту')]=='Хорні' for row in rows),1)

    async def test_worker_request_single_owner_button_and_retry_no_duplicate(self):
        r=self.h.runtime(456)
        result=await r.prepare_project_request('Хорні','')
        self.assertIsNone(canonical_project(self.h.store,'Хорні'))
        self.assertIsNone(self.h.store.get_pending(456))
        card=self.messages(123)[0]
        self.assertEqual(card['text'],'Новий проєкт: Хорні')
        data=card['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.assertLessEqual(len(data.encode()),64)
        await self.h.runtime(456,event=2).prepare_project_request('Хорні','')
        self.assertEqual(len(self.messages(123)),1)
        # Another unrelated pending draft cannot replace this decision button.
        await self.h.runtime().prepare_table('Інше',['Назва'])
        with patch.object(self.h.app,'run_agent',side_effect=AssertionError('No model after click')):
            await self.click(data)
            await self.click(data)
        self.assertEqual(canonical_project(self.h.store,'Хорні'),'Хорні')
        self.assertEqual(len(self.messages(123)),2)  # project card + unrelated table draft
        self.assertEqual(self.h.sent[-1][0],'editMessageText')
        self.assertEqual(self.h.sent[-1][1]['text'],'Проєкт «Хорні» погоджено.')

    async def test_worker_cannot_approve_callback_or_model_tool(self):
        await self.click('prj:yes:PR1',456)
        self.assertIsNone(canonical_project(self.h.store,'Новий тест'))
        with self.assertRaises(ValueError):
            await self.h.runtime(456).prepare_project_decision('PR1',True)

    async def test_rejection_final_and_no_catalogue_entry(self):
        await self.click('prj:no:PR1')
        await self.click('prj:yes:PR1')
        self.assertIsNone(canonical_project(self.h.store,'Новий тест'))
        self.assertIn('Відхилений',self.messages(123)[0]['text'])

    async def test_text_decision_direct_no_second_confirmation(self):
        r=self.h.runtime()
        result=await r.prepare_project_decision('PR1',True)
        self.assertTrue(result['approved'])
        self.assertIsNone(self.h.store.get_pending(123))
        self.assertEqual(self.messages(123)[0]['text'],'Проєкт «Новий тест» погоджено.')

    async def test_owner_create_resolves_existing_request(self):
        await self.h.runtime().prepare_project_request('Новий тест','')
        h,_,row=self.h.store._lookup('Запити на проєкти','PR1')
        self.assertEqual(row[h.index('Статус')],'Погоджено')
        await self.click('prj:yes:PR1')
        h,rows=self.h.store.read_table('Проєкти')
        self.assertEqual(sum(r[h.index('Назва проєкту')]=='Новий тест' for r in rows),1)

    async def test_failed_owner_notification_can_retry_saved_request(self):
        self.h.failed.add(123)
        result=await self.h.runtime(456).prepare_project_request('Хорні','')
        self.assertFalse(result['owner_notified'])
        self.h.failed.clear()
        retry=await self.h.runtime(456,event=2).prepare_project_request('Хорні','')
        self.assertEqual(result['request_id'],retry['request_id'])
        self.assertTrue(retry['owner_notified'])
        self.assertEqual(len(self.messages(123)),1)

    async def test_partial_approval_retry_finishes_existing_project(self):
        original=self.h.store.update_field
        with patch.object(self.h.store,'update_field',side_effect=RuntimeError('write failed')):
            await self.click('prj:yes:PR1')
        self.assertEqual(canonical_project(self.h.store,'Новий тест'),'Новий тест')
        await self.click('prj:yes:PR1')
        h,_,row=self.h.store._lookup('Запити на проєкти','PR1')
        self.assertEqual(row[h.index('Статус')],'Погоджено')
