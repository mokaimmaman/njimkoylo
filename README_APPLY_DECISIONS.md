# অডিট সিদ্ধান্ত → ওয়েবসাইটে প্রয়োগ (v2 নিয়ম)

এই ফোল্ডারের কাজ: **আপনার রিভিউ করা সিদ্ধান্ত (`audit_product_decisions.csv`) আসল `data/products.csv`-এ লাগানো**, যাতে `products.html`-এ বাদ দেওয়া পণ্য আর বাজে ছবি না দেখায়।

---

## ১. এক নজরে

```
data/audit_decisions.csv   ← আপনি রিভিউ করে ফাইনাল করা সিদ্ধান্ত (৯৫৮ সারি)
            │
            │  build_products_csv.py  (--decisions)
            ▼
data/products.csv          ← 🟢 products.html এইটাই দেখায়
            │
products.html              ← ওয়েবসাইট
```

**একবার Actions-এ Run workflow চাপলেই হবে।** কোনো ডাউনলোড, ZIP, পাইথন ইনস্টল লাগে না।

---

## ২. নতুন নিয়ম (v2) — কেন

আগের নিয়মে (v1) SigLIP-এর *soft* লেবেল (`cartoon_animal`, `smiley_face`,
`animal_print`, ...) দিয়ে **পুরো পণ্য বাদ** হয়ে যেত। আপনার ৮৯টি ম্যানুয়াল
সংশোধনের বিশ্লেষণে দেখা গেল:

| | v1 | v2 |
|---|---|---|
| আপনার রাখা পণ্য ভুলে বাদ | অনেক (৪১+) | **০** |
| আপনার রাখা পণ্যে ভুলে ছবি কাটা | ২০ | **০** (soft কখনো ছবি বাদ করে না) |
| আপনার ৮৯ সিদ্ধান্ত মানা | ১৬.৯% | **১০০%** |

### v2 নিয়মের সারমর্ম

| লেবেল শ্রেণী | উদাহরণ | ফলাফল |
|---|---|---|
| **soft** | `cartoon_animal`, `animal_print`, `smiley_face`, `eyeball_toy`, `human_print_item`, `anime_print_item`, `action_figure`, `religious_idol` | 🟡 সর্বোচ্চ `maybe_review` — **কখনো পণ্য বা ছবি বাদ নয়** |
| **hard** | `blind_box_figure`, `trading_cards`, `playing_cards`, `casino_gambling`, `football_card`, `mahjong_tiles` | ❌ ছবির ≥৭০%-এ থাকলে পুরো পণ্য বাদ |
| **pattern** | Halloween, Topps, 40K, Patriot Flag, 4EVETATE, blind box | ❌ পুরো পণ্য বাদ (আপনার ১৬ বাদ-দেওয়া থেকে শেখা, ১০০% পবিত্র) |
| **Rule #3** | আংশিক hard হিট | ✂️ শুধু ওই ছবি+ভ্যারিয়েন্ট বাদ, **পণ্য থাকবে** |
| **empty guard** | সব ছবি বাদ পড়ে যাবে | 🛑 পণ্য বাদ নয় — `maybe_review` + ব্যাকআপ ছবির সুপারিশ |
| **manual lock** | `data/audit_decisions.csv`-এ আপনি যা দিয়েছেন | 🔒 **কখনো বদলাবে না** |

---

## ৩. কীভাবে চালাবেন (৩ ধাপ)

### ধাপ ১ — ওয়ার্কফ্লো কপি (একবারই)
`workflows/apply-audit-decisions.yml` → কপি → `main`-এ নতুন ফাইল:
**`.github/workflows/apply-audit-decisions.yml`** → Commit

> কেন: GitHub App-এর `workflows` permission নেই, তাই ফাইলটা `workflows/`-এ রাখা।

### ধাপ ২ — Actions → Run workflow
https://github.com/mokaimmaman/njimkoylo/actions/workflows/apply-audit-decisions.yml

| ইনপুট | মান | অর্থ |
|---|---|---|
| `dry_run` | **`true`** (প্রথমবার) | কিছুই commit হবে না — শুধু কত বদলাবে দেখাবে |
| `decisions_file` | `data/audit_decisions.csv` | সিদ্ধান্ত ফাইল |
| `allow_empty_products` | `false` | ০-ছবি পণ্য থাকলে job fail (নিরাপত্তা) |

প্রথমবার `dry_run=true` দিয়ে চালান → লগে দেখুন `products=... images=... empty=0`।
তারপর **`dry_run=false`** দিয়ে আবার চালান → `data/products.csv` push হবে,
`products.html` সাথে সাথে নতুন ডেটা দেখাবে।

### ধাপ ৩ — যাচাই
`products.html?branch=main` খুলে দেখুন বাদ দেওয়া পণ্য আর নেই। কাজ না হলে
`?csv=data/products.csv` দিয়ে জোর করে রিফ্রেশ করুন।

---

## ৪. নিরাপত্তা জাল

- 🛑 **০-ছবি পণ্য হলে commit হবে না** — job fail করবে, আপনি ঠিক করার সুযোগ পাবেন।
- 🔒 **ব্যাকআপ** — `audit_work/products.csv.before` Artifact-এ ১৪ দিন থাকবে।
- 📉 **কোনো পণ্য অকারণে যোগ হয় না** — workflow যোগ হলে fail করে।
- 🔁 **`--no-decisions`** দিয়ে পুরোনো আচরণে ফেরা যায় (lokale: `python3 build_products_csv.py --no-decisions`)

---

## ৫. লোকালি চালানাে (ঐচ্ছিক)

```bash
# কত বদলাবে দেখুন (লিখে না)
python3 build_products_csv.py --check

# আসল products.csv বানান
python3 build_products_csv.py --output data/products.csv

# সিদ্ধান্ত ছাড়া (পুরোনো)
python3 build_products_csv.py --output /tmp/x.csv --no-decisions
```

প্রথমবার যা যা হবে:

```
decisions: 958 usable rows from data/audit_decisions.csv
audit decisions applied: 463
  -> products dropped  : 98
  -> images trimmed    : 34
kept rows              : 593
```

---

## ৬. দুটি Actions ওয়ার্কফ্লো — কবে কোনটা

| ওয়ার্কফ্লো | কাজ | কখন |
|---|---|---|
| `audit-products.yml` (`workflows/`) | 🌐 **স্ক্যান** — ছবি ডাউনলোড, YOLO/SigLIP/OCR, রিপোর্ট তৈরি | নতুন ছবি/পণ্য এলে আবার অডিট |
| `apply-audit-decisions.yml` (`workflows/`) | 📦 **প্রয়োগ** — সিদ্ধান্ত `products.csv`-এ লাগানো | রিপোর্ট রিভিউ হয়ে গেলে |

**প্রবাহ:** `audit-products` (full) → `product_audit_tool.html`-এ রিভিউ → সিদ্ধান্ত এক্সপোর্ট → `data/audit_decisions.csv` আপলোড → `apply-audit-decisions` চালান।

---

## ৭. নতুন পণ্য/ছবি স্ক্যান না হলেও?

`products.csv`-এ **২০৪টি পণ্য** আছে যাদের সিদ্ধান্ত নেই (৬১৫টি ছবি) — এগুলো
**অপরিবর্তিত** থাকবে। চাইলে পরে `audit-products.yml` চালিয়ে তাদেরও অডিট করা যাবে।

---

## ৮. ফাইল তালিকা (এই সেটআপের)

| ফাইল | কাজ |
|---|---|
| `data/audit_decisions.csv` | আপনার ৯৫৮টি চূড়ান্ত সিদ্ধান্ত (manual lock) |
| `audit_rules.py` | v2 নিয়ম + ম্যানুয়াল লক (স্বতন্ত্র, টেস্টযোগ্য) |
| `build_products_csv.py` | `--decisions` যোগ; সিদ্ধান্ত দিয়ে products.csv বানায় |
| `audit_products.py` | `merge --rules v2 --decisions-csv ... --hard-ratio 0.70` |
| `workflows/apply-audit-decisions.yml` | 🆕 Actions: products.csv-এ সিদ্ধান্ত লাগায় |
| `workflows/audit-products.yml` | আপডেট: `rules`, `decisions_csv`, `hard_ratio` ইনপুট |
