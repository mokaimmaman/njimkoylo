# পণ্য কমপ্লায়েন্স, ফ্যাক্টরি ছবি ও ফাঁকা-পণ্য অডিট গাইড

এই টুলকিটটি **শুধুমাত্র `data/unique_image_links.csv` (৮,৮৭৭ লিংক / ৯৫৮ HTML ফাইল / ৯৩৫ `offerId`)** অডিট করে — কোনো বাড়তি ২০৪ পণ্য বা ৬১৯ ছবি ডাউনলোড করা হয় না। আগের **Run `#47641340279`**-এর OCR + মহিলা স্ক্যান ফলাফল ও আপনার **৩৬৮টি ম্যানুয়াল এডিট (`data/manual_review_edits.csv`)** সরাসরি রিইউজ ও অপরিবর্তিত রাখা হয়।

---

## ১. কী কী যুক্ত হয়েছে

| ফাইল | কাজ |
| :--- | :--- |
| `audit_products.py` | CLI অডিটর (`prepare`, `shard`, `merge`, `retry-errors`, `empty-audit`) — `.xlsx` + `html.7z` DOM/SKU পার্সার, YOLO11n + YuNet + ৬-হেড SigLIP ভিজ্যুয়াল ক্লাসিফায়ার (**OCR রিপিট নেই**) |
| `workflows/audit-products.yml` | GitHub Actions ওয়ার্কফ্লো (আগের `scan-models-v1-ViT-B-16-SigLIP-256` ও `pip` ক্যাশ রিইউজ করে; ডিফল্ট `commit_report=false`) |
| `product_audit_tool.html` | সম্পূর্ণ অফলাইন বাংলা+ইংরেজি HTML ওয়ার্কবেঞ্চ (`📦 পণ্য অডিট` + `🧸 সব খেলনা ২২৮` + `✂️ নিয়ম ৩ ভ্যারিয়েন্ট/ছবি পিকার` + `🏭 ফ্যাক্টরি রিভিউ (অপশন ক)` + `⚠️ ফাঁকা-পণ্য সেফটি`) |
| `data/manual_review_edits.csv` | আপনার ৩৬৮টি যাচাইকৃত ম্যানুয়াল এডিটের UTF-8-BOM কপি (অপরিবর্তিত) |
| `image_review_tool.html` | `➕ রিপোর্ট মার্জ` আপগ্রেড — এখন `filtered_edited.csv` / `manual_review_edits.csv` / `final_all_rows.csv` সরাসরি `state.overrides`-এ রিস্টোর করা যায় |

---

## ২. GitHub Actions চালু করার ১ ধাপ

> স্যান্ডবক্সের GitHub App-এ `workflows` পারমিশন না থাকায় ওয়ার্কফ্লো ফাইলটি `workflows/audit-products.yml`-এ রাখা হয়েছে।

1. PR মার্জ করার পর GitHub ওয়েবে **`workflows/audit-products.yml`** খুলুন → **Copy raw file**।
2. **`.github/workflows/audit-products.yml`** নামে নতুন ফাইল বানিয়ে পেস্ট করে `main`-এ Commit করুন (পুরোনো `scan-images.yml` ও `clean-chinese-images.yml` অপরিবর্তিত থাকবে)।
3. **Actions → `Audit Products (Factory Images, Compliance & Empty-Product Safety)` → Run workflow**:
   - **`text_only`** (~১৫ সেকেন্ড, কোনো ছবি ডাউনলোড নয়): `html.7z` DOM/SKU + `.xlsx` টেক্সট + Run `#47641340279` OCR + ৩৬৮ এডিট + ফাঁকা-পণ্য অডিট।
   - **`test`** (~২ মিনিট, `max_images=120`): প্রথম ১২০টি ছবিতে পুরো ভিজ্যুয়াল স্ক্যান যাচাই।
   - **`full`** (~১২–১৮ মিনিট, `shards=10`): ৮,৮৭৭টি লিংকে সম্পূর্ণ ভিজ্যুয়াল স্ক্যান (OCR না থাকায় আগের ৩০ মিনিটের চেয়ে অনেক দ্রুত)।
   - **`retry_errors`**: কোনো ছবি ডাউনলোড ফেইল হলে শুধু সেগুলো পুনরায় স্ক্যান করে মার্জ করে।
   - **`commit_report`**: ডিফল্ট **`false`** রাখুন (রিপোজিটরি jsDelivr-এর ৫০ MB সীমার নিচে রাখতে)। ফলাফল **`product-audit-results`** Artifact ZIP থেকে ডাউনলোড করুন।

---

## ৩. অফলাইনে রিভিউ করার নিয়ম (`product_audit_tool.html`)

1. `product-audit-results.zip` আনজিপ করুন।
2. `product_audit_tool.html` ব্রাউজারে ডাবল-ক্লিক করে খুলুন।
3. একসাথে ড্র্যাগ-এন্ড-ড্রপ করুন:
   - **`image_audit_report.csv`** *(আবশ্যিক — এটি একাই লোড করলেও পুরো টুল চলবে)*
   - `product_compliance_summary.csv` *(ঐচ্ছিক — পূর্ণ ভ্যারিয়েন্ট তালিকা)*
   - `empty_products_audit.csv` *(ঐচ্ছিক — লাইভ `data/products.csv`-এর ৭টি ফাঁকা পণ্যের রিপোর্ট ও ব্যাকআপ ছবি)*

### তিনটি প্রধান ট্যাব
- **📦 পণ্য অডিট (নিয়ম ৩):**
  - যেসব পণ্যের শুধু নির্দিষ্ট কিছু ভ্যারিয়েন্ট বা ছবিতে সমস্যা (যেমন: কিচেন ম্যাটের প্রাণী ভ্যারিয়েন্ট, কিচেইনের কুকুর ভ্যারিয়েন্ট), সেগুলোতে **`✂️ ভ্যারিয়েন্ট`** বা ছবিতে ক্লিক করে **Rule #3 Modal** খুলুন → শুধু ওই ভ্যারিয়েন্ট চিপ ও ছবি বাদ সিলেক্ট করে **`✂️ শুধু সিলেক্টেড ভ্যারিয়েন্ট ও ছবি বাদ (পণ্য থাকবে)`** চাপুন।
  - **`🧸 সব খেলনা`** ট্যাব স্বয়ংক্রিয়ভাবে কম্প্যাক্ট গ্রিডে খোলে যাতে সব ২২৮টি খেলনা দ্রুত চোখে দেখে নেওয়া যায়।
  - **`High` / `Maybe` স্লাইডার** শুধু আন-এডিটেড পণ্যে কাজ করে — আপনার ম্যানুয়াল সিদ্ধান্ত কখনো বদলায় না।
- **🏭 ফ্যাক্টরি ও ছবি রিভিউ (অপশন ক — নন-ডেস্ট্রাক্টিভ):**
  - কোনো ছবি নিজে থেকে মুছে দেওয়া হয় না; আলাদা ট্যাবে (`factory_high`, `factory_maybe`, `review_thumb`, `repeated ≥2 offerId`, `ui_icon`) ট্যাগ করা থাকে।
  - রিভিউ শেষে সিলেক্ট করে বা **`⚡ এই ট্যাবের সব বাদ`** দিয়ে ১ ক্লিকে বাদ মার্ক করুন (কোনো পণ্য ০ ছবি হয়ে গেলে আগেই সতর্কতা দেখাবে)।
  - লাইটবক্স শর্টকাট: `←`/`→` আগে/পরে, `X` ফ্যাক্টরি বাদ, `C` কমপ্লায়েন্স বাদ, `K` রাখুন, `R` রিসেট, `P` পণ্য মোডাল, `Esc` বন্ধ।
- **⚠️ ফাঁকা-পণ্য সেফটি:**
  - লাইভ `data/products.csv` (রিড-অনলি, ৭টি `EMPTY_0` + ১০টি `LOW_1`, যেমন `JKW2ZZFG`-এর ৭টি ব্যাকআপ ছবি) এবং `unique_image_links.csv`-এর লাইভ হিসাব একসাথে দেখায়।

### এক্সপোর্ট ফাইলসমূহ (UTF-8-BOM)
- `audit_product_decisions.csv` — সব ৯৫৮ পণ্যের চূড়ান্ত সিদ্ধান্ত
- `partial_variant_exclusions.csv` — শুধু নিয়ম ৩ (`exclude_variants_only`) পণ্য, `excluded_variants` ও `excluded_image_urls`-সহ
- `excluded_products.csv` — পুরোপুরি বাদ দেয়া পণ্য
- `excluded_images_links.csv` — বাদ দেয়া ফ্যাক্টরি / রিভিউ / কমপ্লায়েন্স ছবি
- `clean_kept_image_links.csv` — সব বাদ দেওয়ার পর পরিষ্কার `file name, img link` তালিকা
- `empty_products_live.csv` — লাইভ ফাঁকা-পণ্য রিপোর্ট
- `audit_decisions_backup.json` — সব সিদ্ধান্তের ব্যাকআপ/রিস্টোর ফাইল

---

## ৪. `image_review_tool.html`-এ ৩৬৮ এডিট রিস্টোর

1. `image_review_tool.html` খুলে মূল `image_scan_report.csv` (Run `#47641340279`) লোড করুন।
2. **`➕ রিপোর্ট মার্জ`** বাটনে ক্লিক করে **`data/manual_review_edits.csv`** (বা আপনার `filtered_edited.csv`) সিলেক্ট করুন।
3. সব ৩৬৮টি ম্যানুয়াল সিদ্ধান্ত (৫টি `chinese→false` ব্যতিক্রমসহ) সরাসরি `state.overrides`-এ রিস্টোর হয়ে `localStorage`-এ সেভ হয়ে যাবে।

---

## ৫. লোকাল দ্রুত টেস্ট (কোনো pip ইনস্টল ছাড়াই)

```bash
python3 audit_products.py empty-audit --skip-html-archive --out-dir audit_work/text_only
```

ফলাফল `audit_work/text_only/bundle/`-এ তৈরি হবে (`.gitignore`-এ `audit_work/` ইগনোর করা আছে)।
