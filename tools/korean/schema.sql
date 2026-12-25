-- 한글화 번역 DB 스키마.
-- extract.py가 이 파일을 실행해 테이블을 만든다. 여러 번 실행해도 안전하다.

PRAGMA foreign_keys = ON;

-- 이벤트 스크립트 하나가 한 행. 번역은 이벤트 단위로 진행한다.
CREATE TABLE IF NOT EXISTS events (
    event_id   INTEGER PRIMARY KEY,           -- 스크립트 파일 이름의 번호 (1.cifa -> 1)
    script     TEXT    NOT NULL,              -- 스크립트 파일 이름
    line_count INTEGER NOT NULL DEFAULT 0,    -- 이 이벤트의 대사 수
    status     TEXT    NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending', 'relations_done', 'translated', 'reviewed')),
    note       TEXT
);

-- 대사 한 줄이 한 행. 같은 원문이라도 화자나 장면이 다르면 번역이 달라질 수 있으므로
-- 원문이 아니라 스크립트 안의 등장 위치(event_id, seq)를 단위로 삼는다.
CREATE TABLE IF NOT EXISTS lines (
    line_id  INTEGER PRIMARY KEY,
    event_id INTEGER NOT NULL REFERENCES events (event_id),
    seq      INTEGER NOT NULL,                -- 스크립트 안에서의 등장 순서 (0부터)
    line_no  INTEGER NOT NULL,                -- 스크립트 파일의 줄 번호 (사람이 찾아보기 위한 값)
    talk_id  INTEGER,                         -- 원본 대사번호(음성 번호). 스크립트에 없으면 NULL
    head_id  INTEGER,                         -- 화자의 초상화 번호. 0은 주인공. 알 수 없으면 NULL
    style    INTEGER,                         -- 대화창 모양. 2와 3은 초상화 없는 해설
    src      TEXT    NOT NULL,                -- 원문 (스크립트의 따옴표 안 내용 그대로)
    ko       TEXT,                            -- 번역
    status   TEXT    NOT NULL DEFAULT 'pending'
             CHECK (status IN ('pending', 'translated', 'reviewed', 'flagged')),
    note     TEXT,
    UNIQUE (event_id, seq)
);

CREATE INDEX IF NOT EXISTS lines_by_head ON lines (head_id);

-- 이벤트 스크립트 원문. 작업 묶음에서 분기 구조(if, else, exit)를 보여 주는 데 쓴다.
CREATE TABLE IF NOT EXISTS scripts (
    event_id INTEGER PRIMARY KEY REFERENCES events (event_id),
    body     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS lines_by_status ON lines (status);

-- 화자(초상화 번호) 하나가 한 행.
CREATE TABLE IF NOT EXISTS characters (
    head_id     INTEGER PRIMARY KEY,
    name_src    TEXT,                         -- 원명. 세이브 DB에서 가져온다. 초상화를 여럿이 쓰면 ' / '로 잇는다
    name_ko     TEXT,                         -- 음독명
    gender      TEXT,                         -- 남 / 여 / 기타
    profile     TEXT,                         -- 신분, 나이대, 성격 등 말투를 정할 때 필요한 메모
    speech      TEXT,                         -- 기본 말투
    line_count  INTEGER NOT NULL DEFAULT 0,   -- 이 화자의 대사 수
    event_count INTEGER NOT NULL DEFAULT 0,   -- 이 화자가 나오는 이벤트 수
    note        TEXT
);

-- 화자가 청자를 어떻게 부르고 어떤 말투를 쓰는지.
-- event_id = 0 인 행이 그 쌍의 기본값이고, 0이 아닌 행은 해당 이벤트에서만 기본값을 덮어쓴다.
-- 줄거리상 관계가 바뀌는 장면은 이벤트별 행으로 기록한다.
CREATE TABLE IF NOT EXISTS relations (
    rel_id        INTEGER PRIMARY KEY,
    speaker_head  INTEGER NOT NULL REFERENCES characters (head_id),
    listener_head INTEGER NOT NULL REFERENCES characters (head_id),
    event_id      INTEGER NOT NULL DEFAULT 0,
    address       TEXT,                       -- 호칭 (예: 형님, 소협, 자네)
    speech        TEXT,                       -- 말투 (예: 반말, 하오체, 합쇼체)
    note          TEXT,
    confirmed     INTEGER NOT NULL DEFAULT 0, -- 사람이 확정했으면 1
    UNIQUE (speaker_head, listener_head, event_id)
);

-- 용어표. 이름은 음독만 하고 글자 수를 원문과 같게 유지한다.
CREATE TABLE IF NOT EXISTS glossary (
    kind      TEXT    NOT NULL,               -- role, nick, item, magic, submap, term
    src       TEXT    NOT NULL,
    ko        TEXT,
    note      TEXT,
    confirmed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (kind, src)
);

-- 이벤트를 읽기 좋게 펼친 뷰. 화자 이름과 해설 여부를 함께 보여 준다.
CREATE VIEW IF NOT EXISTS v_lines AS
SELECT l.event_id,
       l.seq,
       l.head_id,
       COALESCE(c.name_ko, c.name_src) AS speaker,
       l.style IN (2, 3)               AS narration,
       l.src,
       l.ko,
       l.status
FROM lines AS l
LEFT JOIN characters AS c ON c.head_id = l.head_id
ORDER BY l.event_id, l.seq;
