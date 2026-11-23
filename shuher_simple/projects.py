"""Confirmed project catalogue and owner-only approval workflow.

Projects are approved only when present in the current 'Проєкти' tab.
New requests do not grant project validity until the owner approves them.
"""
import re
import hashlib


def create_owner_project(store, name, owner):
    """One serialized operation; an explicit owner request is approval."""
    name=' '.join(str(name or '').split())
    if not name or len(name)>90:
        raise ValueError('Назва проєкту має містити 1–90 символів.')
    existing=canonical_project(store,name)
    created=False
    if not existing:
        rid='PR-'+hashlib.sha256(_norm(name).encode()).hexdigest()[:24]
        created=store.append_record('Проєкти',{'Назва проєкту':name,'Статус':'Діючий'},rid,owner)
    name=existing or name
    # An owner can create a project that a worker has already requested.
    headers,rows=store.read_table('Запити на проєкти')
    for row in rows:
        fields=dict(zip(headers,row))
        if _norm(fields.get('Назва проєкту'))==_norm(name) and fields.get('Статус')=='Очікує погодження':
            store.update_field('Запити на проєкти',fields['ID'],'Погодив',owner)
            from store import now
            store.update_field('Запити на проєкти',fields['ID'],'Дата рішення',now())
            store.update_field('Запити на проєкти',fields['ID'],'Статус','Погоджено')
    return created,name


def request_project(store, name, author, reason, record_id):
    name=' '.join(str(name or '').split())
    if not name or len(name)>90:
        raise ValueError('Назва проєкту має містити 1–90 символів.')
    existing=canonical_project(store,name)
    if existing:return None,existing
    headers,rows=store.read_table('Запити на проєкти')
    for row in rows:
        fields=dict(zip(headers,row))
        if _norm(fields.get('Назва проєкту'))==_norm(name) and fields.get('Статус')=='Очікує погодження':
            return fields['ID'],fields['Назва проєкту']
    store.append_project_request(record_id,name,author,reason)
    return record_id,name


def _norm(value):
    return " ".join(str(value or "").strip().casefold().split())


def approved_projects(store):
    headers,rows=store.read_table("Проєкти")
    if "Назва проєкту" not in headers:
        raise ValueError("У довіднику «Проєкти» немає колонки «Назва проєкту».")
    col=headers.index("Назва проєкту")
    entries=[]
    seen=set()
    for row in rows:
        name=str(row[col]).strip() if col<len(row) else ""
        if name and _norm(name) not in seen:
            entries.append(name)
            seen.add(_norm(name))
    return entries


def canonical_project(store,requested):
    candidate=_norm(requested)
    if not candidate or candidate in ("null","none","невідомо","-"):
        return None
    return next((s for s in approved_projects(store) if _norm(s)==candidate),None)


def explicit_project_in_message(store,text):
    """Accept project only when named as a project, never by substring guess."""
    message=str(text or "")
    for name in sorted(approved_projects(store),key=len,reverse=True):
        pattern=(r"(?:\bпроєкт(?:у|а|і|ом)?\b|"
                 r"\bпроект(?:у|а|і|ом)?\b)"
                 r"\s*[:\-—]?\s*"+re.escape(name)+r"(?=$|[\s,.;!?])")
        if re.search(pattern,message,re.IGNORECASE):
            return name
    return None



def unique_explicit_project(store,text):
    """Return project only if ONE distinct approved project is explicitly named.

    Multi-document messages may mention different projects. Never silently
    assign the project of a paid-card purchase to an unrelated invoice.
    """
    message=str(text or "")
    matches=[]
    for name in approved_projects(store):
        pattern=(r"(?:\bпроєкт(?:у|а|і|ом)?\b|"
                 r"\bпроект(?:у|а|і|ом)?\b)"
                 r"\s*[:\-—]?\s*"+re.escape(name)+r"(?=$|[\s,.;!?])")
        if re.search(pattern,message,re.IGNORECASE):
            matches.append(name)
    return matches[0] if len(matches)==1 else None

def select_project_message(store,purpose="запису"):
    names=approved_projects(store)
    return (
        "На який проєкт віднести "+purpose+"?\n"
        + "\n".join(f"{i}. {name}" for i,name in enumerate(names,1))
        + "\n\nНадішли номер або точну назву проєкту. "
        "Якщо потрібного немає, напиши «новий: назва проєкту». "
        "Новий проєкт затверджує тільки власник."
    )


def select_project_answer(store,text):
    options=approved_projects(store)
    answer=str(text or "").strip()
    if answer.isdigit():
        index=int(answer)-1
        return options[index] if 0<=index<len(options) else None
    return next((name for name in options if _norm(name)==_norm(answer)),None)


def requested_new_project(text):
    s=str(text or "").strip()
    if not re.match(r"^новий(?:\s+проєкт)?\s*[:：-]\s*",s,re.IGNORECASE):
        return None
    name=re.sub(r"^новий(?:\s+проєкт)?\s*[:：-]\s*","",s,flags=re.IGNORECASE).strip()
    if not name or len(name)>90:
        raise ValueError("Напиши назву нового проєкту (до 90 символів).")
    return name


def approve_new_project(store,record_id,owner):
    headers,_,row=store._lookup("Запити на проєкти",record_id)
    data={h:str(row[i]).strip() if i<len(row) else "" for i,h in enumerate(headers)}
    name=data.get("Назва проєкту","")
    if not name:
        raise ValueError("У запиті немає назви проєкту.")
    status=data.get("Статус","")
    if status=="Відхилено":
        raise ValueError("Відхилений запит не можна затверджувати повторно.")
    if status=="Погоджено":
        return False,name
    if status!="Очікує погодження":
        raise ValueError("Цей запит не очікує погодження.")
    found=canonical_project(store,name)
    # Deterministic ID prevents duplicate projects if Telegram retries.
    project_id="PR-"+record_id
    created=False if found else store.append_record("Проєкти",{
        "Назва проєкту":name,"Статус":"Діючий",
        "Примітка":"Погоджено власником за запитом "+record_id,
    },project_id,owner)
    try:
        store.update_field("Запити на проєкти",record_id,"Погодив",owner)
        store.update_field("Запити на проєкти",record_id,"Статус","Погоджено")
    except Exception:
        raise ValueError("Проєкт додано, але статус запиту не оновлено. "
                         "Перевір «Проєкти» перед повторною дією.")
    return created,name


def decide_project(store,record_id,owner,approve,decision_time):
    """Run the complete owner decision in one serialized Sheets operation."""
    if approve:
        created,name=approve_new_project(store,record_id,owner)
        store.update_field("Запити на проєкти",record_id,"Дата рішення",decision_time)
        return created,name
    headers,_,row=store._lookup("Запити на проєкти",record_id)
    fields=dict(zip(headers,row))
    status=fields.get("Статус","")
    if status=="Відхилено":
        return False,fields.get("Назва проєкту","")
    if status!="Очікує погодження":
        raise ValueError("Рішення щодо цього запиту вже змінилося. Перевір його статус.")
    store.update_field("Запити на проєкти",record_id,"Статус","Відхилено")
    store.update_field("Запити на проєкти",record_id,"Погодив",owner)
    store.update_field("Запити на проєкти",record_id,"Дата рішення",decision_time)
    return True,fields.get("Назва проєкту","")
