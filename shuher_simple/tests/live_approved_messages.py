"""Real model with synthetic storage and captured Telegram; no real recipients."""
import argparse, asyncio, json
from pathlib import Path
from openai import AsyncOpenAI
from agent import run_agent
from test_approved_messages import ApprovedMessages

async def main(path):
    import yaml
    cfg=yaml.safe_load(Path(path).read_text())
    api=AsyncOpenAI(api_key=cfg['OPENAI_API_KEY'],timeout=90,max_retries=1)
    results=[]
    for kind,message in [
        ('procurement','Оформи Юрі в закупку на Тестовий проєкт терміново: гайки RFH М4 оцинковані 36 шт., М5 4 шт., М6 24 шт. і лист СТЭФ 4×500×1000 мм — 1 шт. Спершу шукати різання, якщо немає — мінімальний лист товщиною 4 мм. Покажи на підтвердження.'),
        ('task','Постав Юрі задачу на Тестовий проєкт: перевірити 36 гайок М4, 4 гайки М5 і 24 гайки М6. Всі мають бути оцинкованими. Фото результату до завтра. Покажи на підтвердження.')]:
        f=ApprovedMessages();await f.asyncSetUp()
        try:
            await run_agent(api,cfg.get('OPENAI_MODEL','gpt-6.1-sol'),f.r,message)
            p=f.h.store.get_pending(123)
            assert p and p['payload'].get('notices'),'No approved message draft'
            text=p['payload']['preview'];assert f.sent(123)[-1]['text']==text
            for needle in ['36','24','М4','М5','М6']:assert needle in text,needle+' missing'
            if kind=='procurement':
                assert 'СТЭФ' in text and '500' in text and '1000' in text,'Sheet details missing'
                assert 'різ' in text.casefold(),'Cutting condition missing'
            await f.r.confirm(p['payload']['token'],True)
            assert f.sent(456)[-1]['text']==text,'Worker text differs from approved preview'
            assert not f.sent(789),'Unexpected recipient'
            result={'case':kind,'status':'PASS','preview':text}
        except Exception as exc:
            result={'case':kind,'status':'FAIL','error':type(exc).__name__+': '+str(exc)[:300]}
        results.append(result);print(json.dumps(result,ensure_ascii=False),flush=True)
        await f.asyncTearDown()
    await api.close()
    assert all(r['status']=='PASS' for r in results),'Live approval evaluation failed'

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',required=True)
    asyncio.run(main(p.parse_args().config))
