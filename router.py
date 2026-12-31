#!/usr/bin/env python3
"""Local macOS Codex Router. Python 3.9+, no pip packages."""
import argparse
import contextlib
import fcntl
import getpass
import queue
import threading
import json
import os
from pathlib import Path
import re
import shlex
import stat
import select
import subprocess
import sys
import tempfile
import time

from bridge import Codex,chat_link,checked_id,draft_link,safe_print,score
from discovery import discover
from policy import Stop,classify,select_model,choose_chat,parse

ROOT=Path(__file__).resolve().parent
INBOX=ROOT/"Inbox"
HOME=Path.home()/"Library/Application Support/LocalCodexRouterNewChat"
CFG=HOME/"projects.json"
HISTORY=HOME/"threads.json"
PIPE=HOME/"in.fifo"
EXAMPLE=ROOT/"projects.example.json"
MAX=160000

def load(file):
    return json.loads(file.read_text(encoding="utf-8"))

def save(file,value):
    data=json.dumps(value,ensure_ascii=False,indent=2)+"\n"
    with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=file.parent,delete=False) as f:
        f.write(data)
    os.replace(f.name,file)

def config():
    if not CFG.is_file():
        raise Stop("Сначала выполните python3 router.py setup.")
    return load(CFG)

def child_env():
    return {k:v for k,v in os.environ.items() if k!="OPENCODE_API_KEY"}

def dialog(text,buttons=("Отмена","Далее"),kind="dialog",rows=None):
    if sys.platform!="darwin":
        raise Stop("Диалог доступен на Mac. Для теста используйте preview или demo.")
    data={"text":text,"buttons":buttons,"input":kind=="input","type":kind,"rows":rows}
    r=subprocess.run(["/usr/bin/osascript","-l","JavaScript",str(ROOT/"mac.js")],
          input=json.dumps(data,ensure_ascii=False),capture_output=True,encoding="utf-8",env=child_env())
    if r.returncode:
        raise Stop("Не удалось открыть окно macOS. "+safe_print(r.stderr)[:200])
    return r.stdout.rstrip("\r\n")

def alert(text):
    print(safe_print(text),flush=True)
    if os.environ.get("CODEX_ROUTER_BACKGROUND")=="1":
        message="Не удалось выполнить задачу. Проверьте проект и доступ к OpenCode Go."
        if text.startswith("Router • Нет однозначного проекта"):
            message="Проект не определён. В новом чате укажите точное название проекта или @код."
        elif text.startswith("Router • В этой папке отключена запись"):
            message="Проект доступен только для чтения. Для анализа начните новый чат с !read."
        subprocess.run(["/usr/bin/osascript","-e",
            'display notification "'+message+'" with title "Codex Router"'],
            env=child_env(),check=False)

def open_url(url):
    if sys.platform!="darwin":
        raise Stop("Открытие ссылки доступно на Mac.")
    if subprocess.run(["/usr/bin/open",url],capture_output=True,env=child_env()).returncode:
        raise Stop("macOS не открыла ссылку. Проверьте настольное приложение и схему codex://.")

def path_for(p):
    if not p.get("path"):
        raise Stop("Нет папки для «"+p["label"]+"». Запустите setup.")
    raw=Path(p["path"]).expanduser()
    if not raw.is_absolute() or not raw.is_dir() or raw.is_symlink():
        raise Stop("Нужна существующая абсолютная папка проекта без символьной ссылки.")
    path=raw.resolve()
    if p.get("discovered"):
        meta=path.stat()
        if (path!=raw or (path/".router-ignore").exists() or meta.st_uid!=os.getuid()
            or meta.st_mode & stat.S_IWOTH or p.get("identity")!=(meta.st_dev,meta.st_ino)):
            raise Stop("Автоматически найденная папка больше недоступна.")
    if (path==Path.home() or path==Path("/") or path==ROOT or ROOT in path.parents
        or path in ROOT.parents or HOME==path or HOME in path.parents or path in HOME.parents):
        raise Stop("Выберите отдельную рабочую папку вне Router и его настроек.")
    return path

def routing_config():
    cfg=config()
    if cfg.get("auto_discover") is not True:
        return cfg
    with Codex(ROOT) as server:
        try:
            records=server.projects()
        except Stop as exc:
            if not str(exc).startswith("project/list •"):
                raise
            print("Список Codex недоступен. Использую локальные папки.",file=sys.stderr)
            records=[]
    excluded=[HOME,Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser()]
    desktop=HOME/"desktop.json"
    if desktop.is_file():
        base=(load(desktop).get("rule") or {}).get("base")
        if base:
            excluded.append(Path(base))
    return discover(cfg,records,ROOT,excluded,path_for)

def setup():
    cfg=load(CFG if CFG.exists() else EXAMPLE)
    scope=dialog("Автоматический запуск без окна маршрута. Режим «Все тексты» передаёт в OpenCode Go текст новых чатов и описания всех проектов, включая расходы и документы клиентов. Не вводите секреты. В режиме «Без личных» распознанные личные запросы идут мимо Jev.",
                 ("Отмена","Без личных","Все тексты"))
    if scope not in ("Все тексты","Без личных"):
        raise Stop("Настройка отменена.")
    cfg["send_private_to_jev"]=scope=="Все тексты"
    for p in cfg["projects"].values():
        selected=dialog(p["label"]+"\nУкажите локальную папку. Отмена сохраняет прежний выбор или пропускает проект.",
                        kind="folder")
        if selected:
            candidate=dict(p,path=selected)
            p["path"]=str(path_for(candidate))
            rule=dialog(p["label"]+"\n"+p["path"]+"\nРазрешить автоматические изменения файлов по запросу? Проверяйте права подключённых инструментов отдельно.",("Отмена","Чтение и запись","Чтение"))
            if rule not in ("Чтение","Чтение и запись"):
                raise Stop("Настройка отменена.")
            p["write"]=rule=="Чтение и запись"
    paths=[v["path"] for v in cfg["projects"].values() if v["path"]]
    if not paths or len(set(paths))!=len(paths):
        raise Stop("Выберите хотя бы одну папку. Папки проектов должны различаться.")
    if INBOX.is_symlink() or (INBOX/".codex").is_symlink():
        raise Stop("Недопустимая ссылка Inbox.")
    (INBOX/".codex").mkdir(parents=True,exist_ok=True)
    save(CFG,cfg)
    hook=INBOX/".codex/hooks.json"
    command=shlex.join([sys.executable,str(ROOT/"router.py"),"hook"])
    obj={"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command","command":command,"timeout":7}]}]}}
    if hook.exists() and load(hook)!=obj:
        raise Stop("Настройки сохранены. Существующий hooks.json отличается. Сначала проверьте его вручную.")
    save(hook,obj)
    guard=INBOX/"AGENTS.md"
    if not guard.exists():
        guard.write_text("This folder is an inbox only. Do not execute tasks, edit files or call tools here. "
            "If you receive the prompt, say in Russian that the Router hook did not intercept it. "
            "Ask the user to check /hooks in Codex CLI and the local router action.\n",encoding="utf-8")
    print("Настройки •",CFG)
    print("Следующий шаг • python3 desktop.py connect")

def preview(text,cfg):
    plan=classify(text,cfg)
    profile=cfg["profiles"][plan.level]
    p=cfg["projects"].get(plan.project,{})
    return " · ".join((plan.project or "уточнить проект",plan.topic or "без темы",
       profile.get("model") or profile["family"],profile["effort"],plan.mode,
       "планируется Jev" if plan.jev else "без Jev",plan.note)).rstrip(" ·")

def route(text,cfg):
    """Classify once. Only validated labels and scores affect execution."""
    plan=classify(text,cfg)
    if plan.jev:
        scores=score(plan.prompt,cfg)
        if not scores:
            raise Stop("Пустой ответ Jev. Запуск отменён.")
        plan=classify(text,cfg,scores)
    if not plan.project:
        raise Stop("Нет однозначного проекта. Укажите @проект из списка python3 router.py projects.")
    if plan.blocked_write:
        raise Stop("В этой папке отключена запись. Файлы не изменены. Для анализа используйте !read.")
    if plan.mode=="workspace-write" and not (plan.strong or plan.targeted):
        raise Stop("Недостаточно данных для автоматической записи. Укажите @"+plan.project+" или запросите !read.")
    if plan.mode=="draft" and "!draft" not in parse(text,cfg)[3]:
        raise Stop("Возможное внешнее или необратимое действие. Автозапуск остановлен. Для черновика добавьте !draft.")
    return plan

def background_status(stage):
    if os.environ.get("CODEX_ROUTER_BACKGROUND")=="1":
        try:
            save(HOME/"last-task.json",{"stage":stage,"time":time.time()})
        except OSError:
            pass

def run_task(text,cfg=None):
    background_status("routing")
    if cfg is None:
        cfg=routing_config()
    plan=route(text,cfg)
    background_status("project")
    p=cfg["projects"][plan.project]
    path=path_for(p)
    if plan.mode=="draft":
        return open_url(draft_link(path,plan.prompt))
    history=load(HISTORY) if HISTORY.exists() else {}
    tid=choose_chat(plan,p,history,path)
    model_info=cfg["profiles"][plan.level]
    background_status("codex")
    with Codex(path) as server:
        model,effort=select_model(model_info,server.models())
        print("Автозапуск •",p["label"],model,effort,plan.mode,plan.source,
              "продолжение" if tid else "новый чат",flush=True)
        if path_for(p)!=path:
            raise Stop("Путь к проекту изменился.")
        background_status("launch")
        new_id=server.launch(plan,model,effort,tid,project_id=p.get("project_id"))
    if plan.topic:
        history[plan.project+"/"+plan.topic]={"id":new_id,"cwd":str(path),"time":time.time()}
        save(HISTORY,history)
    print("Ход завершён. Открываю локальный чат • "+chat_link(new_id),flush=True)
    background_status("open")
    open_url(chat_link(new_id))

@contextlib.contextmanager
def lock():
    with (HOME/"router.lock").open("a") as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("Router уже запущен. Для ask или bind сначала остановите serve через Ctrl+C.")
        yield

def bind(project,topic,link):
    cfg=config()
    if project not in cfg["projects"] or topic not in cfg["projects"][project]["topics"]:
        raise Stop("Неизвестный проект или тема.")
    tid=checked_id(link.removeprefix("codex://threads/"))
    path=path_for(cfg["projects"][project])
    with Codex(path) as server:
        server.check(tid)
    history=load(HISTORY) if HISTORY.exists() else {}
    history[project+"/"+topic]={"id":tid,"cwd":str(path),"time":time.time()}
    save(HISTORY,history)
    print("Привязано",project,topic,chat_link(tid))

def submit(data):
    # A single writer. Opening a FIFO without a live reader fails immediately.
    with (HOME/"send.lock").open("a") as gate:
        fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
        meta=PIPE.lstat()
        if not stat.S_ISFIFO(meta.st_mode) or meta.st_uid!=os.getuid():
            return False
        fd=os.open(PIPE,os.O_WRONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
        deadline=time.monotonic()+3
        try:
            if not os.path.samestat(meta,os.fstat(fd)):
                return False
            remaining=memoryview(data+b"\n")
            while remaining:
                if not select.select([], [fd], [], max(0,deadline-time.monotonic()))[1]:
                    return False
                try:
                    written=os.write(fd,remaining)
                    remaining=remaining[written:]
                except BlockingIOError:
                    continue
            # Keep the writer open so the next FIFO cannot reuse this inode.
            while time.monotonic()<deadline:
                try:
                    if not os.path.samestat(meta,PIPE.lstat()):
                        return True
                except FileNotFoundError:
                    return True
                time.sleep(.015)
            return False
        finally:
            os.close(fd)

def hook():
    reason="Router недоступен или занят. Проверьте действие serve и чат перед повтором."
    try:
        msg=json.load(sys.stdin)
        if (msg.get("hook_event_name")!="UserPromptSubmit" or not msg.get("cwd")
             or Path(msg["cwd"]).resolve()!=INBOX or not isinstance(msg.get("prompt"),str)):
            raise ValueError()
        data=json.dumps({"prompt":msg["prompt"]},ensure_ascii=False).encode()
        if len(data)>MAX or not msg["prompt"].strip():
            raise ValueError()
        if submit(data):
            reason="Запрос передан Router. Результат или причина остановки появится в терминале serve. Здесь дубль заблокирован."
    except (ValueError,OSError,TypeError,AttributeError):
        pass
    print(json.dumps({"decision":"block","reason":reason},ensure_ascii=False))

def receive():
    os.mkfifo(PIPE,0o600)
    try:
        with PIPE.open("rb") as stream:
            data=stream.readline(MAX+2)
            if not data.endswith(b"\n") or len(data)>MAX+1:
                return None
            try:
                value=json.loads(data)["prompt"]
                return value if isinstance(value,str) else None
            except (ValueError,TypeError,KeyError):
                return None
    finally:
        PIPE.unlink(missing_ok=True)

def read_agent_key():
    key=sys.stdin.buffer.read(1025)
    if not re.fullmatch(rb"[!-~]{1,1024}",key):
        raise Stop("Не удалось получить ключ из связки ключей.")
    os.environ["OPENCODE_API_KEY"]=key.decode("ascii")

def ensure_key():
    if not os.environ.get("OPENCODE_API_KEY","").strip() and sys.stdin.isatty():
        os.environ["OPENCODE_API_KEY"]=getpass.getpass("Ключ OpenCode Go на время сеанса (ввод скрыт) • ").strip()
    if not os.environ.get("OPENCODE_API_KEY","").strip():
        raise Stop("Нужен OPENCODE_API_KEY. Запустите serve в интерактивном терминале.")

def intake(tasks,slots):
    # Wait for a free slot before acknowledging another request.
    try:
        while True:
            slots.acquire()
            text=receive()
            if text:
                tasks.put(text)
            else:
                slots.release()
    except Exception as exc:
        tasks.put(exc)

def serve():
    config()
    ensure_key()
    if PIPE.exists() and stat.S_ISFIFO(PIPE.lstat().st_mode):
        PIPE.unlink()
    tasks=queue.Queue()
    slots=threading.BoundedSemaphore(9)
    threading.Thread(target=intake,args=(tasks,slots),daemon=True).start()
    print("Router ожидает задачи. Задачи выполняются последовательно. Ctrl+C остановит обработку и очистит очередь.",flush=True)
    try:
        while True:
            text=tasks.get()
            if isinstance(text,Exception):
                raise Stop("Канал Inbox недоступен. Перезапустите serve.") from text
            try:
                run_task(text)
                background_status("completed")
            except Exception as e:
                # Only record fixed diagnostic categories, never server replies or tasks.
                if isinstance(e,Stop):
                    if str(e).startswith("Нет однозначного проекта"):
                        background_status("ambiguous")
                    elif str(e).startswith("В этой папке отключена запись"):
                        background_status("read-only")
                    elif str(e).startswith(("Jev ","OpenCode Go ")):
                        code=re.search(r"HTTP (\d{3})",str(e))
                        background_status("jev"+(" "+code.group(1) if code else ""))
                alert("Router • "+safe_print(e)[:500])
            finally:
                slots.release()
    finally:
        if PIPE.exists() and stat.S_ISFIFO(PIPE.lstat().st_mode):
            PIPE.unlink()

def main():
    parser=argparse.ArgumentParser(description="Codex Router для macOS")
    parser.add_argument("command",choices=["setup","new","models","projects","demo","preview","check","ask","serve","hook","bind"])
    parser.add_argument("args",nargs="*")
    a=parser.parse_args()
    if a.command=="hook":
        return hook()
    if a.command=="new":
        config()
        if not INBOX.is_dir():
            raise Stop("Сначала выполните setup.")
        return open_url(draft_link(INBOX,""))
    if a.command=="demo":
        for text in ["Проверь SEO сайта","Сократи заголовок объявления на Авито","Минус 350 с карты на обед",
                     "Создай 3D-модель дома по чертежам","Сравни договоры ИЖС","Обнови сайт и объявления Авито","Опубликуй сайт"]:
            print(text,"\n  ",preview(text,load(EXAMPLE)))
        return
    if a.command=="projects":
        for key,p in routing_config()["projects"].items():
            if p.get("path"):
                print("@"+key,p["label"],"Codex" if p.get("project_id") else "папка",
                      "чтение и запись" if p["write"] else "чтение",p["path"],sep=" · ")
        return
    if a.command=="preview":
        return print(preview(" ".join(a.args) or sys.stdin.read(),routing_config() if CFG.exists() else load(EXAMPLE)))
    if a.command=="models":
        with Codex(ROOT) as server:
            models=server.models()
            for m in models:
                print(m["model"],", ".join(z["reasoningEffort"] for z in m["supportedReasoningEfforts"]))
            for name,p in load(CFG if CFG.exists() else EXAMPLE)["profiles"].items():
                print(name,"→",*select_model(p,models))
        return
    os.umask(0o077)
    HOME.mkdir(mode=0o700,parents=True,exist_ok=True)
    if HOME.is_symlink() or HOME.stat().st_uid!=os.getuid():
        raise Stop("Проверьте каталог настроек.")
    HOME.chmod(0o700)
    with lock():
        if a.command=="setup":
            return setup()
        if a.command=="check":
            cfg=config()
            ensure_key()
            result=route("Проверь SEO сайта",cfg)
            print("Jev •",result.project,result.level,result.mode,"• задача не запускалась")
            return
        if a.command=="serve":
            if a.args==["keychain"]:
                read_agent_key()
            return serve()
        if a.command=="bind":
            if len(a.args)!=3:
                raise Stop("Пример • python3 router.py bind site seo ID")
            return bind(*a.args)
        text=sys.stdin.read() if a.args==["-"] else (" ".join(a.args) or dialog("Напишите или продиктуйте задачу",kind="input"))
        if text.strip():
            cfg=routing_config()
            if classify(text,cfg).jev:
                ensure_key()
            run_task(text,cfg)

if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено. Если запуск уже начался, проверьте чат перед повтором.")
        sys.exit(130)
    except (OSError,Stop,KeyError,ValueError,TypeError) as e:
        print("Router •",safe_print(e),file=sys.stderr)
        sys.exit(1)
