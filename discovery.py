"""Build a fresh, read-only view of projects. Never write into Codex or a project."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from policy import PRIVATE, Stop, terms, words


# Only these fixed descriptions may leave the machine for discovered projects.
# Folder names, project titles, filenames and text excerpts stay in the local index.
DOMAINS = {
    "Разработка сайтов, лендинги, веб-интерфейсы и SEO": (
        "сайт", "лендинг", "website", "site", "web", "landing", "frontend", "seo", "wordpress", "html", "vite", "nextjs"),
    "Telegram, каналы, чат-боты и автоматизация сообщений": (
        "телеграм", "telegram", "чатбот", "бот", "bot", "aiogram", "telegraf", "tg"),
    "Мобильные приложения для iOS и Android": (
        "мобильн", "android", "ios", "swiftui", "xcodeproj", "flutter"),
    "Интернет-магазин, товары, корзина и заказы": (
        "магазин", "shop", "storefront", "ecommerce", "корзин", "woocommerce"),
    "CRM, продажи, лиды и воронки": ("crm", "срм", "битрикс", "bitrix", "воронк"),
    "Реклама, маркетинг, рекламные кампании и продвижение": (
        "реклам", "маркетинг", "marketing", "директ", "adwords", "таргет"),
    "Объявления и размещения на Авито": ("авито", "avito"),
    "Архитектура домов, строительство и сметы": (
        "строитель", "стройк", "смет", "коттедж", "фундамент", "стройматериал"),
    "Дизайн интерьера, планировки и мебель": ("интерьер", "мебел", "планировк", "interior"),
    "Трёхмерная графика, модели и рендеры": ("blender", "блендер", "рендер", "3d", "3д", "blend"),
    "Фото, иллюстрации, обложки и графический дизайн": (
        "облож", "фотограф", "иллюстрац", "дизайн", "photo", "figma", "cover"),
    "Видеомонтаж, ролики, YouTube и сценарии": (
        "ютуб", "youtube", "видео", "ролик", "video", "монтаж"),
    "Аналитика данных, отчёты и дашборды": (
        "аналитик", "дашборд", "отчет", "analytics", "dashboard", "статистик"),
    "Учёт личных финансов, доходов и расходов": (
        "расход", "трат", "бюджет", "финанс", "доход", "budget", "finance"),
    "Юридические документы, регистрация и договоры": (
        "документ", "договор", "юридич", "росреестр", "кадастр", "егрн"),
}
SENSITIVE = re.compile(r"личн|финанс|доход|расход|бюджет|договор|документ|здоров|private|finance|budget|medical|secret")


def excerpt(path, limit):
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return ""
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                return f.read(limit).decode("utf-8", "ignore")
    except OSError:
        pass
    return ""


def profile(path, label, *, write=False):
    names = [words(label), words(path.name)]
    name_words = set(w for group in names for w in group)
    sample = ""
    for filename in ("README.md", "README", "README.rst"):
        sample = excerpt(path / filename, 2048)
        if sample:
            sample = " ".join(line.strip() for line in sample.splitlines()
                              if line.strip() and not line.startswith(("!", "[", "<", "```")))[:500]
            break
    try:
        package = json.loads(excerpt(path / "package.json", 32768))
        if isinstance(package, dict):
            sample += " " + " ".join(package[k][:200] for k in ("name", "description")
                                     if isinstance(package.get(k), str))
    except (ValueError, RecursionError):
        pass
    hints = set(words(sample))
    try:
        with os.scandir(path) as entries:
            for i, entry in enumerate(entries):
                if i >= 100:
                    break
                if not entry.name.startswith(".") and not entry.is_symlink():
                    hints.update(words(entry.name))
    except OSError:
        pass
    domains = [title for title, keys in DOMAINS.items()
               if any(w == k or (len(k) >= 4 and w.startswith(k))
                      for w in name_words | hints for k in keys)]
    sensitive = " ".join(name_words | hints)
    private = bool(PRIVATE.search(sensitive) or SENSITIVE.search(sensitive))
    return dict(label=label, path=str(path), write=write, private=private,
                description=". ".join(domains[:4]), keywords=[], topics={}, reuse_hours={},
                discovered=True, aliases=[" ".join(g) for g in names if g],
                title_terms=terms(name_words), hints=terms(hints),
                domain_terms=[keys for title, keys in DOMAINS.items() if title in domains],
                local_only=private or not domains)


def discover(cfg, records, root, excluded, validate):
    """Manual mappings take priority. Rebuild ephemeral entries on every request."""
    base = Path.home() / "codex"
    reserved = [root, base / "sandbox", Path.home() / "Library", *excluded]
    forbidden = {base, *(Path.home() / n for n in ("Desktop", "Documents", "Downloads"))}
    projects = {}
    registered = {}
    candidates = set()
    for record in records:
        roots = record.get("roots") or []
        if not roots or not record.get("id"):
            continue
        path = Path(roots[0]["path"])
        if path.is_absolute():
            registered.setdefault(path, []).append(record)
            candidates.add(path)
    try:
        if not base.is_symlink():
            candidates.update(base.iterdir())
    except OSError:
        pass
    private_terms = []
    used = set()
    for key, p in cfg["projects"].items():
        if p["private"]:
            private_terms.extend(p["keywords"])
        if not p.get("path"):
            continue
        path = Path(p["path"]).expanduser()
        used.add(path)
        if not path.is_dir() or path.is_symlink():
            continue
        projects[key] = dict(p)
        if len(registered.get(path, [])) == 1:
            projects[key]["project_id"] = registered[path][0]["id"]
    for path in sorted(candidates):
        if path in used or path in forbidden or Path.home() not in path.parents:
            continue
        if any(part.startswith(".") or part in {"node_modules", "__pycache__", "venv"}
               for part in path.relative_to(Path.home()).parts):
            continue
        if any(path == d or d in path.parents or path in d.parents for d in reserved):
            continue
        rows = registered.get(path, [])
        if len(rows) > 1:
            continue
        try:
            if not path.is_dir():
                continue
            meta = path.stat()
            identity = (meta.st_dev,meta.st_ino)
            validate({"path":str(path),"discovered":True,"identity":identity})
            label = (rows[0].get("name") if rows else None) or path.name
            p = profile(path, label, write=cfg.get("auto_discover_write") is True)
            p["identity"] = identity
            if rows:
                p["project_id"] = rows[0]["id"]
            key = "_".join(words(label))[:45] or "project"
            if key in cfg["projects"] or key in projects:
                key += "_" + hashlib.sha256(os.fsencode(path)).hexdigest()[:8]
                while key in cfg["projects"] or key in projects:
                    key += "_"
            projects[key] = p
        except (OSError, RuntimeError, Stop):
            continue
    return dict(cfg, projects=projects, private_terms=private_terms)
