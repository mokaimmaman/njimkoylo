# প্রোডাক্ট ইমেজ স্ক্যানার — মহিলা ও চাইনিজ/কোরিয়ান লেখা শনাক্তকরণ

এই সেটআপটি `data/unique_image_links.csv` (**৮,৮৭৭টি** ইউনিক লিংক / **৯৫৮টি** HTML ফাইল) সম্পূর্ণ ফ্রিতে **GitHub Actions (প্যারালাল Matrix CPU)** দিয়ে স্ক্যান করে এবং **Offline HTML রিভিউ টুল (`image_review_tool.html`)** দিয়ে দ্রুত যাচাই ও CSV এক্সপোর্টের সুবিধা দেয়।

---

## মূল নিয়ম ও শর্টকাট

* **কোরিয়ান লেখাও `has_chinese = true`:** চাইনিজ (`Hanzi`) এবং কোরিয়ান (`Hangul` — `korean_PP-OCRv5_mobile_rec.onnx`) **দুটিই** `has_chinese = true` হিসেবে ধরা হয়। পাশাপাশি `has_hanzi`, `has_korean`, `cjk_scripts`, ও `korean_text` আলাদা কলামে থাকে।
* **শিশু মেয়ে আলাদা (`child_girl`):** `women-img-link.md`-এর আগের নিয়ম অনুযায়ী প্রাপ্তবয়স্ক মহিলা `has_woman = true` (বা সন্দেহজনক `maybe`) এবং শিশু মেয়ে আলাদা `child_girl` ক্যাটাগরিতে থাকে।
* **ডুয়াল মহিলা ডিটেক্টর + Cropped SigLIP/CLIP:**
  * `yolo11n.onnx` (`person`, `conf ≥ 0.18`) — মাস্ক পরা, সাইড/পেছন প্রোফাইল, গোল ব্যাজ ও হালকা ব্যাকগ্রাউন্ড মডেল ধরে।
  * `face_detection_yunet_2023mar.onnx` (+ `2×2` ওভারল্যাপিং টাইল পাস) — প্যাকেটের বক্সে ছাপা অতি-ছোট মুখ, ক্লোজ-আপ চোখ/ভ্রু ও কোণার ছোট চ্যাম্পিয়ন/সেলিব্রিটি কাটআউট ধরে।
  * প্রতিটি শনাক্ত মানুষ/মুখ আলাদা করে crop করে `ViT-B-16-SigLIP-256` (fallback `ViT-B-32`) দিয়ে **সর্বোচ্চ (`MAX`) `woman_score`** নেওয়া হয়।
* **৪টি শর্টকাট (স্বয়ংক্রিয়):**
  1. **Shortcut 1 (`output/cleaning_report.csv`):** **৮০৭টি** নরমালাইজড লিংকের আগের চাইনিজ OCR রেজাল্ট ও `cleaned_jsdelivr_url` রিইউজ (`৪৭৪` আছে, `৩৩৩` নেই)।
  2. **Shortcut 2 (ছোট আইকন/GIF):** **৪৫টি** `ui_icon` (`<150×150`) ও **১টি** `.gif` স্কিপ; **৮টি** চিকন ব্যানারে (`ui_banner`) OCR চালু থাকে; **৬৮টি** `av-auth-doc` আলাদা ট্যাগ হয়। ডাউনলোডের পর `<100×100px` হলে `tiny_image` হিসেবে অটো-স্কিপ।
  3. **Shortcut 3 (URL ডুপ্লিকেট):** resize/query suffix বাদ দিয়ে **২০টি** ডুপ্লিকেট একবারই স্ক্যান হয়, তবে ফাইনাল CSV-তে **সব ৮,৮৭৭ রো-ই** থাকে।
  4. **Shortcut 4 (`data/known_women_links.csv`):** **১১টি** নিশ্চিত প্রাপ্তবয়স্ক মহিলা ও **১টি** শিশু মেয়ে সরাসরি প্রি-ট্যাগ। বাকি **৭৯৫টি** আগে-চেক-করা লিংক `skip_prev_checked_women = true` (ডিফল্ট) থাকলে স্কিপ হয়, অথবা `false` দিলে ডাবল-চেক হয়।

> **jsDelivr `50 MB` সীমা সুরক্ষিত:** স্ক্যানার কোনো ছবি রিপোতে সেভ করে না এবং ডিফল্টে `commit_report = false` — সব ফলাফল **GitHub Actions Artifact ZIP** হিসেবে ডাউনলোড হয়।

---

## GitHub Actions চালানোর নিয়ম

1. এই ব্রাঞ্চটি **`main`**-এ মার্জ করুন।
2. রিপোতে `workflows/scan-images.yml` ফাইলটি **`.github/workflows/scan-images.yml`** হিসেবে যোগ করুন *(GitHub App টোকেনে `workflows` পারমিশন না থাকলে এটি একবার GitHub Web UI থেকে কপি/আপলোড করতে হয় — যেমন আগের `workflows/clean-chinese-images.yml` করা হয়েছিল)*।
3. রিপোর **Actions** → **Scan Product Images (Woman & Chinese/Korean Text)** → **Run workflow**।
4. ধাপে ধাপে `mode` বেছে চালান:

| ধাপ | `mode` | কী করবে | সময় |
| :---: | :--- | :--- | :---: |
| ১ | **`benchmark`** | লোকাল `cleaned-images/`-এর **২৫টি নিশ্চিত মহিলা** + `max_images` সংখ্যক নেগেটিভ ছবি (`0` = সব ৮৭৫) এবং `Kitchen-Art` কোরিয়ান বক্স ছবি টেস্ট করে থ্রেশহোল্ড টেবিল দেবে | ~২–৩ মি. |
| ২ | **`test`** | প্রথম `max_images` (যেমন `100`) লিংক দিয়ে পুরো এন্ড-টু-এন্ড টেস্ট | ~২–৩ মি. |
| ৩ | **`full`** | `shards = 8` প্যারালাল জবে সব **৮,৮৭৭টি** লিংক স্ক্যান + মার্জ | ~১০–২০ মি. |
| ৪ | **`retry_errors`** | আগের রানের শুধু ব্যর্থ/এরর লিংকগুলো আবার স্ক্যান করে আপডেটেড ZIP দেবে | ~১–৩ মি. |

*(ঐচ্ছিক: `cleaning_report.csv`-এর ৩৩৩টি `no_chinese` ছবিতেও কোরিয়ান চেক করতে চাইলে `recheck_korean_on_cached = true` দিন।)*

---

## Offline HTML রিভিউ টুল ব্যবহার

1. রান শেষ হলে **Artifacts** থেকে **`image-scan-results.zip`** ডাউনলোড ও আনজিপ করুন।
2. ভেতরের **`image_review_tool.html`** Chrome/Edge-এ ওপেন করে **`image_scan_report.csv`** ড্র্যাগ-অ্যান্ড-ড্রপ করুন।
   * *(ব্রাউজারে `alicdn.com`-এর ছবি দেখাতে ইন্টারনেট সংযোগ লাগবে; `no-referrer` চালু আছে।)*
3. **`👩 মহিলা (নিশ্চিত)`** ও **`🤔 সন্দেহজনক`** ট্যাবে দ্রুত চোখ বুলান (কীবোর্ড: `W` মহিলা, `M` Maybe, `G` শিশু মেয়ে, `C` চাইনিজ/কোরিয়ান, `O` পরিষ্কার/OK, `R` রিভিউড + পরের, `←/→` নেভিগেট)।
4. সব এডিট `localStorage`-এ অটো-সেভ হয়। শেষে **⬇️ CSV এক্সপোর্ট** থেকে দরকারি ফাইনাল CSV ডাউনলোড করুন।

> **টিপস:** GitHub Actions চালানোর আগেই `image_review_tool.html`-এ `data/unique_image_links.csv` লোড করে **➕ রিপোর্ট মার্জ** দিয়ে `output/cleaning_report.csv` ও `data/known_women_links.csv` মিলিয়ে সাথে সাথেই কাজ শুরু করা যাবে।
