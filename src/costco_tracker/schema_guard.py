from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def scan_raw_product_schema(
    path: str | Path,
    max_files: int = 500,
    max_file_size_bytes: int = 5_000_000,
) -> dict[str, Any]:
    root = Path(path)
    files = sorted(root.rglob("*.json"))[:max_files]
    paths: set[str] = set()
    product_samples = 0
    skipped_large_files = 0
    for file in files:
        try:
            if file.stat().st_size > max_file_size_bytes:
                skipped_large_files += 1
                continue
        except OSError:
            continue
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        body = payload.get("payload") if isinstance(payload, dict) else None
        products = body.get("products") if isinstance(body, dict) else None
        if not isinstance(products, list):
            continue
        for product in products:
            if not isinstance(product, dict):
                continue
            product_samples += 1
            paths.update(_extract_paths(product, prefix="product", depth=0, max_depth=8))
    return {
        "root": str(root),
        "scanned_files": len(files),
        "skipped_large_files": skipped_large_files,
        "product_samples": product_samples,
        "field_paths": sorted(paths),
    }


def run_schema_drift_guard(
    raw_path: str | Path,
    baseline_path: str | Path,
    update_baseline: bool = False,
) -> dict[str, Any]:
    current = scan_raw_product_schema(raw_path)
    current_paths = set(current["field_paths"])
    baseline_file = Path(baseline_path)

    baseline_paths: set[str] = set()
    if baseline_file.exists():
        try:
            baseline_obj = json.loads(baseline_file.read_text(encoding="utf-8"))
            baseline_paths = set(baseline_obj.get("field_paths") or [])
        except Exception:  # noqa: BLE001
            baseline_paths = set()

    new_paths = sorted(current_paths - baseline_paths)
    missing_paths = sorted(baseline_paths - current_paths)

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "raw_path": str(raw_path),
        "baseline_path": str(baseline_file),
        "field_count_current": len(current_paths),
        "field_count_baseline": len(baseline_paths),
        "new_paths": new_paths,
        "missing_paths": missing_paths,
        "status": "WARN" if new_paths or missing_paths else "OK",
        "scanned_files": current["scanned_files"],
        "skipped_large_files": current["skipped_large_files"],
        "product_samples": current["product_samples"],
    }

    if update_baseline:
        baseline_file.parent.mkdir(parents=True, exist_ok=True)
        baseline_file.write_text(
            json.dumps(
                {
                    "generated_at": report["generated_at"],
                    "field_paths": sorted(current_paths),
                    "scanned_files": current["scanned_files"],
                    "skipped_large_files": current["skipped_large_files"],
                    "product_samples": current["product_samples"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        report["baseline_updated"] = True
    else:
        report["baseline_updated"] = False
        report["baseline_exists"] = baseline_file.exists()

    return report


def _extract_paths(obj: Any, prefix: str, depth: int, max_depth: int) -> set[str]:
    if depth > max_depth:
        return {prefix}
    if isinstance(obj, dict):
        out: set[str] = set()
        for key, value in obj.items():
            key_path = f"{prefix}.{key}" if prefix else str(key)
            out.add(key_path)
            out.update(_extract_paths(value, key_path, depth + 1, max_depth))
        return out
    if isinstance(obj, list):
        out = {f"{prefix}[]"}
        for item in obj[:5]:
            out.update(_extract_paths(item, f"{prefix}[]", depth + 1, max_depth))
        return out
    return {prefix}
