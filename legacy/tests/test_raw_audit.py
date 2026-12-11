import json
from pathlib import Path

from costco_tracker_legacy.raw_audit import audit_raw_payload_dir


def test_audit_raw_payload_dir(tmp_path: Path) -> None:
    root = tmp_path / "raw"
    root.mkdir()

    valid_payload = {
        "payload": {
            "products": [
                {
                    "name": "A",
                    "hidePriceValue": True,
                    "stock": {"stockLevelStatus": "outOfStock"},
                    "categories": [{"name": "飲料、果汁"}],
                },
                {
                    "name": "B",
                    "price": {"value": 123},
                    "stockLevelStatus": "inStock",
                    "categories": [{"name": "手機、平板周邊"}],
                },
            ]
        }
    }
    (root / "a.json").write_text(json.dumps(valid_payload, ensure_ascii=False), encoding="utf-8")
    (root / "b.json").write_text("{bad json", encoding="utf-8")

    report = audit_raw_payload_dir(root)
    assert report["total_files"] == 2
    assert report["valid_files"] == 1
    assert report["invalid_files"] == 1
    assert report["total_products_in_raw"] == 2
    assert report["hidden_price_products"] == 1
    assert report["missing_price_products"] == 1
    assert report["nested_stock_only_products"] == 1
    assert report["stock_status_breakdown"]["outOfStock"] == 1
    assert report["stock_status_breakdown"]["inStock"] == 1
