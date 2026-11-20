"""Offline publisher for the licensed HowToLiveBetter book snapshot."""

import re
import sqlite3
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

import jieba

REPOSITORY = "https://github.com/eternity4719/HowToLiveBetter"
DEFAULT_INDEX = Path(__file__).with_name("book.sqlite3")
CHAPTER = re.compile(r"^# (\d+)\. (.+)$", re.M)
ITEM = re.compile(r"^### (\d+)\. (.+)$", re.M)
STOP = set(
    "人生 避坑 建议 指南 问问 怎么 如何 什么 我 我想 的 了 有 哪些 帮我 请 可以 "
    "和 与 是 在 要 该 哪个 一下 总结 注意 请问 一个 "
    "有没有 有什么 帮 帮忙 需要 吗 这 个 第一次 第一 一次 事项 注意事项".split()
)


def terms(text: str) -> list[str]:
    return [w for w in jieba.cut_for_search(text.casefold()) if w.isalnum() and w not in STOP]


def publish(archive: Path, commit: str, target: Path) -> tuple[int, int]:
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("需要完整的上游 commit SHA")
    prefix = f"HowToLiveBetter-{commit}/"
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as stage, tarfile.open(archive) as tar:
        tmp = Path(stage) / "book.sqlite3"
        db = sqlite3.connect(tmp)
        try:
            db.executescript("""
                CREATE TABLE metadata(commit_sha TEXT, license TEXT);
                CREATE TABLE chapters(id INTEGER PRIMARY KEY, title TEXT, path TEXT,
                                      intro TEXT, outline TEXT);
                CREATE TABLE items(id INTEGER PRIMARY KEY, chapter INTEGER, number INTEGER,
                                   title TEXT, body TEXT, start INTEGER, end INTEGER,
                                   UNIQUE(chapter, number));
                CREATE VIRTUAL TABLE words USING fts5(title, chapter, body, content='');
            """)
            license_text = tar.extractfile(prefix + "LICENSE").read().decode()
            db.execute("INSERT INTO metadata VALUES(?,?)", (commit, license_text))
            for member in tar:
                if not member.name.startswith(prefix + "book/") or not member.name.endswith(".md"):
                    continue
                if not member.isfile():
                    raise ValueError(f"无效的文档类型 {member.name}")
                path = member.name.removeprefix(prefix)
                text = tar.extractfile(member).read().decode("utf-8-sig")
                heading = CHAPTER.search(text)
                matches = list(ITEM.finditer(text))
                if (
                    not heading
                    or not matches
                    or len(matches) != len(re.findall("^### ", text, re.M))
                ):
                    raise ValueError(f"无法解析章节或条目 {path}")
                cid, title = int(heading[1]), heading[2]
                intro = text[heading.end() : matches[0].start()].strip()
                if not intro:
                    raise ValueError(f"章节缺少简介 {path}")
                digest = []
                for i, match in enumerate(matches):
                    end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
                    body = text[match.end() : end].strip()
                    if not body:
                        raise ValueError(f"空条目 {path}#{match[1]}")
                    plain = re.search(r"^- 说人话[：:]([^\n]+)", body, re.M)
                    # Extract a complete source sentence for each item in the chapter digest.
                    lead = (
                        re.split(r"(?<=[。！？])", plain[1].strip(), maxsplit=1)[0] if plain else ""
                    )
                    digest.append(f"{match[1]}. {match[2]} {lead}".strip())
                    start_line = text.count("\n", 0, match.start()) + 1
                    row = db.execute(
                        "INSERT INTO items VALUES(NULL,?,?,?,?,?,?)",
                        (
                            cid,
                            int(match[1]),
                            match[2],
                            body,
                            start_line,
                            start_line + text[match.start() : end].rstrip().count("\n"),
                        ),
                    )
                    searchable = re.sub(r"https?://\S+|<!--.*?-->", "", body)
                    db.execute(
                        "INSERT INTO words(rowid,title,chapter,body) VALUES(?,?,?,?)",
                        (
                            row.lastrowid,
                            " ".join(terms(match[2])),
                            " ".join(terms(title)),
                            " ".join(terms(searchable)),
                        ),
                    )
                db.execute(
                    "INSERT INTO chapters VALUES(?,?,?,?,?)",
                    (cid, title, path, intro, "\n".join(digest)),
                )
            counts = tuple(
                db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in ("chapters", "items")
            )
            if not all(counts):
                raise ValueError("资料为空")
            db.commit()
        finally:
            db.close()
        tmp.replace(target)
    return counts
