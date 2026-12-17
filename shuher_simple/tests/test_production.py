import copy
import json
import unittest
from unittest.mock import patch

from agent_fixture import Harness, client, call
from agent import run_agent
from production import Production, calculate, report_outputs, notice, LEDGER
from sheet_fixtures import API, Req, make_store

P109='Труба 54х1,5х109'
P180='Труба 54х1,5х180'
P216='Труба 54х1,5х216'
LASER='Лазер 1,2 — комбінований'
WORKER={'id':456,'name':'Тестовий Ігор'}
OTHER={'id':789,'name':'Тестовий Денис'}


def report(rid='R-new',note='54*1.5*109 40шт',**kwargs):
    return dict(id=rid,date='2026-12-17',worker=WORKER['name'],product='Інша работа',good=1,
                scrap=0,note=note,machine='',**kwargs)


class NativeAPI(API):
    """Native cells/atomic append support; no network or live recipients."""
    def __init__(self,data):
        super().__init__(data)
        self.ids={name:i+1 for i,name in enumerate(data)}
        self.after_commit_failure=False
        self.requests=[]

    def get(self,**kw):
        if 'range' in kw:return super().get(**kw)
        return Req(lambda:{'sheets':[{'properties':{'title':n,'sheetId':i,
                   'gridProperties':{'rowCount':500,'columnCount':38}}} for n,i in self.ids.items()]})

    def batchUpdate(self,**kw):
        def go():
            self.requests+=copy.deepcopy(kw['body']['requests'])
            for r in kw['body']['requests']:
                if 'addSheet' in r:
                    p=r['addSheet']['properties'];self.ids[p['title']]=p['sheetId'];self.data[p['title']]=[]
                if 'updateCells' in r and r['updateCells']['fields']=='userEnteredValue':
                    u=r['updateCells'];g=u['range'];name=next(n for n,i in self.ids.items() if i==g['sheetId'])
                    col=g['startColumnIndex'];row=g['startRowIndex'];dest=self.data[name]
                    for k,src in enumerate(u['rows']):
                        while len(dest)<=row+k:dest.append([])
                        while len(dest[row+k])<col+len(src['values']):dest[row+k].append('')
                        for c,v in enumerate(src['values']):
                            dest[row+k][col+c]=next(iter(v.get('userEnteredValue',{}).values()),'')
                if 'appendCells' in r:
                    u=r['appendCells'];name=next(n for n,i in self.ids.items() if i==u['sheetId'])
                    self.data[name]+=[[next(iter(v['userEnteredValue'].values())) for v in row['values']] for row in u['rows']]
            if self.after_commit_failure:
                self.after_commit_failure=False
                raise TimeoutError('response lost after commit')
            return {}
        return Req(go)


def setup_service():
    s=make_store();s.id='production-test'
    staff=[['']]*4+[['Працівник','Посада','Д12','Н12','Telegram ID','Статус','Роль','','','','','Перевірка']]
    for p in (WORKER,OTHER):
        staff.append([p['name'],'',0,0,str(p['id']),'Працює','Працівник','','','','','OK'])
    norms=[['']]*5+[[LASER,p,600,'',1,'','','OK'] for p in (P109,P180,P216)]
    s.client=NativeAPI({'ШТАТ':staff,'Норми':norms,'Замовлення':[['ДОК','','','','Кузня','','','','Сурікова'],
                        ['Дата розміщення','Дедлайн','Кількість','','Дата розміщення','Дедлайн','Кількість','','Дата розміщення','Дедлайн','Кількість']]})
    source=make_store();source.id='mf-test';service=Production(s,source)
    service.source_reports=lambda *args:[]
    return service


class ProductionMath(unittest.TestCase):
    def setUp(self):
        self.s=setup_service()
        self.order=self.s.prepare(123,1,'ДОК','2026-12-17','2026-12-20',[
            {'product':P109,'machine':LASER,'quantity':100,'operator_ids':[456]}])

    def test_legacy_comments_split_exact_quantities(self):
        out,issues=report_outputs(report(note='лазерна порізка труби\n54*1.5*180 1519 шт\n54*1.5*216 650 шт'),{P180,P216})
        self.assertEqual(out,{P180:1519,P216:650});self.assertFalse(issues)
        self.assertEqual(report_outputs(report(note='54х216-520шт\n54х200-504шт'),{P216})[0],{P216:520})

    def test_circle_and_cut_40(self):
        products={'Коло d31,1_NJ','Труба 40х3х125,5_AL'}
        self.assertEqual(report_outputs(report(note='Налаштування, робота на лазері(31,1) 4000 шт, прибирання'),products)[0],{'Коло d31,1_NJ':4000})
        self.assertEqual(report_outputs(report(note='40*3*125.5 1890шт'),products)[0],{'Труба 40х3х125,5_AL':1890})

    def test_old_reports_duplicates_and_correction(self):
        self.order['baseline_ids']=['old']
        r=report()
        count,_=calculate([self.order],[report('old'),r,r],{P109})
        self.assertEqual(count[self.order['items'][0]['id']],40)
        changed=report(note='54x1.5x109 25шт')
        self.assertEqual(calculate([self.order],[changed],{P109})[0][self.order['items'][0]['id']],25)

    def test_conflicting_source_id_and_missing_id_not_counted(self):
        bad=report(note='54x1.5x109 25шт')
        counts,issues=calculate([self.order],[report(),bad,report('')],{P109})
        self.assertEqual(sum(counts.values()),0);self.assertEqual(len(issues),2)

    def test_ambiguous_batches_not_fifo_guessed(self):
        second=self.s.prepare(123,2,'ДОК','2026-12-17','',[
            {'product':P109,'machine':LASER,'quantity':100,'operator_ids':[456]}])
        counts,issues=calculate([self.order,second],[report()],{P109})
        self.assertEqual(sum(counts.values()),0);self.assertTrue(issues)
        r=report(note='54x1.5x109 40шт '+second['id'])
        counts,_=calculate([self.order,second],[r],{P109})
        self.assertEqual(counts[second['items'][0]['id']],40)

    def test_no_relevant_production_no_noise(self):
        counts,issues=calculate([self.order],[report(note='Прибирання, ремонт котла')],{P109})
        self.assertEqual(sum(counts.values()),0);self.assertFalse(issues)

    def test_legacy_scrap_and_multiple_amounts_refused(self):
        r=report();r['scrap']=2
        self.assertFalse(report_outputs(r,{P109})[0])
        r=report(note='54x109 10шт\n54x109 15шт')
        self.assertFalse(report_outputs(r,{P109})[0])

    def test_invalid_quantity_product_employee_and_deadline(self):
        for qty in (-1,0,0.5,float('nan')):
            with self.assertRaises(ValueError):self.s.prepare(123,1,'ДОК','','',[{'product':P109,'machine':LASER,'quantity':qty,'operator_ids':[456]}])
        for project,product,uid in [('ДОК',P216,456),('Кузня',P109,456),('ДОК',P109,999)]:
            with self.assertRaises(ValueError):self.s.prepare(123,1,project,'','',[{'product':product,'machine':LASER,'quantity':10,'operator_ids':[uid]}])
        with self.assertRaises(ValueError):self.s.prepare(123,1,'ДОК','2026-12-20','2026-12-19',[])

    def test_atomic_commit_timeout_retry_and_baseline(self):
        self.s.source_reports=lambda *args:[report('old')]
        self.s.store.client.after_commit_failure=True
        with self.assertRaises(TimeoutError):self.s.commit(self.order)
        saved,created=self.s.commit(self.order)
        self.assertFalse(created);self.assertEqual(saved['baseline_ids'],['old'])
        self.assertEqual(len(self.s.orders()),1)
        self.assertEqual(len(self.s.store.client.data[LEDGER]),2)

    def test_revoked_identity_between_preview_and_commit(self):
        self.s.store.client.data['ШТАТ'][5][5]='Не працює'
        with self.assertRaises(ValueError):self.s.commit(self.order)
        self.assertFalse(self.s.orders())

    def test_private_rows_and_shared_target_not_multiplied(self):
        o=self.s.prepare(123,2,'ДОК','2026-12-17','',[{'product':P109,'machine':LASER,'quantity':100,'operator_ids':[456,789]}])
        self.s.commit(o)
        self.s.source_reports=lambda *args:[report()]
        a=self.s.status(456)['orders'][0]['items'][0]
        self.assertEqual(a['remaining'],60);self.assertEqual(a['planned'],100)
        self.assertEqual(a['operators'],[WORKER])
        with self.assertRaises(ValueError):self.s.status(999)
        self.assertEqual(self.s.status(123,True)['orders'][0]['items'][0]['operators'],[WORKER,OTHER])

    def test_separate_orders_other_worker_invisible(self):
        self.s.commit(self.order)
        second=self.s.prepare(123,2,'Кузня','2026-12-17','',[{'product':P216,'machine':LASER,'quantity':150,'operator_ids':[789]}])
        self.s.commit(second)
        text=json.dumps(self.s.status(456),ensure_ascii=False)
        self.assertNotIn('Кузня',text);self.assertNotIn(P216,text);self.assertNotIn(OTHER['name'],text)

    def test_refresh_counts_and_preserve_manual_text(self):
        o,_=self.s.commit(self.order);self.s.source_reports=lambda *args:[report()]
        self.s.refresh_view();row=o['view_row']+3
        self.assertIn('Готово: 40',self.s.store.client.data['Замовлення'][row][2])
        self.s.store.client.data['Замовлення'][row][0]='Редагування власника'
        result=self.s.refresh_view()
        self.assertTrue(result['issues']);self.assertEqual(self.s.store.client.data['Замовлення'][row][0],'Редагування власника')

    def test_live_source_shape_is_read_only_and_filters_employment_status(self):
        headers=['ID','Дата','Зміна']+['']*8+['Працівник']+['']*13+['Примітка']
        def row(rid,worker,status='Головний'):
            r=['']*26;r[0]=rid;r[1]='17.12.2026';r[6]=status;r[11]=worker;r[12]='10'
            r[15]='Інша работа';r[16]='1';r[18]='1';r[25]='54*1.5*109 40шт';return r
        raw=[headers,row('main',WORKER['name']),row('parallel',OTHER['name'],'Паралельний'),
             row('cancelled',WORKER['name'],'Скасовано'),row('foreign','Чужий працівник')]
        self.s.reports.client=NativeAPI({'Звіт':raw})
        del self.s.source_reports
        before=copy.deepcopy(self.s.reports.client.data)
        found=self.s.source_reports()
        self.assertEqual([r['id'] for r in found],['main','parallel'])
        self.assertEqual(found[0]['good'],1)
        self.assertEqual(report_outputs(found[0],{P109})[0],{P109:40})
        self.assertEqual(self.s.reports.client.data,before)
        self.assertFalse(self.s.reports.client.requests)
        archive=copy.deepcopy(raw);archive[1][0]='archived';archive[1][1]='31.12.2026'
        self.s.reports.client=NativeAPI({'Звіт':[headers], 'грудень 2026':archive})
        found=self.s.source_reports('2026-12-17')
        self.assertIn('archived',[r['id'] for r in found])

    def test_fractional_and_negative_structured_production_not_credited(self):
        for q in (-2,2.5,float('inf')):
            r=report();r.update(product=P109,good=q)
            counts,issues=calculate([self.order],[r],{P109})
            self.assertEqual(sum(counts.values()),0);self.assertTrue(issues)


class ProductionTools(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.h=Harness();self.service=setup_service()
        self.p=patch.object(self.h.app,'production',self.service);self.p.start()
    async def asyncTearDown(self):self.p.stop();self.h.close()

    async def prepare(self):
        runtime=self.h.runtime()
        await runtime.prepare_production_order('ДОК','2026-12-17','2026-12-20',[
            {'product':P109,'machine':LASER,'quantity':100,'operator_ids':[456]}])
        return runtime,self.h.store.get_pending(123)['payload']

    async def test_preview_exact_delivery_one_click_no_repeat(self):
        runtime,pending=await self.prepare()
        self.assertFalse(self.service.orders());self.assertFalse(self.h.texts(456))
        text=pending['order']['notices'][0]['text'];self.assertIn(text,self.h.texts(123))
        result=await runtime.confirm(pending['token'],True)
        self.assertTrue(result['ok']);self.assertEqual(self.h.texts(456),text)
        await runtime.confirm(pending['token'],True)
        self.assertEqual(len(self.service.orders()),1)
        self.assertEqual(self.h.texts(456),text)

    async def test_delivery_failure_retry_keeps_record_and_text(self):
        runtime,pending=await self.prepare();self.h.failed.add(456)
        result=await runtime.confirm(pending['token'],True)
        self.assertFalse(result['ok']);self.assertTrue(result['committed'])
        self.assertEqual(len(self.service.orders()),1)
        self.h.failed.clear()
        result=await self.h.runtime(event=99).production_retry_delivery(result['order_id'])
        self.assertTrue(result['ok']);self.assertEqual(self.h.texts(456),pending['order']['notices'][0]['text'])

    async def test_worker_no_create_or_retry_or_foreign_people(self):
        worker=self.h.runtime(456)
        catalog=await worker.production_catalog();self.assertEqual(catalog['people'],[WORKER])
        with self.assertRaises(ValueError):await worker.prepare_production_order('ДОК','','',[])
        with self.assertRaises(ValueError):await worker.production_retry_delivery('unknown')
        with self.assertRaises(ValueError):await self.h.runtime(999).production_tasks('')

    async def test_model_loop_native_tool_path_preserves_private_result(self):
        runtime,pending=await self.prepare();await runtime.confirm(pending['token'],True)
        llm=client(([call('production_tasks',{'day':''})],''),([], 'Труба 54×1,5×109 — залишилось 100 шт.'))
        answer=await run_agent(llm,'test',self.h.runtime(456,10),'які задачі на сьогодні?')
        self.assertIn('100',answer)
        output=llm.responses.calls[-1]['input']
        returned=[x['output'] for x in output if x.get('type')=='function_call_output']
        self.assertNotIn(OTHER['name'],str(returned))

    async def test_worker_without_legacy_grants_can_chat(self):
        self.h.store.client.data['_Shuher_Access']=[self.h.store.client.data['_Shuher_Access'][0]]
        with patch.object(self.h.app,'run_agent',return_value='Ваших незавершених завдань немає.') as agent:
            await self.h.app.handle_message({'update_id':33,'message':{'from':{'id':456,'first_name':'Оператор'},
                'chat':{'id':456,'type':'private'},'text':'що різати сьогодні?'}})
        agent.assert_awaited_once();self.assertIn('незавершених',self.h.texts(456))

    async def test_existing_revoke_all_still_blocks_production(self):
        for row in self.h.store.client.data['_Shuher_Access'][1:]:
            if row[0]=='456':row[2]='none'
        with self.assertRaises(ValueError):await self.h.runtime(456).production_tasks('')
        with patch.object(self.h.app,'run_agent') as agent:
            await self.h.app.handle_message({'update_id':34,'message':{'from':{'id':456},
                'chat':{'id':456,'type':'private'},'text':'мої задачі'}})
        agent.assert_not_awaited()

    async def test_cancel_has_no_order_or_delivery(self):
        runtime,pending=await self.prepare()
        await runtime.confirm(pending['token'],False)
        self.assertFalse(self.service.orders());self.assertFalse(self.h.texts(456))
