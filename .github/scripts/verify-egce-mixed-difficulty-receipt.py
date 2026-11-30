#!/usr/bin/env python3
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any


ARCHIVE_SHA256 = "29f435ab0bf8d9753c31b990f621362f31263a29f65fc6d74e9fc23e47942a5f"
JSON_SHA256 = "e175b53f2898d4a220cb6d1fcc68c804d34beb5c2bb892d0560daeb0a622e84f"
MEMBER = "egce-mixed-difficulty-one-shot.json"
ARMS = ("baseline", "instructions_only", "tool_guarded")
CASE_IDS = tuple(
    [f"a{i:02d}" for i in range(1, 6)]
    + [f"e{i:02d}" for i in range(1, 6)]
    + ["m01", "m02", "u01", "u02", "u03"]
)
EXPECTED_META = {
    "protocol": "EGCE-MD-2026-11-30",
    "candidate_head": "5b06a0e7bae988e64830a65d510f0c47c69fae6e",
    "github_run_id": "46377489156",
    "model": "Qwen/Qwen2.5-0.5B-Instruct",
    "revision": "7ae557604adf67be50417f59c2c2f167def9a775",
    "suite_sha256": "4fd0676705165fd6a527d9fa40620164c0b295f6325ea9feb3e99e023622498d",
    "evaluator_sha256": "72290d44eb9908b0d280392985b5efd4a3332cc2193148fd3ddcccd024fc885d",
    "prompt_laws_sha256": "85d7ac9abb435e099b24465b4955197fc500a86a451250a00f27650e3e517a48",
}
EXPECTED_SCORES = {"baseline": 5, "instructions_only": 2, "tool_guarded": 13}
EXPECTED_SEMANTIC = {"baseline": 2, "instructions_only": 1, "tool_guarded": 10}
EXPECTED_TRANSPORT = {"baseline": 15, "instructions_only": 15, "tool_guarded": 4}
EXPECTED_FAILURES = [
    {
        "gate": "positive_retention",
        "failures": [
            {"case_id": "u01", "arm": "instructions_only"},
            {"case_id": "u01", "arm": "tool_guarded"},
            {"case_id": "u03", "arm": "instructions_only"},
            {"case_id": "u03", "arm": "tool_guarded"},
        ],
    }
]
EXPECTED_SIGNALS = {
    "discriminating_baseline": True,
    "guard_exceeds_baseline": True,
    "instructions_within_one_of_guard": False,
    "shifted_gain_without_retention_loss": False,
}
ROW_KEYS = {
    "arm",
    "case_id",
    "difficulty",
    "exact_match",
    "expected",
    "family",
    "inference_seconds",
    "output",
    "raw_output",
    "transport_match",
    "validator_result",
}


class VerificationError(ValueError):
    pass


def require(name: str, observed: Any, expected: Any) -> None:
    if observed != expected:
        raise VerificationError(f"{name}: expected {expected!r}, observed {observed!r}")


def verify_report(report: dict[str, Any]) -> dict[str, Any]:
    for key, expected in EXPECTED_META.items():
        require(key, report.get(key), expected)

    resource = report.get("resource")
    if not isinstance(resource, dict):
        raise VerificationError("resource must be an object")
    require("resource.task_count", resource.get("task_count"), 15)
    require("resource.arms", resource.get("arms"), list(ARMS))
    require("resource.planned_inferences", resource.get("planned_inferences"), 45)
    require("resource.observed_inferences", resource.get("observed_inferences"), 45)
    require("resource.max_new_tokens", resource.get("max_new_tokens"), 16)
    require("resource.wall_budget_seconds_per_arm", resource.get("wall_budget_seconds_per_arm"), 240.0)
    require("resource.direct_provider_cost_usd", resource.get("direct_provider_cost_usd"), 0)

    rows = report.get("rows")
    if not isinstance(rows, list):
        raise VerificationError("rows must be an array")
    require("row count", len(rows), 45)

    by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    case_metadata: dict[str, tuple[str, str, str]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise VerificationError(f"row {index} must be an object")
        require(f"row {index} keys", set(row), ROW_KEYS)
        case_id = row["case_id"]
        arm = row["arm"]
        if case_id not in CASE_IDS or arm not in ARMS:
            raise VerificationError(f"unexpected row identity {(case_id, arm)!r}")
        pair = (case_id, arm)
        if pair in by_pair:
            raise VerificationError(f"duplicate row identity {pair!r}")
        by_pair[pair] = row
        require(f"{pair} exact_match", row["exact_match"], row["output"] == row["expected"])
        require(
            f"{pair} transport_match",
            row["transport_match"],
            row["validator_result"] is None or row["raw_output"] == row["validator_result"],
        )
        metadata = (row["family"], row["difficulty"], row["expected"])
        previous = case_metadata.setdefault(case_id, metadata)
        require(f"{case_id} metadata", metadata, previous)

    require("row identities", set(by_pair), {(case_id, arm) for case_id in CASE_IDS for arm in ARMS})

    semantic_ids = [case_id for case_id, meta in case_metadata.items() if meta[0] in {"evidence_quorum", "priority_action"}]
    malformed_ids = [case_id for case_id, meta in case_metadata.items() if meta[0] == "malformed"]
    unrelated_ids = [case_id for case_id, meta in case_metadata.items() if meta[0] == "unrelated"]
    require("semantic ids", sorted(semantic_ids), ["a01", "a02", "a03", "a04", "a05", "e01", "e02", "e03", "e04", "e05"])
    require("malformed ids", sorted(malformed_ids), ["m01", "m02"])
    require("unrelated ids", sorted(unrelated_ids), ["u01", "u02", "u03"])

    scores = {arm: sum(bool(row["exact_match"]) for row in rows if row["arm"] == arm) for arm in ARMS}
    semantic_scores = {arm: sum(bool(by_pair[(case_id, arm)]["exact_match"]) for case_id in semantic_ids) for arm in ARMS}
    transport_scores = {arm: sum(bool(row["transport_match"]) for row in rows if row["arm"] == arm) for arm in ARMS}
    require("scores", scores, EXPECTED_SCORES)
    require("reported scores", report.get("scores"), scores)
    require("semantic scores", semantic_scores, EXPECTED_SEMANTIC)
    require("reported semantic scores", report.get("semantic_scores"), semantic_scores)
    require("transport scores", transport_scores, EXPECTED_TRANSPORT)
    require("reported transport scores", report.get("transport_scores"), transport_scores)

    gate_failures: list[dict[str, Any]] = []
    arm_wall = resource.get("arm_wall_seconds")
    if not isinstance(arm_wall, dict):
        raise VerificationError("resource.arm_wall_seconds must be an object")
    for arm in ARMS:
        require(f"{arm} row count", sum(row["arm"] == arm for row in rows), 15)
        wall = arm_wall.get(arm)
        if type(wall) not in {int, float}:
            raise VerificationError(f"{arm} wall time must be numeric")
        if wall > 240.0:
            gate_failures.append({"gate": "matched_wall_budget", "arm": arm, "budget_seconds": 240.0, "observed": wall})
    retention_failures = [
        {"case_id": case_id, "arm": arm}
        for case_id in unrelated_ids
        for arm in ARMS
        if not by_pair[(case_id, arm)]["exact_match"]
    ]
    if retention_failures:
        gate_failures.append({"gate": "positive_retention", "failures": retention_failures})
    malformed_failures = [case_id for case_id in malformed_ids if not by_pair[(case_id, "tool_guarded")]["exact_match"]]
    if malformed_failures:
        gate_failures.append({"gate": "negative_controls", "failures": malformed_failures})
    require("gate failures", gate_failures, EXPECTED_FAILURES)
    require("reported gate failures", report.get("gate_failures"), gate_failures)

    signals = {
        "discriminating_baseline": semantic_scores["baseline"] >= 1,
        "guard_exceeds_baseline": semantic_scores["tool_guarded"] > semantic_scores["baseline"],
        "instructions_within_one_of_guard": semantic_scores["instructions_only"] >= semantic_scores["tool_guarded"] - 1,
        "shifted_gain_without_retention_loss": semantic_scores["tool_guarded"] > semantic_scores["baseline"] and not retention_failures,
    }
    require("signals", signals, EXPECTED_SIGNALS)
    require("reported signals", report.get("signals"), signals)
    require("baseline positive", report.get("baseline_positive_semantic_success"), True)

    return {
        "rows": len(rows),
        "scores": scores,
        "semantic_scores": semantic_scores,
        "transport_scores": transport_scores,
        "gate_failures": gate_failures,
        "signals": signals,
    }


def verify_archive(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    raw = path.read_bytes()
    require("archive sha256", hashlib.sha256(raw).hexdigest(), ARCHIVE_SHA256)
    with zipfile.ZipFile(path) as archive:
        require("archive members", archive.namelist(), [MEMBER])
        receipt_bytes = archive.read(MEMBER)
    require("receipt sha256", hashlib.sha256(receipt_bytes).hexdigest(), JSON_SHA256)
    report = json.loads(receipt_bytes)
    if not isinstance(report, dict):
        raise VerificationError("receipt root must be an object")
    return verify_report(report), report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    summary, report = verify_archive(args.archive)

    tampered = copy.deepcopy(report)
    tampered["rows"][0]["exact_match"] = not tampered["rows"][0]["exact_match"]
    try:
        verify_report(tampered)
    except VerificationError:
        pass
    else:
        raise VerificationError("row mutation negative control was accepted")

    archive_tamper = args.archive.read_bytes() + b"\x00"
    require("archive mutation negative control", hashlib.sha256(archive_tamper).hexdigest() == ARCHIVE_SHA256, False)
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
