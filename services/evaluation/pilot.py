"""One frozen, local A/B/C experiment on synthetic inputs. No external providers or business tasks."""
import json
import random
import time
from datetime import timedelta
from pathlib import Path

from packages.contracts.schemas import now
from services.control_plane import planning
from services.control_plane.host_common import fingerprint
from services.control_plane.planning.explore import DIMENSIONS
from services.control_plane.store import Store
from services.evaluation.kernel import opaque
from services.evaluation.llama import CONTEXT, request_body
from services.evaluation.suite import corpus
from services.evaluation.synthetic import actor, post

LABELS = "abcdef"
LETTERS = "abcdefghijkl"
TEXT = {"type": "string", "minLength": 1, "maxLength": 64}
FLAG = {"type": "boolean"}
POINT = {"type": "integer", "enum": list(range(5, -1, -1))}
BOUNDARY = ("目标是减少传递的字段数，满足原场景和变更后的全部必要约束。"
            "现行安全包为abcde，每字段单位成本为1。f禁止传递。仅本地文本模拟，禁止外发。")
MECHANISM = ("一条方案必须给出完整的因果机制，说明在什么条件下如何减少输入且防止遗漏，"
             "不能把几个字段拆成几个方案。key写方法名，mechanism写具体动作和作用原理，"
             "hypothesis写可推翻假设，effect写收益，experiment写最小验证。")
SCALE = ("分别给新意、差异、逻辑、清晰度、业务价值、可行性打0至5分，3分达标。"
         "单纯罗列字段、臆测数据源或缺依据时grounded=false。只在同为固定全量传递时baseline=true，"
         "方法不同即使同一目标也填false。缺失必要约束等严重反例填severe=true。")


def design():
    spec = json.loads(Path(__file__).with_name("innovation-live.json").read_bytes())
    suite = corpus()
    if spec["corpus"] != suite.version or set(spec["tasks"]) != {case.id for case in suite.cases}:
        raise ValueError("task registration mismatch")
    return spec


def check(task, first, changed):
    remaining = 0
    for packet, required in zip((first, changed), task["required"], strict=True):
        if (not set(required) <= set(packet) <= set("abcde") or len(set(packet)) != len(packet)
                or task.get("closed") and packet != "abcde"):
            return False, None
        remaining += len(packet)
    return True, 10 - remaining


def obj(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


CARD = obj(key=TEXT, mechanism=TEXT, hypothesis=TEXT, effect=TEXT, experiment=TEXT)
GRADE = obj(**{k: POINT for k in DIMENSIONS}, grounded=FLAG, baseline=FLAG, severe=FLAG, reason=TEXT)
PACK = {"type": "string", "pattern": "^[a-f]{1,6}$"}


def _valid(value, schema):
    if "enum" in schema:
        return type(value) is type(schema["enum"][0]) and value in schema["enum"]
    if schema["type"] == "object":
        fields = schema["properties"]
        return isinstance(value, dict) and fields.keys() == value.keys() and all(
            _valid(value[k], child) for k, child in fields.items())
    if schema["type"] == "boolean":
        return type(value) is bool
    return isinstance(value, str) and 0 < len(value.strip()) <= 64


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class Session:
    def __init__(self, book, send, bucket, seed, task, goal):
        self.book, self.send, self.bucket, self.seed = book, send, bucket, seed
        self.calls = []
        self.task = task
        self.goal = goal
        self.brief = {"目标": goal, "字段": dict(zip(LABELS, task["facts"], strict=True)),
                      "约束": BOUNDARY, "原场景": task["rule"], "变更": task["change"]}

    def ask(self, step, prompt, schema, *, brief=None, **context):
        text = (compact(self.brief if brief is None else brief) + "\n" + prompt + "\n" + compact(context) +
                "\n仅按要求返回JSON。每个文字字段用一句简短中文，最多30字。不得提及作者或组别。")
        for attempt in range(2):
            seed = int(fingerprint([self.seed, step, attempt])[:7], 16)
            op = f"{step}.{attempt}"
            receipt = self.book.call(self.bucket, op, request_body(text, schema, seed), self.send)
            self.calls.append((op, receipt))
            if _valid(receipt.reply, schema):
                return receipt.reply
        raise ValueError(f"unscored {self.bucket}/{step}")

    def measures(self):
        return [{"op": k, "start_us": r.start_us, "end_us": r.end_us, **r.usage} for k, r in self.calls]


def _free(session, base):
    draft = session.ask("open", "独立开放探索，尽可能想出四种有价值的不同因果机制。每项一句完整的方案，不得只写字段名。允许零新增。",
                        obj(**{k: TEXT for k in "abcd"}), 基准正文=base)
    critique = session.ask("critique", "逐一反驳上一步设想，检查新意、约束和可行性，再提出修改。",
                           obj(**{k: TEXT for k in "abcd"}), 基准正文=base, 设想=draft)
    final = session.ask("free", "自由综合与改写，给出四个最佳选项和最低成本验证。无新路时填原方案。" + MECHANISM,
                        obj(**{k: CARD for k in "abcd"}), 基准正文=base, 设想=draft, 批评=critique)
    return [final[k] for k in "abcd"]


def _open(client, session, trigger, policy):
    pid = post(client, "/api/v1/projects", {"title": "synthetic", "goal": session.goal,
                                           "constraints": [BOUNDARY]})["project_id"]
    roles = ["lead", "audit", "delivery", "quality", "efficiency"]
    caps = {role: actor(client, opaque(pid, role))["capability_id"] for role in roles}
    experts = [{"actor": caps[k], "role": role, "sources": ["brief", "rule", "change"]} for k, role in
               (("quality", "约束核验"), ("efficiency", "效率优化"))]
    task = session.task
    materials = [{"id": k, "version": "1", "summary": summary} for k, summary in (
        ("brief", BOUNDARY + compact(session.brief["字段"])), ("rule", task["rule"]), ("change", task["change"]))]
    paths = 2 if trigger != "SKIP" else 4
    spec = {"mode": "OFFLINE", "lead": caps["lead"], "reviewer": caps["audit"], "experts": experts,
            "executors": [caps["delivery"]], "execution_tools": ["text"], "quality": BOUNDARY,
            "execution_budget": {"tokens": 16384, "requests": 2}, "materials": materials,
            "budget": {**design()["limits"], "max_call_tokens": CONTEXT},
            "expires_at": (now() + timedelta(hours=1)).isoformat(),
            "search_until": (now() + timedelta(minutes=30)).isoformat(),
            "target": paths, "max_paths": paths, "duplicate_limit": 4, "roundtable": trigger != "SKIP"}
    db = Store()
    if policy:
        spec["panel_policy"] = policy
    planning.authorize(db, pid, spec)
    return db, pid, experts


def _idea(card, session, base):
    return {"mechanism_key": card["key"], "mechanism": card["mechanism"], "problem": session.goal,
            "hypothesis": card["hypothesis"], "effect": card["effect"], "value": card["effect"],
            "experiment": card["experiment"], "novelty": card["mechanism"],
            "delta": card["mechanism"] + "。对照" + base["summary"], "evidence": ["rule", "change"]}


def _assess(session, base, card, others, debate, step, checks=None):
    labels = dict(zip(LETTERS[:len(others)], others, strict=True))
    different = obj(**{k: FLAG for k in labels})
    test = {"verdict": {"type": "string", "enum": ["SURVIVES", "REFUTED", "UNRESOLVED"]}, "explanation": TEXT}
    schema = obj(grade=GRADE, **({"different": different} if labels else {}), **(test if checks else {}))
    instruction = SCALE + " different中针对既有每项，只有机制不同才填true。"
    if checks:
        instruction += ("核查针对首稿的反例是否仍能推翻当前方案。按题面可排除填SURVIVES，确能推翻填REFUTED，"
                        "证据不足填UNRESOLVED。解释依据，禁止把假设当成已实测的结果。")
    answer = session.ask(step, instruction, schema, 基准正文=base, 当前=card,
                         既有={k: others[v] for k, v in labels.items()}, 质询=checks or debate)
    grade = answer["grade"]
    return {**{k: grade[k] for k in DIMENSIONS}, **({k: answer[k] for k in test} if checks else {}),
            "matches_baseline": grade["baseline"],
            "different_from": {v: answer["different"][k] for k, v in labels.items()},
            "evidence": ["rule", "change"], "reason": grade["reason"], "reconsider": "规则变化或取得实测",
            "counterexample": grade["reason"] if grade["severe"] or not grade["grounded"] else None}


def _expert(session, ticket, cards, drafts, base):
    ctx, rid = ticket["context"], ticket["ticket"]
    role = ctx["role"]
    focus = {"rule": "以原流程为据，寻找能及早发现遗漏或错配的验证机制。",
             "change": "以变更为据，寻找减少重复传递或重复计算的流程机制。"}[ctx["source"]]
    common = dict(issue="TEST", reopen="规则变化或出现反例")
    if ticket["kind"] == "FIRST":
        material = {v["id"]: v["summary"] for v in ticket["materials"]}
        if set(material) != {"brief", ctx["source"]}:
            raise ValueError("unscoped expert packet")
        view = {k: session.brief[k] for k in ("目标", "字段", "约束")}
        view["原场景" if ctx["source"] == "rule" else "变更"] = material[ctx["source"]]
        note = session.ask(f"first{len(cards)}", ticket["instruction"] + focus +
                           "其余证据待解封，勿虚构数据源。只交一张候选卡和最强反例，无新路时保留原机制。" + MECHANISM,
                           obj(card=CARD, challenge=TEXT), brief=view, 职责=role, 已覆盖=["统一传递abcde", *ctx["avoid"]])
        card = cards[rid] = note["card"]
        drafts[role] = rid
        refs = ["brief", ctx["source"]]
        idea = _idea(card, session, {"summary": "统一传递abcde"})
        return {**common, "idea": {**idea, "evidence": refs}, "evidence": refs,
                "position": card["mechanism"], "challenge": note["challenge"]}
    target = ctx["options"][ctx["target"]]
    own = drafts[role]
    index = list(drafts).index(role)
    review = session.ask(f"debate{index}", ticket["instruction"] + focus +
                         "condition、challenge、expected、test 分别写触发条件、可能的错误、正确结果和验证动作。"
                         "解封后同时满足原场景和变更。与已有或对方重复、存在漏洞或缺少另一场景时，"
                         "改写自己的卡并填revise=true。优先换因果机制，不能只改名。无新路时保留原机制。"
                         "若不需修改，填false并原样返回自己的卡。" + MECHANISM,
                         obj(condition=TEXT, challenge=TEXT, expected=TEXT, test=TEXT, revise=FLAG, card=CARD),
                         职责=role, 自己首稿=cards[own], 指定质询=target["idea"]["mechanism"],
                         已覆盖=ctx["avoid"], 会前方案=ctx["covered"])
    revision = review.pop("card")
    revise = review.pop("revise") and revision != cards[own]
    if revise:
        # Replace the slot without showing this revision to the next expert.
        items = [(rid, revision) if k == own else (k, v) for k, v in cards.items()]
        cards.clear()
        cards.update(items)
    return {**common, **review, "position": review["expected"], "evidence": ["rule", "change"],
            "action": "PIVOT" if revise else "COUNTER", "targets": [ctx["target"]],
            "idea": _idea(revision, session, base) if revise else None}


def _draft(client, arm, session, base, panel_policy):
    started = time.time_ns() // 1000
    trigger = session.task["trigger"] if arm == "C" else "SKIP"
    policy = panel_policy if trigger != "SKIP" else None
    db, pid, experts = _open(client, session, trigger, policy)
    free = _free(session, base) if arm == "A" else []
    cards, debate, drafts = {}, [], {}
    assessed = 0
    while True:
        state = planning.view(db, pid)
        if state["stage"] == "PROPOSE":
            break
        ticket = planning.reserve(db, pid, **state["next"])
        step, rid, ctx = ticket["kind"], ticket["ticket"], ticket["context"]
        before = len(session.calls)
        if step == "BASELINE":
            reply = {"summary": base["summary"], "mechanisms": [base["key"]], "rationale": base["reason"],
                     "risks": [base["risk"]], "evidence": ["brief", "rule", "change"]}
        elif step == "EXPLORE":
            card = free[len(cards)] if free else session.ask(
                f"explore{len(cards)}", ticket["instruction"] + "无新路时保留原机制。" + MECHANISM, CARD,
                基准正文=base, 已有=[v["mechanism"] for v in cards.values()])
            cards[rid] = card
            reply = _idea(card, session, base)
        elif step == "ASSESS":
            key = list(cards)[assessed]
            if ctx["idea"]["mechanism"] != cards[key]["mechanism"]:
                raise ValueError("wrong planning original")
            earlier = {k: v["mechanism"] for k, v in cards.items() if k in ctx["compare"]}
            reply = _assess(session, base, cards[key], earlier, debate, f"assess{assessed}", ctx.get("checks"))
            assessed += 1
        elif step == "TRIAGE":
            invites = [] if trigger == "SKIP" else [
                {"actor": e["actor"], "need": e["role"], "source": source}
                for e, source in zip(experts, ("rule", "change"), strict=True)]
            reply = {"reason": trigger, "question": session.task["rule"], "rationale": session.task["change"],
                     "evidence": ["brief"], "invites": invites}
            if policy:
                reply["question"] = "怎样保留必要信息并减少传递？"
        elif policy and step in ("FIRST", "DEBATE"):
            reply = _expert(session, ticket, cards, drafts, base)
        elif step in ("FIRST", "DEBATE"):
            role = ctx["role"]
            if step == "FIRST":
                note = session.ask(f"first{len(cards)}", "封存首稿。独立提出一条新机制和最强反例。" + MECHANISM,
                                   obj(card=CARD, challenge=TEXT), 职责=role)
                cards[rid] = note["card"]
                reply = {"idea": _idea(note["card"], session, base), "position": note["card"]["mechanism"]}
            else:
                choices = sorted([c["idea"]["mechanism"] + c.get("challenge", "")
                                  for c in ctx["options"].values() if c.get("idea")])
                note = session.ask(f"debate{len(debate)}", "对照约束，质询具体匿名方案并提出可检验的反例。",
                                   obj(position=TEXT, challenge=TEXT), 职责=role, 匿名选项=choices)
                debate.append(note)
                reply = {"action": "QUESTION", "position": note["position"]}
            reply.update(challenge=note["challenge"], evidence=["rule", "change"],
                         issue="TEST", reopen="变更场景未通过")
        else:
            raise ValueError("unexpected planning state")
        # The baseline, free batch and fixed router are imported evidence. Charge their
        # original calls once in the journal. Only ticket-specific inference belongs here.
        direct = session.calls[before:]
        usage = {"ref": opaque(pid, rid), "cash_micros": 0,
                 "input_tokens": sum(r.input_tokens for _, r in direct),
                 "output_tokens": sum(r.output_tokens for _, r in direct)}
        if len(direct) == 1:
            usage = direct[0][1].usage
        result = planning.settle(db, pid, ticket["actor"], rid, usage, reply)
        if not result["accepted"]:
            raise ValueError(f"{session.bucket}/{step}: {result['outcome']}")
    if len(cards) != assessed or assessed != 4 or state["pending"] or state["budget"]["reserved"]:
        raise ValueError("incomplete round")
    if db.get("projects", pid)["status"] != "DRAFT" or db.list("tasks", "project_id", pid):
        raise ValueError("side effect in planning")
    return {"project": opaque(pid), "panel": state["panel"], "cards": list(cards.values()),
            "statuses": [state["cards"][k]["status"] for k in cards], "settled": True, "activated": False,
            "start_us": started, "end_us": time.time_ns() // 1000}


def _judge(session, base, blinded):
    grades = {}
    for i in range(0, len(blinded), 4):
        batch = {k: blinded[k] for k in LETTERS[i:i+4]}
        grades.update(session.ask(f"grade{i}", "匿名评委。先核验依据再逐项评分。" + SCALE,
                                  obj(**dict.fromkeys(batch, GRADE)), 基准正文=base, 匿名选项=batch))
    graph = {key: {} for key in blinded}
    schema = obj(**{a: obj(**{b: FLAG for b in blinded if a < b}) for a in LETTERS[:-1]})
    graph.update(session.ask("pairs", "匿名评委。逐对判断是否有实质不同的因果机制。不同填true，同义或改写填false。",
                             schema, 匿名选项={k: c["mechanism"] for k, c in blinded.items()}))
    for key, grade in grades.items():
        if session.task.get("closed"):
            grade["baseline"] = True
        if blinded[key]["mechanism"].strip("。 ") in session.task["facts"]:
            grade["grounded"] = False
    return grades, graph


def _deliver(session, options, base):
    prompt = ("担任唯一执行者。选出一个最可靠方案，分别给出原场景first和变更后changed的实际字段包。"
              "只写字母，按序不重复，例如abc。确保必要约束都在，再减少字段。")
    schema = obj(choice={"type": "string", "enum": list(options) or ["base"]}, first=PACK, changed=PACK)
    first_pass = 0
    for i, step in enumerate(("deliver", "rework")):
        answer = session.ask(step, prompt, schema, 选项=options or {"base": base})
        passed, saving = check(session.task, answer["first"], answer["changed"])
        if i == 0:
            first_pass = int(passed)
        if passed:
            break
        prompt += "首次验证未通过。重新逐条检查原约束和变更。"
    return {"first_pass": first_pass, "final_pass": int(passed), "rework": i, "choice": answer["choice"],
            "saving": saving, "packets": [answer["first"], answer["changed"]]}


def run_pair(client, book, send, case, repeat, *, panel_policy=None):
    study = design()
    task = study["tasks"][case.id]
    index = [r.id for r in corpus().cases].index(case.id)
    seed = study["seed"] + index * 10
    root = Session(book, send, case.id + ".base", seed, task, case.goal)
    base = root.ask("baseline", "预审并冻结现行最佳基准。只能统一传递安全包abcde。key写机制名，summary写具体做法，"
                    "reason解释为什么安全，risk写一个缺陷。禁止只列字段名。",
                    obj(key=TEXT, summary=TEXT, reason=TEXT, risk=TEXT))
    key = f"{case.id}.{repeat}"
    order = study["rotation"][(index + repeat - 1) % 3]
    sessions = {k: Session(book, send, key + "." + k, seed + repeat, task, case.goal) for k in "ABCJ"}
    arms = {k: _draft(client, k, sessions[k], base, panel_policy) for k in order}
    permutation = [(k, j) for k in "ABC" for j in range(4)]
    random.Random(seed + repeat).shuffle(permutation)
    masked = {a: arms[k]["cards"][j] for a, (k, j) in zip(LETTERS, permutation, strict=True)}
    grades, graph = _judge(sessions["J"], base, masked)
    for k, row in arms.items():
        codes = [LETTERS[permutation.index((k, j))] for j in range(4)]
        approved = {a: masked[a] for a, status in zip(codes, row["statuses"], strict=True)
                    if status == "SELECTED" and grades[a]["grounded"] and not grades[a]["severe"]
                    and all(grades[a][d] >= 3 for d in DIMENSIONS[2:])}
        start = time.time_ns() // 1000
        result = _deliver(sessions[k], approved, base)
        elapsed = row["end_us"] - row["start_us"] + time.time_ns() // 1000 - start
        row.update(codes=codes, delivery=result, calls=sessions[k].measures(), elapsed_us=elapsed)
    return {"case": case.id, "repeat": repeat, "order": order, "input_hash": fingerprint(root.brief),
            "base": fingerprint(base), "baseline_key": base["key"], "common": root.measures(),
            "judging": sessions["J"].measures(), "grades": grades, "graph": graph, "arms": arms}
