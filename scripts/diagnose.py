"""Read-only project triage. Combine local inventory and health evidence. Never save a plan."""
import argparse
import json
from pathlib import Path
import re

from engine import project
from health import allowed, arguments, diagnostic_cli, private
from history import SnapshotScan, analyse
from inventory import classify, inventory

TYPES = {
    "课程或团队作业": r"课程|作业|答辩|交稿|课件|小组|submission",
    "实验或数据分析": r"实验|仿真|复现|数据|模型|结果|(?:^|/)(?:data|models?|experiments?|results?)/|\.(?:ipynb|csv|parquet|npy)$",
    "软件项目": r"(?:^|/)(?:pyproject\.toml|package\.json|cargo\.toml|go\.mod|makefile|src/)|\.(?:py|js|ts|rs|java|go)$",
    "演示与文档": r"讲稿|报告|\.(?:pptx?|docx?|pdf|key|pages)$",
    "阅读与笔记": r"阅读|读书|摘录|笔记",
    "申请材料": r"简历|投递|求职|申请|面试",
}
INDEX = re.compile(r"readme|交接|项目总结|复盘|复现说明|笔记", re.I)
HISTORY = re.compile(r"旧版|试画|草图|早期|初稿|草稿|旧稿|备份|历史|(?:^|/)(?:drafts?|old|archive)(?:/|$)", re.I)


def examine(root, args):
    kinds = set()
    root_files = 0
    indexes, history = [], []
    visible = 0

    def observe(rel):
        nonlocal visible, root_files
        if not allowed(rel):
            return
        p = Path(rel)
        if len(p.parts) == 1:
            root_files += 1
        if classify(rel):
            return
        visible += 1
        if p.suffix.lower() in (".md", ".markdown", ".txt") and INDEX.search(p.name):
            if len(indexes) < 5:
                indexes.append(rel)
        hit = HISTORY.search(rel)
        archived = any(x.casefold() in {"历史归档","已归档","归档","archive","archives"} for x in p.parts[:-1])
        if hit and not archived and len(history) < 5:
            unit = rel.split("/", 1)[0]
            if unit not in history:
                history.append(unit)
        for label, regex in TYPES.items():
            if label not in kinds and re.search(regex, rel, re.I):
                kinds.add(label)

    for label, regex in TYPES.items():
        if re.search(regex, root.name, re.I):
            kinds.add(label)
    scan = SnapshotScan(root, getattr(args, "progress", False))
    scan.report("诊断", force=True)
    info = inventory(scan, observe)
    delta, health, _ = analyse(scan, args, info["git"])
    scan.report("完成", force=True)
    warnings = health["warnings"]
    levels = warnings["counts"]
    problems = [area for area, totals in warnings["by_area"].items()
                if area != "privacy" and (totals.get("fix") or totals.get("review"))]
    costs = {g["kind"]: {"files": g["files"], "bytes": g["bytes"]} for g in info["cost_groups"]}
    expensive = sorted(set(costs) & {"original","high_compute","paid_risk"})
    candidates = [d for d in info["candidates"] if allowed(d["path"])]
    git = info["git"]
    git.pop("sample", None)
    if git.get("branch") and private(git["branch"]):
        git.pop("branch")
    privacy = health["privacy"]
    local = privacy["counts"]
    advice = privacy["advice"]
    dirty = any(code != "??" for code in git.get("counts", {}))
    if levels["fix"]:
        focus = "优先核对需要修复的交付文件、首页或复现入口，保留旧版和原件"
    elif advice["scope"] == "delivery":
        focus = advice["focus"]
    elif health["delivery"]["mode"] == "conflict":
        focus = "首页或交接记录指向多个交付包，先核对当前版本，保留全部原件"
    elif advice["audience"] == "public" or any(privacy["archive_counts"].values()):
        focus = advice["focus"]
    elif any(local.values()) and not problems and not (dirty or info["error_count"]):
        focus = advice["focus"]
    elif levels["review"] or info["error_count"] or dirty or git["status"] == "not_checked":
        focus = "只对待核实的版本、文件用途或改动补证，保留现有路径"
    elif not visible:
        focus = "未识别到可核实的主要成果，先确认范围"
    elif levels["ignore"] and not history and not candidates:
        focus = "当前警告均有可忽略的依据，无需为此改动文件"
    elif history or any(c["kind"] in ("temporary_review", "cache") for c in candidates):
        focus = "复核历史阶段和临时产物，区分归档与清理"
    elif indexes:
        focus = "沿用现有入口，检查是否确有内容需要补充"
    else:
        focus = "优先梳理成果和下次使用入口"
    return dict(root=str(root) if allowed(str(root)) else None, files=info["files"], bytes=info["bytes"],
                signals=dict(types=sorted(kinds), root_files=root_files, notes=indexes,
                             history_samples=history, preserve=expensive, issues=problems,
                             warning_counts=levels, privacy_counts=local, focus=focus,
                             audience=advice["audience"], privacy_scope=advice["scope"]),
                git=git, skipped=info["skipped"], errors=info["error_count"], costs=costs,
                candidates=candidates, candidate_count=info["candidate_count"],
                health=health, history=delta, note="仅为名称、元数据和有限检查线索。核实具体内容、归属与依赖后再推荐。候选量不等于清理量。")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    arguments(p)
    p.add_argument("--progress", action="store_true")
    args = p.parse_args()
    print(json.dumps(examine(project(args.root), args), ensure_ascii=False)
          .encode("utf-8", "backslashreplace").decode("utf-8"))


if __name__ == "__main__":
    diagnostic_cli(main)
