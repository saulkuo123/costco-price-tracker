from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class CrawlTarget:
    category_url: str
    category_name: str | None = None
    max_pages: int = 1
    delay_seconds: float = 1.0
    sort_key: str = "relevance"
    enabled: bool = True
    tags: tuple[str, ...] = ()


def load_targets(config_path: str | Path) -> list[CrawlTarget]:
    path = Path(config_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        items = payload.get("targets", [])
    elif isinstance(payload, list):
        items = payload
    else:
        raise ValueError("config must be a JSON object or array")

    targets: list[CrawlTarget] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"target #{idx} must be an object")
        category_url = str(item.get("category_url", "")).strip()
        if not category_url:
            raise ValueError(f"target #{idx} missing category_url")
        targets.append(
            CrawlTarget(
                category_url=category_url,
                category_name=_null_if_empty(item.get("category_name")),
                max_pages=int(item.get("max_pages", 1)),
                delay_seconds=float(item.get("delay_seconds", 1.0)),
                sort_key=str(item.get("sort_key", "relevance")),
                enabled=bool(item.get("enabled", True)),
                tags=tuple(_to_str_list(item.get("tags"))),
            )
        )
    return [target for target in targets if target.enabled]


def write_example_config(path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    example = {
        "targets": [
            {
                "category_url": "https://www.costco.com.tw/c/hot-buys",
                "category_name": "Hot Buys",
                "max_pages": 2,
                "delay_seconds": 1.0,
                "sort_key": "relevance",
                "enabled": True,
                "tags": ["starter"],
            },
            {
                "category_url": "https://www.costco.com.tw/Household/c/household",
                "category_name": "Household",
                "max_pages": 2,
                "delay_seconds": 1.0,
                "sort_key": "relevance",
                "enabled": True,
                "tags": ["starter"],
            },
        ]
    }
    target.write_text(json.dumps(example, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _null_if_empty(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    if not text:
        return []
    return [text]
