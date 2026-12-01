"""Okey counts only matching backend labels, independently of translation and review."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
import pandas as pd

from feedback import bug_review
from feedback.config import load_config
from feedback.importer import read_feedback
from feedback.storage import atomic_csv, read_csv
from feedback.workflow import run_report


class OkeyTests(unittest.TestCase):
    def test_only_unmatched_rows_generate_excluded_sheet_without_model(self):
        config = load_config("okey")
        rows = pd.DataFrame([{"反馈ID": "01", "反馈时间": "2026-11-09", "反馈标签": "旧标签"},
                             {"反馈ID": "02", "反馈时间": "2026-11-16", "反馈标签": " "}])
        rows["用户自己填写的内容"] = "Feedback"
        with TemporaryDirectory() as temp, patch("feedback.ai_client.request_json") as model:
            folder = Path(temp)
            rows.to_csv(folder / "source.csv", index=False)
            atomic_csv(folder / "rows.csv", read_feedback(folder / "source.csv", config))
            result = run_report(folder, config, "2026-11-16", "2026-11-16", False, "all", lambda **kw: None)
            self.assertEqual((result["total"], result["previous_total"]), (0, 0))
            self.assertEqual(result["selection"]["unmatched_in_period"], 2)
            model.assert_not_called()

    def test_standard_labels_control_statistics_and_report_candidates(self):
        config = load_config("okey", prompt_overrides={"classification": "旧的分类提示"})
        self.assertEqual(config["classification_source"], "source_label")
        label_rows = [
            ("001", "购买与支付", "Yardım edin"),
            ("002", "购买与支付", "Çip satın alamıyorum! Şerefsizler!"),
            ("003", "停用的旧标签", "İnternet bağlantım kesiliyor"),
            ("004", "", "Yeniden deneme düğmesi ekleyin"),
            ("005", "信息不完整", "Oyunla ilgili bir sorun var"),
            ("006", "建议与一般支持", "Yeniden deneme düğmesi ekleyin"),
            ("007", " BUG ", "İnternet bağlantım kesiliyor! Şerefsizler!"),
            ("008", "建议与一般支持", "Synthetic abusive feedback"),
            ("009", "重复反馈", "Synthetic repeated feedback"),
            ("010", "无效反馈", "Synthetic invalid feedback"),
            ("011", "账号访问与安全", "Hesabıma giriş yapamıyorum"),
        ]
        source = pd.DataFrame([
            {"反馈ID": feedback_id, "用户自己填写的内容": body, "反馈标签": label,
             "用户主动选择的标签": "提建议" if feedback_id == "003" else "",
             "反馈时间": "2026-11-09" if feedback_id == "011" else "2026-11-16"}
            for feedback_id, label, body in label_rows
        ])
        translations = {
            "001": "请帮帮我。", "002": "无法购买金币！无耻！", "005": "游戏出现问题。",
            "006": "建议增加重试按钮。", "007": "网络连接中断！无耻！", "008": "只有骂人的话。",
            "011": "无法登录账号。",
        }

        def model(prompt, payload, config, validate, should_stop=None):
            if "feedbacks" in payload:
                self.assertNotIn("旧的分类提示", prompt)
                self.assertRegex(prompt, r"(?i)\bjson\b")
                answers = []
                for item in payload["feedbacks"]:
                    self.assertEqual(set(item), {"feedback_id", "feedback"})
                    feedback_id = item["feedback_id"]
                    answer = {"feedback_id": feedback_id, "translation_zh": translations[feedback_id]}
                    if feedback_id == "002":
                        answer.update(label="玩法相关", theme="BUG", subtheme="模型自行填写",
                                      is_valid=False, exclusion_reason="含辱骂内容")
                    answers.append(answer)
                return validate({"results": answers})
            ids = [item["feedback_id"] for item in payload["items"]]
            if payload.get("task") == "bugs":
                self.assertEqual(ids, ["007"])
                return validate({"bugs": [{"text": "玩家反映，网络连接中断，具体情况仍待核查。", "feedback_ids": ids}]})
            if "label" in payload:
                self.assertNotEqual(payload["label"], "BUG")
                return validate({"text": "玩家反馈了该模块的问题。", "feedback_ids": ids[:1]})
            self.assertEqual(ids, ["006", "008"])
            return validate({"suggestions": [{"text": "增加重试按钮。", "feedback_ids": ["006"]}]})

        with TemporaryDirectory() as temp:
            folder = Path(temp)
            csv_path = folder / "source.csv"
            source.to_csv(csv_path, index=False)
            atomic_csv(folder / "rows.csv", read_feedback(csv_path, config))
            with patch("feedback.ai_client.request_json", side_effect=model) as request:
                result = run_report(folder, config, "2026-11-16", "2026-11-16", False, "first", lambda **kw: None)
                calls = request.call_count
                # Even a cached decision must not override the current source label.
                cached = read_csv(folder / "processed.csv")
                cached.loc[cached["反馈ID"].eq("002"), ["是否有效", "排除原因"]] = ["否", "含辱骂内容"]
                atomic_csv(folder / "processed.csv", cached)
                run_report(folder, config, "2026-11-16", "2026-11-16", False, "retry", lambda **kw: None)
                self.assertEqual(request.call_count, calls)
            self.assertEqual((result["total"], result["previous_total"]), (6, 1))
            self.assertEqual(result["selection"]["excluded_in_period"], 4)
            self.assertEqual(result["selection"]["unmatched_in_period"], 2)
            self.assertEqual(result["selection"]["abusive_excluded_in_period"], 0)
            self.assertEqual((result["suggestions"], result["suggestion_feedback_count"]), (1, 2))

            saved = read_csv(folder / "processed.csv").set_index("反馈ID")
            self.assertEqual(saved.at["002", "是否有效"], "是")
            categories = ["最终标签", "具体主题", "三级主题"]
            expected = {
                "001": ("金币相关", "购买与支付", ""),
                "002": ("金币相关", "购买与支付", ""),
                "003": ("", "", ""),
                "004": ("", "", ""),
                "005": ("其他", "信息不完整", ""),
                "007": ("BUG", "BUG", ""),
                "008": ("其他", "建议与一般支持", ""),
            }
            for feedback_id, path in expected.items():
                with self.subTest(feedback_id=feedback_id):
                    self.assertEqual(tuple(saved.loc[feedback_id, categories]), path)
            self.assertEqual(saved.loc["003", "反馈标签"], "停用的旧标签")
            self.assertEqual(saved.loc["004", "反馈标签"], "")

            report = folder / "reports" / "first"
            review = json.loads((report / "review.json").read_text(encoding="utf-8"))
            self.assertEqual(review["suggestions"][0]["feedback_ids"], ["006"])
            self.assertEqual(review["bugs"][0]["feedback_ids"], ["007"])
            report_body = (report / "report.md").read_text(encoding="utf-8")
            self.assertIn("本期按原始标签统计：BUG 反馈 1 条，建议反馈 2 条。", report_body)
            bug_row = "| BUG | 1（16.7%） | 0 | 新增（上周同期为 0） | — |"
            self.assertIn(bug_row, report_body)
            self.assertIn("| 金币相关 | 2（33.3%） | 0 |", report_body)
            self.assertIn("| 其他 | 3（50.0%） | 0 |", report_body)
            state = bug_review.details(report)
            item = state["bugs"][0]
            bug_review.save(report, state["version"], [{"id": item["id"], "text": item["text"],
                            "included": False, "feedback_ids": []}])
            edited = (report / "report.md").read_text(encoding="utf-8")
            self.assertIn("BUG 反馈 1 条", edited)
            self.assertIn(bug_row, edited)
            self.assertIn("本期没有列入清单的疑似问题。", edited)

            workbook = load_workbook(report / "feedback_details.xlsx", read_only=True)
            try:
                sheet = workbook["本期反馈明细"]
                headers = [cell.value for cell in sheet[4]]
                details = {row[headers.index("反馈ID")]: row for row in sheet.iter_rows(min_row=5, values_only=True)}
                self.assertEqual(set(details), {"001", "002", "005", "006", "007", "008"})
                self.assertEqual(details["002"][headers.index("II 类别")], "购买与支付")
                self.assertEqual(details["001"][headers.index("中文翻译")], "请帮帮我。")
                self.assertEqual(details["001"][headers.index("原文")], "Yardım edin")
                excluded = workbook["排除反馈明细"]
                self.assertEqual(excluded["G4"].value, "原始反馈标签")
                self.assertEqual([(r[0], r[5], r[6]) for r in excluded.iter_rows(min_row=5, values_only=True)],
                                 [("003", "未匹配原标签", "停用的旧标签"), ("004", "未匹配原标签", None)])
            finally:
                workbook.close()
