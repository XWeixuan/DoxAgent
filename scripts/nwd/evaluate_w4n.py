"""Real W4N evaluation of every pre-dedup candidate in a frozen evidence window."""

import asyncio
import json
import os
from pathlib import Path

from doxagent.nwd.models import Models
from doxagent.persistent_runtime_v2.openai_platform import OpenAIPlatformClient


async def main():
    root = Path("/opt/nwd/docs/evidence/nwd-development-20261222")
    cohort = os.environ.get("NWD_EVALUATION_WINDOW", "hour")
    source = json.loads((root / (cohort + "-articles.json")).read_text(encoding="utf-8-sig"))
    front = json.loads((root / (cohort + "-front.json")).read_text())
    articles = {r["article_key"]: r for r in source["articles"]}
    client = OpenAIPlatformClient(os.environ["OPENAI_API_KEY"])
    models = Models(None, client, None, "/opt/nwd/prompts/persistent_runtime_v2")
    # Evaluation only: bounded HTTP fanout; production has no per-strategy one-Case cap.
    slots = asyncio.Semaphore(4)

    async def one(row):
        async with slots:
            article = articles[row["article_key"]]
            try:
                value, receipt = await models.w4n(
                    dict(
                        message=article.get("result") or article["message"],
                        candidates=row["candidates"],
                    )
                )
                return dict(article_key=row["article_key"], result=value, receipt=receipt)
            except Exception as exc:
                return dict(article_key=row["article_key"], error=str(exc))

    try:
        results = await asyncio.gather(*(one(r) for r in front["rows"] if r["outcome"] == "PASS"))
        print(json.dumps(dict(cohort=len(results), results=results), ensure_ascii=True))
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
