#!/usr/bin/env python3
"""Opt-in user hooks for the first text turn of a new projectless Mac chat."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import sys
import tempfile
import time

import router as r
from policy import Stop

CODEX=Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser().resolve()
EVENTS=("SessionStart","UserPromptSubmit")
DAY=re.compile(r"20\d\d[-_.](?:0[1-9]|1[0-2])[-_.](?:0[1-9]|[12]\d|3[01])")
TTL=86400

def store():
    return r.HOME/"desktop.json"

def hooks():
    return CODEX/"hooks.json"

def entries():
    command=shlex.join([sys.executable,str(Path(__file__).resolve()),"event"])
    return {name:{"hooks":[{"type":"command","command":command,"timeout":7}]}
            for name in EVENTS}

def no_duplicates(pairs):
    out={}
    for k,v in pairs:
        if k in out:
            raise Stop("Повторяющийся ключ в hooks.json. Изменения не внесены.")
        out[k]=v
    return out

def update_hooks(add,items):
    path=hooks()
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise Stop("Проверьте hooks.json. Символические ссылки не поддерживаются.")
    before=path.read_bytes() if path.exists() else None
    obj=json.loads(before,object_pairs_hook=no_duplicates) if before is not None else {}
    if not isinstance(obj,dict) or not isinstance(obj.get("hooks",{}),dict):
        raise Stop("Неизвестный формат hooks.json.")
    source=obj.setdefault("hooks",{})
    touched=False
    for name in EVENTS:
        row=items[name]
        groups=source.get(name,[])
        if not isinstance(groups,list):
            raise Stop("Неизвестная структура hooks.json.")
        if add:
            if row in groups:
                continue
            if any("desktop.py" in str(group) and "event" in str(group)
                   and "CodexRouterNewChat" in str(group) for group in groups):
                raise Stop("Обнаружена другая версия глобального хука. Сначала отключите её.")
            source[name]=groups+[row]
            touched=True
        elif row in groups:
            groups.remove(row)
            if not groups:
                source.pop(name)
            touched=True
    if not touched:
        return
    if before is not None:
        with tempfile.NamedTemporaryFile(dir=r.HOME,prefix="hooks-backup-",suffix=".json",delete=False) as b:
            b.write(before)
        print("Копия прежнего файла •",b.name)
    CODEX.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.is_symlink() or (path.read_bytes() if path.exists() else None)!=before:
        raise Stop("Файл изменился. Повторите после проверки.")
    r.save(path,obj)

def connect():
    r.config()
    rows=entries()
    if store().exists() and r.load(store()).get("entries")!=rows:
        raise Stop("Изменился путь программы. Сначала выполните disconnect.")
    update_hooks(True,rows)
    state={"entries":rows,"mode":"probe","tokens":["check-"+secrets.token_hex(5) for _ in range(2)],
           "samples":[],"until":time.time()+1800}
    r.save(store(),state)
    print("Проверьте оба пользовательских хука в /hooks и перезапустите приложение.")
    print("В двух РАЗНЫХ новых локальных чатах рядом с «Недавними» отправьте по одной строке в указанном порядке.")
    print(*state["tokens"],sep="\n")
    print("Затем в течение 30 минут выполните python3 desktop.py activate")

def disconnect():
    if not store().exists():
        print("Нет активной настройки.")
        return
    state=r.load(store())
    state["mode"]="off"
    r.save(store(),state)
    update_hooks(False,state["entries"])
    store().unlink()
    print("Маршрутизация выключена. Перезапустите Codex. Другие хуки сохранены.")

def excluded(cwd,cfg):
    if not cwd.is_absolute() or cwd==Path.home() or Path.home() not in cwd.parents:
        return True
    targets=[r.ROOT,r.HOME,CODEX]
    targets.extend(Path(p["path"]).expanduser().resolve() for p in cfg["projects"].values() if p.get("path"))
    if any(cwd==p or p in cwd.parents for p in targets):
        return True
    return any((d/".git").exists() for d in (cwd,*cwd.parents) if d!=Path.home() and Path.home() in d.parents)

def shape(sample):
    """Learn a narrow sibling pattern, never a generic home-directory prefix."""
    parent=sample.parent
    dated=bool(DAY.fullmatch(parent.name))
    base=parent.parent if dated else parent
    same_day=bool(DAY.fullmatch(sample.name))
    if same_day:
        dated=False
        base=sample.parent
    if (base==Path.home() or Path.home() not in base.parents
        or not any("codex" in s.lower() or "chatgpt" in s.lower()
                   for s in base.relative_to(Path.home()).parts)):
        raise Stop("Нет узкого шаблона папок Codex. Не включаю автоперехват. Используйте router.py new.")
    return {"base":str(base),"date":dated,"day_only":same_day}

def fits(cwd,rule):
    try:
        parts=cwd.relative_to(Path(rule["base"])).parts
    except ValueError:
        return False
    if rule["date"]:
        return len(parts)==2 and bool(DAY.fullmatch(parts[0]))
    return len(parts)==1 and (not rule["day_only"] or bool(DAY.fullmatch(parts[0])))

def activate():
    state=r.load(store())
    if state.get("mode")!="probe" or len(state["samples"])!=2 or state["until"]<time.time():
        raise Stop("Нет двух свежих тестов. Проверьте /hooks и повторите connect.")
    a,b=[Path(x["cwd"]) for x in state["samples"]]
    cfg=r.config()
    rule=shape(a)
    if (not fits(b,rule) or shape(b)!=rule or (a==b and not rule["day_only"])
        or any(excluded(p,cfg) for p in [a,b])):
        raise Stop("Не удалось отличить новые чаты от обычных проектов. Используйте router.py new.")
    print("Папки тестовых чатов •",a,b,sep="\n")
    suffix="/YYYY-MM-DD/*" if rule["date"] else "/YYYY-MM-DD" if rule["day_only"] else "/*"
    print("Будут перехвачены первые сообщения новых сессий в",rule["base"]+suffix)
    print("Если там также есть обычные рабочие папки, не включайте этот режим.")
    if input("Введите YES для включения • ").strip()!="YES":
        raise Stop("Активация отменена.")
    r.save(store(),{"mode":"active","entries":state["entries"],"rule":rule})
    print("Готово. Запустите python3 router.py serve и создайте новый локальный чат.")

@contextlib.contextmanager
def gate():
    with (r.HOME/"event.lock").open("a") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        yield

def process(msg):
    if not store().is_file() or os.environ.get("CODEX_ROUTER_CHILD")=="1":
        return
    sid=msg.get("session_id")
    raw=msg.get("cwd")
    name=msg.get("hook_event_name")
    if (not isinstance(sid,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{3,160}",sid)
        or not raw or not Path(raw).is_absolute() or name not in EVENTS):
        return
    cwd=Path(raw).resolve()
    now=time.time()
    with gate():
        state=r.load(store())
        mode=state.get("mode")
        if mode not in ("active","probe"):
            return
        if mode=="probe" and state["until"]<now:
            return
        if mode=="active" and not fits(cwd,state["rule"]):
            return
        if excluded(cwd,r.config()):
            return
        cache=r.HOME/"sessions.json"
        records=r.load(cache) if cache.exists() else {}
        records={k:v for k,v in records.items() if now-v["ts"]<TTL}
        if name=="SessionStart":
            if msg.get("source")=="startup":
                records.setdefault(sid,{"ts":now,"cwd":str(cwd),"mode":mode})
            else:
                records.pop(sid,None)
            r.save(cache,records)
            return
        rec=records.get(sid)
        if not rec or rec.get("cwd")!=str(cwd) or rec.get("mode")!=mode:
            return
        turn=msg.get("turn_id")
        if "used" in rec:
            if turn and rec["used"]==turn:
                return "Повтор того же события остановлен."
            return
        text=msg.get("prompt")
        if not isinstance(text,str) or not text.strip():
            records.pop(sid,None)
            r.save(cache,records)
            return
        if mode=="probe":
            records.pop(sid,None)
            r.save(cache,records)
            n=len(state["samples"])
            if n==2 or text.strip()!=state["tokens"][n]:
                return
            if any(p["id"]==sid for p in state["samples"]):
                return "Откройте отдельный новый чат."
            state["samples"].append({"id":sid,"cwd":str(cwd)})
            r.save(store(),state)
            return "Проверка "+str(n+1)+"/2. Задача не запускалась."
        rec["used"]=turn
        r.save(cache,records)
    if text.strip().lower()=="router-test":
        return "Тест Router пройден. Перехвачено первое сообщение. Вызовов Jev и Codex нет."
    if len(text)>24000:
        return "Слишком длинный запрос. Максимум 24 000 символов."
    try:
        decision=r.submit_desktop(text)
    except Stop as exc:
        return str(exc)
    except OSError:
        return "Router недоступен или очередь заполнена. Проверьте serve. Для повтора откройте новый чат."
    if decision=="here":
        return
    if decision=="queued":
        return "Передано Router. Проект выбран. После успешного выполнения Router откроет целевой чат."
    return "Router остановил запуск. "+decision

def main():
    os.umask(0o077)
    action=sys.argv[1] if len(sys.argv)>1 else ""
    if action=="event":
        try:
            reason=process(json.load(sys.stdin))
        except (OSError,ValueError,TypeError,KeyError,Stop):
            reason=None
        if reason:
            print(json.dumps({"decision":"block","reason":reason},ensure_ascii=False))
        return
    if action not in ("connect","activate","disconnect","status"):
        raise Stop("Команды • connect, activate, status, disconnect")
    if not r.HOME.is_dir() or r.HOME.is_symlink() or r.HOME.stat().st_uid!=os.getuid():
        raise Stop("Сначала выполните python3 router.py setup.")
    if action=="status":
        state=r.load(store()) if store().exists() else {}
        print("Режим •",state.get("mode","off"),"Проверки •",len(state.get("samples",[])))
        print("Шаблон •",state.get("rule","—"))
        return
    with r.lock(),gate():
        {"connect":connect,"activate":activate,"disconnect":disconnect}[action]()

if __name__=="__main__":
    try:
        main()
    except (Stop,ValueError,OSError,KeyError,TypeError) as exc:
        sys.exit("Router • "+str(exc))
