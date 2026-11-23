"""Real model with synthetic Sheets and captured Telegram; no live recipients."""
import argparse,asyncio,json
from pathlib import Path
from openai import AsyncOpenAI
from agent import run_agent
from agent_fixture import Harness
from projects import canonical_project

async def main(path):
    import yaml
    cfg=yaml.safe_load(Path(path).read_text())
    api=AsyncOpenAI(api_key=cfg['OPENAI_API_KEY'],timeout=90,max_retries=1)
    results=[]
    for case,uid,message in [
        ('owner',123,'новий проект Хорні'),
        ('worker',456,'Створи новий проєкт Хорні'),
        ('question',123,'Чи вже є проєкт Хорні?'),
        ('negated',123,'Не створюй проєкт Хорні, поки він не потрібен.')]:
        h=Harness();r=h.runtime(uid)
        try:
            answer=await run_agent(api,cfg.get('OPENAI_MODEL','gpt-6.1-sol'),r,message)
            found=canonical_project(h.store,'Хорні')
            assert bool(found)==(case=='owner'),'Wrong project creation result'
            assert h.store.get_pending(uid) is None,'Unexpected confirmation draft'
            cards=[p for m,p,_ in h.sent if m=='sendMessage' and p.get('reply_markup')]
            if case=='worker':
                assert len(cards)==1 and cards[0]['chat_id']==123,'Expected one owner card'
                data=cards[0]['reply_markup']['inline_keyboard'][0][0]['callback_data']
                await h.app.handle_callback({'update_id':2,'callback_query':{'id':'q','from':{'id':123},
                    'data':data,'message':{'message_id':1,'chat':{'id':123,'type':'private'}}}})
                assert canonical_project(h.store,'Хорні'),'One-click approval did not create project'
            else:assert not cards,'Unexpected approval card'
            if case in ('owner','worker'):
                assert answer is None,'Duplicate model reply'
                assert len([p for m,p,_ in h.sent if m=='sendMessage' and p['chat_id']==uid])==1,'Duplicate requester messages'
            else:
                assert len(h.store.read_table('Запити на проєкти')[1])==1,'Unexpected project request'
            result={'case':case,'status':'PASS'}
        except Exception as exc:
            result={'case':case,'status':'FAIL','error':str(exc)[:240]}
        finally:h.close()
        results.append(result);print(json.dumps(result,ensure_ascii=False),flush=True)
    await api.close()
    assert all(r['status']=='PASS' for r in results),'Project evaluation failed'

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',required=True)
    asyncio.run(main(p.parse_args().config))
