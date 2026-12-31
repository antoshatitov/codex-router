"""Local App Server transport, OpenCode Go scoring and desktop links."""
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from policy import Stop, visible_to_jev

GO="https://opencode.ai/inference/go/systemone/v1/systemone"
APPROVALS={"approvalPolicy":"on-request","approvalsReviewer":"user"}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def questions(cfg):
    q={"p_"+name:{"type":"noul","instructions":"Is this task primarily about this project? "+p["description"]}
       for name,p in cfg["projects"].items() if visible_to_jev(p,cfg)}
    q["deep"]={"type":"noul","instructions":"Does this need complex multi-step reasoning, architecture or diagnosis?"}
    q["quick"]={"type":"noul","instructions":"Is this a simple short rewrite, classification or arithmetic task?"}
    return q

def score(prompt,cfg):
    key=os.environ.get("OPENCODE_API_KEY","").strip()
    if not key:
        raise Stop("Нет OPENCODE_API_KEY.")
    questions_by_key=questions(cfg)
    names=[k for k in questions_by_key if k.startswith("p_")]
    scores={}
    # Compare every candidate, even when the catalog exceeds one Jev request.
    # Map generated project keys to opaque slots before sending the request.
    for offset in range(0,max(1,len(names)),8):
        batch=names[offset:offset+8]
        slots={("slot_"+str(i) if cfg["projects"][k[2:]].get("discovered") else k):k
               for i,k in enumerate(batch)}
        if not offset:
            slots.update(deep="deep",quick="quick")
        answers=score_batch(prompt,key,{wire:questions_by_key[k] for wire,k in slots.items()})
        scores.update({k:answers[wire] for wire,k in slots.items()})
    return scores

def score_batch(prompt,key,q):
    body=json.dumps({"model":"jev-1.16","state":prompt,"questions":q},ensure_ascii=False).encode()
    req=urllib.request.Request(GO,data=body,headers={
        "Authorization":"Bearer "+key,
        "Content-Type":"application/json",
        "User-Agent":"Codex-Router/0.3",
    })
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=6) as r:
            answers=json.loads(r.read(65536))["answers"]
        scores={k:answers[k]["noul"] for k in q}
        if not all(type(v) in (float,int) and math.isfinite(v) and 0<=v<=1 for v in scores.values()):
            raise ValueError()
        return scores
    except urllib.error.HTTPError as exc:
        exc.close()
        raise Stop(f"OpenCode Go вернул HTTP {exc.code}. Автозапуск отменён.") from None
    except Exception as exc:
        raise Stop("Jev не ответил или формат ответа отличается. Автозапуск отменён.") from exc

def draft_link(path,prompt):
    return "codex://threads/new?"+urllib.parse.urlencode({"path":str(path),"prompt":prompt},quote_via=urllib.parse.quote)

def checked_id(tid):
    if not isinstance(tid,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{3,160}",tid):
        raise Stop("Некорректный ID чата.")
    return tid

def chat_link(tid):
    return "codex://threads/"+checked_id(tid)

def safe_print(s):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]","",str(s))

def setup_params(path,model,mode,tid=None):
    if mode not in ("read-only","workspace-write"):
        raise Stop("Неизвестный режим.")
    params={"model":model,"cwd":str(path),"sandbox":mode,**APPROVALS}
    if tid:
        params["threadId"]=checked_id(tid)
    return params

def turn_params(path,model,effort,mode,tid,prompt):
    if mode=="workspace-write":
        sandbox={"type":"workspaceWrite","writableRoots":[str(path)],"networkAccess":False,
                 "excludeSlashTmp":True,"excludeTmpdirEnvVar":True}
    elif mode=="read-only":
        sandbox={"type":"readOnly","networkAccess":False}
    else:
        raise Stop("Неизвестный режим.")
    return {"threadId":checked_id(tid),"model":model,"effort":effort,"cwd":str(path),
            **APPROVALS,"sandboxPolicy":sandbox,"input":[{"type":"text","text":prompt}]}

def verify_thread(thread,path,tid):
    if checked_id(thread.get("id"))!=tid or not thread.get("cwd") or Path(thread["cwd"]).resolve()!=path:
        raise Stop("ID или папка чата не совпали с выбранным проектом.")
    if (thread.get("status") or {}).get("type") not in ("idle","notLoaded"):
        raise Stop("Чат занят или не готов. Дождитесь окончания либо используйте !new.")

def denial(msg):
    method=msg["method"]
    response={"id":msg["id"]}
    if method in ("item/commandExecution/requestApproval","item/fileChange/requestApproval"):
        response["result"]={"decision":"decline"}
    elif method=="item/permissions/requestApproval":
        response["result"]={"permissions":{},"scope":"turn"}
    elif method=="mcpServer/elicitation/request":
        response["result"]={"action":"decline","content":None,"_meta":None}
    else:
        response["error"]={"code":-32601,"message":"Unsupported by local router. Request denied."}
    return response

def requests_network(profile):
    network=profile.get("network") if isinstance(profile,dict) else None
    return isinstance(network,dict) and network.get("enabled") is True

def command_prompt(p):
    choices=p.get("availableDecisions")
    if p.get("kind","command")!="command":
        return None
    if choices is not None and (not isinstance(choices,list) or "accept" not in choices):
        return None
    # An "accept" decision cannot grant just a subset of command permissions.
    extra=p.get("additionalPermissions")
    if extra is not None:
        if not isinstance(extra,dict) or extra.get("fileSystem") is not None or set(extra)-{"fileSystem","network"}:
            return None
        if extra.get("network") is not None and not requests_network(extra):
            return None
    net=p.get("networkApprovalContext")
    if net is not None:
        if not isinstance(net,dict) or not all(isinstance(net.get(k),str) and net[k].strip()
                                               for k in ("host","protocol")):
            return None
        return ("Разрешить ожидающие подключения к этому адресу без сохранения правила?",
                "Адрес • "+net["protocol"]+"://"+net["host"])
    command=p.get("command")
    if not isinstance(command,str) or not command.strip():
        return None
    warning=("Разрешить этой команде доступ к сети?" if requests_network(extra) else
             "Разрешить эту команду один раз? Она может выйти из песочницы, получить доступ к сети "
             "и изменить файлы даже в режиме чтения.")
    return warning,"Команда\n"+command

def approval_response(msg,tid,turn,confirm):
    """Only the current turn may prompt. Never save a rule or grant file permissions."""
    p=msg.get("params")
    if (not confirm or not isinstance(p,dict) or p.get("threadId")!=tid
        or p.get("turnId")!=turn or not p.get("itemId")):
        return denial(msg)
    if msg["method"]=="item/permissions/requestApproval":
        if not requests_network(p.get("permissions")):
            return denial(msg)
        warning="Разрешить доступ к сети для всех команд до конца текущего хода? Права на файлы останутся прежними."
        result={"permissions":{"network":{"enabled":True}},"scope":"turn"}
        action=""
    elif msg["method"]=="item/commandExecution/requestApproval":
        prompt=command_prompt(p)
        if not prompt:
            return denial(msg)
        warning,action=prompt
        result={"decision":"accept"}
    else:
        return denial(msg)
    details=[]
    for label,key in (("Рабочая папка","cwd"),("Причина от Codex","reason")):
        value=p.get(key)
        if value:
            if not isinstance(value,str):
                return denial(msg)
            details.append(label+" • "+value.replace("\n"," "))
    if action:
        details.append(action)
    text="\n\n".join(details)
    if safe_print(text)!=text or "\r" in text or not confirm(warning,text):
        return denial(msg)
    return {"id":msg["id"],"result":result}

class ChatSettingsMismatch(Stop):
    pass

class QueueUnconfirmed(Stop):
    pass

def compatible_settings(info,path,mode):
    """Queue submissions inherit the writer's settings. Check the last saved snapshot."""
    try:
        log=Path(info["path"]).resolve()
        home=Path(os.environ.get("CODEX_HOME") or Path.home()/".codex").expanduser()
        if not log.is_relative_to((home/"sessions").resolve()) or not log.name.endswith(info["id"]+".jsonl"):
            return False
        settings=None
        with log.open("rb") as stream:
            for line in stream:
                if b'"turn_context"' not in line and b'"thread_settings_applied"' not in line:
                    continue
                entry=json.loads(line)
                payload=entry["payload"]
                if entry["type"]=="turn_context":
                    settings=payload
                elif entry["type"]=="event_msg" and payload.get("type")=="thread_settings_applied":
                    settings=payload["thread_settings"]
        if not settings or Path(settings["cwd"]).resolve()!=path:
            return False
        profile=settings["permission_profile"]
        fs=profile["file_system"]
        if (settings["approval_policy"]!="on-request" or settings["approvals_reviewer"]!="user"
            or profile["type"]!="managed" or profile["network"]!="restricted" or fs["type"]!="restricted"):
            return False
        writable=False
        for rule in fs["entries"]:
            if rule["access"]=="write":
                if rule["path"]!={"type":"path","path":str(path)}:
                    return False
                writable=True
            elif rule["access"] not in ("read","none"):
                return False
        return mode==("workspace-write" if writable else "read-only")
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return False

class Codex:
    def __init__(self,path,confirm=None,on_queued=None):
        self.path=path
        self.confirm=confirm
        self.on_queued=on_queued
        self.seq=0
        self.queue=queue.Queue()
        self.pending=[]
        self.p=None

    def __enter__(self):
        exe=shutil.which("codex")
        if not exe:
            raise Stop("Не найден Codex CLI. Проверьте codex --version и PATH.")
        env=os.environ.copy()
        env.pop("OPENCODE_API_KEY",None)
        env["CODEX_ROUTER_CHILD"]="1"
        self.p=subprocess.Popen([exe,"app-server","--listen","stdio://","-c",'web_search="disabled"'],
             stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
             text=True,encoding="utf-8",cwd=self.path,env=env)
        threading.Thread(target=self.read_loop,daemon=True).start()
        try:
            self.info=self.call("initialize",{"clientInfo":{"name":"local_codex_router","version":"0.3.0"},
                                             "capabilities":{"experimentalApi":True}})
            self.send({"method":"initialized"})
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.p:
            try:
                self.p.stdin.close()
                self.p.wait(timeout=2)
            except (OSError,subprocess.TimeoutExpired):
                self.p.terminate()
                try:
                    self.p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.p.kill()
                    self.p.wait()
            self.p.stdout.close()

    def __exit__(self,*args):
        self.close()

    def read_loop(self):
        try:
            for line in self.p.stdout:
                self.queue.put(json.loads(line))
        finally:
            self.queue.put(None)

    def send(self,msg):
        self.p.stdin.write(json.dumps(msg,ensure_ascii=False)+"\n")
        self.p.stdin.flush()

    def receive(self,deadline):
        try:
            m=self.queue.get(timeout=max(0,deadline-time.monotonic()))
        except queue.Empty:
            raise Stop("Тайм-аут App Server. Проверьте чат до повтора.")
        if m is None:
            raise Stop("App Server закрыл соединение. Проверьте CLI, вход и состояние чата.")
        return m

    def call(self,method,params):
        self.seq+=1
        self.send({"id":self.seq,"method":method,"params":params})
        deadline=time.monotonic()+60
        while True:
            msg=self.receive(deadline)
            if "method" in msg and "id" in msg:
                # Requests can arrive before turn/start returns its turn id.
                if method=="turn/start" and msg["method"] in (
                        "item/commandExecution/requestApproval","item/permissions/requestApproval"):
                    self.pending.append(msg)
                else:
                    self.send(denial(msg))
                continue
            if msg.get("id")==self.seq:
                if "error" in msg:
                    raise Stop(method+" • "+safe_print(msg["error"].get("message","Ошибка RPC"))[:450])
                return msg["result"]
            if msg.get("method") in ("turn/completed","item/completed"):
                self.pending.append(msg)

    def pages(self,method,**params):
        params["limit"]=80
        rows=[]
        seen=set()
        while True:
            page=self.call(method,params.copy())
            rows.extend(page["data"])
            if not page.get("nextCursor"):
                return rows
            if page["nextCursor"] in seen:
                raise Stop("Повтор курсора в "+method)
            params["cursor"]=page["nextCursor"]
            seen.add(params["cursor"])

    def models(self):
        return self.pages("model/list",includeHidden=False)

    def projects(self):
        return self.pages("project/list")

    def check(self,tid):
        info=self.call("thread/read",{"threadId":checked_id(tid),"includeTurns":False})["thread"]
        verify_thread(info,self.path,tid)
        return info

    def launch(self,plan,model,effort,tid,project_id=None):
        if tid:
            self.check(tid)
        settings=setup_params(self.path,model,plan.mode,tid)
        if project_id and not tid:
            settings["projectId"]=project_id
        try:
            reply=self.call("thread/resume" if tid else "thread/start",settings)
        except Stop as exc:
            # Only a definitive refusal before turn/start is safe to redirect.
            if not tid or str(exc)!=f"thread/resume • thread {tid} already has an active writer":
                raise
            return self.queue_existing(plan,tid,project_id)
        new_id=checked_id(reply["thread"]["id"])
        verify_thread(reply["thread"],self.path,tid or new_id)
        assigned=reply["thread"].get("projectId")
        if project_id and assigned!=project_id and (not tid or assigned is not None):
            raise Stop("Сервер выбрал другой проект Codex. Сообщение не отправлено.")
        expected="readOnly" if plan.mode=="read-only" else "workspaceWrite"
        if (reply["model"]!=model or reply["sandbox"]["type"]!=expected
            or reply["sandbox"].get("networkAccess",False) is not False
            or any(reply.get(k)!=v for k,v in APPROVALS.items()) or Path(reply["cwd"]).resolve()!=self.path):
            raise Stop("Сервер изменил модель, права или папку. Сообщение не отправлено.")
        print("Локальный чат • "+chat_link(new_id),flush=True)
        args=turn_params(self.path,model,effort,plan.mode,new_id,plan.prompt)
        result=self.call("turn/start",args)
        turn_id=result["turn"]["id"]
        try:
            self.finish(new_id,turn_id)
        except (KeyboardInterrupt,Stop):
            try:
                self.call("turn/interrupt",{"threadId":new_id,"turnId":turn_id})
            except Exception:
                pass
            raise
        return new_id

    def queue_existing(self,plan,tid,project_id):
        info=self.check(tid)
        if project_id and info.get("projectId") not in (None,project_id):
            raise Stop("Чат относится к другому проекту. Сообщение не отправлено.")
        if not compatible_settings(info,self.path,plan.mode):
            raise ChatSettingsMismatch("Права открытого чата не совпадают с задачей или не установлены. Сообщение не отправлено.")
        client_id=str(uuid.uuid4())
        params={"threadId":tid,"clientUserMessageId":client_id,"input":[{"type":"text","text":plan.prompt}]}
        try:
            result=self.call("thread/queue/add",params)["queuedSubmission"]
            if result["clientUserMessageId"]!=client_id or not result["id"]:
                raise ValueError()
            print("Задача в очереди открытого чата • "+chat_link(tid),flush=True)
            if self.on_queued:
                self.on_queued(tid)
            turn=self.wait_queued(tid,client_id)
        except (Stop,OSError,KeyError,TypeError,ValueError) as exc:
            raise QueueUnconfirmed("Проверьте очередь и ответ в открытом чате перед повтором.") from exc
        if turn["status"]!="completed":
            raise Stop("Задача в открытом чате не завершена • "+safe_print(turn["status"]))
        for item in turn["items"]:
            if item.get("type")=="agentMessage":
                print(safe_print(item.get("text","")),flush=True)
        return tid

    def wait_queued(self,tid,client_id):
        # The other process owns approvals, cancellation and live events.
        deadline=time.monotonic()+60
        started=False
        while time.monotonic()<deadline:
            turns=self.call("thread/turns/list",{"threadId":tid,"limit":5,"deferImages":True})["data"]
            for turn in turns:
                if any(i.get("type")=="userMessage" and i.get("clientId")==client_id for i in turn["items"]):
                    if turn["status"] in ("completed","failed","interrupted"):
                        return turn
                    if not started:
                        started=True
                        deadline=time.monotonic()+3600
                    break
            time.sleep(2)
        raise Stop("Нет подтверждения завершения хода.")

    def finish(self,tid,turn):
        deadline=time.monotonic()+3600
        while True:
            m=self.pending.pop(0) if self.pending else self.receive(deadline)
            if "method" in m and "id" in m:
                self.send(approval_response(m,tid,turn,self.confirm))
                continue
            p=m.get("params",{})
            if p.get("threadId")!=tid:
                continue
            item=p.get("item",{})
            if m.get("method")=="item/completed" and p.get("turnId")==turn and item.get("type")=="agentMessage":
                print(safe_print(item.get("text","")),flush=True)
            if m.get("method")=="turn/completed" and p["turn"]["id"]==turn:
                t=p["turn"]
                if t["status"]!="completed":
                    msg=(t.get("error") or {}).get("message",t["status"])
                    raise Stop("Задача не завершена • "+safe_print(msg)[:350])
                return
