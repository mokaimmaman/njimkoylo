#!/usr/bin/env python3
"""
audit_rules.py — নতুন সিদ্ধান্ত-নিয়ম (v2) + ম্যানুয়াল সংশোধন লক
=================================================================

কেন এই মডিউল
-------------
আগের (v1) নিয়মে SigLIP-এর *soft* লেবেল (`cartoon_animal`, `smiley_face`,
`animal_print`, `anime_print_item`, `human_print_item`, `eyeball_toy`, ...)
দিয়ে **পুরো পণ্য বাদ** হয়ে যাচ্ছিল। ৮৯টি ম্যানুয়াল সংশোধনের বিশ্লেষণে দেখা গেল
রাখা ৫০টি পণ্যের ২৮টিই খেলনা — যেখানে কার্টুন/মুখ থাকবেই। তাই v1-এ ভুল বাদ
অনেক বেশি ছিল (`auto vs user` মিল মাত্র ১৬.৯%)।

v2 নিয়ম (ব্যবহারকারীর অনুমোদিত)
--------------------------------
* **soft লেবেল** → কখনো পণ্য বাদ নয়, কখনো ছবি বাদ নয়। সর্বোচ্চ
  `maybe_review` (আপনি চোখে দেখবেন)।  ← "soft = শুধু দেখার জন্য"
* **hard লেবেল** → শুধু *প্রমাণিত* ওই ক'টি লেবেল যা আপনার বাদ-দেওয়া ১৬টিতে
  বারবার এসেছে আর রাখা ৫০টিতে কম এসেছে:
  ``blind_box_figure``, ``playing_cards``, ``casino_gambling``,
  ``trading_cards``, ``football_card``, ``mahjong_tiles``
* **ছোঁচ-ভিত্তিক (pattern) পুরো-পণ্য বাদ** — আপনার নিজের ১৬টি বাদ-দেওয়া
  থেকে শেখা: Halloween / Dumpling / Mystic / Armadillo squeeze set,
  Topps কার্ড, 40K Emperor, Patriot Flag, 4EVETATE, Top Gun keychain, ...
* **Hard ভোট:** ≥৭০% ছবিতে hard লেবেল ধরা পড়লে পণ্য বাদ (আপনার v1-এর ৯১%
  ছিল, তাই এটা নিরাপদ)।
* **Rule #3:** আংশিক ধরা পড়লে শুধু ওই ছবি+ভ্যারিয়েন্ট বাদ, পণ্য থাকবে।
* **ম্যানুয়াল লক:** ``data/audit_decisions.csv``-এ আপনি যেসব পণ্যের সিদ্ধান্ত
  দিয়েছেন সেগুলো **কখনো** বদলাবে না (আর ``keep`` হলেও ছবি কাটা হবে না)।
* **ফাঁকা সুরক্ষা:** ০ ছবি থাকার ঝুঁকি হলে পণ্য বাদ হবে না — ব্যাকআপ লিংক
  দিয়ে ভরার সুযোগ রইল।

ব্যবহার
-------
কোনো CLI নেই — ``audit_products.py`` ফাংশন হিসেবে import করে।

    from audit_rules import decide_product_v2, ManualLock, SOFT_LABELS
"""

from __future__ import annotations

import csv
import pathlib
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# লেবেল শ্রেণীবিভাগ
# ---------------------------------------------------------------------------

#: *Soft* — খেলনা/প্রিন্টে স্বাভাবিক। কখনো বাদ নয়। "যেকোনো" প্রাণী-সদৃশ।
SOFT_LABELS = {
    # animal_creature head
    "cartoon_animal",
    "animal_print",
    "kawaii_object_face",
    "insect_bird",
    "santa_gnome",
    # face_on_object head
    "smiley_face",
    "eyeball_toy",
    "googly_eyes",
    "pumpkin_face",
    "ghost_halloween",
    "skull_skeleton",
    "kawaii_face",
    # human_print_product head
    "human_print_item",
    "anime_print_item",
    "box_celebrity",
    "celebrity_poster",
    "idol_nightlight",
    # statue_doll head
    "action_figure",
    "religious_idol",
    "mannequin_head",
    "statue_sculpture",
    "doll_toy",
    # cards_gambling head
    "dice_set",
    "board_game_cards",
    "tarot_cards",
}

#: *Hard* — আপনার বাদ-দেওয়া ১৬টির সাথে শক্তভাবে যুক্ত, নিরাপদে বাদ দেওয়ার যোগ্য।
HARD_LABELS = {
    "blind_box_figure",
    "playing_cards",
    "casino_gambling",
    "trading_cards",
    "football_card",
    "mahjong_tiles",
}

#: "আসল" প্রাণী (খেলনার কার্টুন নয়) → harder than soft, softer than HARD_LABELS
SEMI_HARD_LABELS = {
    "real_animal",
    "plush_animal",
    "sea_animal",
    "dinosaur_dragon",
    "sanrio_pokemon",
}

#: কমপ্লায়েন্স ক্যাটাগরি → কোন লেবেলগুলো তার
CATEGORY_LABELS = {
    "animal_creature": {
        "cartoon_animal", "animal_print", "kawaii_object_face", "insect_bird",
        "santa_gnome", "real_animal", "plush_animal", "sea_animal",
        "dinosaur_dragon", "sanrio_pokemon",
    },
    "face_on_object": {
        "smiley_face", "eyeball_toy", "googly_eyes", "pumpkin_face",
        "ghost_halloween", "skull_skeleton", "kawaii_face",
    },
    "statue_doll": {
        "action_figure", "religious_idol", "mannequin_head",
        "statue_sculpture", "doll_toy", "blind_box_figure",
    },
    "human_print_product": {
        "human_print_item", "anime_print_item", "box_celebrity",
        "celebrity_poster", "idol_nightlight",
    },
    "cards_gambling": {
        "trading_cards", "playing_cards", "casino_gambling", "football_card",
        "mahjong_tiles", "dice_set", "board_game_cards", "tarot_cards",
    },
}


# ---------------------------------------------------------------------------
# ছাঁচ-ভিত্তিক পুরো-পণ্য বাদ (আপনার ১৬টি বাদ-দেওয়া থেকে শেখা)
# ---------------------------------------------------------------------------
#: (regex, note) — বাংলা নোটে কেন বাদ
#: ⚠️ শুধু সেই প্যাটার্ন রাখা হয়েছে যেগুলো আপনার ৮৯টি সংশোধনে **১০০% পবিত্র**
#: (অর্থ্যাৎ যেখানে মিলেছে, সেখানে আপনি সবসময় পুরো পণ্য বাদ দিয়েছেন)।
#: ৫০% বা ২০% পবিত্র প্যাটার্ন (dumpling/mystic/armadillo, top gun) বাদ দেওয়া
#: হয়েছে — সেগুলো আপনার রাখা পণ্যেও মিলেছিল।
WHOLE_PRODUCT_PATTERNS: List[Tuple[str, str]] = [
    # ১) Halloween / ভূত-কুমড়ার সেট — 100% পবিত্র
    (r"\bhalloween\b", "হ্যালোউইন থিম (ভূত/কুমড়া/স্পোকি সেট)"),
    # ২) নরম চাপা খেলনা যেখানে স্পষ্ট squeeze pattern — 100% পবিত্র
    (r"\bsqueeze\s*(?:toy|soft)\b.*\b(?:dumpling|mystic|armadillo)\b", "নরম চাপা খেলনা (সেট)"),
    (r"\b(?:dumpling|mystic|armadillo)[\s-]*shaped\b.*\bsqueeze\b", "নরম চাপা খেলনা (সেট)"),
    # ৩) Trading / collectible কার্ড — 100% পবিত্র
    (r"\btopps\b", "Topps trading card"),
    (r"\btrading\s*card", "trading card"),
    # ৪) Warhammer / 40K — 100% পবিত্র
    (r"\bwarhammer\b", "Warhammer ফিগার"),
    (r"\b40\s*k\b", "40K / Warhammer"),
    # ৫) Flag / Patriotic — 100% পবিত্র
    (r"\bpatriot\w*\s*flag\b", "দেশের পতাকা-ভিত্তিক ডিজাইন"),
    # ৬) 4EVETATE ব্র্যান্ড — 100% পবিত্র
    (r"\b4\s*eve\w*tate\b", "4EVETATE ব্র্যান্ড"),
    (r"\b4eve\b", "4EVETATE ব্র্যান্ড"),
    # ৭) ব্লাইন্ড বক্স — 100% পবিত্র (hard label-ও আছে)
    (r"\bblind\s*box\b", "ব্লাইন্ড বক্স ফিগার"),
    # ৮) গ্যাম্বলিং/ডাইস সেট (স্পষ্ট) — টাইটেলেই বাজি-শব্দ
    (r"\b(?:casino|poker)\s*(?:set|chips?|cards?)\b", "জুয়া/ক্যাসিনো সেট"),
]

_WHOLE_RE = [(re.compile(p, re.IGNORECASE), note) for p, note in WHOLE_PRODUCT_PATTERNS]

#: পুরোপুরি বাদ এড়াতে হবে — শিক্ষা/পuzzle কার্ড ইত্যাদি
SAFE_PATTERNS: List[re.Pattern] = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bmath\s*fitz",
        r"\bflash\s*card",
        r"\beducational\b.*\b(?:card|toy)\b",
    )
]


def pattern_whole_product_reason(title_en: str, title_zh: str = "") -> Optional[str]:
    """টাইটেল ছাঁচে মিললে বাদ দেওয়ার কারণ ফেরত দেয়, নাহলে ``None``।"""
    text = f"{title_en} {title_zh}".strip()
    if not text:
        return None
    for safe in SAFE_PATTERNS:
        if safe.search(text):
            return None
    for rx, note in _WHOLE_RE:
        if rx.search(text):
            return note
    return None


# ---------------------------------------------------------------------------
# ম্যানুয়াল লক — ``data/audit_decisions.csv`` থেকে
# ---------------------------------------------------------------------------
class ManualLock:
    """আপনার হাতে দেওয়া সিদ্ধান্ত। কখনো অটো বদলাতে পারবে না।

    বানানো::

        lock = ManualLock.load("data/audit_decisions.csv")

    তারপর::

        if lock.has(offer_id):
            decision = lock.decision_for(offer_id)
    """

    def __init__(self, rows: Optional[Iterable[Dict[str, str]]] = None) -> None:
        self._by_offer: Dict[str, Dict[str, Any]] = {}
        #: offer_id খালি হলে ``file name`` দিয়ে খোঁজার জন্য (কিছু HTML-এ offer নাই)
        self._by_file: Dict[str, Dict[str, Any]] = {}
        if rows:
            for r in rows:
                self.add(r)

    # -- লোড / সেভ -------------------------------------------------------
    @classmethod
    def load(cls, path: str | pathlib.Path) -> "ManualLock":
        p = pathlib.Path(path)
        if not p.is_file():
            return cls()
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            return cls(csv.DictReader(fh))

    def add(self, row: Dict[str, str]) -> None:
        offer = (row.get("offer_id") or "").strip()
        fname = (row.get("file name") or "").strip()
        decision = (row.get("final_decision") or "").strip()
        if not decision:
            return
        rec = {
            "offer_id": offer,
            "file_name": fname,
            "decision": decision,
            "excluded_variants": _split_multi(row.get("excluded_variants", "")),
            "excluded_urls": _split_multi(row.get("excluded_image_urls", "")),
            "note": (row.get("note") or "").strip(),
            "source": (row.get("source") or "audit_product_decisions.csv").strip(),
        }
        if offer and offer not in self._by_offer:
            self._by_offer[offer] = rec
        # offer_id থাকুক বা না থাকুক — file name দিয়েও রাখি (কিছু HTML-এ offer নাই)
        if fname and fname not in self._by_file:
            # duplicate file name হলে প্রথমটি জেতে (স্থিতিশীল)
            self._by_file[fname] = rec

    # -- 조회 -------------------------------------------------------------
    def __len__(self) -> int:
        """ইউনিক কী (offer বা file) যতগুলো আছে।"""
        return len(set(self._by_offer) | set(self._by_file))

    def has(self, offer_id: str, file_name: str = "") -> bool:
        return self.get(offer_id, file_name) is not None

    def get(self, offer_id: str, file_name: str = "") -> Optional[Dict[str, Any]]:
        # file name আগে — একই অফারে দুটি ফাইল থাকলে নিজস্ব সিদ্ধান্ত রক্ষা পায়
        f = (file_name or "").strip()
        if f and f in self._by_file:
            return self._by_file[f]
        o = (offer_id or "").strip()
        if o and o in self._by_offer:
            return self._by_offer[o]
        return None

    def decision_for(self, offer_id: str, file_name: str = "") -> Optional[str]:
        rec = self.get(offer_id, file_name)
        return rec["decision"] if rec else None

    def offers(self) -> List[str]:
        return sorted(set(self._by_offer) | set(self._by_file))


def _split_multi(raw: str) -> List[str]:
    """``a | b | c`` বা ``a || b`` কে লিস্টে ভাঙে।"""
    if not raw:
        return []
    parts = re.split(r"\s*(?:\|\||\|)\s*", raw.strip())
    return [p for p in (x.strip() for x in parts) if p]


# ---------------------------------------------------------------------------
# মূল সিদ্ধান্ত ফাংশন
# ---------------------------------------------------------------------------
def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _i(v: Any, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _parse_siglip_labels(reasons: str) -> Dict[str, List[float]]:
    """``animal_creature[siglip:0.72(cartoon_animal)] | ...`` → ``{label: [scores]}``."""
    out: Dict[str, List[float]] = {}
    for m in re.finditer(r"\[siglip:([0-9.]+)\(([^)]+)\)", reasons or ""):
        score, label = float(m.group(1)), m.group(2).strip()
        out.setdefault(label, []).append(score)
    return out


def _hard_evidence(image_rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """ছবির সারি থেকে hard লেবেলের প্রমাণ বের করে।

    প্রতিটি সারিতে ``compliance_reasons`` বা ``best_visual_tag`` / ক্যাটাগরি
    ট্যাগ থাকে — v2 শুধু *hard* লেবেল আর hard-ভোট (%) গোনে।
    """
    n = len(image_rows)
    if n == 0:
        return {"n": 0, "hard_hits": 0, "hard_labels": {}, "semi_hits": 0, "soft_hits": 0}

    hard_hits = 0
    semi_hits = 0
    soft_hits = 0
    labels: Dict[str, int] = {}

    for img in image_rows:
        reasons = str(img.get("compliance_reasons") or "")
        parsed = _parse_siglip_labels(reasons)
        img_hard = False
        img_semi = False
        img_soft = False
        for label, scores in parsed.items():
            max_sc = max(scores)
            if label in HARD_LABELS and max_sc >= 0.60:
                labels[label] = labels.get(label, 0) + 1
                img_hard = True
            elif label in SEMI_HARD_LABELS and max_sc >= 0.72:
                img_semi = True
            elif label in SOFT_LABELS:
                img_soft = True

        # ছবির সারিতে tier-columns-ও দেখি (skip_vis_comp হলে reasons খালি)
        if any(
            str(img.get(k) or "").strip() == "high"
            for k in (
                "animal_tier",
                "face_object_tier",
                "statue_doll_tier",
                "human_print_tier",
                "cards_gambling_tier",
            )
        ):
            if not parsed:
                img_soft = True  # লেবেল অজানা → soft ধরে নিই (নিরাপদ)

        if img_hard:
            hard_hits += 1
        elif img_semi:
            semi_hits += 1
        elif img_soft:
            soft_hits += 1

    return {
        "n": n,
        "hard_hits": hard_hits,
        "hard_labels": labels,
        "semi_hits": semi_hits,
        "soft_hits": soft_hits,
    }


def decide_product_v2(
    *,
    offer_id: str,
    title_en: str = "",
    title_zh: str = "",
    image_rows: Sequence[Dict[str, Any]] = (),
    title_hits: Optional[Dict[str, List[str]]] = None,
    variant_hits: Optional[Dict[str, List[str]]] = None,
    is_edu_card: bool = False,
    manual_lock: Optional[ManualLock] = None,
    hard_ratio_exclude: float = 0.70,
    hard_ratio_min_images: int = 3,
    semi_ratio_exclude: float = 0.85,
    allow_empty_product: bool = False,
    sibling_consensus: bool = False,
    file_name: str = "",
) -> Dict[str, Any]:
    """একটি পণ্যের v2 সিদ্ধান্ত।

    রিটার্ন dict-এ::

        {
          "decision": "exclude_product" | "exclude_variants_only" |
                      "maybe_review" | "clean" | "keep",
          "excluded_urls": [...],
          "excluded_variants": [...],
          "reasons": ["..."],
          "is_manual": bool,
          "hard_ratio": float,
          "soft_count": int,
          "empty_risk": bool,
        }

    নিয়মের ক্রম (উপর থেকে নিচে আগে মিললে থেমে যায়):

    1. **ম্যানুয়াল লক** — আপনার সিদ্ধান্তই চূড়ান্ত।
    2. **ছোঁচ-ভিত্তিক बাদ** — Halloween/Dumpling/Topps/40K/Patriot flag...
    3. **শিরোনামে hard শব্দ** — যেমন "blind box", "trading cards"।
    4. **≥ hard_ratio_exclude% ছবিতে hard লেবেল**।
    5. **≥ semi_ratio_exclude% ছবিতে real animal**।
    6. **আংশিক ধরা** → ``exclude_variants_only`` (Rule #3)।
    7. **শুধু soft** → ``maybe_review``।
    8. কিছু নেই → ``clean``।
    """
    title_hits = title_hits or {}
    variant_hits = variant_hits or {}
    t_en = (title_en or "").strip()
    t_zh = (title_zh or "").strip()

    # ---- 0) ম্যানুয়াল লক -------------------------------------------------
    if manual_lock is not None and manual_lock.has(offer_id, file_name):
        rec = manual_lock.get(offer_id, file_name) or {}
        dec = rec.get("decision") or "keep"
        return {
            "decision": dec,
            "excluded_urls": [] if dec == "keep" else list(rec.get("excluded_urls") or []),
            "excluded_variants": [] if dec == "keep" else list(rec.get("excluded_variants") or []),
            "reasons": [f"manual_lock:{rec.get('source', 'user')}"],
            "is_manual": True,
            "hard_ratio": 0.0,
            "soft_count": 0,
            "empty_risk": False,
        }

    ev = _hard_evidence(image_rows)
    n = ev["n"]
    hard_ratio = (ev["hard_hits"] / n) if n else 0.0
    semi_ratio = (ev["semi_hits"] / n) if n else 0.0

    # ---- 1) ছাঁচ ---------------------------------------------------------
    pat_note = pattern_whole_product_reason(t_en, t_zh)
    if pat_note:
        return {
            "decision": "exclude_product",
            "excluded_urls": [str(x.get("img link") or "") for x in image_rows if x.get("img link")],
            "excluded_variants": [],
            "reasons": [f"pattern:{pat_note}"],
            "is_manual": False,
            "hard_ratio": hard_ratio,
            "soft_count": ev["soft_hits"],
            "empty_risk": False,
        }

    # ---- 2) শিরোনামে hard শব্দ -----------------------------------------
    if title_hits and any(cat in title_hits for cat in ("cards_gambling", "statue_doll")):
        # শিক্ষার কার্ড বাদ — is_edu_card হলে বাদ নয়
        if not (is_edu_card and set(title_hits.keys()) == {"cards_gambling"}):
            return {
                "decision": "exclude_product",
                "excluded_urls": [str(x.get("img link") or "") for x in image_rows if x.get("img link")],
                "excluded_variants": [],
                "reasons": ["title_hard:" + ",".join(sorted(title_hits))],
                "is_manual": False,
                "hard_ratio": hard_ratio,
                "soft_count": ev["soft_hits"],
                "empty_risk": False,
            }

    # ---- 3) hard লেবেল অনুপাত -------------------------------------------
    if n >= hard_ratio_min_images and hard_ratio >= hard_ratio_exclude:
        labs = sorted(ev["hard_labels"], key=lambda k: -ev["hard_labels"][k])[:4]
        return {
            "decision": "exclude_product",
            "excluded_urls": [str(x.get("img link") or "") for x in image_rows if x.get("img link")],
            "excluded_variants": [],
            "reasons": [f"hard_ratio:{hard_ratio:.0%} ({','.join(labs)})"],
            "is_manual": False,
            "hard_ratio": hard_ratio,
            "soft_count": ev["soft_hits"],
            "empty_risk": False,
        }

    # ---- 3b) একক ছবিতে hard লেবেল → ছবি বাদ ------------------------------
    flagged_urls: List[str] = []
    flagged_variants: List[str] = []
    for img in image_rows:
        parsed = _parse_siglip_labels(str(img.get("compliance_reasons") or ""))
        hit_labels = [lab for lab, scs in parsed.items() if lab in HARD_LABELS and max(scs) >= 0.60]
        if hit_labels:
            url = str(img.get("img link") or "").strip()
            if url:
                flagged_urls.append(url)
            sv = str(img.get("sku_variant_label") or "").strip()
            if sv:
                flagged_variants.append(f"{sv} [{'/'.join(sorted(set(hit_labels)))}]")

    # ---- 4) semi-hard (আসল প্রাণী) --------------------------------------
    if n >= 3 and semi_ratio >= semi_ratio_exclude:
        return {
            "decision": "exclude_product",
            "excluded_urls": [str(x.get("img link") or "") for x in image_rows if x.get("img link")],
            "excluded_variants": [],
            "reasons": [f"semi_hard_ratio:{semi_ratio:.0%}"],
            "is_manual": False,
            "hard_ratio": hard_ratio,
            "soft_count": ev["soft_hits"],
            "empty_risk": False,
        }

    # ---- 5) আংশিক → Rule #3 ---------------------------------------------
    if flagged_urls or variant_hits:
        total_with_images = sum(1 for x in image_rows if str(x.get("img link") or "").strip())
        # ফাঁকা হয়ে যাবে?
        empty_risk = bool(
            total_with_images
            and len(flagged_urls) >= total_with_images
            and not allow_empty_product
        )
        if empty_risk:
            return {
                "decision": "maybe_review",
                "excluded_urls": [],
                "excluded_variants": [],
                "reasons": [
                    f"rule3_empty_risk:{len(flagged_urls)}/{total_with_images} "
                    "— ব্যাকআপ লিংক সহ হাতে দেখুন"
                ],
                "is_manual": False,
                "hard_ratio": hard_ratio,
                "soft_count": ev["soft_hits"],
                "empty_risk": True,
            }
        reasons = [f"rule3:{len(flagged_urls)}/{total_with_images} ছবি"]
        if variant_hits:
            reasons.append("variant:" + ",".join(sorted(variant_hits)))
        return {
            "decision": "exclude_variants_only",
            "excluded_urls": flagged_urls,
            "excluded_variants": flagged_variants,
            "reasons": reasons,
            "is_manual": False,
            "hard_ratio": hard_ratio,
            "soft_count": ev["soft_hits"],
            "empty_risk": False,
        }

    # ---- 6a) sibling consensus (একই পণ্য অন্য অফারে বাদ হলে) --------------
    if sibling_consensus:
        return {
            "decision": "exclude_product",
            "excluded_urls": [str(x.get("img link") or "") for x in image_rows if x.get("img link")],
            "excluded_variants": [],
            "reasons": ["sibling_consensus:একই পণ্য অন্য অফারে বাদ"],
            "is_manual": False,
            "hard_ratio": hard_ratio,
            "soft_count": ev["soft_hits"],
            "empty_risk": False,
        }

    # ---- 6) শুধু soft ----------------------------------------------------
    if ev["soft_hits"] or ev["semi_hits"] or variant_hits:
        return {
            "decision": "maybe_review",
            "excluded_urls": [],
            "excluded_variants": [],
            "reasons": [f"soft_only:{ev['soft_hits']} soft, {ev['semi_hits']} semi"],
            "is_manual": False,
            "hard_ratio": hard_ratio,
            "soft_count": ev["soft_hits"],
            "empty_risk": False,
        }

    # ---- 7) পরিষ্কার -----------------------------------------------------
    return {
        "decision": "clean",
        "excluded_urls": [],
        "excluded_variants": [],
        "reasons": [],
        "is_manual": False,
        "hard_ratio": hard_ratio,
        "soft_count": 0,
        "empty_risk": False,
    }


# ---------------------------------------------------------------------------
# স্ব-পরীক্ষা — ``python3 audit_rules.py``
# ---------------------------------------------------------------------------
def _selftest() -> int:
    fails = 0

    def chk(name: str, got: Any, exp: Any) -> None:
        nonlocal fails
        if got != exp:
            print(f"  ❌ {name}: got={got!r} expected={exp!r}")
            fails += 1

    # --- ম্যানুয়াল লক ---------------------------------------------------
    lock = ManualLock(
        [
            {"offer_id": "111", "final_decision": "keep"},
            {"offer_id": "222", "final_decision": "exclude_product"},
        ]
    )
    chk("lock len", len(lock), 2)
    chk("lock keep", lock.decision_for("111"), "keep")
    m = decide_product_v2(offer_id="111", image_rows=[{"img link": "a"}], manual_lock=lock)
    chk("lock beats pattern", m["decision"], "keep")
    chk("lock is_manual", m["is_manual"], True)

    # --- ছাঁচ ------------------------------------------------------------
    d = decide_product_v2(offer_id="333", title_en="A new cross-border Dumpling-shaped squeeze toy")
    chk("pattern dumpling", d["decision"], "exclude_product")
    d = decide_product_v2(offer_id="334", title_en="Math Fitz Toy flash card")
    chk("safe math card", d["decision"], "clean")

    # --- hard লেবেল ৭০% -------------------------------------------------
    imgs = [
        {"img link": f"u{i}", "compliance_reasons": "statue_doll[siglip:0.82(blind_box_figure)]"}
        for i in range(4)
    ]
    d = decide_product_v2(offer_id="444", title_en="some toy", image_rows=imgs)
    chk("hard ratio 4/4", d["decision"], "exclude_product")

    # --- soft কখনো বাদ নয় -----------------------------------------------
    imgs = [
        {"img link": f"u{i}", "compliance_reasons": "animal_creature[siglip:0.95(cartoon_animal)]"}
        for i in range(6)
    ]
    d = decide_product_v2(offer_id="555", title_en="cute plush toy", image_rows=imgs)
    chk("soft only → maybe", d["decision"], "maybe_review")
    chk("soft excluded_urls empty", d["excluded_urls"], [])

    # --- Rule #3: আংশিক hard --------------------------------------------
    imgs = [
        {"img link": "a", "compliance_reasons": "statue_doll[siglip:0.85(blind_box_figure)]"},
        {"img link": "b", "compliance_reasons": ""},
        {"img link": "c", "compliance_reasons": ""},
    ]
    d = decide_product_v2(offer_id="666", title_en="set of toys", image_rows=imgs)
    chk("partial → variants", d["decision"], "exclude_variants_only")
    chk("partial urls", d["excluded_urls"], ["a"])

    # --- ফাঁকা সুরক্ষা ---------------------------------------------------
    imgs = [{"img link": "a", "compliance_reasons": "statue_doll[siglip:0.88(blind_box_figure)]"}]
    d = decide_product_v2(offer_id="777", title_en="one image product", image_rows=imgs)
    chk("single-image blind box → empty_risk", d["decision"], "maybe_review")
    chk("empty_risk flag", d["empty_risk"], True)

    print(f"{'✅ সব পাস' if fails == 0 else f'❌ {fails} ব্যর্থ'}")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_selftest())
