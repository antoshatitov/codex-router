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
import urllib.parse
import urllib.request
from policy import Stop

GO="https://opencode.ai/inference/go/systemone/v1/systemone"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def questions(cfg):
    q={"p_"+name:{"type":"noul","instructions":"Is this task primarily about this project? "+p["description"]}
       for name,p in cfg["projects"].items() if cfg.get("send_private_to_jev") is True or not p["private"]}
    q["deep"]={"type":"noul","instructions":"Does this need complex multi-step reasoning, architecture or diagnosis?"}
    q["quick"]={"type":"noul","instructions":"Is this a simple short rewrite, classification or arithmetic task?"}
    return q

def score(prompt,cfg):
    key=os.environ.get("OPENCODE_API_KEY","").strip()
    if not key:
        raise Stop("Нет OPENCODE_API_KEY.")
    q=questions(cfg)
    if len(q)>10:
        raise Stop("Для Jev оставьте до восьми проектов.")
    body=json.dumps({"model":"jev-1.16","state":prompt,"questions":q},ensure_ascii=False).encode()
    req=urllib.request.Request(GO,data=body,headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=6) as r:
            answers=json.loads(r.read(65536))["answers"]
        scores={k:answers[k]["noul"] for k in q}
        if not all(type(v) in (float,int) and math.isfinite(v) and 0<=v<=1 for v in scores.values()):
            raise ValueError()
        return scores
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
    params={"model":model,"cwd":str(path),"sandbox":mode,"approvalPolicy":"never"}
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
            "approvalPolicy":"never","sandboxPolicy":sandbox,"input":[{"type":"text","text":prompt}]}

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

class Codex:
    def __init__(self,path):
        self.path=path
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
            self.info=self.call("initialize",{"clientInfo":{"name":"local_codex_router","version":"0.3.0"}})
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
        while True:
            try:
                m=self.queue.get(timeout=max(0,deadline-time.monotonic()))
            except queue.Empty:
                raise Stop("Тайм-аут App Server. Проверьте чат до повтора.")
            if m is None:
                raise Stop("App Server закрыл соединение. Проверьте CLI, вход и состояние чата.")
            if "method" in m and "id" in m:
                self.send(denial(m))
                continue
            return m

    def call(self,method,params):
        self.seq+=1
        self.send({"id":self.seq,"method":method,"params":params})
        deadline=time.monotonic()+60
        while True:
            msg=self.receive(deadline)
            if msg.get("id")==self.seq:
                if "error" in msg:
                    raise Stop(method+" • "+safe_print(msg["error"].get("message","Ошибка RPC"))[:450])
                return msg["result"]
            if msg.get("method") in ("turn/completed","item/completed"):
                self.pending.append(msg)

    def models(self):
        params={"limit":80,"includeHidden":False}
        models=[]
        for _ in range(10):
            page=self.call("model/list",params.copy())
            models.extend(page["data"])
            if not page.get("nextCursor"):
                return models
            params["cursor"]=page["nextCursor"]
        raise Stop("Слишком много страниц model/list.")

    def check(self,tid):
        info=self.call("thread/read",{"threadId":checked_id(tid),"includeTurns":False})["thread"]
        verify_thread(info,self.path,tid)
        return info

    def launch(self,plan,model,effort,tid):
        if tid:
            self.check(tid)
        settings=setup_params(self.path,model,plan.mode,tid)
        reply=self.call("thread/resume" if tid else "thread/start",settings)
        new_id=checked_id(reply["thread"]["id"])
        verify_thread(reply["thread"],self.path,tid or new_id)
        expected="readOnly" if plan.mode=="read-only" else "workspaceWrite"
        if (reply["model"]!=model or reply["sandbox"]["type"]!=expected
            or reply["approvalPolicy"]!="never" or Path(reply["cwd"]).resolve()!=self.path):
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

    def finish(self,tid,turn):
        deadline=time.monotonic()+3600
        while True:
            m=self.pending.pop(0) if self.pending else self.receive(deadline)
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
