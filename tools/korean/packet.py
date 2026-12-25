#!/usr/bin/env python3
"""번역 작업 묶음을 다룬다.

    make   번역할 이벤트를 골라 에이전트에게 줄 작업 묶음(Markdown)을 만든다
    apply  에이전트가 쓴 결과(JSON)를 검사해 번역 DB에 넣는다.
           에이전트가 새로 정한 용어, 인물 정보, 관계도 미확정으로 함께 넣는다
    check  번역 DB에 든 번역과 용어표를 다시 검사하고, 줄의 상태(flagged)를 결과에 맞춘다
    accept 검사에 걸렸지만 번역이 옳은 줄을 받아들인다
    show   이벤트의 원문과 번역을 나란히 보여 준다
    export 번역 DB의 내용을 텍스트 파일로 내보낸다 (DB 파일은 git에 올라가지 않는다)
    import export로 내보낸 파일을 번역 DB에 되돌려 넣는다

예:
    python3 tools/korean/packet.py make --speaker 51 --out /tmp/p1.md
    python3 tools/korean/packet.py apply /tmp/p1.json
"""

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "translation.db"
RULES = HERE / "rules.md"

# 묶음에서 빼는 스크립트 줄. 장면 흐름을 읽는 데 도움이 되지 않는 상태 변경 호출이다.
NOISE = re.compile(
    r"^\s*(ModifyEvent|SetSubMapLayerData|Add3EventNum|PlayAnimation|Play2Amination|"
    r"SubMapViewFromTo|OldSetScenePosition|SetTowards|PlayWave|ChangeMainMapMusic|"
    r"PlayMusic|WalkFromTo|ChangeSubMapPic)\s*\(", re.I)
TALK = re.compile(r"\b(talk|newtalk)\s*\(", re.I)
HANJA = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
FULLWIDTH = "．，！？＜＞"
# 음독 글자 수가 원문과 같아야 하는 용어 종류
NAME_KINDS = ("role", "nick", "item", "magic", "submap")

REFERENCE_LINES = 12  # 인물 한 명당 참고 번역으로 보여 줄 최대 줄 수

PROMPT = """무협 게임 대사를 중국어(번체)에서 한국어로 번역하는 작업이다.

작업 묶음 파일을 읽어라: {packet}

이 파일에 번역 규칙, 인물, 관계, 용어표, 참고 번역, 번역할 이벤트, 결과 형식이 모두 들어 있다. 이 파일만 근거로 삼아라. 다른 파일이나 데이터베이스를 찾아보지 마라.

규칙을 빠짐없이 지켜 모든 이벤트의 모든 대사를 번역하고, 파일에 적힌 결과 형식(JSON) 그대로 다음 경로에 써라: {result}

다 쓴 뒤 그 JSON이 올바르게 읽히는지, 이벤트마다 순번이 빠짐없이 들어 있는지 직접 확인하라. 보고에는 번역한 줄 수만 한 줄로 적어라. 판단이 어려웠던 점은 보고가 아니라 JSON의 notes에 적어라."""


REVIEW_PROMPT = """무협 게임 대사의 한국어 번역을 검수하는 작업이다.

작업 묶음 파일을 읽어라: {packet}

이 파일에 번역 규칙, 인물, 관계, 용어표, 검수할 이벤트(원문과 번역), 검수 지시가 모두 들어 있다. 이 파일만 근거로 삼아라. 다른 파일이나 데이터베이스를 찾아보지 마라.

파일 끝의 검수 지시에 따라 고쳐야 할 줄만 골라 고치고, 거기 적힌 결과 형식(JSON) 그대로 다음 경로에 써라: {result}

다 쓴 뒤 그 JSON이 올바르게 읽히는지 직접 확인하라. 보고에는 고친 줄 수만 한 줄로 적어라."""

REVIEW_GUIDE = """## 검수 지시

위 번역은 여러 번역자가 나누어 옮긴 것이라, 같은 인물의 말투와 호칭이 이벤트마다 다를 수 있다. 다음에 해당하는 줄만 고친다.

1. 같은 화자가 같은 청자에게 하는 말인데 이벤트에 따라 말투(반말, 하게체, 하오체, 해요체, 합쇼체)나 호칭이 다른 줄. 관계 표가 있으면 관계 표에, 없으면 그 쌍의 대사 가운데 다수가 쓰는 쪽에 맞춘다. 줄거리상 관계가 바뀌어 달라진 것(적이 됨, 사제가 됨, 의형제를 맺음)은 고치지 않는다.
2. 한 줄 안에서 어미가 섞인 줄 (합쇼체 대사에 -요 등).
3. 원문의 뜻과 다르게 옮긴 줄, 빠뜨리거나 덧붙인 내용이 있는 줄.
4. 같은 화자가 같은 청자에게 하는 같은 원문인데 번역이 다른 줄.
5. 이름이나 용어 표기가 용어표와 다른 줄.

문체를 다듬으려고 고치지 않는다. 틀리지 않은 줄은 그대로 둔다. 고친 번역도 위의 번역 규칙을 모두 지켜야 한다.

결과는 다음 형식의 JSON이다. 위의 결과 형식 대신 이것을 쓴다.

```json
{
  "lines": {"12": {"3": "고친 번역문"}},
  "notes": ["12-3: 다른 이벤트에서는 합쇼체인데 여기만 해요체라 합쇼체로 맞췄다."]
}
```

- `lines`: 고친 줄만 넣는다. 바깥 키는 이벤트 번호, 안쪽 키는 순번이다. 고칠 줄이 없으면 빈 객체로 둔다.
- `notes`: 고친 줄마다 `이벤트-순번: 고친 이유`를 한 줄씩 적는다.
"""


def connect(path):
    if not Path(path).is_file():
        sys.exit(f"번역 DB가 없다: {path} (먼저 extract.py를 실행한다)")
    return sqlite3.connect(path)


def parse_events(text):
    """'1,2,5-10' 같은 표기를 이벤트 번호 목록으로 바꾼다."""
    events = []
    for part in text.split(","):
        part = part.strip()
        if "-" in part:
            first, last = part.split("-", 1)
            events += range(int(first), int(last) + 1)
        elif part:
            events.append(int(part))
    return sorted(set(events))


def placeholders(values):
    return ",".join("?" * len(values))


def speaker_labels(conn):
    """{초상화 번호: 묶음에 쓸 이름}."""
    return {head: ko or src for head, src, ko in
            conn.execute("SELECT head_id, name_src, name_ko FROM characters")}


def label(labels, head, style):
    if style in (2, 3):
        return "해설"
    if head is None:
        return "화자 불명"
    return labels.get(head) or f"초상화 {head}번"


def glossary(conn):
    """표기가 정해진 용어를 긴 것부터 돌려준다."""
    return conn.execute(
        "SELECT kind, src, ko FROM glossary WHERE ko IS NOT NULL ORDER BY LENGTH(src) DESC, src").fetchall()


def line_problems(src, ko, terms):
    """번역 한 줄의 규칙 위반을 목록으로 돌려준다. 없으면 빈 목록이다."""
    if ko is None or not ko.strip():
        return ["번역이 비어 있음"]
    problems = []
    bad = sorted({ch for ch in ko if 0x80 <= ord(ch) < 0x800 or ch in '"\\\n\r\t'})
    if bad:
        problems.append("금지 문자 " + " ".join(repr(ch) for ch in bad))
    wide = sorted(set(ko) & set(FULLWIDTH))
    if wide:
        problems.append("전각 문장부호 " + " ".join(wide))
    hanja = sorted(set(HANJA.findall(ko)))
    if hanja:
        problems.append("한자가 남음 " + "".join(hanja))
    # 긴 용어부터 맞춰 보고 맞은 부분은 지운다. 恆山派를 찾은 뒤 恆山을 또 찾지 않기 위해서다.
    rest = src
    compact = ko.replace(" ", "")
    for _, term, written in terms:
        if term in rest:
            rest = rest.replace(term, " ")
            if written.replace(" ", "") not in compact:
                problems.append(f"용어 {term} → {written} 없음")
    return problems


# ---------------------------------------------------------------- make

def pick_events(conn, speaker, max_lines, exclude):
    """번역할 이벤트를 고른다.

    화자를 주면 그 인물의 이벤트만 고른다. 주지 않으면 남은 대사가 가장 많은 인물부터
    차례로, 상한에 닿을 때까지 여러 인물의 이벤트를 채운다. 같은 인물의 이벤트는 한 묶음에
    모이고, 대사가 적은 인물들은 한 묶음에 함께 들어간다.
    돌려주는 값은 (이벤트 목록, 첫 번째로 고른 인물)이다.
    """
    chosen, total, lead = [], 0, None
    only = speaker
    while True:
        skip = sorted(set(exclude) | set(chosen))
        marks = placeholders(skip)
        head = only
        if head is None:
            row = conn.execute(
                f"SELECT head_id FROM lines WHERE ko IS NULL AND head_id > 0 "
                f"AND (style IS NULL OR style NOT IN (2, 3)) AND event_id NOT IN ({marks}) "
                f"GROUP BY head_id ORDER BY COUNT(*) DESC, head_id LIMIT 1", skip).fetchone()
            head = row[0] if row else None
        if head is None:
            # 주인공과 해설만 남은 경우
            candidates = conn.execute(
                f"SELECT event_id, line_count FROM events WHERE event_id NOT IN ({marks}) "
                f"AND event_id IN (SELECT event_id FROM lines WHERE ko IS NULL) "
                f"ORDER BY event_id", skip).fetchall()
        else:
            candidates = conn.execute(
                f"SELECT event_id, line_count FROM events WHERE event_id NOT IN ({marks}) "
                f"AND event_id IN (SELECT event_id FROM lines WHERE head_id = ?) "
                f"AND event_id IN (SELECT event_id FROM lines WHERE ko IS NULL) "
                f"ORDER BY event_id", skip + [head]).fetchall()
        if not candidates:
            break
        if lead is None:
            lead = head
        full = False
        for event_id, count in candidates:
            if chosen and total + count > max_lines:
                full = True
                break
            chosen.append(event_id)
            total += count
        if full or only is not None or head is None:
            break
    return sorted(chosen), lead


def outline(body, rows, labels):
    """스크립트 원문에서 대사는 '[순번] 화자: 원문'으로 바꾸고, 흐름을 보여 주는 줄만 남긴다."""
    out = []
    for number, text in enumerate(body.split("\n"), 1):
        if number in rows:
            seq, head, style, src, ko = rows[number]
            indent = re.match(r"\s*", text).group(0)
            out.append(f"{indent}[{seq}] {label(labels, head, style)}: {src}")
            if ko is not None:
                out.append(f"{indent}    → {ko}")
        elif not text.strip() or TALK.search(text) or NOISE.match(text):
            continue
        else:
            out.append(text.rstrip())
    return out


def cmd_make(args):
    conn = connect(args.db)
    if args.events:
        events = parse_events(args.events)
        known = {row[0] for row in conn.execute(
            f"SELECT event_id FROM events WHERE event_id IN ({placeholders(events)})", events)}
        missing = [event for event in events if event not in known]
        if missing:
            sys.exit(f"번역 DB에 없는 이벤트: {missing}")
        speaker = None
    else:
        exclude = parse_events(args.exclude) if args.exclude else []
        events, speaker = pick_events(conn, args.speaker, args.max_lines, exclude)
        if not events:
            sys.exit("번역할 이벤트가 남아 있지 않다")

    marks = placeholders(events)
    labels = speaker_labels(conn)
    lines = conn.execute(
        f"SELECT event_id, seq, line_no, head_id, style, src, ko FROM lines "
        f"WHERE event_id IN ({marks}) ORDER BY event_id, seq", events).fetchall()
    if not args.review:
        lines = [line[:6] + (None,) for line in lines]
    heads = sorted({head for _, _, _, head, style, _, _ in lines
                    if head is not None and head >= 0 and style not in (2, 3)})
    source = "\n".join(line[5] for line in lines)

    out = [RULES.read_text(encoding="utf-8").rstrip(), ""]

    out += ["## 인물", "", "| 초상화 | 이름 | 원명 | 성별 | 인물 | 기본 말투 |", "|---|---|---|---|---|---|"]
    for head, src, ko, gender, profile, speech in conn.execute(
            f"SELECT head_id, name_src, name_ko, gender, profile, speech FROM characters "
            f"WHERE head_id IN ({placeholders(heads)}) ORDER BY head_id", heads):
        cells = [str(head), ko or f"초상화 {head}번", src, gender, profile, speech]
        out.append("| " + " | ".join(cell or "-" for cell in cells) + " |")

    out += ["", "## 관계", "", "화자가 청자를 부르는 호칭과 쓰는 말투다.", "",
            "| 화자 | 청자 | 적용 | 호칭 | 말투 | 비고 |", "|---|---|---|---|---|---|"]
    relations = conn.execute(
        f"SELECT speaker_head, listener_head, event_id, address, speech, note FROM relations "
        f"WHERE speaker_head IN ({placeholders(heads)}) AND listener_head IN ({placeholders(heads)}) "
        f"AND event_id IN (0,{marks}) ORDER BY speaker_head, listener_head, event_id",
        heads + heads + events).fetchall()
    for speaker_head, listener_head, event_id, address, speech, note in relations:
        scope = "기본" if event_id == 0 else f"이벤트 {event_id}에서만"
        cells = [label(labels, speaker_head, None), label(labels, listener_head, None),
                 scope, address, speech, note]
        out.append("| " + " | ".join(cell or "-" for cell in cells) + " |")
    if not relations:
        out.append("| (정해진 관계가 없다. 인물의 기본 말투를 따른다) | | | | | |")

    out += ["", "## 용어표", "", "| 원문 | 표기 |", "|---|---|"]
    terms = sorted((src, ko) for _, src, ko in glossary(conn) if src in source)
    out += [f"| {src} | {ko} |" for src, ko in terms] or ["| (이 묶음에 해당하는 용어가 없다) | |"]

    out += ["", "## 참고 번역", "", "같은 인물이 나오는 다른 이벤트에서 이미 번역된 대사다.", ""]
    seen = set()
    reference = {}
    for head in heads:
        if head == 0 or args.review:
            continue
        for event_id, seq, speaker_head, style, src, ko in conn.execute(
                f"SELECT event_id, seq, head_id, style, src, ko FROM lines "
                f"WHERE ko IS NOT NULL AND status != 'flagged' AND event_id NOT IN ({marks}) "
                f"AND event_id IN (SELECT event_id FROM lines WHERE head_id = ?) "
                f"ORDER BY event_id, seq LIMIT ?", events + [head, REFERENCE_LINES]):
            if (event_id, seq) not in seen:
                seen.add((event_id, seq))
                reference.setdefault(event_id, []).append((seq, speaker_head, style, src, ko))
    for event_id in sorted(reference):
        out += [f"이벤트 {event_id}", ""]
        for seq, speaker_head, style, src, ko in sorted(reference[event_id]):
            out += [f"- {label(labels, speaker_head, style)}: {src}", f"  → {ko}"]
        out.append("")
    if not reference:
        out += ["(아직 없다)", ""]
    if args.review:
        del out[out.index("## 참고 번역"):]

    out += ["## 검수할 이벤트" if args.review else "## 번역할 이벤트", "",
            "각 대사는 `[순번] 화자: 원문` 형태다. 대사가 아닌 줄은 장면 흐름을 보여 주는 스크립트 원문이다."
            + (" 대사 아래의 `→` 줄이 지금의 번역이다." if args.review else ""), ""]
    bodies = dict(conn.execute(f"SELECT event_id, body FROM scripts WHERE event_id IN ({marks})", events))
    for event_id in events:
        rows = {line_no: (seq, head, style, src, ko)
                for ev, seq, line_no, head, style, src, ko in lines if ev == event_id}
        out += [f"### 이벤트 {event_id}", "", "```"]
        if event_id in bodies:
            out += outline(bodies[event_id], rows, labels)
        else:
            for seq, head, style, src, ko in rows.values():
                out.append(f"[{seq}] {label(labels, head, style)}: {src}")
                if ko is not None:
                    out.append(f"    → {ko}")
        out += ["```", ""]
    if args.review:
        out += [REVIEW_GUIDE]

    args.out.write_text("\n".join(out), encoding="utf-8")
    result = args.out.with_suffix(".json")
    who = f", 첫 인물: {label(labels, speaker, None)}" if speaker is not None else ""
    print(f"이벤트 {len(events)}개, 대사 {len(lines)}줄{who}", file=sys.stderr)
    print(f"이벤트 번호: {','.join(map(str, events))}", file=sys.stderr)
    print(f"작업 묶음: {args.out}", file=sys.stderr)
    print(f"결과를 쓸 곳: {result}", file=sys.stderr)
    print("--- 에이전트 지시문 ---", file=sys.stderr)
    prompt = REVIEW_PROMPT if args.review else PROMPT
    print(prompt.format(packet=args.out.resolve(), result=result.resolve()))


# ---------------------------------------------------------------- apply

def cmd_apply(args):
    conn = connect(args.db)
    data = json.loads(args.result.read_text(encoding="utf-8"))
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, dict):
        sys.exit("결과 형식이 틀렸다: 맨 위에 lines 객체가 있어야 한다")

    # 구조 검사. 하나라도 틀리면 아무것도 쓰지 않는다.
    errors = []
    wanted = {}
    for event_key, given in lines.items():
        if not event_key.isdigit() or not isinstance(given, dict):
            errors.append(f"이벤트 {event_key}: 형식이 틀림")
            continue
        event_id = int(event_key)
        source = {seq: (src, ko) for seq, src, ko in conn.execute(
            "SELECT seq, src, ko FROM lines WHERE event_id = ?", (event_id,))}
        if not source:
            errors.append(f"이벤트 {event_id}: 번역 DB에 없음")
            continue
        got = {}
        for seq_key, text in given.items():
            if not seq_key.isdigit() or int(seq_key) not in source:
                errors.append(f"이벤트 {event_id}: 없는 순번 {seq_key}")
            elif not isinstance(text, str):
                errors.append(f"이벤트 {event_id}-{seq_key}: 번역이 문자열이 아님")
            else:
                got[int(seq_key)] = text
        missing = [] if args.partial else sorted(set(source) - set(got))
        if missing:
            errors.append(f"이벤트 {event_id}: 빠진 순번 {missing}")
        wanted[event_id] = (source, got)
    if errors:
        print("결과를 넣지 않았다. 고쳐야 할 것:")
        for error in errors:
            print("  " + error)
        return 1

    terms = glossary(conn)
    written = flagged = kept = 0
    with conn:
        for event_id, (source, got) in sorted(wanted.items()):
            for seq, text in sorted(got.items()):
                src, old = source[seq]
                if old is not None and not (args.force or args.partial):
                    kept += 1
                    continue
                problems = line_problems(src, text, terms)
                conn.execute(
                    "UPDATE lines SET ko = ?, status = ?, note = ? WHERE event_id = ? AND seq = ?",
                    (text, "flagged" if problems else "translated",
                     "; ".join(problems) or None, event_id, seq))
                written += 1
                if problems:
                    flagged += 1
                    print(f"  {event_id}-{seq}: " + "; ".join(problems))
            if not conn.execute(
                    "SELECT 1 FROM lines WHERE event_id = ? AND ko IS NULL", (event_id,)).fetchone():
                conn.execute(
                    "UPDATE events SET status = 'translated' WHERE event_id = ? AND status != 'reviewed'",
                    (event_id,))

        # 에이전트가 정한 용어를 미확정으로 용어표에 넣는다. 이미 다른 표기가 있으면 알리기만 한다.
        added = 0
        conflicts = []
        for term in data.get("terms") or []:
            if not isinstance(term, dict):
                continue
            src, ko = term.get("src"), term.get("ko")
            if not isinstance(src, str) or not isinstance(ko, str) or not src.strip() or not ko.strip():
                continue
            src, ko = src.strip(), ko.strip()
            existing = conn.execute("SELECT kind, ko FROM glossary WHERE src = ?", (src,)).fetchall()
            if not existing:
                kind = term.get("kind") if term.get("kind") in NAME_KINDS else "term"
                conn.execute("INSERT INTO glossary (kind, src, ko, note) VALUES (?, ?, ?, ?)",
                             (kind, src, ko, term.get("note") or "에이전트 제안"))
                added += 1
            elif all(old is None for _, old in existing):
                conn.execute("UPDATE glossary SET ko = ?, note = '에이전트 제안' WHERE src = ? AND ko IS NULL",
                             (ko, src))
                added += 1
            elif all(old != ko for _, old in existing if old is not None):
                conflicts.append(f"{src}: 용어표 {existing[0][1]} / 제안 {ko}")

        # 에이전트가 정한 인물 정보와 관계. 비어 있던 칸만 채우고, 이미 있는 값은 건드리지 않는다.
        filled = 0
        heads = {row[0] for row in conn.execute("SELECT head_id FROM characters")}
        for person in data.get("characters") or []:
            if not isinstance(person, dict) or person.get("head") not in heads:
                continue
            for column in ("name_src", "name_ko", "gender", "profile", "speech"):
                value = person.get(column)
                if isinstance(value, str) and value.strip():
                    cur = conn.execute(
                        f"UPDATE characters SET {column} = ? WHERE head_id = ? AND {column} IS NULL",
                        (value.strip(), person["head"]))
                    filled += cur.rowcount
        related = 0
        for pair in data.get("relations") or []:
            if not isinstance(pair, dict):
                continue
            speaker, listener = pair.get("speaker"), pair.get("listener")
            if speaker not in heads or listener not in heads:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO relations (speaker_head, listener_head, address, speech, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (speaker, listener, pair.get("address") or None, pair.get("speech") or None,
                 pair.get("note") or None))
            related += cur.rowcount

    print(f"번역 {written}줄 기록 (그중 규칙 위반으로 flagged {flagged}줄), "
          f"이미 번역이 있어 건너뜀 {kept}줄")
    if kept:
        print("  기존 번역을 덮어쓰려면 --force 를 준다")
    print(f"용어표에 제안 {added}개 추가, 인물 정보 {filled}칸 채움, 관계 {related}쌍 추가")
    for conflict in conflicts:
        print("  용어 충돌: " + conflict)
    # 에이전트 메모. '이벤트-순번: 내용' 꼴이면 그 줄의 note에 남긴다. 규칙 위반 기록은 덮어쓰지 않는다.
    notes = [note for note in data.get("notes") or [] if isinstance(note, str)]
    with conn:
        for note in notes:
            match = re.match(r"\s*(\d+)-(\d+)\s*:\s*(.+)", note, re.S)
            if match:
                conn.execute(
                    "UPDATE lines SET note = ? WHERE event_id = ? AND seq = ? AND status != 'flagged'",
                    (match.group(3).strip(), int(match.group(1)), int(match.group(2))))
    if notes:
        print("에이전트 메모:")
        for note in notes:
            print("  " + note)
    return 0


# ---------------------------------------------------------------- check / show

def cmd_check(args):
    conn = connect(args.db)
    terms = glossary(conn)
    found = 0
    cleared = 0
    for event_id, seq, src, ko, status in conn.execute(
            "SELECT event_id, seq, src, ko, status FROM lines WHERE ko IS NOT NULL ORDER BY event_id, seq"):
        problems = line_problems(src, ko, terms)
        if status == "reviewed":
            # 사람이 보고 받아들인 줄은 용어 표기가 달라도 넘어간다. 금지 문자와 한자는 그대로 검사한다.
            problems = [problem for problem in problems if not problem.startswith("용어 ")]
        if problems:
            found += 1
            print(f"{event_id}-{seq}: " + "; ".join(problems))
            if status != "reviewed":
                conn.execute("UPDATE lines SET status = 'flagged', note = ? WHERE event_id = ? AND seq = ?",
                             ("; ".join(problems), event_id, seq))
        elif status == "flagged":
            conn.execute("UPDATE lines SET status = 'translated', note = NULL WHERE event_id = ? AND seq = ?",
                         (event_id, seq))
            cleared += 1
    conn.commit()
    if cleared:
        print(f"문제가 풀린 줄 {cleared}개를 translated로 되돌렸다")
    for kind, src, ko in terms:
        if kind in NAME_KINDS and (len(ko) != len(src) or " " in ko):
            found += 1
            print(f"용어표 {src} → {ko}: 이름은 글자 수가 원문과 같아야 함")
    done, total = conn.execute(
        "SELECT SUM(ko IS NOT NULL), COUNT(*) FROM lines").fetchone()
    print(f"번역된 대사 {done or 0}/{total}줄, 문제 {found}건")
    return 1 if found else 0


def cmd_accept(args):
    """검사에 걸렸지만 번역이 옳은 줄을 받아들인다 (status = reviewed).

    용어 검사는 원문에 그 글자가 들어 있는지만 본다. 三十四任教主의 任教主, 스님을 부르는 師父처럼
    용어표의 뜻과 다르게 쓰인 곳은 사람이 보고 받아들여야 한다.
    """
    conn = connect(args.db)
    done = 0
    with conn:
        for item in args.lines.split(","):
            event_id, seq = (int(part) for part in item.strip().split("-"))
            done += conn.execute(
                "UPDATE lines SET status = 'reviewed', note = ? WHERE event_id = ? AND seq = ? AND ko IS NOT NULL",
                (args.note, event_id, seq)).rowcount
    print(f"{done}줄을 reviewed로 바꿨다")
    return 0


def cmd_show(args):
    conn = connect(args.db)
    labels = speaker_labels(conn)
    for event_id in parse_events(args.events):
        print(f"=== 이벤트 {event_id}")
        for seq, head, style, src, ko, status in conn.execute(
                "SELECT seq, head_id, style, src, ko, status FROM lines WHERE event_id = ? ORDER BY seq",
                (event_id,)):
            print(f"[{seq}] {label(labels, head, style)}: {src}")
            print(f"    → {ko if ko is not None else '(번역 없음)'}"
                  + (f"  [{status}]" if status == "flagged" else ""))
    return 0


# 내보내는 파일과 그 내용. 한 줄에 JSON 객체 하나라서 git에서 줄 단위로 비교할 수 있다.
EXPORTS = {
    "lines.jsonl": ("SELECT event_id, seq, head_id, style, src, ko, status, note FROM lines "
                    "ORDER BY event_id, seq"),
    "characters.jsonl": ("SELECT head_id, name_src, name_ko, gender, profile, speech, note FROM characters "
                         "ORDER BY head_id"),
    "relations.jsonl": ("SELECT speaker_head, listener_head, event_id, address, speech, note, confirmed "
                        "FROM relations ORDER BY speaker_head, listener_head, event_id"),
    "glossary.jsonl": "SELECT kind, src, ko, note, confirmed FROM glossary ORDER BY kind, src",
}


def cmd_export(args):
    """번역 DB의 내용을 텍스트 파일로 내보낸다. DB 파일은 git에 올라가지 않기 때문이다."""
    conn = connect(args.db)
    conn.row_factory = sqlite3.Row
    args.dir.mkdir(parents=True, exist_ok=True)
    for name, query in EXPORTS.items():
        rows = conn.execute(query).fetchall()
        with open(args.dir / name, "w", encoding="utf-8", newline="\n") as out:
            for row in rows:
                out.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
        print(f"{name}: {len(rows)}행")
    return 0


def read_jsonl(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def cmd_import(args):
    """export로 내보낸 파일을 번역 DB에 되돌려 넣는다.

    extract.py로 대사를 먼저 넣은 DB에 쓴다. 원문이 같은 줄에만 번역을 넣고,
    이미 있는 번역, 인물 정보, 관계, 용어는 덮어쓰지 않는다.
    """
    conn = connect(args.db)
    filled = changed = 0
    with conn:
        for row in read_jsonl(args.dir / "lines.jsonl"):
            if not row.get("ko"):
                continue
            current = conn.execute("SELECT src, ko FROM lines WHERE event_id = ? AND seq = ?",
                                   (row["event_id"], row["seq"])).fetchone()
            if current is None or current[0] != row["src"]:
                changed += 1
                continue
            if current[1]:
                continue
            conn.execute("UPDATE lines SET ko = ?, status = ?, note = ? WHERE event_id = ? AND seq = ?",
                         (row["ko"], row["status"], row["note"], row["event_id"], row["seq"]))
            filled += 1
        conn.execute("UPDATE events SET status = 'translated' WHERE status = 'pending' AND event_id NOT IN "
                     "(SELECT event_id FROM lines WHERE ko IS NULL)")
        for row in read_jsonl(args.dir / "characters.jsonl"):
            for column in ("name_src", "name_ko", "gender", "profile", "speech", "note"):
                if row.get(column):
                    conn.execute(f"UPDATE characters SET {column} = ? WHERE head_id = ? AND {column} IS NULL",
                                 (row[column], row["head_id"]))
        for row in read_jsonl(args.dir / "relations.jsonl"):
            conn.execute(
                "INSERT OR IGNORE INTO relations (speaker_head, listener_head, event_id, address, speech, note, "
                "confirmed) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (row["speaker_head"], row["listener_head"], row["event_id"], row["address"], row["speech"],
                 row["note"], row["confirmed"]))
        for row in read_jsonl(args.dir / "glossary.jsonl"):
            conn.execute("INSERT OR IGNORE INTO glossary (kind, src, ko, note, confirmed) VALUES (?, ?, ?, ?, ?)",
                         (row["kind"], row["src"], row["ko"], row["note"], row["confirmed"]))
    print(f"번역 {filled}줄을 넣었다. 원문이 달라졌거나 없어져서 건너뛴 줄 {changed}줄")
    return 0


def main():
    parser = argparse.ArgumentParser(description="번역 작업 묶음을 만들고, 결과를 넣고, 검사한다.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help=f"번역 DB 경로 (기본: {DEFAULT_DB})")
    commands = parser.add_subparsers(dest="command", required=True)

    make = commands.add_parser("make", help="작업 묶음을 만든다")
    make.add_argument("--events", help="이벤트 번호 (예: 1,2,5-10). 주지 않으면 번역이 남은 이벤트에서 고른다")
    make.add_argument("--speaker", type=int, help="이 초상화 번호의 인물이 나오는 이벤트를 고른다")
    make.add_argument("--max-lines", type=int, default=60, help="자동으로 고를 때의 대사 수 상한 (기본: 60)")
    make.add_argument("--exclude", help="자동으로 고를 때 뺄 이벤트 번호. 다른 에이전트가 번역 중인 이벤트를 준다")
    make.add_argument("--review", action="store_true",
                      help="번역이 아니라 검수용 묶음을 만든다. --events와 함께 쓰고, 결과는 apply --partial로 넣는다")
    make.add_argument("--out", type=Path, required=True, help="작업 묶음을 쓸 경로 (.md)")
    make.set_defaults(run=cmd_make)

    apply = commands.add_parser("apply", help="번역 결과를 번역 DB에 넣는다")
    apply.add_argument("result", type=Path, help="에이전트가 쓴 결과 JSON")
    apply.add_argument("--force", action="store_true", help="이미 있는 번역을 덮어쓴다")
    apply.add_argument("--partial", action="store_true",
                       help="검수에서 고친 줄만 넣는다. 순번이 빠져도 되고, 준 줄은 덮어쓴다")
    apply.set_defaults(run=cmd_apply)

    check = commands.add_parser("check", help="번역과 용어표를 다시 검사한다")
    check.set_defaults(run=cmd_check)

    accept = commands.add_parser("accept", help="검사에 걸렸지만 번역이 옳은 줄을 받아들인다")
    accept.add_argument("lines", help="이벤트-순번 목록 (예: 498-2,498-4)")
    accept.add_argument("--note", required=True, help="받아들이는 이유")
    accept.set_defaults(run=cmd_accept)

    show = commands.add_parser("show", help="원문과 번역을 나란히 보여 준다")
    show.add_argument("events", help="이벤트 번호 (예: 1,2,5-10)")
    show.set_defaults(run=cmd_show)

    export = commands.add_parser("export", help="번역 DB의 내용을 텍스트 파일로 내보낸다")
    export.add_argument("--dir", type=Path, required=True, help="내보낼 폴더 (예: tools/korean/data/original)")
    export.set_defaults(run=cmd_export)

    restore = commands.add_parser("import", help="export로 내보낸 파일을 번역 DB에 되돌려 넣는다")
    restore.add_argument("--dir", type=Path, required=True, help="export로 내보낸 폴더")
    restore.set_defaults(run=cmd_import)

    args = parser.parse_args()
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
