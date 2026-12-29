"""Versioned kickoff report rendered from a validated, frozen host plan."""
from html import escape
from pathlib import Path
from urllib.parse import quote

from services.control_plane.host_common import fingerprint

TEMPLATE = "kickoff-v2"

PROFILE_LABELS = {
    "project_manager": "项目协调", "router": "任务路由",
    "workflow_worker": "执行", "explore_worker": "调研",
    "independent_reviewer": "独立评审",
}


def snapshot(project, plan):
    report = {
        "template": TEMPLATE,
        "title": project["title"], "goal": project["goal"],
        "constraints": project.get("constraints", []),
        "deliverables": project.get("expected_deliverables", []),
        "nodes": [n.model_dump(mode="json") for n in plan.nodes],
        "tasks": [t.model_dump(mode="json", include={"key", "title", "description", "node", "dependencies", "reviewer", "reviewed_inputs", "start_conditions"}) for t in plan.tasks],
    }
    if plan.root_capability_id is not None:
        # Identify even two different workspaces of the same name without
        # carrying a private absolute path or a raw session ID in the report.
        workspace = plan.dispatch_workspace
        report["native_scope"] = {
            "binding": fingerprint([plan.root_capability_id, workspace]),
            "folder": (Path(workspace).name or "工作区根目录") if workspace else None,
        }
        for item, task in zip(report["tasks"], plan.tasks, strict=True):
            item["scope"] = (task.charter.model_dump(mode="json", include={"read", "write", "network", "tools"})
                             if task.charter else {"read": [], "write": [], "network": "deny", "tools": None})
    return report


def report_url(project_id):
    return f"/api/v2/host/projects/{quote(project_id, safe='')}/kickoff-report"


def render(report, revision):
    def e(value):
        return escape(str(value))

    def items(values, empty):
        if not values:
            return f"<p>{e(empty)}</p>"
        return "<ul>" + "".join(f"<li>{e(v)}</li>" for v in values) + "</ul>"

    def section(index, title, content):
        return f'<section><h2><small>{index}</small> {title}</h2>{content}</section>'

    children = {}
    for n in report["nodes"]:
        children.setdefault(n["parent"], []).append(n)

    def tree(parent=None, level=1):
        branches = []
        for n in children.get(parent, []):
            budget = "、".join(f"{k}: {v}" for k, v in n["budget"].items()) or "未列明"
            kind = "review" if n["profile"] == "independent_reviewer" else "role"
            branches.append(f'<li><article class="{kind}">'
                            f'<strong>L{level} · {e(n["title"])}</strong>'
                            f'<p>{e(PROFILE_LABELS[n["profile"]])}｜{e(n["mission"])}</p>'
                            f'<small>预算：{e(budget)}</small></article>{tree(n["key"], level + 1)}</li>')
        return '<ul class="tree">' + "".join(branches) + "</ul>" if branches else ""

    tasks = {t["key"]: t for t in report["tasks"]}
    nodes = {n["key"]: n for n in report["nodes"]}
    remaining, finished, waves = list(tasks), set(), []
    while remaining:
        wave = [key for key in remaining if set(tasks[key]["dependencies"]) <= finished]
        if not wave:
            raise ValueError("validated plan contains an unresolved dependency")
        waves.append(wave)
        finished.update(wave)
        remaining = [key for key in remaining if key not in finished]

    def scope_label(task):
        scope = task.get("scope")
        if scope is None:
            return ""
        paths = "<p>仅处理文本，不读写工作区文件。</p>"
        if scope["read"] or scope["write"]:
            def paths_for(label, values):
                entries = " ".join(f'<code dir="auto">{e(path)}</code>' for path in values)
                return f'<p class="paths"><b>{label}</b><span>{entries or "无"}</span></p>'

            paths = paths_for("可读取", scope["read"]) + paths_for("可写入", scope["write"])
        network = "工单不允许联网" if scope["network"] == "deny" else "联网范围由宿主策略限定"
        return paths + f"<small>{network}</small>"

    def task_card(key):
        t = tasks[key]
        reviewer = t.get("reviewer")
        assignment = (f'<p>独立复核：{e(nodes[reviewer]["title"])} · {e(reviewer)}</p>'
                      if reviewer is not None else "")
        selected = t.get("reviewed_inputs") or {}
        predecessors = "、".join(f'{p} · {tasks[p]["title"]}' + (f" → {selected[p]}" if p in selected else "")
                                for p in t["dependencies"])
        order = f"等以下工作完成后开始 · {predecessors}" if predecessors else "确认开工后即可安排"
        transfer = ""
        if t.get("start_conditions"):
            details = []
            for predecessor in t["dependencies"]:
                source = tasks[predecessor]
                rule = t["start_conditions"].get(predecessor)
                reviewer_key = source.get("reviewer")
                by = f'{nodes[reviewer_key]["title"]} · {reviewer_key}' if reviewer_key else "见前项独立复核分工"
                condition = f"开工前需独审确认（{by}）：{rule}" if rule else "等前项完成，未登记额外开工条件"
                material = f"交接原件：{selected[predecessor]}" if predecessor in selected else "不交接原件"
                details.append(f'《{source["title"]}》 · {condition} · {material}')
            limit = "只交接点名的原件，其余材料留在前项。" if selected else "只通知开工条件已满足，不交接原件。"
            transfer = (f'<p>接收人：{e(nodes[t["node"]]["title"])} · 《{e(t["title"])}》。{limit}</p>'
                        + items(details, ""))
        elif t["dependencies"] and "native_scope" in report:
            restricted = [(p, name, target) for p in t["dependencies"]
                          for name, target in tasks[p].get("exclusive_outputs", {}).items()]
            if t.get("held_inputs"):
                materials = "点选的原件已暂扣，不交接其他附件"
            elif selected:
                materials = "只交接上面列明的原件"
            elif restricted:
                direct = [f'《{tasks[p]["title"]}》的 {name}' for p, name, target in restricted if target == key]
                materials = "可交接前项未指定接收人的原件"
                if direct:
                    materials += "，另可领取指定给本项的原件 " + "、".join(direct)
            else:
                materials = "交接前项全部原件"
            transfer = f"<p>未登记额外开工条件，{e(materials)}。任务简述中的条件不会自动阻止派工。</p>"
        for name, target in t.get("exclusive_outputs", {}).items():
            if target is None:
                reason = t.get("handoff_conflicts", {}).get(name, "交接范围待核")
                transfer += (f"<p><strong>交接冲突</strong>：{e(reason)}。"
                             f"暂扣《{e(t['title'])}》的 {e(name)}，其他工作可继续。</p>")
                continue
            role = nodes[tasks[target]["node"]]["title"]
            transfer += f"<p>接收范围：{e(name)} 只交给{e(role)}，不得另行转交。</p>"
        return (f'<article><strong>{e(key)} · {e(t["title"])}</strong>'
                f'<p>负责人：{e(nodes[t["node"]]["title"])}</p>{assignment}<small>{e(order)}</small>'
                f'{transfer}{scope_label(t)}<details><summary>任务简述</summary><p>{e(t["description"])}</p></details></article>')

    graph = "".join(
        f'<div class="wave"><small>第 {i} 步{" · 可分别安排" if len(wave) > 1 else ""}</small>'
        f'<div class="cards">{"".join(map(task_card, wave))}</div></div>'
        for i, wave in enumerate(waves, 1)
    )
    role_checks = [
        f'{n["title"]}：{"；".join(n["acceptance"])}' for n in report["nodes"] if n["acceptance"]
    ]
    authority = '<p class="muted">报告供开工审批，不代表已批准。未列明的权限和预算不得视作授权。</p>'
    if "native_scope" in report:
        scope = report["native_scope"]
        folder = (f'本机工作目录 <strong>{e(scope["folder"])}</strong>。请在宿主中核对完整路径。'
                  if scope["folder"] else "未绑定文件目录。")
        authority += (f'<p>{folder}每张工单的读写范围见下方任务卡。</p>'
                      '<p>工单的联网限制约定了执行工具的使用范围。对话、执行和复核可能消耗宿主的模型额度。'
                      '使用远程模型时，相关内容会发往模型服务，可能计费。请先核对宿主设置、岗位预算和文件范围。</p>'
                      f'<details><summary>核对本次会话与文件夹</summary>会话与文件夹编号 {e(scope["binding"][:12])}</details>')
    authority += items(report["constraints"], "没有填写项目约束。")
    role_limits = []
    for n in report["nodes"]:
        allowed = "、".join(n["permissions"]) or "未授予"
        prohibited = "；".join(n["non_goals"]) or "未额外声明"
        role_limits.append(f'{n["title"]}：权限 {allowed}。不在范围 {prohibited}')
    authority += f'<details><summary>各角色的权限与范围</summary>{items(role_limits, "")}</details>'
    body = section("01", "目标与开工审批", f'<p>{e(report["goal"])}</p>{authority}')
    body += section("02", "团队分工树", tree() + '<p class="muted">这里列出计划中的岗位。当前谁在工作，请查看作战室。</p>')
    body += section("03", "哪些工作先做，哪些可以同时做", graph + '<p class="muted">每张任务卡都列出需要先完成的工作。能否同时开始，还取决于授权和资源。</p>')
    body += section("04", "如何交接和继续工作",
                    '<p>团队在你批准的范围内工作。上一项复核通过后，再安排依赖它的任务。遇到超出范围或需要你决定的事，先停下来核对。</p>'
                    '<p>交接时核对所用材料、交付物和下一步。中断后先查看上次完成到哪里，避免重复提交。</p>'
                    f'<details><summary>计划内角色验收条件</summary>{items(role_checks, "尚未填写角色验收条件。")}</details>')
    body += section("05", "最终交付与本人验收",
                    items(report["deliverables"], "尚未列明交付件，开工前补齐。") +
                    '<p>交付时会区分实测、模拟和未核验的结果。独立复核通过后，仍由你决定是否签收。</p>')
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(report['title'])} · 开工审批报告</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f1ecdb;color:#141412;font:16px/1.6 "Microsoft YaHei","PingFang SC",system-ui,sans-serif}}
main{{max-width:1100px;margin:auto;padding:clamp(16px,4vw,44px);overflow-wrap:anywhere}}h1{{font-size:clamp(28px,4vw,46px);line-height:1.3;margin:.28em 0}}
header{{border-bottom:3px solid;padding-bottom:1em}}header strong{{font:700 14px/1.6 Arial,sans-serif;color:#1747b0}}
header strong::before{{content:"";display:inline-block;width:.8em;height:.8em;margin-right:.55em;background:#d93421}}
section{{margin-top:2em}}h2{{font-size:clamp(18px,3vw,23px);margin-bottom:.55em}}h2 small{{background:#ffc928;color:#141412;padding:.14em .38em;font:700 16px/1.4 Consolas,monospace}}
p{{margin:.35rem 0}}.muted,small{{color:#45433c}}summary{{cursor:pointer;color:#1747b0;padding:.35em 0;font-weight:600}}
summary:focus-visible{{outline:3px solid #1747b0;outline-offset:2px}}summary:hover{{text-decoration:underline}}
.tree{{list-style:none;margin:0;padding:.8rem 0 0 1rem;border-left:2px solid #141412;display:grid;gap:.6rem}}
.tree:empty{{display:none}}.tree>li{{min-width:0;position:relative}}.tree>li::before{{content:"";position:absolute;left:-1rem;top:1.25rem;width:1rem;border-top:2px solid #141412}}
article{{padding:.75rem 1rem;background:#fbf7eb;border:1px solid #817c6e;border-top:3px solid #141412;min-width:0}}
article.review{{border-top-color:#d93421}}article.role{{border-top-color:#1747b0}}
.paths{{display:grid;grid-template-columns:auto minmax(0,1fr);gap:.5rem}}.paths span{{display:flex;flex-wrap:wrap;gap:.35rem}}.paths code{{white-space:pre-wrap;max-width:100%;border:1px solid #cdc6b4;padding:0 .35em;background:#f1ecdb}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(250px,100%),1fr));gap:.6rem}}.wave+.wave::before{{display:block;content:"↓";color:#1747b0}}footer{{margin-top:2em;padding-top:1em;border-top:2px solid #141412}}
@media(max-width:540px){{.tree .tree{{padding-left:.6rem}}.tree .tree>li::before{{width:.6rem;left:-.6rem}}article{{padding:.65rem}}}}
</style></head><body><main>
<header><strong>CEO Agent Kernel　/　开工审批报告</strong><h1>{e(report['title'])}</h1><p>请先核对分工、预算和执行范围。成果交付后由你签收。</p></header>
{body}<footer><details><summary>查看报告版本</summary><small>{e(report["template"])} · {e(revision)}</small></details><small>报告保存了规划时的内容。执行和批准状态请查项目记录。</small></footer>
</main></body></html>"""
