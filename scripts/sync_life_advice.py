"""Run with PYTHONPATH=src uv run python scripts/sync_life_advice.py <commit>."""

import argparse
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from app.services.life_advice.index import DEFAULT_INDEX, publish


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("commit", help="HowToLiveBetter 的完整 commit SHA")
    parser.add_argument("--archive", type=Path, help="使用已有的 GitHub 源码 tar.gz")
    parser.add_argument("--output", type=Path, default=DEFAULT_INDEX)
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.commit):
        parser.error("需要 40 位小写 commit SHA")
    with TemporaryDirectory() as tmp:
        archive = args.archive or Path(tmp) / "source.tar.gz"
        if not args.archive:
            url = f"https://codeload.github.com/eternity4719/HowToLiveBetter/tar.gz/{args.commit}"
            with urlopen(url, timeout=60) as response, archive.open("wb") as dest:
                shutil.copyfileobj(response, dest)
        chapters, items = publish(archive, args.commit, args.output)
        print(f"已发布 {chapters} 章、{items} 条建议：{args.output}")


if __name__ == "__main__":
    main()
