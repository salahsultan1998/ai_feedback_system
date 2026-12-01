"""All report numbers and attention flags are computed here, not by AI."""
from .cleaning import parse_dates
from .selection import period_mask
from .policies import UNMATCHED_SOURCE_LABEL, abuse_mask, bug_mask, suggestion_mask
from .taxonomy import validate_path


def change_rate(current, previous):
    return (current - previous) / previous if previous else (0.0 if current == 0 else None)


def build_statistics(processed, selection, config):
    if "是否有效" not in processed or not processed["是否有效"].isin(["是", "否"]).all():
        raise ValueError("处理结果缺少有效性判断，请按新规则重新生成。")
    processed = processed.copy()
    dates = parse_dates(processed["反馈时间"])
    abusive = abuse_mask(processed, config)
    valid = processed["是否有效"].eq("是") & ~abusive
    if config.get("classification_source") != "source_label":
        for row in processed.loc[valid].to_dict("records"):
            if not isinstance(row.get("三级主题"), str):
                raise ValueError("处理结果缺少三级分类，请按新规则重新生成。")
            validate_path(row["最终标签"], row["具体主题"], row["三级主题"], config["schema"])
    processed["是否建议"] = (valid & suggestion_mask(processed, config)).map({True: "是", False: "否"})
    current_mask = period_mask(dates, selection["periods"]["current"])
    previous_mask = period_mask(dates, selection["periods"]["previous"])
    current = processed.loc[valid & current_mask].copy()
    previous = processed.loc[valid & previous_mask].copy()
    excluded = processed.loc[~valid & ~abusive].copy()
    selection = {**selection, "processed_count": len(processed),
        "current_count": len(current), "previous_count": len(previous), "selected_count": int(valid.sum()),
        "semantic_excluded_in_period": len(excluded),
        "abusive_excluded_in_period": int(abusive.sum()),
        "excluded_in_period": selection.get("excluded_in_period", 0) + int((~valid).sum())}
    if config.get("classification_source") == "source_label":
        selection["semantic_excluded_in_period"] = 0
        selection["unmatched_in_period"] = int(excluded["排除原因"].eq(UNMATCHED_SOURCE_LABEL).sum())
    counts, old_counts = current["最终标签"].value_counts(), previous["最终标签"].value_counts()
    thresholds = config["report"]["module_growth_thresholds"]
    modules = []
    for label in config["schema"]["labels"]:
        if label == "BUG" and (config.get("bugs_prompt") or config.get("classification_source") == "source_label"):
            continue
        count, old = int(counts.get(label, 0)), int(old_counts.get(label, 0))
        if not count and not old:
            continue
        rate = change_rate(count, old)
        threshold = thresholds[label]
        # A zero baseline has no percentage: any current feedback is new.
        flagged = count > 0 and (old == 0 or rate >= threshold)
        modules.append(dict(label=label, count=count, previous=old, share=count / len(current) if len(current) else 0,
                            flagged=bool(flagged)))
    snapshot = {"current": current, "previous": previous, "excluded": excluded, "modules": modules, "selection": selection,
            "suggestion_feedback_count": int(current["是否建议"].eq("是").sum()),
            "total": len(current), "previous_total": len(previous)}
    if config.get("classification_source") == "source_label":
        count = int(bug_mask(current, config).sum())
        snapshot["bug_feedback_count"] = count
        modules.append(dict(label="BUG", count=count, previous=int(bug_mask(previous, config).sum()),
                            share=count / len(current) if len(current) else 0, flagged=False))
    modules.sort(key=lambda item: -item["count"])
    return snapshot
