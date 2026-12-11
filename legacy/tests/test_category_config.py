from pathlib import Path

from costco_tracker_legacy.category_config import load_targets, write_example_config


def test_load_targets_and_filter_enabled(tmp_path: Path) -> None:
    config = tmp_path / "targets.json"
    config.write_text(
        """
        {
          "targets": [
            {
              "category_url": "https://www.costco.com.tw/c/hot-buys",
              "category_name": "Hot Buys",
              "max_pages": 2,
              "delay_seconds": 1.2,
              "sort_key": "price-asc",
              "enabled": true,
              "tags": ["food", "discount"]
            },
            {
              "category_url": "https://www.costco.com.tw/search?q=%3Arelevance%3Acategory%3A10402",
              "category_name": "手機、平板周邊",
              "enabled": false
            }
          ]
        }
        """,
        encoding="utf-8",
    )

    targets = load_targets(config)
    assert len(targets) == 1
    assert targets[0].category_name == "Hot Buys"
    assert targets[0].sort_key == "price-asc"
    assert targets[0].tags == ("food", "discount")


def test_write_example_config(tmp_path: Path) -> None:
    output = write_example_config(tmp_path / "example.json")
    loaded = load_targets(output)
    assert len(loaded) >= 1
    assert loaded[0].category_url.startswith("https://")

