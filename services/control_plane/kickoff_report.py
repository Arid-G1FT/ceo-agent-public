"""Versioned kickoff report rendered from a validated, frozen host plan."""
from html import escape
from urllib.parse import quote

TEMPLATE = "kickoff-v2"

PROFILE_LABELS = {
    "project_manager": "项目协调", "router": "任务路由",
    "workflow_worker": "执行", "explore_worker": "调研",
    "independent_reviewer": "独立评审",
}


def snapshot(project, plan):
    return {
        "template": TEMPLATE,
        "title": project["title"], "goal": project["goal"],
        "constraints": project.get("constraints", []),
        "deliverables": project.get("expected_deliverables", []),
        "nodes": [n.model_dump(mode="json") for n in plan.nodes],
        "tasks": [t.model_dump(mode="json", include={"key", "title", "description", "node", "dependencies"}) for t in plan.tasks],
    }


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

    def task_card(key):
        t = tasks[key]
        predecessors = "、".join(f'{p} · {tasks[p]["title"]}' for p in t["dependencies"]) or "无上游"
        return (f'<article><strong>{e(key)} · {e(t["title"])}</strong>'
                f'<p>负责人：{e(nodes[t["node"]]["title"])}</p><small>等候：{e(predecessors)}</small>'
                f'<details><summary>任务简述</summary><p>{e(t["description"])}</p></details></article>')

    graph = "".join(
        f'<div class="wave"><small>{i:02d} · {"同批可并行候选" if len(wave) > 1 else "依赖层"}</small>'
        f'<div class="cards">{"".join(map(task_card, wave))}</div></div>'
        for i, wave in enumerate(waves, 1)
    )
    role_checks = [
        f'{n["title"]}：{"；".join(n["acceptance"])}' for n in report["nodes"] if n["acceptance"]
    ]
    authority = '<p class="muted">报告供开工审批，不代表已批准。未列明的权限和预算不得视作授权。</p>'
    authority += items(report["constraints"], "没有填写项目约束。")
    role_limits = []
    for n in report["nodes"]:
        allowed = "、".join(n["permissions"]) or "未授予"
        prohibited = "；".join(n["non_goals"]) or "未额外声明"
        role_limits.append(f'{n["title"]}：权限 {allowed}；不在范围 {prohibited}')
    authority += f'<details><summary>各角色的权限与范围</summary>{items(role_limits, "")}</details>'
    body = section("01", "目标与开工审批", f'<p>{e(report["goal"])}</p>{authority}')
    body += section("02", "团队分工树", tree() + '<p class="muted">职责层级不等于运行实例数；只显示计划实际设置的岗位。</p>')
    body += section("03", "任务依赖链与并发", graph + '<p class="muted">依赖层便于读图，不是额外屏障；能否并行还取决于授权和资源。每张卡列出真实上游。</p>')
    body += section("04", "执行、交接与恢复验证",
                    '<p>在批准范围内推进；上游评审通过后重算依赖。超范围、结果不明或确需人工决策时暂停核对。</p>'
                    '<p>交接记录包含任务与尝试编号、上游版本与哈希、产物证据、检查点和下一步。恢复与去重应以实测回执为准。</p>'
                    f'<details><summary>计划内角色验收条件</summary>{items(role_checks, "尚未填写角色验收条件。")}</details>')
    body += section("05", "最终交付与本人验收",
                    items(report["deliverables"], "尚未列明交付件，开工前补齐。") +
                    '<p>交付时区分实测、模拟和未验；独立评审不代替项目所有者签收。</p>')
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(report['title'])} · 开工审批报告</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f6f0df;color:#163c38;font:16px/1.6 system-ui,sans-serif}}
main{{max-width:1100px;margin:auto;padding:clamp(16px,4vw,44px)}}h1{{font-size:clamp(28px,5vw,52px);margin:.2em 0}}
header{{border-bottom:2px solid #c4bba2;padding-bottom:1em}}section{{margin-top:2em}}h2 small{{border:1px solid #206762;padding:0 .3em}}
p{{margin:.35em 0}}.muted,small{{color:#455753}}summary{{cursor:pointer}}
.tree{{list-style:none;margin:0;padding:.8rem 0 0 1rem;border-left:2px solid #206762;display:grid;gap:.6rem}}
.tree:empty{{display:none}}.tree>li{{min-width:0;position:relative}}.tree>li::before{{content:"";position:absolute;left:-1rem;top:1.25rem;width:1rem;border-top:2px solid #206762}}
article{{padding:.65rem .8rem;background:#e9eef1;border:1px solid #3a5578;overflow-wrap:anywhere}}article.review{{background:#eee8f0;border-color:#66506e}}article.role{{background:#e7eee3;border-color:#206762}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));gap:.6rem}}.wave+.wave::before{{display:block;content:"↓";color:#206762}}footer{{margin-top:2em;padding-top:1em;border-top:2px solid #c4bba2;overflow-wrap:anywhere}}
</style></head><body><main>
<header><strong>CEO AGENT / PREFLIGHT · {e(report['template'])}</strong><h1>{e(report['title'])} × 开工审批报告</h1><p>先确认计划，再执行；交付后由你签收。</p></header>
{body}<footer><small>报告版本指纹：{e(revision)}<br>按规划时的快照生成，不是执行记录或授权凭证。</small></footer>
</main></body></html>"""
