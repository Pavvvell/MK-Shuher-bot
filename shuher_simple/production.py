"""Production instruments over existing Sheets. No message/intent routing.

MF reports are read-only. Counts are recalculated, never incremented on retry.
The hidden journal stores stable order IDs, their exact approved notices and
the source IDs already present when an order was created.
"""
import hashlib
import json
import math
import re
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

from store import quoted

KYIV = ZoneInfo('Europe/Kyiv')
LEDGER = '_Shuher_Production'
PROJECTS = {'ДОК': 0, 'Кузня': 4, 'Сурікова': 8}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def number(value):
    text = str(value or '').replace('\xa0', '').replace(' ', '').replace(',', '.')
    try:
        result = float(text)
    except ValueError:
        raise ValueError('Потрібна числова кількість.') from None
    if not math.isfinite(result):
        raise ValueError('Кількість має бути скінченною.')
    return result


def iso_date(value):
    if not value:
        return ''
    for fmt in ('%Y-%m-%d', '%d.%m.%Y'):
        try:
            return datetime.strptime(str(value), fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError('Дата має бути YYYY-MM-DD.')


def show_date(value):
    return date.fromisoformat(value).strftime('%d.%m.%Y') if value else 'без строку'


def normalized(value):
    text=str(value).casefold().replace('×', 'x').replace('х', 'x').replace('*', 'x').replace(',', '.')
    return re.sub(r'\s*x\s*', 'x', text)


def report_outputs(report, products):
    """Conservative extraction of measurements, not classification of prose.

    Prefer structured MF output/good count. Legacy code-10 comments are
    accepted only when an explicit known dimension is followed by N шт.
    Unknown and conflicting measurements remain unallocated for the owner.
    """
    name = report['product']
    if name in products:
        return {name: report['good']}, []
    text = normalized(report['note'])
    found = defaultdict(list)
    dimensions = {
        'Труба 54х1,5х109': ('54x1.5x109', '54x109', '54x1.5x109.5'),
        'Труба 54х1,5х180': ('54x1.5x180', '54x180', '54x1.5x179'),
        'Труба 54х1,5х166': ('54x1.5x166', '54x166'),
        'Труба 54х1,5х200': ('54x1.5x200', '54x200'),
        'Труба 54х1,5х216': ('54x1.5x216', '54x216'),
        'Труба 40х3х125,5_AL': ('40x3x125.5', '40x3x125_al'),
        'Коло d31,1_NJ': ('31.1', 'd31.1', 'д31.1'),
    }
    for product, aliases in dimensions.items():
        if product not in products:
            continue
        for alias in aliases:
            pattern = r'(?<![\d.])' + re.escape(alias) + r'(?![\d.])\s*\)?\s*(?:[-—:=]\s*)?(\d[\d \xa0]*)(?:\s*)шт\b'
            for match in re.finditer(pattern, text):
                found[product].append((match.start(), match.end(), number(match.group(1))))
    outputs, issues = {}, []
    for product, matches in found.items():
        # Aliases may match overlapping spans of the same measurement.
        unique = []
        for item in sorted(matches, key=lambda v: (v[0], -v[1])):
            if not any(item[0] < old[1] and old[0] < item[1] for old in unique):
                unique.append(item)
        if len(unique) != 1:
            issues.append('Кілька кількостей для ' + product)
        elif report['scrap']:
            issues.append('Брак у змішаному звіті: ' + product)
        else:
            outputs[product] = unique[0][2]
    return outputs, issues


def calculate(orders, reports, products):
    """Pure reconciliation; duplicates, edits and retries cannot add twice."""
    counts = {line['id']: 0 for order in orders for line in order['items']}
    issues, by_id = [], defaultdict(list)
    for report in reports:
        by_id[report['id']].append(report)
    for source_id, group in sorted(by_id.items(),key=lambda pair:pair[1][0]['date']):
        report = group[0]
        relevant = [o for o in orders if any(r['date'] >= o['placed_date'] and r['worker'] in
                    {p['name'] for line in o['items'] for p in line['operators']} for r in group)]
        if not relevant:
            continue
        if report['date']>datetime.now(KYIV).date().isoformat():
            issues.append({'source_id':source_id,'reason':'Майбутня дата звіту; виробіток не зараховано.'})
            continue
        if not source_id or len({digest(r) for r in group}) != 1:
            issues.append({'source_id': source_id, 'reason': 'Немає унікального ID звіту або різні рядки з одним ID.'})
            continue
        eligible_orders = [o for o in orders if report['id'] not in o['baseline_ids']
                           and report['date'] >= o['placed_date']
                           and report['worker'] in {p['name'] for line in o['items'] for p in line['operators']}]
        if not eligible_orders:
            continue
        outputs, problems = report_outputs(report, products)
        issues.extend({'source_id': source_id, 'reason': p} for p in problems)
        if not outputs and any(token in normalized(report['note']) for token in ('54x', '40x3', '31.1')):
            issues.append({'source_id': source_id, 'reason': 'У звіті немає однозначної кількості відомої номенклатури.'})
        for product, quantity in outputs.items():
            candidates = [(o, line) for o in eligible_orders for line in o['items']
                          if line['product'] == product
                          and any(p['name'] == report['worker'] for p in line['operators'])
                          and (not report['machine'] or report['machine'] == line['machine'])]
            explicit = [(o, line) for o, line in candidates if line['id'] in report['note'] or o['id'] in report['note']]
            if explicit:
                candidates = explicit
            else:
                candidates = [(o, line) for o, line in candidates if counts[line['id']] < line['quantity']]
            if len(candidates) != 1:
                if candidates:
                    issues.append({'source_id': source_id, 'reason': 'Кілька партій для ' + product,
                                   'order_ids': [o['id'] for o, _ in candidates]})
                continue
            if quantity < 0 or not math.isfinite(quantity) or not float(quantity).is_integer():
                issues.append({'source_id': source_id, 'reason': 'Некоректна кількість.'})
                continue
            counts[candidates[0][1]['id']] += quantity
    return counts, issues


def notice(order, uid=None):
    lines = order['items'] if uid is None else [line for line in order['items']
                                              if any(p['id'] == uid for p in line['operators'])]
    result = [order['project'] + ' · виробниче завдання',
              'До ' + show_date(order['due_date']) if order['due_date'] else 'Строк не задано']
    for line in lines:
        result += [f"{line['product']} — {line['quantity']:g} шт.",
                   line['machine'] + ' · ' + ', '.join(p['name'] for p in line['operators'])]
    return '\n'.join(result)


class Production:
    def __init__(self, store, reports):
        self.store, self.reports = store, reports

    def people(self):
        rows = self.store.data('ШТАТ', 105)
        if len(rows) < 5 or rows[4][0] != 'Працівник':
            raise ValueError('Неочікувана структура ШТАТ дільниці.')
        people = []
        for row in rows[5:]:
            row = list(row) + [''] * 13
            if row[0] and row[5] == 'Працює' and row[6] == 'Працівник' and row[11] == 'OK' and str(row[4]).isdigit():
                people.append({'id': int(row[4]), 'name': row[0]})
        ids = [p['id'] for p in people]
        if len(ids) != len(set(ids)):
            raise ValueError('Повтор Telegram ID у ШТАТ.')
        return people

    def allowed(self, uid):
        return any(p['id'] == uid for p in self.people())

    def catalogue(self):
        rows = self.store.data('Норми', 405)
        result = []
        for row in rows[5:]:
            row = list(row) + [''] * 8
            if row[7] == 'OK':
                result.append({'product': row[1], 'machine': row[0]})
        return result

    def source_reports(self, since=''):
        # Bounded by live grid size; source is NEVER written.
        since=since or min((o['placed_date'] for o in self.orders()),default=datetime.now(KYIV).date().isoformat())
        def fetch():
            metadata = self.reports.client.get(spreadsheetId=self.reports.id,
                fields='sheets.properties').execute()
            months='січень лютий березень квітень травень червень липень серпень вересень жовтень листопад грудень'.split()
            ranges=[]
            for sheet in metadata['sheets']:
                prop=sheet['properties'];title=prop['title'];parts=title.split()
                relevant=title=='Звіт'
                if len(parts)==2 and parts[0] in months and parts[1].isdigit():
                    month=f'{int(parts[1]):04d}-{months.index(parts[0])+1:02d}'
                    relevant=month>=since[:7]
                if relevant:
                    end=prop['gridProperties']['rowCount']
                    if end>20000:
                        raise ValueError('Аркуш звітів завеликий; потрібна перевірка діапазону власником.')
                    ranges.append(quoted(title)+f'!A1:Z{end}')
            if not ranges or not any(r.startswith(quoted('Звіт')+'!') for r in ranges):
                raise ValueError('Не знайдено аркуш Звіт у МФ ЗВІТИ.')
            chunks=self.reports.client.values().batchGet(spreadsheetId=self.reports.id,ranges=ranges,
                valueRenderOption='FORMATTED_VALUE').execute().get('valueRanges',[])
            combined=[]
            for chunk in chunks:
                values=chunk.get('values',[])
                if not values or values[0][:3]!=['ID','Дата','Зміна'] or len(values[0])<26 or values[0][11]!='Працівник' or values[0][25]!='Примітка':
                    raise ValueError('Змінилася структура МФ ЗВІТИ або місячного архіву.')
                combined.extend(values if not combined else values[1:])
            return combined
        rows = self.reports._read(('production-reports',since), fetch)
        if not rows or rows[0][:3] != ['ID', 'Дата', 'Зміна'] or rows[0][11] != 'Працівник' or rows[0][25] != 'Примітка':
            raise ValueError('Змінилася структура МФ ЗВІТИ.')
        out = []
        members={p['name'] for p in self.people()}
        for row in rows[1:]:
            row = list(row) + [''] * 26
            if row[11] not in members or row[6] not in ('Головний', 'Паралельний'):
                continue
            try:
                report_date = iso_date(row[1])
                if report_date<since:
                    continue
                qty = number(row[16]) if row[16] else 0
                scrap = number(row[17]) if row[17] else 0
                good = number(row[18]) if row[18] else qty - scrap
            except ValueError:
                raise ValueError('Некоректна дата або кількість у звіті дільниці; автоматичний підрахунок зупинено.') from None
            code = str(row[12]).replace(',', '.')
            # Only the equivalences explicitly approved by the owner.
            machine = {'1.3': 'Лазер 1,2 — комбінований', '1.1': 'Лазер 1,1 — листоріз',
                       '2.1': 'Вальці 2,1', '2.2': 'Вальці 2,2'}.get(code, '')
            if code != '10' and not machine:
                continue
            out.append({'id': str(row[0]), 'date': report_date, 'worker': row[11],
                        'product': row[15], 'good': good, 'scrap': scrap,
                        'note': row[25], 'machine': machine})
        return out

    def orders(self):
        if LEDGER not in self.store.titles():
            return []
        result = []
        for row in self.store.data(LEDGER, None)[1:]:
            if row and len(row) > 1 and row[1]:
                result.append(json.loads(row[1]))
        return result

    def prepare(self, uid, event_id, project, placed_date, due_date, items):
        if project not in PROJECTS:
            raise ValueError('Проєкт має бути ДОК, Кузня або Сурікова.')
        placed_date = iso_date(placed_date) or datetime.now(KYIV).date().isoformat()
        due_date = iso_date(due_date)
        if due_date and due_date < placed_date:
            raise ValueError('Дедлайн раніше дати розміщення.')
        people = {p['id']: p for p in self.people()}
        valid = {(r['product'], r['machine']) for r in self.catalogue()}
        cleaned = []
        permitted = {'ДОК': {'Труба 54х1,5х109', 'Труба 54х1,5х180'},
                     'Кузня': {'Труба 54х1,5х166', 'Труба 54х1,5х200', 'Труба 54х1,5х216'},
                     'Сурікова': {'Труба 40х3х125,5_AL', 'В_40х3х(113+0,6)_AL', 'Коло d31,1_NJ'}}
        for item in items:
            quantity = number(item['quantity'])
            ids = list(dict.fromkeys(item['operator_ids']))
            if quantity <= 0 or not quantity.is_integer() or not ids or not set(ids) <= set(people):
                raise ValueError('Потрібні додатна ціла кількість та чинні оператори зі ШТАТ.')
            if (item['product'], item['machine']) not in valid or item['product'] not in permitted[project]:
                raise ValueError('Номенклатура/верстат не відповідає нормам або проєкту.')
            if any(x['product'] == item['product'] and x['machine'] == item['machine'] for x in cleaned):
                raise ValueError('Об’єднай повторну позицію в одну кількість і список операторів.')
            cleaned.append({'product': item['product'], 'machine': item['machine'],
                            'quantity': quantity, 'operators': [people[p] for p in ids]})
        if not cleaned or len(cleaned) > 12:
            raise ValueError('Потрібно від 1 до 12 позицій.')
        order_id = 'PR-' + digest([uid, str(event_id), project, placed_date, due_date, cleaned])[:16]
        existing = next((o for o in self.orders() if o['id'] == order_id), None)
        if existing:
            return existing
        for i, item in enumerate(cleaned, 1):
            item['id'] = order_id + '-' + str(i)
        order = {'id': order_id, 'project': project, 'placed_date': placed_date, 'due_date': due_date,
                 'items': cleaned, 'baseline_ids': [], 'notices': [], 'author': uid, 'version': 1}
        targets = sorted({p['id'] for line in cleaned for p in line['operators']})
        order['notices'] = [{'recipient': target, 'text': notice(order, target)} for target in targets]
        return order

    def _grid(self):
        meta = self.store.client.get(spreadsheetId=self.store.id, fields='sheets.properties').execute()
        return next(s['properties'] for s in meta['sheets'] if s['properties']['title'] == 'Замовлення')

    def commit(self, order):
        existing = next((o for o in self.orders() if o['id'] == order['id']), None)
        if existing:
            return existing, False
        # Revalidate current employment, identity, product and machine at click time.
        people = self.people()
        valid = {(r['product'], r['machine']) for r in self.catalogue()}
        for line in order['items']:
            if any(p not in people for p in line['operators']) or (line['product'], line['machine']) not in valid:
                raise ValueError('Доступ оператора або норми змінилися. Підготуй завдання знову.')
        order = json.loads(json.dumps(order))
        order['baseline_ids'] = sorted({r['id'] for r in self.source_reports(order['placed_date']) if r['id']})
        order['created_at'] = datetime.now(KYIV).isoformat()
        grid = self._grid()
        col = PROJECTS[order['project']]
        visible = self.store.client.values().get(spreadsheetId=self.store.id,
            range=quoted('Замовлення') + '!A1:K' + str(grid['gridProperties']['rowCount'])).execute().get('values', [])
        last = max((i for i, row in enumerate(visible) if any(row[col:col+3])), default=1)
        start = max(2, last + 2)
        order['view_row'] = start
        ledger = next((s for s in self.store.client.get(spreadsheetId=self.store.id,
            fields='sheets.properties').execute()['sheets'] if s['properties']['title'] == LEDGER), None)
        requests = []
        if ledger is None:
            ledger_id = 2061217011
            requests.append({'addSheet': {'properties': {'sheetId': ledger_id, 'title': LEDGER, 'hidden': True,
                                                        'gridProperties': {'rowCount': 1000, 'columnCount': 2}}}})
            requests.append({'updateCells': {'range': {'sheetId': ledger_id, 'startRowIndex': 0, 'endRowIndex': 1,
                                                      'startColumnIndex': 0, 'endColumnIndex': 2},
                'rows': [{'values': [{'userEnteredValue': {'stringValue': 'ID'}}, {'userEnteredValue': {'stringValue': 'Дані JSON'}}]}], 'fields': 'userEnteredValue'}})
        else:
            ledger_id = ledger['properties']['sheetId']
        payload = json.dumps(order, ensure_ascii=False, separators=(',', ':'))
        if len(payload) > 45000:
            raise ValueError('Запис партії завеликий; потрібен коротший період джерела звітів.')
        requests += self.view_requests(order, {line['id']: 0 for line in order['items']}, grid)
        requests.append({'appendCells': {'sheetId': ledger_id,
            'rows': [{'values': [{'userEnteredValue': {'stringValue': order['id']}}, {'userEnteredValue': {'stringValue': payload}}]}], 'fields': 'userEnteredValue'}})
        self.store._invalidate()
        self.store.client.batchUpdate(spreadsheetId=self.store.id, body={'requests': requests}).execute()
        verified = next((o for o in self.orders() if o['id'] == order['id']), None)
        if verified != order:
            raise ValueError('Не вдалося підтвердити запис партії; перевір стан перед повтором.')
        return order, True

    def view_requests(self, order, counts, grid, quantities_only=False):
        col, start, sid = PROJECTS[order['project']], order['view_row'], grid['sheetId']
        quantity_text = lambda line: f"План: {line['quantity']:g}\nГотово: {counts[line['id']]:g}\nЗалишок: {max(0, line['quantity']-counts[line['id']]):g}"
        rows = [['Дата розміщення', 'Дедлайн', 'Кількість'],
                [show_date(order['placed_date']), show_date(order['due_date']), sum(l['quantity'] for l in order['items'])],
                ['Номенклатура', 'Оператор', 'Кількість']]
        rows += [[line['product'] + '\n' + line['machine'], '\n'.join(p['name'] for p in line['operators']), quantity_text(line)] for line in order['items']]
        end = start + len(rows)
        requests = []
        if end > grid['gridProperties']['rowCount']:
            requests.append({'updateSheetProperties': {'properties': {'sheetId': sid, 'gridProperties': {'rowCount': end + 50}}, 'fields': 'gridProperties.rowCount'}})
        if quantities_only:
            for i, line in enumerate(order['items'], start+3):
                requests.append({'updateCells': {'range': {'sheetId': sid, 'startRowIndex': i, 'endRowIndex': i+1, 'startColumnIndex': col+2, 'endColumnIndex': col+3},
                    'rows': [{'values': [{'userEnteredValue': {'stringValue': quantity_text(line)}}]}], 'fields': 'userEnteredValue'}})
            return requests
        requests.append({'updateCells': {'range': {'sheetId': sid, 'startRowIndex': start, 'endRowIndex': end, 'startColumnIndex': col, 'endColumnIndex': col+3},
            'rows': [{'values': [{'userEnteredValue': {'numberValue' if isinstance(v, (int, float)) else 'stringValue': v}} for v in row]} for row in rows], 'fields': 'userEnteredValue'}})
        base = {'sheetId': sid, 'startRowIndex': start, 'endRowIndex': end, 'startColumnIndex': col, 'endColumnIndex': col+3}
        requests.append({'repeatCell': {'range': base, 'cell': {'userEnteredFormat': {'wrapStrategy': 'WRAP', 'verticalAlignment': 'MIDDLE',
            'numberFormat': {'type': 'TEXT'}, 'horizontalAlignment': 'LEFT'}}, 'fields': 'userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment,userEnteredFormat.numberFormat,userEnteredFormat.horizontalAlignment'}})
        pale={'ДОК':{'red':240/255,'green':245/255,'blue':241/255},
              'Кузня':{'red':239/255,'green':244/255,'blue':248/255},
              'Сурікова':{'red':250/255,'green':245/255,'blue':237/255}}
        requests.append({'repeatCell':{'range':base,'cell':{'userEnteredFormat':{'backgroundColor':pale[order['project']]}},'fields':'userEnteredFormat.backgroundColor'}})
        requests.append({'updateDimensionProperties': {'range': {'sheetId': sid, 'dimension': 'ROWS', 'startIndex': start, 'endIndex': end}, 'properties': {'pixelSize': 132}, 'fields': 'pixelSize'}})
        for offset in (0, 2):
            requests.append({'repeatCell': {'range': {**base, 'startRowIndex': start+offset, 'endRowIndex': start+offset+1},
                'cell': {'userEnteredFormat': {'textFormat': {'bold': True}}}, 'fields': 'userEnteredFormat.textFormat.bold'}})
        for i, line in enumerate(order['items'], start+3):
            requests.append({'updateCells': {'range': {'sheetId': sid, 'startRowIndex': i, 'endRowIndex': i+1, 'startColumnIndex': col, 'endColumnIndex': col+1},
                'rows': [{'values': [{'note': line['id']}]}], 'fields': 'note'}})
        return requests

    def status(self, uid, owner=False, day=''):
        if not owner and not self.allowed(uid):
            raise ValueError('Немає доступу до виробничих завдань.')
        orders = self.orders()
        # Filter before reading reports and before returning any data to model.
        visible = orders if owner else [o for o in orders if any(p['id'] == uid for l in o['items'] for p in l['operators'])]
        if not visible:
            return {'ok': True, 'orders': [], 'issues': []}
        counts, issues = calculate(orders, self.source_reports(), {line['product'] for o in orders for line in o['items']})
        output = []
        for order in visible:
            items = []
            for line in order['items']:
                if not owner and not any(p['id'] == uid for p in line['operators']):
                    continue
                made = counts[line['id']]
                if not owner and made >= line['quantity']:
                    continue
                if day and order['placed_date'] > iso_date(day):
                    continue
                items.append({'id': line['id'], 'product': line['product'], 'machine': line['machine'],
                              'planned': line['quantity'], 'made': made, 'remaining': max(0, line['quantity']-made),
                              'operators': line['operators'] if owner else [p for p in line['operators'] if p['id'] == uid]})
            if items:
                output.append({'id': order['id'], 'project': order['project'], 'placed_date': order['placed_date'],
                               'due_date': order['due_date'], 'items': items})
        return {'ok': True, 'orders': output, 'issues': issues if owner else [], 'source': 'МФ ЗВІТИ'}

    def refresh_view(self):
        orders = self.orders()
        if not orders:
            return {'ok': True, 'orders': 0, 'issues': []}
        counts, issues = calculate(orders, self.source_reports(), {line['product'] for o in orders for line in o['items']})
        requests = []
        grid = self._grid()
        current = self.store.client.values().get(spreadsheetId=self.store.id,
            range=quoted('Замовлення')+'!A1:K'+str(grid['gridProperties']['rowCount'])).execute().get('values', [])
        for order in orders:
            col=PROJECTS[order['project']]
            expected=[[line['product']+'\n'+line['machine'], '\n'.join(p['name'] for p in line['operators'])] for line in order['items']]
            actual=[(current[order['view_row']+3+i]+['']*11)[col:col+2]
                    if order['view_row']+3+i<len(current) else [] for i in range(len(expected))]
            if actual!=expected:
                issues.append({'order_id':order['id'],'reason':'Позиції у Замовлення змінено вручну; не перезаписував.'})
                continue
            requests += self.view_requests(order, counts, grid, quantities_only=True)
        self.store._invalidate('Замовлення')
        if requests:
            self.store.client.batchUpdate(spreadsheetId=self.store.id, body={'requests': requests}).execute()
        return {'ok': True, 'orders': len(orders), 'issues': issues}
