from app.agent.skills import SkillCatalog, _terms


def write_skill(root, name, description, body):
    folder = root / name
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n{body}", encoding="utf-8"
    )


def test_large_catalog_selects_only_matching_body(tmp_path):
    for i in range(300):
        write_skill(tmp_path, f"skill-{i}", f"topic{i}", f"body-{i}")
    catalog = SkillCatalog([tmp_path], max_skills=2)
    assert len(catalog.skills) == 300
    assert catalog.select("topic42") == [
        {"name": "skill-42", "description": "topic42", "content": "body-42"}
    ]
    assert catalog.select("unrelated") == []
    assert catalog.select("$skill-99")[0]["name"] == "skill-99"


def test_budget_chinese_and_fresh_body(tmp_path):
    write_skill(tmp_path, "sleep", "睡眠记录", "short")
    catalog = SkillCatalog([tmp_path], character_budget=5)
    assert catalog.select("记录睡眠")[0]["content"] == "short"
    (tmp_path / "sleep" / "SKILL.md").write_text(
        "---\nname: sleep\ndescription: 睡眠记录\n---\nfar too long", encoding="utf-8"
    )
    assert catalog.select("睡眠") == []


def test_limit_and_bad_metadata(tmp_path):
    for name in ("a", "b", "c"):
        write_skill(tmp_path, name, "shared", "body")
    write_skill(tmp_path, "bad", "[]", "body")
    catalog = SkillCatalog([tmp_path], max_skills=1)
    assert "bad" not in catalog.skills
    assert len(catalog.select("shared")) == 1


def test_jieba_terms_preserve_words_and_skill_identifiers():
    terms = _terms("记录睡眠，Sleep-Tracker V2 水")
    assert {"记录", "睡眠", "sleep-tracker", "v2", "水"} <= terms
    assert "录睡" not in terms
    assert not _terms(" ，！ ")
