#!/usr/bin/env python3
"""이벤트 스크립트와 세이브 DB에서 번역 대상을 뽑아 번역 DB(SQLite)에 넣는다.

사용법:
    python3 tools/korean/extract.py --scripts <게임폴더>/script/event-cifa
    python3 tools/korean/extract.py --save <게임폴더>/save/0.zip
    두 옵션은 함께 줄 수 있다. 번역 DB 위치는 --db 로 바꾼다.

여러 번 실행해도 된다. 이미 넣은 번역(ko)과 상태는 지우지 않는다.
원문이 바뀐 줄은 번역을 남긴 채 상태를 flagged 로 바꾼다.
"""

import argparse
import bisect
import re
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "translation.db"
SCHEMA = HERE / "schema.sql"

# 엔진(ScriptCifa.cpp)이 대사 함수로 등록한 이름. 대소문자를 가리지 않는다.
TALK_NAMES = {"talk", "newtalk"}

STRING_LITERAL = re.compile(r'"((?:[^"\\]|\\.)*)"', re.S)
INT_LITERAL = re.compile(r"[-+]?\d+")

# 세이브 DB에서 이름을 가져올 (테이블, 컬럼, 용어 종류). 컬럼명은 src/NewSave.h 기준이다.
NAME_COLUMNS = [
    ("role", "名字", "role"),
    ("role", "外号", "nick"),
    ("item", "物品名", "item"),
    ("magic", "名称", "magic"),
    ("submap", "名称", "submap"),
]

GENDERS = {0: "남", 1: "여", 2: "기타"}


def skip_string(text, pos):
    """pos가 여는 따옴표일 때, 닫는 따옴표 다음 위치를 돌려준다."""
    i = pos + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
        elif text[i] == '"':
            return i + 1
        else:
            i += 1
    return len(text)


def read_args(text, pos):
    """pos는 여는 괄호 다음 위치. (인자 문자열 목록, 닫는 괄호 다음 위치)를 돌려준다.

    괄호가 닫히지 않으면 (None, 끝 위치)를 돌려준다.
    """
    args = []
    start = pos
    depth = 1
    i = pos
    while i < len(text):
        c = text[i]
        if c == '"':
            i = skip_string(text, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                args.append(text[start:i].strip())
                return args, i + 1
        elif c == "," and depth == 1:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return None, len(text)


def find_talk_calls(text):
    """스크립트에서 대사 함수 호출을 찾아 (줄 번호, 인자 목록)을 차례로 내놓는다.

    주석과 문자열 안의 글자는 건너뛴다.
    """
    newlines = [m.start() for m in re.finditer("\n", text)]
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            i = skip_string(text, i)
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        elif c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            k = j
            while k < n and text[k].isspace():
                k += 1
            if text[i:j].lower() in TALK_NAMES and k < n and text[k] == "(":
                args, end = read_args(text, k + 1)
                if args is not None:
                    yield bisect.bisect_left(newlines, i) + 1, args
                i = end
            else:
                i = j
        else:
            i += 1


def parse_talk(args):
    """대사 호출의 인자를 엔진과 같은 규칙으로 해석한다.

    엔진은 첫 번째 문자열 인자를 대사로, 숫자 인자를 순서대로 초상화, 모양, 음성 번호로 쓴다.
    대사가 문자열 상수가 아니면(변수 등) None을 돌려준다.
    변수나 수식으로 넘긴 숫자 자리는 값을 알 수 없으므로 None으로 둔다.
    """
    text = None
    numbers = []
    for arg in args:
        m = STRING_LITERAL.fullmatch(arg)
        if m:
            if text is None:
                text = m.group(1)
        elif INT_LITERAL.fullmatch(arg):
            numbers.append(int(arg))
        elif arg:
            numbers.append(None)
    if text is None:
        return None
    numbers += [None] * 3
    head, style, voice = numbers[:3]
    if voice is not None and voice < 0:
        voice = None
    return {"src": text, "head_id": head, "style": style, "talk_id": voice}


def parse_script(text):
    """스크립트 본문에서 (대사 목록, 대사가 문자열 상수가 아닌 호출의 줄 번호 목록)을 뽑는다."""
    lines = []
    dynamic = []
    for line_no, args in find_talk_calls(text):
        talk = parse_talk(args)
        if talk is None:
            dynamic.append(line_no)
            continue
        talk["line_no"] = line_no
        talk["seq"] = len(lines)
        lines.append(talk)
    return lines, dynamic


def script_files(scripts_dir):
    """번호로 된 스크립트 파일을 {이벤트 번호: 경로}로 모은다. 엔진처럼 .cifa를 .c보다 먼저 쓴다."""
    found = {}
    skipped = []
    for suffix in (".c", ".cifa"):
        for path in scripts_dir.glob("*" + suffix):
            if path.stem.isdigit():
                found[int(path.stem)] = path
            else:
                skipped.append(path.name)
    return dict(sorted(found.items())), sorted(set(skipped))


def import_scripts(conn, scripts_dir):
    files, skipped = script_files(scripts_dir)
    stats = {"files": len(files), "events": 0, "no_talk": 0, "dynamic": [],
             "new": 0, "same": 0, "changed": 0, "removed": 0, "orphaned": 0}

    for event_id, path in files.items():
        body = path.read_text(encoding="utf-8-sig")
        lines, dynamic = parse_script(body)
        stats["dynamic"] += [f"{path.name}:{line_no}" for line_no in dynamic]
        existing = {
            seq: (src, ko)
            for seq, src, ko in conn.execute(
                "SELECT seq, src, ko FROM lines WHERE event_id = ?", (event_id,))
        }
        if not lines and not existing:
            stats["no_talk"] += 1
            continue

        stats["events"] += 1
        conn.execute(
            "INSERT INTO events (event_id, script, line_count) VALUES (?, ?, ?) "
            "ON CONFLICT (event_id) DO UPDATE SET script = excluded.script, "
            "line_count = excluded.line_count",
            (event_id, path.name, len(lines)))
        conn.execute(
            "INSERT INTO scripts (event_id, body) VALUES (?, ?) "
            "ON CONFLICT (event_id) DO UPDATE SET body = excluded.body", (event_id, body))

        for line in lines:
            key = (event_id, line["seq"])
            meta = (line["line_no"], line["talk_id"], line["head_id"], line["style"])
            old = existing.get(line["seq"])
            if old is None:
                conn.execute(
                    "INSERT INTO lines (event_id, seq, line_no, talk_id, head_id, style, src) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", key + meta + (line["src"],))
                stats["new"] += 1
                continue
            conn.execute(
                "UPDATE lines SET line_no = ?, talk_id = ?, head_id = ?, style = ? "
                "WHERE event_id = ? AND seq = ?", meta + key)
            old_src, old_ko = old
            if old_src == line["src"]:
                stats["same"] += 1
                continue
            stats["changed"] += 1
            conn.execute("UPDATE lines SET src = ? WHERE event_id = ? AND seq = ?",
                         (line["src"],) + key)
            if old_ko is not None:
                conn.execute(
                    "UPDATE lines SET status = 'flagged', note = ? WHERE event_id = ? AND seq = ?",
                    ("원문이 바뀜. 이전 원문: " + old_src,) + key)

        # 스크립트에서 사라진 줄. 번역이 없으면 지우고, 번역이 있으면 남겨서 표시한다.
        for seq, (_, old_ko) in existing.items():
            if seq < len(lines):
                continue
            if old_ko is None:
                conn.execute("DELETE FROM lines WHERE event_id = ? AND seq = ?", (event_id, seq))
                stats["removed"] += 1
            else:
                conn.execute(
                    "UPDATE lines SET status = 'flagged', note = ? WHERE event_id = ? AND seq = ?",
                    ("스크립트에서 사라진 줄", event_id, seq))
                stats["orphaned"] += 1

    # 화자별 대사 수를 다시 센다. 해설(모양 2, 3)은 초상화가 표시되지 않으므로 뺀다.
    conn.execute(
        "INSERT INTO characters (head_id, line_count, event_count) "
        "SELECT head_id, COUNT(*), COUNT(DISTINCT event_id) FROM lines "
        "WHERE head_id >= 0 AND (style IS NULL OR style NOT IN (2, 3)) "
        "GROUP BY head_id "
        "ON CONFLICT (head_id) DO UPDATE SET line_count = excluded.line_count, "
        "event_count = excluded.event_count")
    return stats, skipped


def open_save(path, tmpdir):
    """세이브 DB를 읽기 전용으로 연다. zip이면 안의 1.db를 임시 폴더에 풀어서 연다."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            target = Path(tmpdir) / "save.db"
            target.write_bytes(archive.read("1.db"))
        path = target
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def table_columns(save, table):
    return [row[1] for row in save.execute(f'PRAGMA table_info("{table}")')]


def import_save(conn, save_path):
    stats = {"glossary": 0, "named": 0}
    warnings = []
    with tempfile.TemporaryDirectory() as tmpdir:
        save = open_save(save_path, tmpdir)
        try:
            for table, column, kind in NAME_COLUMNS:
                if column not in table_columns(save, table):
                    warnings.append(f"세이브 DB에 {table}.{column} 컬럼이 없어 건너뜀")
                    continue
                names = {row[0].strip() for row in save.execute(
                    f'SELECT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL')}
                for name in sorted(names - {""}):
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO glossary (kind, src) VALUES (?, ?)", (kind, name))
                    stats["glossary"] += cur.rowcount

            columns = table_columns(save, "role")
            if not {"头像", "名字"} <= set(columns):
                warnings.append("세이브 DB의 role 테이블에 头像, 名字 컬럼이 없어 화자 이름을 채우지 못함")
                return stats, warnings
            gender_column = '"性别"' if "性别" in columns else "NULL"
            order = '"编号"' if "编号" in columns else "rowid"
            by_head = {}
            for head, name, gender in save.execute(
                    f'SELECT "头像", "名字", {gender_column} FROM role ORDER BY {order}'):
                name = (name or "").strip()
                if not name:
                    continue
                names, genders = by_head.setdefault(head, ([], set()))
                if name not in names:
                    names.append(name)
                genders.add(gender)
        finally:
            save.close()

    for head, (names, genders) in by_head.items():
        cur = conn.execute("UPDATE characters SET name_src = ? WHERE head_id = ?",
                           (" / ".join(names), head))
        stats["named"] += cur.rowcount
        # 같은 초상화를 쓰는 인물들의 성별이 모두 같을 때만 채운다.
        if len(genders) == 1 and next(iter(genders)) in GENDERS:
            conn.execute(
                "UPDATE characters SET gender = ? WHERE head_id = ? AND gender IS NULL",
                (GENDERS[next(iter(genders))], head))
    return stats, warnings


def main():
    parser = argparse.ArgumentParser(description="번역 대상을 번역 DB에 추출한다.")
    parser.add_argument("--scripts", type=Path, help="이벤트 스크립트 폴더 (script/event-cifa)")
    parser.add_argument("--save", type=Path, help="세이브 DB 파일 또는 그것이 든 zip (예: save/0.zip)")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"번역 DB 경로 (기본: {DEFAULT_DB})")
    args = parser.parse_args()

    if not args.scripts and not args.save:
        parser.error("--scripts 와 --save 중 하나는 주어야 한다")
    if args.scripts and not args.scripts.is_dir():
        parser.error(f"스크립트 폴더가 없다: {args.scripts}")
    if args.save and not args.save.is_file():
        parser.error(f"세이브 파일이 없다: {args.save}")

    conn = sqlite3.connect(args.db)
    try:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        with conn:
            if args.scripts:
                stats, skipped = import_scripts(conn, args.scripts)
                print(f"스크립트 {stats['files']}개 중 대사가 있는 이벤트 {stats['events']}개 "
                      f"(대사 없는 스크립트 {stats['no_talk']}개)")
                print(f"대사: 새로 추가 {stats['new']}, 변화 없음 {stats['same']}, "
                      f"원문 바뀜 {stats['changed']}")
                if stats["removed"] or stats["orphaned"]:
                    print(f"스크립트에서 사라진 줄: 번역 없는 {stats['removed']}개 삭제, "
                          f"번역 있는 {stats['orphaned']}개는 flagged 로 남김")
                if stats["dynamic"]:
                    shown = ", ".join(stats["dynamic"][:10])
                    more = " 등" if len(stats["dynamic"]) > 10 else ""
                    print(f"주의: 대사가 문자열 상수가 아닌 호출 {len(stats['dynamic'])}개는 "
                          f"추출하지 못했다. 직접 확인 필요: {shown}{more}")
                if skipped:
                    print(f"주의: 이름이 번호가 아닌 스크립트 {len(skipped)}개는 건너뛰었다: "
                          + ", ".join(skipped[:5]) + (" 등" if len(skipped) > 5 else ""))
            if args.save:
                stats, warnings = import_save(conn, args.save)
                print(f"용어표에 이름 {stats['glossary']}개 추가, 화자 {stats['named']}명에 원명 기록")
                for warning in warnings:
                    print("주의: " + warning)

        totals = conn.execute(
            "SELECT (SELECT COUNT(*) FROM events), (SELECT COUNT(*) FROM lines), "
            "(SELECT COUNT(*) FROM characters), (SELECT COUNT(*) FROM glossary)").fetchone()
        print("번역 DB 현재: 이벤트 %d, 대사 %d, 화자 %d, 용어 %d" % totals)
        print(f"저장 위치: {args.db}")
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
