"""Per-binding daily tasks. All changes are persisted under the server config lock."""
from collections import Counter
from datetime import timedelta
import random
import re
import secrets

DEFAULT_MESSAGES = ["续火花🔥", "🔥", "早安，今天也要开心哦"]


def new_id():
    return secrets.token_hex(16)


def tasks_for(account):
    """An empty list is authoritative, even after deleting a migrated task."""
    if "tasks" in account:
        return account["tasks"]
    names = [f["name"] for f in account.get("friends", []) if f.get("selected")]
    if not (names or account.get("enabled") or account.get("send_time", "21:00") != "21:00"
            or account.get("random_minutes", 30) != 30
            or account.get("messages", DEFAULT_MESSAGES) != DEFAULT_MESSAGES):
        return []
    task = dict(id="legacy", revision="legacy", name="每日续火花", selected=names,
                enabled=bool(account.get("enabled")), send_time=account.get("send_time", "21:00"),
                random_minutes=account.get("random_minutes", 30),
                messages=list(account.get("messages") or DEFAULT_MESSAGES))
    for key in ("offset", "offset_date", "last_scheduled"):
        if key in account:
            task[key] = account[key]
    return [task]


def migrate(account):
    if "tasks" in account:
        return False
    tasks = tasks_for(account)
    if not tasks:
        return False
    account["tasks"] = tasks
    return True


def find(account, task_id):
    return next((t for t in tasks_for(account) if t["id"] == task_id), None)


def recipients(account, task):
    names = Counter(f["name"] for f in account["friends"])
    allowed = {f["name"] for f in account["friends"] if names[f["name"]] == 1
               and not f.get("ambiguous") and not f.get("stale")}
    return [name for name in task["selected"] if name in allowed]


def validated(account, data, previous=None):
    """Never accept runtime fields, dates, other owners' contacts or caller-supplied IDs."""
    title = data.get("name")
    if not isinstance(title, str) or not title.isprintable() or not 1 <= len(title.strip()) <= 36:
        raise ValueError("请填写 1–36 个字符的任务名称")
    when = data.get("send_time")
    if not isinstance(when, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", when):
        raise ValueError("请选择每天的发送时间")
    span = data.get("random_minutes", 0)
    if type(span) is not int or not 0 <= span <= 180:
        raise ValueError("浮动范围为 0–180 分钟")
    enabled = data.get("enabled", False)
    if type(enabled) is not bool:
        raise ValueError("请检查任务开关")
    messages = data.get("messages")
    if (not isinstance(messages, list) or not 1 <= len(messages) <= 80 or
            any(not isinstance(m, str) or not 1 <= len(m.strip()) <= 500
                or re.search(r"[\r\n\ud800-\udfff]", m) for m in messages)):
        raise ValueError("请输入 1–80 条文案，每条最多 500 个字符")
    names = data.get("selected")
    if (not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names)
            or len(set(names)) != len(names)):
        raise ValueError("请选择好友，名单不能重复")
    available = recipients(account, data)
    kept = set(previous["selected"]) if previous else set()
    if not set(names).issubset(set(available) | kept):
        raise ValueError("好友名单已变化，请同步后重新选择")
    if enabled and not available and not (previous and previous.get("enabled")):
        raise ValueError("没有可用的好友，请先同步好友")
    task = dict(id=previous["id"] if previous else new_id(), revision=new_id(), name=title.strip(),
                enabled=enabled, selected=names, send_time=when, random_minutes=span,
                messages=[m.strip() for m in messages])
    if previous:
        for key in ("last_scheduled", "last_result", "last_run"):
            if key in previous:
                task[key] = previous[key]
        if when == previous["send_time"] and span == previous["random_minutes"]:
            for key in ("offset", "offset_date"):
                if key in previous:
                    task[key] = previous[key]
    return task


def due_tasks(account, now):
    """Return all due IDs in time order. The caller reserves a batch atomically."""
    today = str(now.date())
    due = []
    changed = False
    if not account.get("logged_in"):
        return [], False
    for task in tasks_for(account):
        if not task["enabled"] or task.get("last_scheduled") == today or not recipients(account, task):
            continue
        hour, minute = map(int, task["send_time"].split(":"))
        base = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if task.get("offset_date") != today:
            span = task["random_minutes"]
            minutes = hour * 60 + minute
            task["offset"] = random.randint(max(-minutes, -span), min(1439 - minutes, span))
            task["offset_date"] = today
            changed = True
        target = base + timedelta(minutes=task.get("offset", 0))
        if target <= now < target + timedelta(minutes=2):
            due.append((target, task["id"]))
    due.sort(key=lambda pair: pair[0])
    return [tid for _, tid in due], changed
