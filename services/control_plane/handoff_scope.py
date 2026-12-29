"""Bind original handoff instructions to the selected source and receiving role."""
import re

from fastapi import HTTPException

from services.control_plane import start_conditions


def _ordered_chain(original, orders):
    """'Next' must be unique in both the user's sequence and the actual graph."""
    sequence = sorted(orders.values(), key=lambda item: original.find(item.title))
    previous = []
    end = 0
    for item in sequence:
        at = original.find(item.title)
        if at < end or at != original.rfind(item.title) or item.dependencies != previous:
            return False
        previous = [item.key]
        end = at + len(item.title)
    return True


# Quoted fields may contain their own spaces, commas and sentence punctuation.
_QUOTES = {"《": "》", "“": "”", "「": "」", "『": "』", "‘": "’", '"': '"', "'": "'", "`": "`"}
_MARKS = "".join(_QUOTES) + "".join(_QUOTES.values())
_QUOTED = "(?:" + "|".join(rf"{left}[^{left}{right}\r\n]+{right}" for left, right in _QUOTES.items()) + ")"
_PLAIN = rf"[^{_MARKS}，,。！？!?；;：:\r\n]+?"
_FILE = rf"(?:{_QUOTED}|{_PLAIN})"
# A broken wrapper can still identify a file to withhold, never one to grant.
_BROKEN = rf"(?:[{_MARKS}]{_PLAIN}[{_MARKS}]?|{_PLAIN}[{_MARKS}])"
# A lone opener before a filename containing 的 is not a source. Only recover
# a damaged source when a separate quoted field follows it.
_BAD_SOURCE = rf"(?!{_QUOTED}){_BROKEN}(?=\s*的\s*[{_MARKS}])"
_ITEM = rf"(?:(?P<source>{_QUOTED}|{_BAD_SOURCE})\s*的\s*)?(?P<file>{_FILE}|{_BROKEN})"
# Retain even an unresolved recipient (e.g. a list or question), so that the
# named file does not silently revert to an unrestricted dependency.
_ROLE = rf"(?P<role>{_QUOTED}|[^，,。；;：:\r\n]*?)"
_GIVE = r"(?:(?P<only>只|仅)\s*)?(?:交给|交接给)"
_PREFIX = r"请?\s*(?P<before>只|仅)?(?:把|将)"
_DIRECTIONS = (
    re.compile(rf"请?\s*{_GIVE}\s*{_ROLE}\s*[：:]\s*{_ITEM}"),
    re.compile(rf"请?\s*(?P<only>只|仅)?向\s*{_ROLE}\s*交接\s*{_ITEM}"),
    re.compile(rf"(?:{_PREFIX}\s*)?{_ITEM}\s*(?:[，,：:]\s*)?{_GIVE}\s*(?:[：:]\s*)?{_ROLE}"),
)


def _field(value):
    if value is None:
        return None
    value = value.strip()
    return value[1:-1] if value and _QUOTES.get(value[0]) == value[-1] else value


def _handoff(sentence, orders, nodes):
    """Bind a unique source and role. Retain the possible sources if the direction is ambiguous."""
    if "交给" not in sentence and "交接" not in sentence:
        return None
    # Parse the named file in questions too, without granting the requested access.
    question = sentence.endswith(("?", "？"))
    if question:
        sentence = sentence[:-1].rstrip()
    for pattern in _DIRECTIONS:
        match = pattern.fullmatch(sentence)
        if match:
            break
    else:
        return None
    name, role, origin = map(_field, match.group("file", "role", "source"))
    broken = any(field and not re.fullmatch(_FILE, field) for field in match.group("file", "source"))
    if broken:
        name = name.strip(_MARKS).strip()
        origin = origin and origin.strip(_MARKS).strip()
    exclusive = bool(match["only"] or match.groupdict().get("before"))
    targets = [t for t in orders.values() if nodes[t.node].title == role]
    dependencies = {k for t in targets for k in t.dependencies}
    sources = {k for k, t in orders.items() if t.title == origin} if origin else dependencies
    if (not question and not broken and sum(n.title == role for n in nodes.values()) == 1
            and len(sources) == 1 and sources <= dependencies):
        source, = sources
        # A nonexclusive role can have several orders that each explicitly
        # selected this same original. Never guess which order an exclusive meant.
        if len(targets) == 1 or (not exclusive and all(
                (task.reviewed_inputs or {}).get(source) == name for task in targets)):
            return sources, name, [task.key for task in targets], exclusive
    return sources or dependencies, name, [None], exclusive


def _independent_clause(sentence, orders):
    """Only explicit work, format or separate-document instructions can coexist with a grant."""
    text = sentence.rstrip("。.!！;；").strip()
    if text == "只交文字":
        return True
    if re.fullmatch(r"(?:仅\w{1,20}可以看到内部记录|内部记录不得转交)", text):
        return True
    # Use the same test in both positions. A second instruction is
    # independent only if it cannot amend or qualify the permission.
    if re.search(r"交接|转交|交给|签字|审批|撤回|撤销|作废|取消|暂缓|待定|例句|示例|转述|引用", text):
        return False
    if re.fullmatch(r"(?:请|另)?(?:将|把)?[\w（）-]+按[\w（）-]+(?:排[序列]|升序|降序)(?:排列)?", text):
        return True
    if re.fullmatch(r"(?:请|另)?(?:给|为)?[\w（）-]+(?:编号|标号)", text):
        return True
    for task in orders.values():
        if sentence in (task.start_conditions or {}).values():
            return start_conditions.explicit_gate(sentence, task, orders)
        if text.endswith(task.title):
            prefix = text.removesuffix(task.title)
            if re.fullmatch(r"(?:请|另|另外)?(?:提交|制作|写|做|起草)|\w{1,32}要交", prefix):
                return True
    return bool(re.fullmatch(r"(?:请|另|另外)?(?:列明|附|做|制作)[\w（）-]{0,36}(?:时间|地点|日期|清单|附表)", text))


def _split(text, delimiters):
    """Split only outside paired delimiters. A wrapped handoff is still a single instruction."""
    start = 0
    for match in re.finditer(rf"{_QUOTED}|{delimiters}", text):
        mark = match[0]
        if mark[0] in _QUOTES:
            continue
        left = text[start:match.start()].strip()
        if mark.isspace() or mark in "，,":
            right = text[match.end():].lstrip()
            # Keep wraps on either side of a heading separator, in both field orders.
            closers = tuple(_QUOTES.values())
            if (re.fullmatch(_PREFIX, left) or left.endswith(("交给", "交接给", "交接", "只向", "仅向"))
                    or (left.endswith(closers) and right.startswith("的"))
                    or (left.endswith("的") and left[:-1].rstrip().endswith(closers))
                    or re.search(r"(?:交给|交接给)\s*[：:]$", left)
                    or re.match(r"(?:[，,：:]\s*)?(?:(?:只|仅)\s*)?(?:交给|交接)", right)
                    or (re.match(rf"请?\s*{_GIVE}", left)
                        and (left.endswith(("：", ":")) or right.startswith(("：", ":"))))):
                continue
        if left:
            yield left if mark.isspace() or mark in "，," else left + mark
        start = match.end()
    if text[start:].strip():
        yield text[start:].strip()


def _handoff_clauses(original):
    for line in _split(original, r"[。！？!?；;]|\.(?=\s|$)|[\r\n]+"):
        if ("交给" in line or "交接" in line) and not line.startswith("每项只向下一项交接"):
            yield from _split(line, "[，,]")
        else:
            yield line


def named_inputs(original, orders, nodes):
    """Resolve each source and full name separately, independent of the order of directions."""
    requests, grants, limits, conflicts = {}, {}, {}, {}
    parents = {key for task in orders.values() for key in task.dependencies}
    withheld = set()
    has_qualifier = False
    for sentence in _handoff_clauses(original):
        text = sentence.rstrip("。.!！;；").strip()
        chain = re.fullmatch(rf"每项只向下一项交接\s*({_FILE})(?:[，,]其他文件限本项使用)?", text)
        if chain:
            ordered = _ordered_chain(original, orders)
            for task in orders.values():
                for key in task.dependencies:
                    requests.setdefault((key, _field(chain[1])), set()).add((task.key if ordered else None, True))
            continue
        direction = _handoff(text, orders, nodes)
        if direction:
            sources, name, targets, exclusive = direction
            for key in sources or parents or orders.keys():
                requests.setdefault((key, name), set()).update((target, exclusive) for target in targets)
            continue
        stop = re.fullmatch(rf"(?:另一个文件|另一份原件)?\s*({_FILE})\s*不得转交", text)
        if stop:
            name = _field(stop[1])
            withheld.add(name.casefold())
            # A specific filename cannot qualify a different document's handoff.
            # Keep global instructions such as "所有文件不得转交" on the conservative path.
            if stop[1][0] in _QUOTES or re.fullmatch(r"[\w()（） -]+(?:\.[\w()（）-]+)+", name):
                continue
        if not _independent_clause(sentence, orders):
            has_qualifier = True

    for (key, name), directions in requests.items():
        exclusive = {target for target, only in directions if only}
        recipients = exclusive or {target for target, _ in directions}
        reason = None
        if None in recipients:
            reason = "来源或接收岗位无法唯一对应分工"
        elif len(exclusive) > 1:
            reason = "指定的唯一接收岗位相互冲突"
        elif name.casefold() in withheld:
            reason = "同一原件还要求不得转交"
        else:
            if exclusive:
                target, = exclusive
                limits.setdefault(key, {})[name] = target
            for target in recipients:
                task = orders[target]
                if (task.start_conditions or task.reviewed_inputs) and (task.reviewed_inputs or {}).get(key) != name:
                    role = nodes[task.node].title
                    verb = "只交给" if exclusive else "交给"
                    reason = f"原要求{verb}{role}，分工未选定这份原件"
                elif task.start_conditions:
                    if has_qualifier:
                        reason = "交接还有未核清的附带条件"
                    else:
                        grants.setdefault(target, {})[key] = name
        if reason:
            # A null recipient forbids every route, including an ordinary dependency or an old attachment.
            limits.setdefault(key, {})[name] = None
            conflicts.setdefault(key, {})[name] = reason

    for task in orders.values():
        for key, name in (task.reviewed_inputs or {}).items():
            recipient = limits.get(key, {}).get(name, task.key)
            if not task.start_conditions and recipient is not None and recipient != task.key:
                raise HTTPException(422, "selected input conflicts with the exclusive recipient")
            if recipient != task.key:
                grants.get(task.key, {}).pop(key, None)
            elif not task.start_conditions:
                grants.setdefault(task.key, {})[key] = name
    return {k: v for k, v in grants.items() if v}, limits, conflicts


def selection_only(task):
    """Removing the last selected input must not turn a narrow order into a general one."""
    return bool(task.get("start_conditions") or task.get("reviewed_inputs") or task.get("held_inputs"))


def permits(source, name, recipient_id):
    """An independent review does not make a restricted original a shared attachment."""
    return recipient_id is not None and source.get("exclusive_outputs", {}).get(name, recipient_id) == recipient_id
