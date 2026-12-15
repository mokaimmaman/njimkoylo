# প্রোডাক্ট CSV + product.html (নতুন সিস্টেম)

এই ফোল্ডারের `products.csv` হলো **একমাত্র পাবলিক প্রোডাক্ট CSV** — `products.html` সরাসরি
GitHub থেকে এটাই লোড করে। হাতে এডিট করার দরকার নেই; স্ক্রিপ্ট দিয়ে তৈরি হয়।

```
data/three_groups_products.csv   ← কাঁচা সোর্স (সাপ্লায়ার রিপোর্ট)
        │  python3 build_products_csv.py
        ▼
data/products.csv                ← পাবলিক CSV (SKU + পরিচ্ছন্ন টেক্সট + ছবি)
        │  products.html  fetch()
        ▼
সাইটে প্রোডাক্ট গ্রিড
```

## ১. কী কী বাদ যায়

**কলাম** (`build_products_csv.py` → `DROP_COLUMNS`):

`Group`, `Also curated?`, `Photo Status`, `Variant Source`, `Colours seen in photo`,
`Photo Note`, `1688 Links`, `Notes`, `Photos (n)`, `Review Status`, `Price Note`,
`Dropped Offer Prices`, `Price Confidence`, `Variant Note`, `Feature Note`, `MOQ`,
`MOQ Note`, `SKU Codes` (পুরনো কোড) — অর্থাৎ product.html-এ যেগুলো লাগে না, সব।

**টেক্সট থেকে** (`NOISE_PATTERNS`): `1688`, `অবাঞ্জিত` / `অবাঞ্ছিত`,
`[from photo]`, `[from photo + specs]` ইত্যাদি মার্কার, `check the 1688 link`,
`Source price $x to $y`, চাইনিজ অক্ষর ও চাইনিজ যতিচিহ্ন।

`Variants` কলাম থেকে দাম ও "N offers" অংশ বাদ যায় — শুধু ভ্যারিয়েন্টের নাম থাকে।

## ২. বাদ দেওয়া পণ্য ও ছবি

`REMOVED_PRODUCTS` (পুরো পণ্য বাদ):

* Hot-Selling Product Mystical Soft Toy Box 5-Piece Toy Set
* Dumpling-shaped Squeeze Toy Halloween Dumpling Squeeze Soft Cute Toy
* Best-Selling New Highland Cow Soft Squeeze Toy

`REMOVED_IMAGES` (শুধু নির্দিষ্ট ছবি বাদ, বাকিগুলো এক ঘর করে এগিয়ে আসে):

| পণ্য | বাদ যাওয়া ছবি |
|---|---|
| Bestseller Nested Box Toy 3D Printed Creative Surprise | Image 3 |
| Children's Water Gun With Continuous | Image 1 |
| 3D Printed Virus Fidget Toy | Image 2 |

## ৩. নতুন SKU (encrypted, readable)

পুরনো `SKU Codes` বাদ। প্রতিটি সারির **প্রথম product id** নিয়ে `sku_codec.py` দিয়ে
৮ অক্ষরের কোড বানানো হয় (0-9, A-Z):

```
y = (id × 48271 + 104729) mod 36^8     → base36 → "HC3W20MA"
id = ((y − 104729) × 48271⁻¹) mod 36^8
```

* key = `KEY_A = 48271`, `KEY_B = 104729`, `MODULUS = 36^8` (`sku_codec.py`-তে)
* ছোট, পড়ার উপযোগী, লেটার কম — কিন্তু key ছাড়া কেউ আইডি বের করতে পারবে না
* কোনো তথ্য হারায় না: সব ১২–১৩ ডিজিটের 1688 আইডি হুবহু ফেরত আসে

```bash
python3 sku_codec.py encode 1078479825767     # 1078479825767 -> HC3W20MA
python3 sku_codec.py decode HC3W20MA          # HC3W20MA -> 1078479825767
```

## ৪. পাবলিক CSV-তে যা ইচ্ছাকৃতভাবে নেই

`Product ID` আর `Source Price Min/Max` পাবলিক ফাইলে রাখা হয়নি — ফাইলটা GitHub-এ
সবাই পড়তে পারে, তাই কাঁচা আইডি বা সাপ্লায়ারের দাম সরাসরি দেখা যাবে না।
আইডি দরকার হলে SKU decode করুন; দাম দরকার হলে সোর্স CSV-ই আছে।

## ৫. product.html কীভাবে লোড করে

```js
GH_REPO   = 'mokaimmaman/njimkoylo'
GH_BRANCH = 'main'
CSV_PATH  = 'data/products.csv'
```

সোর্সগুলো ক্রমান্বয়ে চেষ্টা করা হয় (একটা না পেলে পরেরটা):

1. `data/products.csv` — page-এর পাশেই ফাইল থাকলে (GitHub Pages/একই ফোল্ডার)
2. `raw.githubusercontent.com/.../main/data/products.csv`
3. `cdn.jsdelivr.net/gh/...@main/data/products.csv`
4. `raw.githubusercontent.com/.../master/...` এবং jsDelivr `@master` (ব্যাকআপ)

প্রয়োজনে URL দিয়ে বদলানো যায়: `products.html?branch=my-branch` বা
`products.html?csv=data/products.csv`।

UI/ডিজাইন আগের মতোই আছে; শুধু ডেটা এখন লাইভ CSV থেকে আসে (SKU, নাম, দাম,
ক্যাটাগরি, প্রথম ছবি)। CSV বদলালে সাইটে পরের রিলোডেই নতুন ডেটা দেখা যাবে।

## ৬. আবার বানানো

```bash
python3 build_products_csv.py            # data/products.csv নতুন করে লেখে
python3 build_products_csv.py --check    # শুধু সারাংশ দেখায়
```

`data/three_groups_products.csv` বদলালে GitHub Action
(**Rebuild Product CSV**) নিজে থেকেই CSV আবার বানিয়ে কমিট করে দেয়।

## Product Details: অতিরিক্ত ছবি

`Image Count` অনুসারে `Image 1` থেকে `Image N` পর্যন্ত পড়ুন, পাঁচে থামবেন না।
`products.html` গ্রিডের প্রচ্ছদ আগের মতোই `Image 1`।

`python3 build_products_csv.py` আগের ছবিগুলো ফিল্টার করার পর অতিরিক্ত ছবি
যোগ করে এবং `output/cleaning_report.csv` থেকে cleaned URL বসায়।
`unique_image_links.csv`-এর ফাইলের নাম → `audit_decisions.csv`-এর offer ID →
সোর্সের variant IDs এবং ছবির seller ID মিলতে হয়। আগে বাদ দেওয়া সোর্স ছবি,
একাধিক ফাইলে থাকা ছবি এবং একই ছবির resize URL নতুন করে যোগ হয় না।

`data/gallery_audit.csv` হলো [পূর্ণ রিপোর্ট](https://github.com/mokaimmaman/fiad-shop-media/blob/d39421d44242ca10adc1481d4cb88b46d5eedfbf/Result/image_audit_report.csv.txt) ও [Image Scan ZIP](https://github.com/mokaimmaman/fiad-shop-media/blob/4bc9951bf1d8dd025d0da1955f12f5b6393a7aaf/Result/image-scan-results%20%281%29.zip) থেকে বাছাই করা ছোট সূচি। এটি দিয়ে স্বাভাবিক rebuild চলে।
শুধু `product_photo`, gallery/variant/detail_top/detail_mid, অন্তত 400×400,
এক অফারে সীমিত ও compliance ফ্ল্যাগবিহীন ছবিই সূচিতে আসে।
`manual_review_edits.csv`-এর সিদ্ধান্ত স্ক্যানের আগে প্রাধান্য পায়।
শুধু `ready` ছবি প্রকাশিত হয়। `unscanned` মানে নিরাপদ নয়।

সূচি পুনর্নির্মাণ ও অপেক্ষমাণ তালিকা হালনাগাদ:

```sh
unzip -p "audit_work/image-scan-results (1).zip" image_scan_report.csv > audit_work/image_scan_report.csv
python3 product_gallery.py audit_work/image_audit_report.csv.txt --scan audit_work/image_scan_report.csv
python3 build_products_csv.py --pending output/gallery_pending.csv
```

স্ক্যান ছাড়া সূচি পুনর্নির্মাণ করবেন না। এতে আগের স্ক্যানের ফল হারিয়ে যাবে।
`translate` ছবি অনুবাদ না হওয়া পর্যন্ত আলাদা থাকবে। `--image-audit` দিয়ে build চালালে
শুধু সেই রানে সূচির বদলে সরাসরি অডিট ব্যবহৃত হয়; এটি পূর্ণ স্ক্যানের বিকল্প নয়।

## njimkoylo2-তে বাকি ছবি প্রকাশ

১. শুধু `mokaimmaman/njimkoylo2`-এ Contents: Read and write সহ স্বল্পমেয়াদি
fine-grained token বানিয়ে `njimkoylo`-এর Actions secret `GALLERY_MEDIA_TOKEN`-এ রাখুন।
২. `workflows/publish-gallery.yml` কপি করে মূল রিপোর `.github/workflows/publish-gallery.yml` হিসেবে সংরক্ষণ করুন।
৩. `main` থেকে **Publish gallery to njimkoylo2** চালান। প্রথমে `10`, তারপর `all`।

`output/gallery_pending.csv` থেকে OCR ও অভিধান ব্যবহার করে 1080px/q74 WebP তৈরি হয়।
আগের অডিট ও মূল ছবির ফাইল আলাদা থাকে। `no_chinese` বা ডাউনলোড ব্যর্থ হলে সংশ্লিষ্ট
লিংক অপেক্ষমাণ থাকে। দুই রিপোর staged tree আলাদাভাবে 50,000,000 বাইটের কম হতে হবে।
আগে media push ও SHA যাচাই, তারপর মূল রিপোতে `data/gallery_media.csv`, `data/products.csv`
ও অপেক্ষমাণ তালিকা প্রকাশ পায়। দ্বিতীয় push আটকে গেলে সর্বশেষ main থেকে পুনরায় চালান।
পুরনো ছবি বা রিপোর্ট মুছবেন না। প্রক্রিয়া শেষ হলে অস্থায়ী token বাতিল করুন।

`all`-সহ যেকোনো ব্যাচে `njimkoylo2/cleaned-images`-এ জায়গা কম হলে
বাকি ছবি `njimkoylo/gallery-images`-এ যায়। ছবির মান কমে না। সূচিতে
`repo` না থাকলে পুরোনো লিংকগুলো `njimkoylo2`-এর বলে গণ্য হয়। দুই রিপোতে
যথাক্রমে ১০০ KB এবং ৫০০ KB সংরক্ষিত রেখে ছবি ভাগ হয়, তারপর চূড়ান্ত
CSV-সহ উভয় Git tree পুনরায় পরীক্ষা হয়। জায়গা না হলে অতিরিক্ত ছবিগুলো
`output/gallery_pending.csv`-এ থেকে যায়।
