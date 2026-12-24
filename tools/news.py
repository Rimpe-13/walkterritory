#!/usr/bin/env python3
"""お知らせ（news.json）の作成・検査・取り下げ・巻き戻し。公開用リポジトリで動かす。

検査の規則はアプリの読み込み（StepTerritoryKit の Announcement.swift）より厳しくしてある。
アプリは書き損じた 1 件を黙って飛ばすので、ここでは公開前に全部止める。
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

MAX_BYTES = 64 * 1024
MAX_ITEMS = 50
MAX_TITLE = 60
MAX_BODY = 1500
JST = datetime.timezone(datetime.timedelta(hours=9))

REQUIRED = ("id", "title", "body", "date")
OPTIONAL = ("urgent", "until", "minVersion", "maxVersion", "appStore")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
VERSION = re.compile(r"[0-9]+(\.[0-9]+)*")
IDENTIFIER = re.compile(r"[A-Za-z0-9._-]{1,80}")


class Invalid(Exception):
    pass


def is_day(value):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def version_key(value):
    parts = [int(p) for p in value.split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return parts


def load(text):
    def no_duplicate_keys(pairs):
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            raise Invalid("同じ項目名が 2 回書かれています")
        return dict(pairs)

    try:
        return json.loads(text, object_pairs_hook=no_duplicate_keys)
    except json.JSONDecodeError as error:
        raise Invalid(f"JSON の書き方が壊れています（{error.lineno} 行目）")


def validate(feed):
    """問題の一覧を返す。空なら合格。"""
    if not isinstance(feed, dict) or set(feed) != {"items"} or not isinstance(feed["items"], list):
        return ['いちばん外側は {"items": [...]} の形にしてください']
    problems = []
    items = feed["items"]
    if len(items) > MAX_ITEMS:
        problems.append(f"お知らせは {MAX_ITEMS} 件までです")
    if len(dump(feed).encode("utf-8")) > MAX_BYTES:
        problems.append("ファイルが大きすぎます（64KB まで）")
    seen = set()
    for number, item in enumerate(items, 1):
        where = f"{number} 件目"
        if not isinstance(item, dict):
            problems.append(f"{where}: 形が違います")
            continue
        for key in sorted(set(item) - set(REQUIRED) - set(OPTIONAL)):
            problems.append(f"{where}: 知らない項目があります（{key}）")
        for key in REQUIRED:
            if not isinstance(item.get(key), str) or not item[key].strip():
                problems.append(f"{where}: {key} がありません")
        for key in ("urgent", "appStore"):
            if key in item and not isinstance(item[key], bool):
                problems.append(f"{where}: {key} は true か false です")
        for key in ("date", "until"):
            if key in item and not is_day(item[key]):
                problems.append(f"{where}: {key} が実在する日付ではありません（例 2027-01-03）")
        versions_ok = True
        for key in ("minVersion", "maxVersion"):
            if key in item and not (isinstance(item[key], str) and VERSION.fullmatch(item[key])):
                problems.append(f"{where}: {key} は 1.2.7 のように書いてください")
                versions_ok = False
        if versions_ok and "minVersion" in item and "maxVersion" in item:
            if version_key(item["minVersion"]) > version_key(item["maxVersion"]):
                problems.append(f"{where}: 対象の版の下限が上限より新しいです")
        if isinstance(item.get("title"), str) and len(item["title"]) > MAX_TITLE:
            problems.append(f"{where}: 見出しは {MAX_TITLE} 字までです")
        if isinstance(item.get("body"), str) and len(item["body"]) > MAX_BODY:
            problems.append(f"{where}: 本文は {MAX_BODY} 字までです")
        if is_day(item.get("date")) and is_day(item.get("until")) and item["until"] < item["date"]:
            problems.append(f"{where}: 表示の終了日が掲載日より前です")
        identifier = item.get("id")
        if isinstance(identifier, str) and not IDENTIFIER.fullmatch(identifier):
            problems.append(f"{where}: id に使えるのは英数字と . _ - だけです")
        elif isinstance(identifier, str):
            if identifier in seen:
                problems.append(f"{where}: id が重複しています（{identifier}）")
            seen.add(identifier)
    return problems


def dump(feed):
    return json.dumps(feed, ensure_ascii=False, indent=2) + "\n"


def post(feed, fields, now):
    """入力欄の値から 1 件足す。空欄は書かない。"""
    today = now.astimezone(JST).date().isoformat()
    title = fields.get("title", "").strip()
    body = fields.get("body", "").strip()
    # 入力欄は 1 行なので、｜（全角・半角）を改行にする
    body = "\n".join(line.strip() for line in re.split(r"[｜|]", body))
    item = {
        "id": now.astimezone(JST).strftime("%Y-%m-%d-%H%M%S"),
        "title": title,
        "body": body,
        "date": today,
    }
    for key in ("until", "minVersion", "maxVersion"):
        value = fields.get(key, "").strip()
        if value:
            item[key] = value
    for key in ("urgent", "appStore"):
        if fields.get(key) == "true":
            item[key] = True
    if "until" in item and is_day(item["until"]) and item["until"] < today:
        raise Invalid("表示の終了日が過去です")
    for old in feed["items"]:
        if (old.get("title"), old.get("body"), old.get("minVersion"), old.get("maxVersion")) == (
                item["title"], item["body"], item.get("minVersion"), item.get("maxVersion")):
            raise Invalid("同じ内容のお知らせがすでにあります")
    return {"items": [item] + feed["items"]}


def withdraw(feed, identifier):
    identifier = identifier.strip()
    rest = [item for item in feed["items"] if item.get("id") != identifier]
    if len(rest) == len(feed["items"]):
        ids = "、".join(item.get("id", "?") for item in feed["items"]) or "なし"
        raise Invalid(f"その id はありません。今ある id: {ids}")
    return {"items": rest}


def previous(ref, steps):
    """承認して公開した内容だけが並ぶブランチ ref で、steps 回前の news.json を返す。"""
    if not ref:
        raise Invalid("承認して公開した履歴がまだありません")
    if steps < 1:
        raise Invalid("何回前かは 1 以上にしてください")
    log = subprocess.run(["git", "log", "--format=%H", ref, "--", "news.json"],
                         capture_output=True, text=True, check=True).stdout.split()
    if steps >= len(log):
        raise Invalid(f"そこまでの履歴はありません（戻せるのは {max(len(log) - 1, 0)} 回前まで）")
    return subprocess.run(["git", "show", f"{log[steps]}:news.json"],
                          capture_output=True, text=True, check=True).stdout


def read_file(path):
    """ファイルを読む。実際の大きさも確かめる（整形し直した大きさではなく）。"""
    with open(path, "rb") as handle:
        data = handle.read()
    if len(data) > MAX_BYTES:
        raise Invalid("ファイルが大きすぎます（64KB まで）")
    try:
        return load(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise Invalid("文字コードが UTF-8 ではありません")


def block(item):
    """内容は変えずに表示する。囲みは、中に出てくる ` の並びより長くする。"""
    text = json.dumps(item, ensure_ascii=False, indent=2)
    fence = "`" * max([3] + [len(run) + 1 for run in re.findall("`+", text)])
    return [fence + "json", text, fence]


def summary(live, after):
    """いま公開されている内容との違いを出す。live が読めないときは公開後の全件を出す。"""
    lines = ["## 公開前の確認（いま公開中の内容との違い）", ""]
    if live is None or validate(live):
        lines.append("**いま公開中の内容を読めないので、公開後の全件を表示します。**")
        for item in after["items"]:
            lines += block(item)
    else:
        old = {item["id"]: item for item in live["items"]}
        new = {item["id"]: item for item in after["items"]}
        for label, ids, source in (
                ("追加", [i for i in new if i not in old], new),
                ("取り下げ", [i for i in old if i not in new], old),
                ("変更", [i for i in new if i in old and new[i] != old[i]], new)):
            for identifier in ids:
                lines += [f"### {label}: {identifier}"] + block(source[identifier])
        if [i for i in old if i in new] != [i for i in new if i in old]:
            lines += ["### 掲載順が変わります", "公開後の順: " + "、".join(new)]
    lines += ["", f"公開後の件数: {len(after['items'])}"]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "post", "withdraw", "rollback"])
    parser.add_argument("--file", default="news.json")
    parser.add_argument("--out")
    parser.add_argument("--live", help="いま公開されている news.json（確認画面の比較相手）")
    parser.add_argument("--history", default="", help="承認して公開した内容のブランチ（巻き戻しに使う）")
    args = parser.parse_args(argv)
    try:
        # 巻き戻しは、今のファイルが壊れていても使えるようにする
        before = None if args.action == "rollback" else read_file(args.file)
        if args.action == "check":
            after = before
        else:
            problems = [] if before is None else validate(before)
            if problems:
                raise Invalid("今の news.json に問題があります。巻き戻してください\n" + "\n".join(problems))
            if args.action == "post":
                fields = {key: os.environ.get(f"NEWS_{key.upper()}", "") for key in REQUIRED + OPTIONAL}
                after = post(before, fields, datetime.datetime.now(JST))
            elif args.action == "withdraw":
                after = withdraw(before, os.environ.get("NEWS_ID", ""))
            else:
                steps = os.environ.get("NEWS_STEPS", "1").strip() or "1"
                if not re.fullmatch(r"[0-9]{1,3}", steps):
                    raise Invalid("何回前かは数字で入れてください")
                after = load(previous(args.history, int(steps)))
        problems = validate(after)
        if problems:
            raise Invalid("\n".join(problems))
    except Invalid as error:
        print(f"公開できません:\n{error}", file=sys.stderr)
        return 1
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(dump(after))
        report = os.environ.get("GITHUB_STEP_SUMMARY")
        if report:
            try:
                live = read_file(args.live) if args.live else None
            except (Invalid, OSError):
                live = None
            with open(report, "a", encoding="utf-8") as handle:
                handle.write(summary(live, after))
    print(f"合格: {len(after['items'])} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
