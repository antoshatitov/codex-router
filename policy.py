"""Pure routing decisions. No OS commands, file access or API calls."""
import re
import time
from dataclasses import dataclass

def norm(s):
    return s.casefold().replace("ё","е")

def matches(s, parts):
    return any(re.search(r"(?<!\w)" + re.escape(norm(p)), s) for p in parts if p)

MONEY = re.compile(r"^(?:(?:минус|плюс)\b|[+−–-])\s*(?:\d|сто\b|двести|триста|тысяч|пятьсот)|(?:\d+\s*(?:₽|руб))\s*(?:с карты|налич)")
PRIVATE = re.compile(r"паспорт|снилс|ипотек|парол|секрет|токен|api.?key|sk-|bearer|ключ|телефон|адрес|клиент|заказчик|@[a-z]|https?://|/users/|\d{5}|₽|\bруб|банк|счет|карт[уыае]|диагноз|медицин")
RISK = re.compile(r"\b(?:пушни|опубли|publish\b|delete\b|send\b|drop table|возьми кредит|переведи средства|удал|сотр|очист|уничтож|опублик|публику|размест|залей|выложи|закоммить|коммит|разошли|запости|отмени|отзови|удали|вылож|отправ|подпиши|подписать|переведи деньги|оплат|задепло|депло|выкат|запуш|загрузи на|измени права|установи|рассыл|подай|купи|заброниру|запусти команд|перезапи|заплат|push\b|deploy\b|sudo\b|rm\b|git reset|prod\b|прод\b|платеж)")
NO_WRITE = re.compile(r"\b(?:не\s+(?:нужно|надо|стоит|меня|измен|прав|запис|созда|сохра|внос|редакт|трог|добав|исправ|удал)|без (?:измен|прав|запис|редакт)|только (?:анализ|проверь|чтение|покажи|посмотри)|как (?:мне )?(?:измен|исправ|созда|добав|запис)|объясни|предложи)")
EDIT = re.compile(r"\b(?:исправь|поправь|измени|обнови|отредактируй|внеси|реализуй|почини|сохрани|запиши|добавь|перепиши|внедри|настрой|сделай правки|создай (?:файл|3[dд]|модель|скрипт|страниц)|сгенерируй файл)")
HARD = re.compile(r"архитектур|рефактор|миграци|оптимизир|полный аудит|комплексн|диагностик|почему|причин|расслед|с нуля|разработай|3[dд].?модел|интеграц|с тестами|регресси|всех страниц")
EASY = re.compile(r"сократи|переименуй|опечатк|перечисли|заголов|вариант[аы]? назван|кратко|посчитай|запиши расход|одн[оу] строч")
class Stop(Exception):
    pass

@dataclass
class Plan:
    prompt: str
    project: str = ""
    topic: str = ""
    level: str = "normal"
    mode: str = "read-only"
    new: bool = False
    resume: bool = False
    jev: bool = False
    private: bool = False
    source: str = "локальные правила"
    strong: bool = False
    targeted: bool = False
    note: str = ""
    blocked_write: bool = False

def parse(text, cfg):
    rest = text.strip()
    flags, project, topic = set(), "", ""
    while rest:
        token = rest.split(maxsplit=1)[0]
        if token.startswith("@") and token[1:] in cfg["projects"]:
            if project:
                raise Stop("Укажите один проект.")
            project = token[1:]
        elif token.startswith("#") and project and re.fullmatch(r"#[a-z0-9_-]+",token):
            topic = token[1:]
        elif token.startswith("!"):
            if token not in {"!new","!resume","!read","!edit","!quick","!normal","!deep","!draft","!jev","!local"}:
                raise Stop("Неизвестный флаг. Используйте !new, !resume, !read, !edit, !quick, !normal, !deep, !draft, !jev или !local.")
            flags.add(token)
        else:
            break
        rest = rest[len(token):].strip()
    if not rest or len(rest)>24000 or "\0" in rest:
        raise Stop("Нужен текст от 1 до 24 000 символов без NUL.")
    for group in ({"!new","!resume"},{"!edit","!read","!draft"},{"!quick","!normal","!deep"},{"!local","!jev"}):
        if len(group & flags)>1:
            raise Stop("Противоречивые флаги.")
    if re.match(r"^@[a-zA-Z0-9_-]+(?:\s|$)",rest):
        raise Stop("Неизвестный @проект. Проверьте projects.json.")
    if topic and topic not in cfg["projects"][project]["topics"]:
        raise Stop("Нет такой темы в настройках проекта.")
    return rest, project, topic, flags

def classify(text,cfg,scores=None,choice=None):
    prompt,explicit,topic,flags = parse(text,cfg)
    s = norm(prompt)
    projects = cfg["projects"]
    hits = [k for k,p in projects.items() if matches(s,p["keywords"])]
    money = bool(MONEY.search(s) or s.startswith(("запиши расход", "добавь расход", "запиши трату"))) and "money" in projects
    pick = explicit or ("money" if money else hits[0] if len(hits)==1 else "")
    if choice:
        if choice not in projects:
            raise Stop("Неизвестный проект.")
        pick=choice
    plan=Plan(prompt,project=pick,new="!new" in flags,resume="!resume" in flags)
    if explicit or choice:
        plan.source="ручной выбор"
    plan.private = bool(money or PRIVATE.search(s) or any(projects[k]["private"] for k in hits+[pick] if k))
    include_private = cfg.get("send_private_to_jev") is True
    plan.jev = "!local" not in flags and (include_private or not plan.private)
    plan.targeted = bool(explicit)
    if not plan.jev:
        plan.note="Без Jev. Маршрут выбран локально."
    deep = bool(HARD.search(s) or len(prompt)>750)
    easy = (money or bool(EASY.search(s))) and len(prompt)<230
    if scores and plan.jev:
        ranked=sorted([(scores.get("p_"+k,0),k) for k,p in projects.items()
                       if include_private or not p["private"]],reverse=True)
        if not (explicit or choice):
            top,k=ranked[0] if ranked else (0,"")
            gap=top-(ranked[1][0] if len(ranked)>1 else 0)
            consistent=(not pick or pick==k) and (len(hits)<=1 or money)
            if top>=.82 and gap>=.25 and consistent:
                plan.strong=top>=.93 and gap>=.35 and pick==k
                pick=plan.project=k
            else:
                pick=plan.project=""
        deep=deep or scores.get("deep",0)>=.8
        easy=easy or scores.get("quick",0)>=.85
        plan.source+=" + Jev"
    plan.level="deep" if deep else "quick" if easy else "normal"
    for level in ("quick","normal","deep"):
        if "!"+level in flags:
            plan.level=level
    if pick:
        p=projects[pick]
        plan.private = plan.private or p["private"]
        topics=[k for k,terms in p["topics"].items() if matches(s,terms)]
        if money and pick=="money" and "ledger" in p["topics"]:
            topics=["ledger"]
        plan.topic=topic or (topics[0] if len(topics)==1 else "")
    if "!draft" in flags or RISK.search(s):
        plan.mode="draft"
        plan.note="Только черновик. Проверьте цель, права и инструменты перед отправкой."
    elif ("!edit" in flags or EDIT.search(s) or money) and "!read" not in flags and not NO_WRITE.search(s):
        if not pick:
            plan.note="Режим зависит от выбранного проекта."
        elif projects[pick]["write"] is True:
            plan.mode="workspace-write"
        else:
            plan.blocked_write=True
            plan.note="Запись отключена для этой папки."
    return plan

def select_model(profile,models):
    available=[m for m in models if not m.get("hidden") and m.get("model") and m.get("supportedReasoningEfforts")]
    wanted=profile.get("model")
    if wanted:
        candidates=[m for m in available if m["model"]==wanted]
        if not candidates:
            raise Stop("Выбранная вручную модель недоступна в model/list.")
    else:
        family=profile["family"].lower()
        candidates=[m for m in available if family in re.split("[^a-z0-9]+",m["model"].lower())]
        if not candidates:
            candidates=[m for m in available if m.get("isDefault")]
    if not candidates:
        raise Stop("Нет совместимой модели. Проверьте models и profiles.")
    m=candidates[0]
    options=[z["reasoningEffort"] for z in m["supportedReasoningEfforts"]]
    effort=profile["effort"]
    if effort not in options:
        effort=m.get("defaultReasoningEffort")
        if effort not in options:
            raise Stop("Нет доступного уровня рассуждений.")
    return m["model"],effort

def choose_chat(plan,project,history,path,now=None):
    if plan.new or plan.mode=="draft":
        return None
    age=project["reuse_hours"].get(plan.topic,0)
    entry=history.get(plan.project+"/"+plan.topic)
    if entry and plan.topic and entry["cwd"]==str(path):
        delta=(time.time() if now is None else now)-entry["time"]
        if plan.resume or (age>0 and 0<=delta<age*3600):
            return entry["id"]
    if plan.resume:
        raise Stop("Подходящего сохранённого чата нет. Укажите @проект #тема или !new.")
    return None
