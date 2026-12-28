"""Local synthetic catalogue only."""

import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "project-wrap-up" / "scripts"))
from discover import find


def row(i, title, semester, tech, topic, output, modes):
    modes = modes.split()
    return {
        "id": i,
        "title": title,
        "result": "无摘要",
        "status": "本地归档",
        "kind": "样本",
        "guide": "/SENSITIVE/DO_NOT_ECHO",
        "links": [{"label": "摘要", "path": "/SENSITIVE/link"}],
        "roots": ["/SENSITIVE/secret"],
        "assessment": {"phase": "archived", "quality": "checked"},
        "library": {
            "version": "3.0",
            "semester": semester,
            "tech": tech.split(),
            "topic": topic.split(),
            "output": output.split(),
            "aliases": [],
            "modes": modes,
            "purpose": ["课程作业"],
            "reuse": (
                [{"name": "小工具", "link": 0, "limit": "限本地", "scope": "评论收集"}]
                if "reuse" in modes
                else []
            ),
            "experience": (
                {"personal": "待核实", "metrics": "待核实", "links": [0]}
                if "experience" in modes
                else {}
            ),
        },
    }


class Discover(unittest.TestCase):
    def setUp(self):
        self.rows = [
            row(
                "01",
                "预测作业",
                "大二下",
                "Python SQL 机器学习",
                "金融",
                "论文",
                "experience review",
            ),
            row(
                "02", "模拟投研", "大二下", "JavaScript OCR AI", "金融", "网站", "experience reuse"
            ),
            row("03", "玻璃温室", "大三上", "Blender", "互动", "网页", "resume reuse"),
            row("04", "算法习题", "未核实", "python 回归", "统计分析", "PPT", "experience"),
            row("05", "归档作品", "大一上", "NoSQL", "信箱", "Mail", "review"),
        ]
        self.rows[1]["library"]["aliases"] = ["鼠标手"]
        self.rows[0]["assessment"]["quality"] = "review"

    def ids(self, *args, **kwargs):
        return [v["id"] for v in find(self.rows, *args, **kwargs)]

    def test_local_data(self):
        self.rows[1]["library"]["tech"].append("浏览器存储")
        self.assertEqual(self.ids("我想找一个有本地存储的网站"), ["02"])
        self.assertEqual(self.ids("支持本地存储的网站"), ["02"])
        self.assertEqual(self.ids("推荐系统"), [])
        self.rows[1]["library"]["topic"].append("推荐系统")
        self.assertEqual(self.ids("推荐系统"), ["02"])

    def test_deliverable_before_alias(self):
        web = row("06", "日记工具", "大一上", "浏览器存储", "效率", "网站", "reuse")
        asset = row("07", "动画素材", "大一上", "浏览器存储", "创意", "素材", "reuse")
        asset["library"]["aliases"] = ["网页动效"]
        for item in ["素材", "网页"]:
            asset["library"]["output"] = [item]
            self.assertEqual(find([asset, web], "我想找一个有本地存储的网站")[0]["id"], "06")

    def test_cutoff(self):
        x = copy.deepcopy(self.rows[3])
        x["id"] = "06"
        self.rows.append(x)
        result = find(self.rows, "挑一个适合投数据分析实习的")
        self.assertEqual(len(result), 1)
        self.assertTrue(any("同分" in s for s in result[0]["matches"]))

    def test_natural(self):
        tests = [
            ("之前做过哪些用到机器学习的项目", ["01"]),
            ("大二下用 Python 做过什么", ["01"]),
            ("大二下学期用过ＰＹＴＨＯＮ的项目", ["01"]),
            ("有什么能复用的 OCR 网站", ["02"]),
            ("哪些还有问题", ["01", "05"]),
            ("挑 4 个适合投数据分析实习的", ["04", "01"]),
            ("投 AI 产品经理哪些最值得写", ["02"]),
            ("我想继续做之前的玻璃温室", ["03"]),
            ("哪些可以继续", ["03"]),
            ("哪些适合写进简历", ["02", "04", "01"]),
            ("帮我回顾一下大学期间做的项目", ["01", "02", "03", "04", "05"]),
            ("我之前做过哪些AI项目", ["01", "02"]),
            ("机器学习网站", []),
            ("大二下 网站", ["02"]),
            ("评论收集", ["02", "03"]),
            ("待复核", ["01", "05"]),
            ("投AI产品经理", ["02"]),
            ("这次投 AI 产品经理，哪些项目最值得写？", ["02"]),
            ("从我的项目里挑 4 个适合投数据分析实习的。", ["04", "01"]),
            ("我之前有没有做过和现在这个需求类似的网站？", ["02", "03"]),
            ("哪些课堂项目适合写进简历？", ["02", "04", "01"]),
            ("我之前那个玻璃温室放在哪里？", ["03"]),
            ("帮我找个之前做过的 OCR 网站", ["02"]),
            ("哪些做过的项目是用Python开发的？", ["01", "04"]),
            ("投数据分析岗", ["04", "01"]),
            ("投数据分析", ["04", "01"]),
            ("之前有做过类似的网站吗", ["02", "03"]),
            ("去年暑假", []),
            ("不存在的项目", []),
            ("鼠标手", ["02"]),
            ("machine learning", ["01"]),
            ("机器学习 不存在", []),
        ]
        for q, want in tests:
            with self.subTest(q=q):
                self.assertEqual(self.ids(q), want)

    def test_filters(self):
        self.assertEqual(
            self.ids(
                filters=dict(
                    semester="大二下",
                    tech="JS",
                    topic="金融",
                    output="网站",
                    purpose="课堂作业",
                    status="已完成",
                )
            ),
            ["02"],
        )
        self.assertEqual(
            self.ids(filters=dict(semester="大二下", tech="python", topic="金融", output="网站")),
            [],
        )
        self.assertEqual(self.ids(filters={"tech": "sql"}), ["01"])
        self.assertEqual(self.ids(filters={"tech": "AI"}), ["01", "02"])
        self.assertEqual(self.ids(filters={"status": "待复核"}), ["01", "05"])
        self.assertEqual(self.ids("SQL"), ["01"])
        self.assertEqual(self.ids("JS"), ["02"])

    def test_limit(self):
        self.assertEqual(self.ids("挑一个适合投数据分析实习的"), ["04"])
        self.assertEqual(self.ids("推荐3个适合投数据分析实习的", limit=1), ["04"])
        self.assertEqual(self.ids("推荐3个项目", limit=0), [])
        self.assertEqual(self.ids(mode="resume"), ["03"])

    def test_ambiguous_exact(self):
        self.rows[4]["title"] = "玻璃温室"
        self.rows.reverse()
        self.assertEqual(self.ids("玻璃温室"), ["03", "05"])
        self.assertEqual(self.ids("我想继续做之前的玻璃温室"), ["03", "05"])
        self.assertEqual(self.ids("03"), ["03"])

    def test_ranking(self):
        x = copy.deepcopy(self.rows[0])
        x["id"] = "06"
        x["assessment"]["quality"] = "checked"
        self.rows.append(x)
        self.assertEqual(self.ids("适合投数据分析实习的")[0], "06")

    def test_evidence(self):
        x = copy.deepcopy(self.rows[3])
        x["id"] = "06"
        x["library"]["manual"] = {
            "experience": {"personal": {"link": 0, "basis": "record", "detail": "DO_NOT_ECHO"}}
        }
        self.rows.append(x)
        ans = find(self.rows, "适合投数据分析实习的")
        self.assertEqual(ans[0]["id"], "06")
        self.assertIn("有分工依据", ans[0]["matches"])
        self.assertNotIn("有分工依据", ans[1]["matches"])
        self.assertNotIn("DO_NOT_ECHO", json.dumps(ans))

    def test_period(self):
        self.rows[3]["library"]["semester"] = "2026年暑假"
        self.rows[1]["library"]["semester"] = "研二下"
        self.rows[4]["title"] = "2026年暑假模拟"
        self.rows[4]["updated"] = "2026-08-10"
        self.assertEqual(self.ids("2026年暑假"), ["04"])
        self.assertEqual(self.ids("去年暑假"), [])
        self.assertEqual(self.ids("研二下学期"), ["02"])

    def test_stale(self):
        self.rows[0]["library"]["stale"] = True
        self.rows[1]["assessment"]["stale"] = True
        self.rows[2].pop("library")
        self.assertEqual(self.ids("预测作业"), ["01"])
        self.assertEqual(self.ids("AI"), [])
        self.assertEqual(self.ids("鼠标手"), [])
        self.assertEqual(self.ids("玻璃温室"), ["03"])
        self.assertEqual(self.ids(mode="resume"), [])
        self.assertEqual(self.ids(mode="reuse"), [])
        self.assertEqual(self.ids(mode="experience"), ["04"])

    def test_errors(self):
        for params in [
            dict(mode="other"),
            dict(limit=True),
            dict(limit=-1),
            dict(filters={"invalid": "x"}),
            dict(filters={"tech": ["Python"]}),
            dict(query="x" * 513),
        ]:
            with self.assertRaises(ValueError):
                self.ids(**params)

    def test_privacy(self):
        before = copy.deepcopy(self.rows)
        for q in ("", "温室", "DO_NOT_ECHO", "SENSITIVE", "项目经历", "Python", "/SENSITIVE/link"):
            result = find(self.rows, q)
            dumped = json.dumps(result, ensure_ascii=False)
            self.assertNotIn("/", dumped)
            self.assertNotIn("SENSITIVE", dumped)
            self.assertNotIn("DO_NOT_ECHO", dumped)
            self.assertNotIn("待核实", dumped)
            for match in result:
                self.assertEqual(set(match), {"id", "matches", "score"})
                self.assertIsInstance(match["score"], int)
        self.assertEqual(self.ids("SENSITIVE"), [])
        self.assertEqual(before, self.rows)


if __name__ == "__main__":
    unittest.main()
