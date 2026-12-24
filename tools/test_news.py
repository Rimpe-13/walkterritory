import datetime
import json
import os
import subprocess
import tempfile
import unittest

import news

NOW = datetime.datetime(2027, 1, 2, 12, 0, 0, tzinfo=news.JST)


def item(**changes):
    base = {"id": "a", "title": "見出し", "body": "本文", "date": "2027-01-02"}
    base.update(changes)
    return base


class ValidateTests(unittest.TestCase):
    def problems(self, *items):
        return news.validate({"items": list(items)})

    def test_accepts_valid_and_empty(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.problems(item(urgent=True, until="2027-01-07", minVersion="1.2", maxVersion="1.2.0")), [])

    def test_rejects_bad_dates(self):
        for value in ("2027-02-30", "2027-1-2", "20270102", "", None):
            self.assertTrue(self.problems(item(date=value)), value)
            self.assertTrue(self.problems(item(until=value)), value)

    def test_rejects_duplicates_versions_types_and_unknown_keys(self):
        self.assertTrue(self.problems(item(), item()))
        self.assertTrue(self.problems(item(minVersion="v1")))
        self.assertTrue(self.problems(item(minVersion="1.3", maxVersion="1.2")))
        self.assertTrue(self.problems(item(urgent="true")))
        self.assertTrue(self.problems(item(untill="2027-01-07")))
        self.assertTrue(self.problems(item(title=" ")))

    def test_rejects_too_many_and_broken_json(self):
        self.assertTrue(self.problems(*[item(id=str(n)) for n in range(51)]))
        for text in ("{", '{"items": [], "items": []}'):
            with self.assertRaises(news.Invalid):
                news.load(text)


    def test_rejects_until_before_date_and_odd_id(self):
        self.assertTrue(self.problems(item(until="2027-01-01")))
        self.assertEqual(self.problems(item(until="2027-01-02")), [])
        self.assertTrue(self.problems(item(id="a\n## b")))

    def test_file_size_is_the_real_size(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "news.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('{"items": []}' + " " * (news.MAX_BYTES - 13))
            self.assertEqual(news.read_file(path), {"items": []})
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(" ")
            with self.assertRaises(news.Invalid):
                news.read_file(path)

    def test_summary_compares_with_published(self):
        live = {"items": [item(id="old")]}
        text = news.summary(live, {"items": [item(id="new")]})
        self.assertIn("追加: new", text)
        self.assertIn("取り下げ: old", text)
        self.assertIn("全件", news.summary(None, live))
        two = {"items": [item(id="x"), item(id="y")]}
        self.assertIn("掲載順", news.summary(two, {"items": two["items"][::-1]}))
        ticks = news.summary(live, {"items": [item(id="n", body="```")]})
        self.assertIn("````json", ticks)
        self.assertIn('"```"', ticks)


class EditTests(unittest.TestCase):
    def test_post_adds_to_top_and_splits_lines(self):
        feed = news.post({"items": [item()]}, {"title": "停止", "body": "一行目｜二行目", "urgent": "true",
                                                "appStore": "false", "until": ""}, NOW)
        first = feed["items"][0]
        self.assertEqual(first["body"], "一行目\n二行目")
        self.assertEqual(first["date"], "2027-01-02")
        self.assertIs(first["urgent"], True)
        self.assertNotIn("appStore", first)
        self.assertNotIn("until", first)
        self.assertEqual(news.validate(feed), [])

    def test_post_rejects_past_until_and_same_content(self):
        with self.assertRaises(news.Invalid):
            news.post({"items": []}, {"title": "a", "body": "b", "until": "2027-01-01"}, NOW)
        with self.assertRaises(news.Invalid):
            news.post({"items": [item()]}, {"title": "見出し", "body": "本文"}, NOW)

    def test_withdraw(self):
        self.assertEqual(news.withdraw({"items": [item()]}, " a "), {"items": []})
        with self.assertRaises(news.Invalid):
            news.withdraw({"items": [item()]}, "b")


class RollbackTests(unittest.TestCase):
    def test_rollback_returns_earlier_content(self):
        with tempfile.TemporaryDirectory() as folder:
            start = os.getcwd()
            os.chdir(folder)
            try:
                def git(*args):
                    subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True)
                git("init", "-q")
                git("config", "user.name", "t")
                git("config", "user.email", "t@example.invalid")
                git("config", "commit.gpgsign", "false")
                for name in ("first", "second"):
                    with open("news.json", "w", encoding="utf-8") as handle:
                        json.dump({"items": [item(id=name)]}, handle)
                    git("add", "news.json")
                    git("commit", "-qm", name)
                git("branch", "news-approved")
                # 承認を通っていない変更は、巻き戻しの対象にならない
                with open("news.json", "w", encoding="utf-8") as handle:
                    handle.write("{")
                git("commit", "-qam", "unapproved")
                self.assertIn("first", news.previous("news-approved", 1))
                for ref, steps in (("news-approved", 2), ("", 1)):
                    with self.assertRaises(news.Invalid):
                        news.previous(ref, steps)
                # 今のファイルが壊れていても戻せる
                self.assertEqual(news.main(["rollback", "--history", "news-approved", "--out", "restored.json"]), 0)
                self.assertEqual(news.read_file("restored.json")["items"][0]["id"], "first")
            finally:
                os.chdir(start)


if __name__ == "__main__":
    unittest.main()
