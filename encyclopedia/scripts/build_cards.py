#!/usr/bin/env python3
"""Build Russian cards from raw public descriptions. Resumable upstream of this step."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import extract
from translate import cyr_ratio, save_cache, title_en, title_ru, to_ru

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "videos.jsonl"
CARDS = ROOT / "src" / "data" / "cards.json"
CONDITIONS = ROOT / "src" / "data" / "conditions.json"
PROOF = ROOT / "data" / "sample" / "filter-proof.json"
REPORT = ROOT / "data" / "filter-report.json"

UK_LETTERS = re.compile(r"[іїєґІЇЄҐ]")


def richness(row: dict) -> int:
    score = len(row["steps"]) * 3 + len(row["foods"]) * 2 + len(row["supplements"]) * 2
    if row.get("publishedAt"):
        score += 1
    if "русская озвучка" in row["title"].lower():
        score -= 4
    return score


def retell_list(items: list[str], limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = to_ru(item)
        text = text.strip(" -–—•")
        if len(text) < 2:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= limit:
            break
    return out


def summary(kind: str, title: str, foods: list[str], supplements: list[str]) -> str:
    lead = {
        "recipe": "Рецепт с количествами и коротким способом приготовления.",
        "protocol": "Режим с дозами или расписанием.",
        "recommendation": "Конкретные ориентиры по еде, добавкам или режиму.",
    }[kind]
    joiner = " " if title.endswith((".", "!", "?")) else ". "
    bits = foods[:5] or supplements[:4]
    if bits:
        label = "Состав" if kind == "recipe" else "В фокусе"
        return f"{title}{joiner}{lead} {label}: {', '.join(bits)}."
    return f"{title}{joiner}{lead}"


def load_rows() -> list[dict]:
    rows = []
    for line in RAW.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def main() -> None:
    rows = load_rows()
    descriptions = {row["id"]: row.get("description") or "" for row in rows}
    decisions = [extract.analyze(row) for row in rows]
    kept = [row for row in decisions if row["keep"]]
    dropped = [row for row in decisions if not row["keep"]]

    def description_words(video_id: str) -> set[str]:
        text = extract.public_description(descriptions.get(video_id, "")).lower().replace("ё", "е")
        return set(re.findall(r"[a-zа-я0-9]{4,}", text))

    def same_upload(left: dict, right: dict) -> bool:
        """True when two kept videos are the same upload, not two topics that share a title."""
        left_words = description_words(left["id"])
        right_words = description_words(right["id"])
        if len(left_words) < 30 or len(right_words) < 30:
            return extract.norm_title(left["title"]) == extract.norm_title(right["title"])
        overlap = len(left_words & right_words) / min(len(left_words), len(right_words))
        return overlap >= 0.9

    best: dict[str, dict] = {}
    duplicate_drops: list[dict] = []
    for row in kept:
        key = extract.norm_title(row["title"])
        prev = best.get(key)
        if prev is not None and not same_upload(prev, row):
            key = f"{key} {row['id']}"
            prev = None
        if prev is None:
            best[key] = row
            continue
        if richness(row) > richness(prev):
            duplicate_drops.append(
                {"dropped": prev["id"], "kept": row["id"], "reason": "same-title"}
            )
            best[key] = row
        else:
            duplicate_drops.append(
                {"dropped": row["id"], "kept": prev["id"], "reason": "same-title"}
            )

    cards = []
    for row in best.values():
        foods = retell_list(row["foods"], 16)
        supplements = retell_list(row["supplements"], 8)
        steps = retell_list(row["steps"], 12)
        ru_title = title_ru(row["title"])
        card = {
            "id": row["id"],
            "titleRu": ru_title,
            "summaryRu": summary(row["kind"], ru_title, foods, supplements),
            "description": extract.public_description(descriptions.get(row["id"], "")),
            "kind": row["kind"],
            "foods": foods,
            "supplements": supplements,
            "steps": steps,
            "conditions": row["conditions"],
            "bodyParts": row["bodyParts"],
            "titleEn": title_en(row["title"]),
            "publishedAt": row.get("publishedAt") or "",
            "url": row["url"],
        }
        cards.append(card)

    save_cache()
    cards.sort(key=lambda card: (card["publishedAt"], card["titleRu"]), reverse=True)

    def description_key(text: str) -> str:
        folded = text.lower().replace("ё", "е")
        return re.sub(r"\s+", " ", folded).strip()

    unique_cards = []
    seen_ids: set[str] = set()
    seen_descriptions: dict[str, str] = {}
    for card in cards:
        if card["id"] in seen_ids:
            duplicate_drops.append(
                {"dropped": card["id"], "kept": card["id"], "reason": "same-id"}
            )
            continue
        seen_ids.add(card["id"])
        key = description_key(card["description"])
        if len(key) >= 180 and key in seen_descriptions:
            duplicate_drops.append(
                {
                    "dropped": card["id"],
                    "kept": seen_descriptions[key],
                    "reason": "same-description",
                }
            )
            continue
        if len(key) >= 180:
            seen_descriptions[key] = card["id"]
        unique_cards.append(card)
    cards = unique_cards
    used = {cid for card in cards for cid in card["conditions"]}
    conditions = [
        {
            "id": cid,
            "nameRu": extract.CONDITION_NAME[cid],
            "bodyParts": extract.CONDITION_ALLOW[cid],
        }
        for cid in extract.CONDITION_NAME
        if cid in used
    ]
    conditions.sort(key=lambda item: item["nameRu"])

    CARDS.write_text(json.dumps(cards, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    CONDITIONS.write_text(
        json.dumps(conditions, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    def proof_item(row: dict) -> dict:
        return {
            "id": row["id"],
            "title": row["title"],
            "keep": row["keep"],
            "reason": row["reason"],
            "kind": row.get("kind"),
            "excerpt": (row.get("cleaned") or "")[:420],
        }

    keeps_by_kind = {}
    for row in best.values():
        keeps_by_kind.setdefault(row["kind"], row)
    drops_by_reason = {}
    for row in dropped:
        drops_by_reason.setdefault(row["reason"], row)
    proof = {
        "channel": "https://www.youtube.com/@DrEricBerg",
        "note": "Short excerpts of public descriptions used to check the filter. Not published as pages.",
        "kept": [proof_item(keeps_by_kind[k]) for k in ("recipe", "protocol", "recommendation") if k in keeps_by_kind],
        "dropped": [proof_item(row) for row in list(drops_by_reason.values())[:4]],
    }
    PROOF.parent.mkdir(parents=True, exist_ok=True)
    PROOF.write_text(json.dumps(proof, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    reasons = Counter(row["reason"] for row in dropped)
    kinds = Counter(card["kind"] for card in cards)
    ukrainian = []
    latin_titles = []
    for card in cards:
        blob = " ".join(
            [card["titleRu"], card["summaryRu"], *card["foods"], *card["supplements"], *card["steps"]]
        )
        if UK_LETTERS.search(blob):
            ukrainian.append(card["id"])
        if cyr_ratio(card["titleRu"]) < 0.5:
            latin_titles.append(card["titleRu"])
    report = {
        "channel": "https://www.youtube.com/@DrEricBerg",
        "indexed": len(rows),
        "kept": len(cards),
        "byKind": dict(kinds),
        "dropped": dict(reasons),
        "conditions": len(conditions),
        "cardsWithUkrainianLetters": len(ukrainian),
        "titlesStillMostlyLatin": len(latin_titles),
        "duplicatesRemoved": len(duplicate_drops),
        "duplicates": duplicate_drops,
    }
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("ukrainian letter cards", ukrainian[:12])
    print("latin titles", latin_titles[:20])


if __name__ == "__main__":
    main()
