import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, Field

from app.services.life_advice.index import REPOSITORY, terms

LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"


class AdviceQuery(BaseModel):
    query: str = Field(min_length=1, max_length=500, description="结合对话补全的检索主题")
    mode: Literal["qa", "summary", "overview"] = "qa"
    chapter: int | None = Field(default=None, gt=0, description="全章总结或限制范围的章号")
    item: int | None = Field(default=None, gt=0, description="按章号、条号回读原文")
    version: str | None = Field(
        default=None, pattern="^[0-9a-f]{40}$", description="追问上轮条目时传其资料版本"
    )


class LifeAdviceService:
    def __init__(self, index: Path, top_k: int, budget: int):
        self.index = index
        self.top_k = top_k
        self.budget = budget

    def query(self, args: AdviceQuery) -> dict:
        uri = self.index.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            sha = db.execute("SELECT commit_sha FROM metadata").fetchone()[0]
            if args.version and args.version != sha:
                return {"status": "not_found", "message": "资料版本已更新，请按主题重新查询。"}
            base = f"{REPOSITORY}/blob/{sha}/"
            if args.mode == "overview":
                chapters = db.execute("SELECT * FROM chapters ORDER BY id").fetchall()
                text = "\n".join(
                    f"{c['id']}. {c['title']}：{c['intro'].splitlines()[0]}" for c in chapters
                )
                evidence = [
                    {"id": "全书导览", "text": text, "url": f"{REPOSITORY}/tree/{sha}/book"}
                ]
                coverage = "all_chapter_introductions"
            elif args.mode == "summary" and args.chapter and not args.item:
                chapter = db.execute(
                    "SELECT * FROM chapters WHERE id=?", (args.chapter,)
                ).fetchone()
                evidence = []
                if chapter:
                    evidence.append(
                        {
                            "id": f"第{args.chapter}章",
                            "chapter": args.chapter,
                            "text": chapter["intro"] + "\n逐条摘要：\n" + chapter["outline"],
                            "url": base + quote(chapter["path"]),
                        }
                    )
                coverage = "chapter_intro_and_all_item_digests"
            else:
                rows = self._items(db, args)
                evidence = []
                remaining = self.budget
                for row in rows:
                    # Full entries include the author's qualifications, references and notes.
                    text = row["title"] + "\n" + row["body"]
                    if len(text) > remaining:
                        continue
                    cid, number = row["chapter"], row["number"]
                    evidence.append(
                        {
                            "id": f"第{cid}章第{number}条",
                            "chapter": cid,
                            "item": number,
                            "title": row["title"],
                            "text": text,
                            "url": (base + quote(row["path"]) + f"#L{row['start']}-L{row['end']}"),
                        }
                    )
                    remaining -= len(text)
                    if len(evidence) == self.top_k:
                        break
                coverage = "selected_items"
            if not evidence or sum(len(e["text"]) for e in evidence) > self.budget:
                return {
                    "status": "not_found",
                    "source_version": sha,
                    "message": "当前资料中没有找到足够依据，或内容超过单次预算。请缩小到具体问题。",
                }
            return {
                "status": "success",
                "source_version": sha,
                "coverage": coverage,
                "evidence": evidence,
            }

    def _items(self, db: sqlite3.Connection, args: AdviceQuery):
        select = (
            "SELECT i.*,c.path,c.title AS chapter_title FROM items i "
            "JOIN chapters c ON c.id=i.chapter "
        )
        if args.item is not None:
            yield from db.execute(
                select + "WHERE chapter=? AND number=?", (args.chapter, args.item)
            )
            return
        keywords = sorted(set(terms(args.query)))
        if not keywords:
            return
        # Single-character words often express grammar. Keep them for standalone queries.
        keywords = [w for w in keywords if len(w) > 1] or keywords
        expression = " OR ".join(f'"{word}"' for word in keywords)
        candidates = db.execute(
            select
            + """
            JOIN words ON words.rowid=i.id WHERE words MATCH ? AND (? IS NULL OR i.chapter=?)
            ORDER BY bm25(words, 6, 2, 1), i.id LIMIT ?
        """,
            (expression, args.chapter, args.chapter, self.top_k * 4),
        )
        for row in candidates:
            content = (row["title"] + row["body"] + row["chapter_title"]).casefold()
            hits = sum(word in content for word in keywords)
            if hits * 2 >= len(keywords) and (hits >= 2 or len(keywords) == 1):
                yield row


def advice_sources(trace: list[dict]) -> str:
    links = {}
    for entry in trace:
        if entry.get("tool_name") != "life_advice":
            continue
        for item in entry.get("result", {}).get("evidence", []):
            links[item["url"]] = item["id"]
    if not links:
        return ""
    references = "、".join(f"[{label}]({url})" for url, label in links.items())
    return (
        f"\n\n资料来源：{references}\n基于 eternity4719 的《高性价比人生指南》整理，"
        f"[CC BY 4.0]({LICENSE_URL})。"
    )


def brief_result(result: dict | None):
    if not result or result.get("tool") != "life_advice":
        return result
    return {
        **result,
        "evidence": [
            {k: v for k, v in item.items() if k != "text"} for item in result.get("evidence", [])
        ],
    }


def brief_trace(trace: list[dict]) -> list[dict]:
    return [
        {**row, "result": brief_result(row.get("result"))}
        if row.get("tool_name") == "life_advice"
        else row
        for row in trace
    ]
