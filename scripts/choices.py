"""Build stable cleanup options from a frozen receipt. No implicit default."""
from collections import defaultdict
import sys

from engine import check, select

LABEL = {"cache":"可再生缓存", "temporary":"临时产物", "duplicate":"重复副本",
         "download":"下载缓存", "environment":"独占环境", "build":"构建产物"}


def ranges(ids):
    out = []
    for n in sorted(ids):
        if out and out[-1][1]+1 == n:
            out[-1][1] = n
        else:
            out.append([n,n])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a,b in out)


def variants(plan):
    rows = [r for r in plan["actions"] if r["op"] == "trash"]
    normal = {r["id"] for r in rows if r["group"] not in ("environment","build")}
    basic = {r["id"] for r in rows if r["group"] in ("temporary","duplicate")}
    all_ids = {r["id"] for r in rows}
    choices = {}
    for letter, ids in (("A", normal), ("B", basic), ("C", all_ids)):
        if ids and ids not in choices.values():
            choices[letter] = ids
    return choices


def approval(plan, answer, confirmed):
    check(plan.get("version") == 2, "Prepare a new V2 plan for cleanup. Legacy receipts are for recovery.")
    ids = select(confirmed, {r["id"] for r in plan["actions"] if r["op"] == "trash"})
    if "option" in plan:
        check(answer == plan["option"] and ids == {r["id"] for r in plan["actions"] if r["op"] == "trash"},
              "Use the chosen project option and exactly its approved cleanup IDs")
    else:
        # Legacy receipts used letters for cleanup subsets, not project recommendations.
        check(answer == "CUSTOM" or variants(plan).get(answer) == ids, "Answer and selection disagree")
    return ids


def stats(rows):
    return dict(actions=len(rows), files=sum(row["before"]["files"] for row in rows),
                bytes=sum(row["before"]["bytes"] for row in rows))


def brief(plan, run):
    by_group = defaultdict(list)
    for row in plan["actions"]:
        by_group[row.get("group", "move")].append(row)
    groups = {g: dict(label=LABEL.get(g,"整理归档"), ids=ranges(r["id"] for r in rows),
                      examples=[r["src"] for r in rows[:3]], **stats(rows))
              for g, rows in by_group.items()}
    if "option" in plan:
        return dict(run=run, root=plan["root"], mode=plan["mode"], option=plan["option"],
                    protected_count=len(plan["protect"]), groups=groups,
                    trash_ids=ranges(r["id"] for r in plan["actions"] if r["op"] == "trash"))
    choices = {}
    for letter, ids in variants(plan).items():
        rows = [r for r in plan["actions"] if r["id"] in ids]
        choices[letter] = dict(ids=ranges(ids), groups=sorted({r["group"] for r in rows}), **stats(rows))
    if choices:
        choices["D"] = "不清理"
    return dict(run=run, root=plan["root"], mode=plan.get("mode","legacy"),
                protected_count=len(plan["protect"]), groups=groups, choices=choices)


def progress(enabled):
    def update(index, total, phase):
        if enabled and (index == 1 or index == total or index % max(100,total//20) == 0):
            print(f"{phase}: {index}/{total}", file=sys.stderr, flush=True)
    return update
