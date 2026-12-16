"""Web Dev Scout: coordinator and three small subagents."""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.json"
REPORTS = ROOT / "reports"
ARCHIVE = REPORTS / "archive"
HN_SEARCH = "https://hn.algolia.com/api/v1/search_by_date"
LOG = logging.getLogger("web-dev-scout")

DEFAULTS: dict[str, Any] = {
    "ollama_url": "http://localhost:11434/api/chat",
    "ollama_model": "qwen2.5-coder:1.5b",
    "num_ctx": 4096,
    "num_predict": 900,
    "lookback_hours": 24,
    "max_stories": 6,
    "hits_per_query": 8,
    "timeout_seconds": 45,
    "queries": [
        "web development",
        "frontend",
        "JavaScript",
        "TypeScript",
        "React",
        "CSS",
        "web framework",
        "browser",
    ],
}


class ScoutError(Exception):
    """A project error that can be shown to the user."""


def load_config() -> dict[str, Any]:
    config = DEFAULTS.copy()
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ScoutError(f"Не удалось прочитать config.json: {exc}") from exc
        if not isinstance(saved, dict):
            raise ScoutError("config.json должен содержать JSON-объект.")
        config.update(saved)
    if not isinstance(config.get("queries"), list) or not config["queries"]:
        raise ScoutError("В config.json нужен непустой список queries.")
    return config


def get_json(
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout: int = 45,
) -> dict[str, Any]:
    headers = {"User-Agent": "WebDevScout/1.0"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace")[:300]
        raise ScoutError(f"Ошибка сервиса {exc.code}: {details}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ScoutError(f"Не удалось подключиться к сервису: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ScoutError("Сервис вернул некорректный JSON.") from exc
    if not isinstance(result, dict):
        raise ScoutError("Сервис вернул данные неожиданного формата.")
    return result


def clean_text(value: str, limit: int = 400) -> str:
    import re

    text = re.sub(r"<[^>]*>", " ", value or "")
    return " ".join(unescape(text).split())[:limit]


class HackerNewsScoutAgent:
    """Подагент поиска свежих историй Hacker News."""

    def __init__(self, config: dict[str, Any]):
        self.config = config

    def run(self) -> list[dict[str, Any]]:
        cutoff = int(
            (
                datetime.now(timezone.utc)
                - timedelta(hours=int(self.config["lookback_hours"]))
            ).timestamp()
        )
        collected: dict[str, dict[str, Any]] = {}

        for query in self.config["queries"]:
            params = urllib.parse.urlencode(
                {
                    "query": str(query),
                    "tags": "story",
                    "numericFilters": f"created_at_i>{cutoff}",
                    "hitsPerPage": int(self.config["hits_per_query"]),
                }
            )
            data = get_json(
                f"{HN_SEARCH}?{params}",
                timeout=int(self.config["timeout_seconds"]),
            )
            for hit in data.get("hits", []):
                if not isinstance(hit, dict):
                    continue
                story_id = str(hit.get("objectID", "")).strip()
                title = clean_text(str(hit.get("title", "")), 300)
                created = int(hit.get("created_at_i") or 0)
                if not story_id or not title or created < cutoff:
                    continue
                story = collected.setdefault(
                    story_id,
                    {
                        "id": story_id,
                        "title": title,
                        "url": hit.get("url")
                        or f"https://news.ycombinator.com/item?id={story_id}",
                        "hn_url": f"https://news.ycombinator.com/item?id={story_id}",
                        "author": hit.get("author") or "",
                        "points": int(hit.get("points") or 0),
                        "comments": int(hit.get("num_comments") or 0),
                        "created_at": datetime.fromtimestamp(
                            created, timezone.utc
                        ).isoformat(),
                        "text_excerpt": clean_text(
                            str(hit.get("story_text") or ""), 400
                        ),
                        "matched_queries": [],
                    },
                )
                story["matched_queries"].append(str(query))

        stories = list(collected.values())
        stories.sort(
            key=lambda item: (
                item["points"] + item["comments"],
                item["created_at"],
            ),
            reverse=True,
        )
        return stories[: int(self.config["max_stories"])]


class LocalQwenAnalystAgent:
    """Подагент резюме: одна короткая пакетная просьба к локальной Ollama."""

    def __init__(self, config: dict[str, Any]):
        self.config = config

    def run(self, stories: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not stories:
            return stories
        compact = [
            {
                "id": item["id"],
                "title": item["title"],
                "text": item["text_excerpt"],
            }
            for item in stories
        ]
        prompt = (
            "Кратко перескажи по-русски каждую историю, используя только "
            "заголовок и текст. Не выдумывай факты. Если информации мало, "
            "скажи, что подробности нужно открыть по ссылке. Верни только JSON "
            'в виде {"items":[{"id":"...","summary":"...","technologies":["..."]}]}. '
            + json.dumps(compact, ensure_ascii=False)
        )
        try:
            answer = get_json(
                str(self.config["ollama_url"]),
                payload={
                    "model": str(self.config["ollama_model"]),
                    "messages": [{"role": "user", "content": prompt}],
                    "format": "json",
                    "think": False,
                    "stream": False,
                    "options": {
                        "temperature": 0.2,
                        "num_ctx": int(self.config["num_ctx"]),
                        "num_predict": int(self.config["num_predict"]),
                    },
                },
                timeout=int(self.config["timeout_seconds"]),
            )
        except ScoutError as exc:
            LOG.warning("Ollama не ответила: %s. Оставляю исходные заголовки.", exc)
            return self._fallback(stories)
        message = answer.get("message", {})
        content = message.get("content", "") if isinstance(message, dict) else ""
        try:
            result = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            result = None
            if isinstance(content, str):
                first = content.find("{")
                last = content.rfind("}")
                if first >= 0 and last > first:
                    try:
                        result = json.loads(content[first : last + 1])
                    except json.JSONDecodeError:
                        result = None
        if not isinstance(result, dict):
            LOG.warning("Qwen вернул не JSON. Оставляю исходные заголовки.")
            return self._fallback(stories)

        entries = result.get("items", []) if isinstance(result, dict) else []
        by_id = {
            str(entry["id"]): entry
            for entry in entries
            if isinstance(entry, dict) and entry.get("id") is not None
        }
        for story in stories:
            entry = by_id.get(story["id"], {})
            story["summary"] = str(entry.get("summary", "")).strip() or (
                "Краткого резюме нет — открой ссылку, чтобы узнать подробности."
            )
            tags = entry.get("technologies", [])
            story["technologies"] = (
                [str(tag).strip() for tag in tags if str(tag).strip()][:8]
                if isinstance(tags, list)
                else []
            )
            story["summary_method"] = "local_ollama"
        return stories

    @staticmethod
    def _fallback(stories: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for story in stories:
            story["summary"] = (
                story["text_excerpt"] or story["title"]
            )
            story["technologies"] = []
            story["summary_method"] = "source_text_fallback"
        return stories


class GitHubPublisherAgent:
    """Подагент публикации: коммитит только JSON-отчёты и делает push."""

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if check and result.returncode != 0:
            details = result.stderr.strip() or result.stdout.strip() or "ошибка git"
            raise ScoutError(f"git {' '.join(args)}: {details}")
        return result

    def run(self, report_paths: list[Path]) -> None:
        repo_root = Path(self.git("rev-parse", "--show-toplevel").stdout.strip()).resolve()
        if repo_root != ROOT.resolve():
            raise ScoutError("Запусти скаут из корня его Git-репозитория.")

        remote = self.git("remote", "get-url", "origin", check=False)
        if remote.returncode != 0 or not remote.stdout.strip():
            raise ScoutError(
                "Нет origin. Подключи GitHub командой git remote add origin <ссылка>."
            )
        branch = self.git("branch", "--show-current").stdout.strip()
        if not branch:
            raise ScoutError("Не удалось определить Git-ветку.")

        staged = self.git("diff", "--cached", "--name-only").stdout.strip()
        if staged:
            raise ScoutError(
                "В Git уже подготовлены другие изменения. Закоммить их отдельно, "
                "чтобы отчёт не добавил чужие файлы."
            )

        paths = [
            path.resolve().relative_to(ROOT.resolve()).as_posix()
            for path in report_paths
        ]
        self.git("add", "--", *paths)
        self.git(
            "commit",
            "-m",
            f"Update Web Dev Scout report {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}",
        )
        self.git("push", "--set-upstream", "origin", branch)
        LOG.info("JSON-отчёт отправлен в GitHub.")


class WebDevScoutAgent:
    """Главный агент, который запускает подагентов по очереди."""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.scout = HackerNewsScoutAgent(config)
        self.analyst = LocalQwenAnalystAgent(config)
        self.publisher = GitHubPublisherAgent()

    def run(self, push: bool) -> None:
        LOG.info("Подагент поиска проверяет Hacker News.")
        stories = self.scout.run()
        LOG.info("Найдено историй: %s.", len(stories))

        LOG.info("Подагент аналитики обращается к локальной Ollama.")
        stories = self.analyst.run(stories)
        generated = datetime.now(timezone.utc)
        report = {
            "project": "Web Dev Scout",
            "generated_at_utc": generated.isoformat(),
            "source": "Hacker News Search API",
            "lookback_hours": int(self.config["lookback_hours"]),
            "count": len(stories),
            "stories": stories,
        }

        REPORTS.mkdir(parents=True, exist_ok=True)
        ARCHIVE.mkdir(parents=True, exist_ok=True)
        content = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        latest = REPORTS / "latest.json"
        archive = ARCHIVE / f"report-{generated:%Y%m%d-%H%M%S}Z.json"
        for path in (latest, archive):
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(path)
        LOG.info("JSON сохранён в reports/latest.json.")

        if push:
            LOG.info("Подагент публикации отправляет отчёт в GitHub.")
            self.publisher.run([latest, archive])
        else:
            LOG.info("Режим без отправки: GitHub не изменялся.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Найти свежие обсуждения web-разработки и сохранить JSON."
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="сохранить отчёт локально без отправки в GitHub",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        WebDevScoutAgent(load_config()).run(push=not args.no_push)
        return 0
    except ScoutError as exc:
        LOG.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        LOG.warning("Запуск остановлен.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
