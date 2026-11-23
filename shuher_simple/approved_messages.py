"""Frozen, user-visible messages for confirmed requests and task handoffs."""
import json
from task_notifications import plain_telegram_text

TAB = '_Shuher_Approved_Messages'
HEADERS = ['Key', 'Payload JSON']


def record_notice(table, values, recipients):
    title = 'Нова заявка у закупівлю' if table == 'Заявки' else 'Нове доручення'
    lines = [title, 'Одержувач: ' + ', '.join(recipients)]
    # Render once. Keep every supplied business field, especially specifications
    # and conditions; do not reconstruct this from the shorter purchasing row.
    for field, value in values.items():
        if str(value).strip() and field not in ('Telegram файли',):
            lines.append(f'{field}: {value}')
    return plain_telegram_text('\n'.join(lines))


def read_notices(store):
    if TAB not in store.titles(): return {}
    rows = store.data(TAB, None)
    if not rows or rows[0] != HEADERS: raise ValueError('Невідома структура погоджених повідомлень.')
    return {r[0]: json.loads(r[1]) for r in rows[1:] if len(r) >= 2}


def freeze_notices(store, notices):
    existing = read_notices(store)
    if TAB not in store.titles():
        store._invalidate()
        store.client.batchUpdate(spreadsheetId=store.id, body={'requests': [
            {'addSheet': {'properties': {'title': TAB, 'hidden': True}}}]}).execute()
        store.update(TAB, 1, HEADERS)
    for notice in notices:
        old = existing.get(notice['key'])
        if old is not None and old != notice:
            raise ValueError('Погоджений текст або адресат змінився. Потрібна нова чернетка.')
        if old is None:
            store.append(TAB, [notice['key'], json.dumps(notice, ensure_ascii=False)])
            existing[notice['key']] = notice


def purchasers(store, owners, created_by):
    # Last grant wins, including revocation. Write-only access is insufficient
    # to receive confidential purchasing details.
    return {int(u[0]): u for u in store.users() if str(u[0]).isdigit()
            and int(u[0]) != created_by and int(u[0]) not in owners
            and store.permissions(int(u[0]), owners).get('Закупка') in ('read', 'write')}


async def send_exact(app, uid, text):
    # No Markdown stripping, shortening, suffixes, or model calls at delivery.
    return await app.bot_call('sendMessage', {'chat_id': uid, 'text': text,
        'link_preview_options': {'is_disabled': True}})
