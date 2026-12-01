"""Source-controlled suggestion candidates and report exclusion rules."""

import pandas as pd

ABUSE_REASON = "含辱骂内容"
UNMATCHED_SOURCE_LABEL = "未匹配原标签"


def is_suggestion_label(label, config):
    return str(label).strip() in config.get("suggestion_labels", ["建议"])


def suggestion_mask(rows, config):
    if config.get("candidate_source") == "ai":
        return rows["是否建议"].eq("是")
    return rows["反馈标签"].astype(str).str.strip().isin(config.get("suggestion_labels", ["建议"]))


def bug_mask(rows, config):
    if config.get("candidate_source") == "ai":
        return rows["是否疑似BUG"].eq("是")
    return rows["反馈标签"].astype(str).str.strip().isin(config.get("bug_labels", ["BUG"]))


def abuse_mask(rows, config):
    if config.get("classification_source") == "source_label":
        return pd.Series(False, index=rows.index)
    # The retired module is also blocked if an older/inconsistent row is supplied.
    return rows["排除原因"].eq(ABUSE_REASON) | rows["最终标签"].eq("辱骂")
