"""Purpose-specific privacy advice derived only from existing read-only evidence."""
from collections import Counter
from pathlib import PurePosixPath

from privacy import LABELS, classify, private


def advice(args, privacy, selected, seen, verified, archives, formats, limited):
    """The caller interprets user intent. Neither project text nor Git grants permission."""
    purpose = getattr(args, "audience", None)
    public = purpose == "public"
    scope = getattr(args, "scope", "project")
    detached = scope == "delivery"
    gaps = set()
    counts = Counter()
    packed = Counter()
    targets = set()
    if detached:
        # Only named deliverables, or the unambiguous automatic ZIP. --entry and
        # --compare are evidence for other checks, never a list of shared files.
        targets.update(args.deliverable or selected)
        if not targets:
            gaps.add("no_unique_delivery")
        for rel in targets:
            path = PurePosixPath(rel)
            if rel not in verified and rel not in selected:
                gaps.add("missing_or_restricted")
            if rel not in seen and rel not in verified and rel not in selected:
                continue
            # A standalone attachment does not transmit its local parent directory.
            if private(path.name):
                counts[classify(path.name)[0]] += 1
            if path.suffix.lower() in formats:
                if rel not in archives:
                    gaps.add("archive_not_checked")
                    continue
                status, signals = archives[rel]
                packed.update(signals)
                if status != "pass":
                    gaps.add("archive_unverified")
    else:
        counts.update(privacy.counts())
        packed.update(privacy.archives)
        if limited:
            gaps.add("scan_limited")
        if any(status != "pass" for status, _ in archives.values()):
            gaps.add("archive_unverified")

    risk = counts + packed
    actions = []
    if public:
        if risk["credential"]:
            actions.append("从公开副本排除疑似凭据和认证日志。复现需要配置时，提供无密钥的示例。")
        if risk["identity"]:
            actions.append("在公开副本中替换个人编号和联系方式，核对文档署名、元数据和引用。")
        if risk["technical_cache"]:
            actions.append("公开副本默认省略可再生成的缓存，保留必要的重建说明。")
        if gaps:
            actions.append("暂缓发布，先核对目标和未检查的部分。")
        if not detached:
            actions.append("按实际发布清单核对。若要公开仓库，另查跟踪文件和提交历史。")
        actions.append("发布前另查正文、隐藏信息和嵌套附件。仅检查名称不能确认适合公开。")
        if risk["credential"] or risk["identity"]:
            decision, focus = "hold", "分享范围内有隐私线索，先核对或脱敏公开副本，保留本地原件"
        elif gaps:
            decision, focus = "unverified", "分享范围或检查结果不完整，先核对再考虑发布"
        else:
            decision, focus = "review", "公开前仍需复核分享副本的内容和元数据"
    else:
        if risk["credential"]:
            actions.append("保留复现所需的环境配置和记录，限制访问。名称命中无法证明含有凭据。")
        if risk["identity"]:
            actions.append("按课程或归档需要保留身份标识，不为消除提醒改名。")
        if risk["technical_cache"]:
            actions.append("疑似技术缓存误报可保留，无需据此清理。")
        if gaps:
            actions.append("单列未核验的部分，不把检查范围以外的内容当作已核实。")
        if not actions:
            actions.append("保留现有归档，没有发现需要仅凭名称处理的项目。")
        if detached and gaps:
            decision, focus = "unverified", "保留归档，先核对目标文件和未核验部分"
        elif "archive_unverified" in gaps:
            decision, focus = "review", "保留原包，单列包内名称线索或其他未核验项"
        else:
            decision, focus = "retain", "按本地归档保留原件，无需仅为隐私名称提醒改动文件"

    return dict(audience=purpose or "local", basis="context" if purpose else "local_default",
                scope=scope, selected_files=len(targets) if detached else None,
                counts={k: counts[k] for k in LABELS}, archive_counts={k: packed[k] for k in LABELS},
                content_audited=False, limitations=sorted(gaps), decision=decision,
                focus=focus, actions=actions)
