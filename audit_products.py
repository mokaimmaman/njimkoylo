#!/usr/bin/env python3
"""
audit_products.py — 1688 Product & Image Audit Pipeline (Factory + Compliance + Empty-Product Safety)
=====================================================================================================

Three integrated capabilities targeting ONLY `data/unique_image_links.csv` (8,877 rows / 958 HTML files;
no extra external product downloads), reusing cached models and OCR/woman results from `scan_images.py`:

1. **Factory / Certificate / Warehouse / Review Image Tagging** (Option ক: non-destructive review tiers)
   - `html.7z` DOM & embedded JSON section parser (`gallery`, `variant`, `detail_top`, `detail_mid`,
     `detail_bottom`, `factory_section`, `review`) + exact `skuProps` image→variant text mapping
   - URL pattern cues (`cbucrm`, `av-auth-doc`, `-rate.`, `1688ciroom`, `tps/tfs`)
   - Cross-product repetition across distinct 1688 `offerId`s from the `.xlsx` archive (`ছবির লিংক`)
   - Reused OCR keywords from `image_scan_report.csv` (zero duplicate OCR!)
   - Cached `ViT-B-16-SigLIP-256:webli` binary `factory_score`

2. **Product & Variant Compliance Audit** (5 independent binary categories; supports Rule #3:
   when only specific images/variants of a product match, flag ONLY those images & variants and KEEP the product!)
   - `animal_creature`     : real / cartoon / plush animals, dinosaurs, unicorns, dragons, bears, etc.
   - `face_on_object`      : one-eyed monsters / cyclops / minions, jack-o'-lantern pumpkins, kawaii eyes/faces
                             drawn on fruit/food/squishies/objects, googly eyes, ghosts, skulls, skeletons
   - `statue_doll`         : statues, sculptures, figurines, action figures, dolls, blind boxes, deities, Santa
   - `human_print_product` : products with human / footballer / celebrity / anime prints (Topps cards, 4EVE lamp, posters)
   - `cards_gambling`      : playing cards / poker, mahjong, dice, casino chips, roulette, tarot, trading cards
                             (notes educational flashcards separately)

3. **Manual Review Edit Preservation & Empty-Product Safety Audit**
   - Loads `data/manual_review_edits.csv` (368 verified edits) + `data/known_women_links.csv` verbatim
   - Audits all 958 HTML files for remaining clean link counts (`EMPTY_0`, `LOW_1`, `LOW_2`, `OK`)
   - Performs a read-only audit of `data/products.csv` (691 public rows — zero extra downloads) and
     suggests clean backup URLs from `unique_image_links.csv` where available

Stdlib-only subcommands (zero ML deps required): `prepare`, `merge`, `empty-audit`
ML subcommands (reuses `requirements-scan.txt` & `scan-models-v1-*` cache): `shard`, `retry-errors`
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import csv
import html as html_lib
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import scan_images as si

# ---------------------------------------------------------------------------
# Lazy / Optional Numeric Imports (loaded only inside ML subcommands)
# ---------------------------------------------------------------------------
cv2: Any = None
np: Any = None


def _require_cv_np() -> None:
    global cv2, np
    si._ensure_vision_imports()
    if cv2 is None:
        cv2 = si.cv2
    if np is None:
        np = si.np


def norm_url(url: str) -> str:
    """Normalize protocol-relative (`//...`) and `http://` URLs before `si.canonicalize_url`."""
    u = (url or "").strip()
    if u.startswith("//"):
        u = "https:" + u
    elif u.startswith("http://"):
        u = "https://" + u[7:]
    return si.canonicalize_url(u)


# ---------------------------------------------------------------------------
# Constants & Canonical Normalization
# ---------------------------------------------------------------------------
DEFAULT_INPUT_CSV = "data/unique_image_links.csv"
DEFAULT_KNOWN_WOMEN = "data/known_women_links.csv"
DEFAULT_MANUAL_EDITS = "data/manual_review_edits.csv"
DEFAULT_CLEANING_REPORT = "output/cleaning_report.csv"
DEFAULT_PRODUCTS_CSV = "data/products.csv"
DEFAULT_THREE_GROUPS_CSV = "output/three_groups_products_cleaned.csv"
DEFAULT_HTML_ARCHIVE = "html.7z"
DEFAULT_DECISIONS_CSV = "data/audit_decisions.csv"

COCO_AUDIT_CLASSES: Dict[int, str] = {
    0: "person",
    14: "bird",
    15: "cat",
    16: "dog",
    17: "horse",
    18: "sheep",
    19: "cow",
    20: "elephant",
    21: "bear",
    22: "zebra",
    23: "giraffe",
    77: "teddy_bear",
}
COCO_ANIMAL_IDS = {14, 15, 16, 17, 18, 19, 20, 21, 22, 23}

# High-recall categories where adaptive 2x2 tile SigLIP pass is worthwhile
TILE_PRIORITY_CATEGORIES = {
    "খেলনা ও শিশু পণ্য",
    "অন্যান্য / যাচাই প্রয়োজন",
    "হোম স্টোরেজ ও অর্গানাইজেশন",
    "রান্নাঘর ও গৃহস্থালি",
}

ALICDN_URL_RE = re.compile(
    r"""((?:https?:)?//(?:[a-z0-9-]+\.)?alicdn\.com/[^"'\s<>\\()]+?\.(?:jpg|jpeg|png|webp|gif)(?:[^"'\s<>\\()]*)?)""",
    re.I,
)
SELLER_ID_RE = re.compile(r"_!!(\d+)-(\d+)-([a-z0-9]+)\.", re.I)
SIZE_SUFFIX_RE = re.compile(
    r"(?:_\d+x\d+(?:q\d+)?(?:\.(?:jpg|jpeg|png|webp))?(?:_\.webp)?|\.(?:summ|search|\d+x\d+)\.(?:jpg|jpeg|png|webp))$",
    re.I,
)
TPS_DIM_RE = re.compile(r"-tps-(\d+)-(\d+)", re.I)
TFS_DIM_RE = re.compile(r"/tfs/[^/]*?-(\d+)-(\d+)\.", re.I)
OFFER_ID_URL_RE = re.compile(r"offer/(\d+)\.html", re.I)


def loose_image_key(url: str) -> str:
    """Canonical key stripping 1688 resize suffixes so HTML gallery/thumb matches full URL."""
    c = norm_url(url)
    # Strip trailing .webp or _620x10000.jpg etc. iteratively
    base = c
    for _ in range(3):
        nb = SIZE_SUFFIX_RE.sub("", base)
        if nb == base:
            break
        base = nb
    # Extract O1CN01... token when present (globally unique on alicdn!)
    m = re.search(r"/(O1CN[0-9A-Za-z_]+_!!\d+-\d+-[a-z0-9]+)", base, re.I)
    if m:
        return m.group(1).lower()
    m2 = re.search(r"/(O1CN[0-9A-Za-z]+)", base, re.I)
    if m2 and len(m2.group(1)) >= 18:
        return m2.group(1).lower()
    return base.lower()


def classify_url_pattern(url: str) -> Tuple[str, str]:
    """Return (url_type, url_flag_reason) without touching the network."""
    low = (url or "").strip().lower()
    if low.endswith(".gif"):
        return "gif_icon", "url:gif_icon"
    m_tps = TPS_DIM_RE.search(low) or TFS_DIM_RE.search(low)
    if m_tps:
        tw, th = int(m_tps.group(1)), int(m_tps.group(2))
        if tw < 150 and th < 150:
            return "ui_icon", f"url:tps_icon({tw}x{th})"
        if tw < 150 or th < 150:
            return "ui_banner", f"url:tps_banner({tw}x{th})"
    if "-rate." in low or "_!!0-rate" in low:
        return "review_rate", "url:buyer_review_rate"
    if "cbucrm" in low:
        return "cbucrm", "url:cbucrm_factory_promo"
    if "av-auth-doc" in low:
        return "auth_doc", "url:av_auth_doc"
    if "1688ciroom" in low:
        return "ciroom", "url:1688ciroom_showroom"
    if "_620x10000" in low:
        return "detail_strip_620", ""
    if "-cib." in low:
        return "cib_product", ""
    return "other", ""


def find_default_xlsx(explicit: str = "") -> Optional[pathlib.Path]:
    if explicit:
        p = pathlib.Path(explicit)
        return p if p.is_file() else None
    cands = sorted(pathlib.Path(".").glob("*ID*.xlsx"))
    if cands:
        return cands[0]
    any_xlsx = sorted(pathlib.Path(".").glob("*.xlsx"))
    return any_xlsx[0] if any_xlsx else None


# ---------------------------------------------------------------------------
# Keyword Rules (Factory OCR + 5 Compliance Categories + False-Positive Mask)
# ---------------------------------------------------------------------------
FACTORY_OCR_RE = re.compile(
    r"工厂实拍|工厂直销|源头工厂|自有工厂|生产车间|无尘车间|加工车间|组装车间|注塑车间|"
    r"厂房|生产线|流水线|仓库|仓储|现货仓库|资质|荣誉证书|检测报告|质检报告|检验报告|"
    r"营业执照|专利证书|外观专利|实用新型专利|商标注册|认证证书|ISO9001|BSCI|SGS|"
    r"深度验厂|实力商家|超级工厂|企业简介|公司简介|公司实力|企业文化|企业荣誉|发展历程|"
    r"办公环境|展厅|样品间|展会|参展|研发团队|设计团队|售后服务|合作流程|采购须知|"
    r"批发说明|发货流程|物流说明|关于我们|联系我们|定制流程|OEM|ODM|来图定制|贴牌代工|"
    r"\b(factory tour|workshop|assembly line|warehouse|certificate|business license|patent|test report|inspection report|iso ?9001|company profile|about us|showroom|exhibition)\b",
    re.I,
)

# Substrings that trigger false animal/card/statue hits if left unmasked
FALSE_POS_EXCLUSIONS: Tuple[str, ...] = (
    "水龙头", "龙头", "龙门", "尼龙", "恐龙蛋壳色", "亚马逊", "马达", "马力", "马克杯", "马克笔",
    "马桶", "马赛克", "木马病毒", "牛津", "牛排", "牛肉", "牛皮", "牛奶", "蜗牛喇叭", "蜗牛壳",
    "鸡尾酒", "鸡蛋", "鸡翅", "鸡肉", "鱼缸", "钓鱼", "鱼骨", "鱼鳞", "鱼饵", "猫眼",
    "数据采集卡", "采集卡", "卡包", "卡夹", "卡扣", "卡槽", "卡尺", "卡箍", "卡簧", "卡座",
    "声卡", "显卡", "网卡", "内存卡", "存储卡", "SIM卡", "TF卡", "SD卡", "刷卡", "打卡",
    "多美卡", "卡车", "卡丁车", "卡式炉", "皮卡", "徕卡", "摩卡", "马卡龙", "卡其",
    "打球器", "播放器", "MP5", "Carplay", "手办展示", "模型展示柜", "手办柜", "手办盒",
    "卡牌工具收纳箱", "卡牌收纳", "扑克收纳", "收纳盒", "测脚码", "羊绒", "羊毛", "猪鬃",
    "鹅颈", "鸟巢", "蜂窝", "蜂鸣", "蝴蝶结", "蝴蝶螺", "蝴蝶阀", "蝴蝶刀",
    "乌龟壳", "鲨鱼夹", "鲨鱼鳍", "章鱼爪", "章鱼脚", "蛇形", "蛇皮", "蛇管", "鳄鱼夹", "鳄鱼钳",
    "虎钳", "老虎钳", "虎口", "龙门架", "龙骨",
    "大力钳", "鹰嘴", "鹤嘴", "鸭嘴", "狗骨头", "鼠标", "鼠尾", "狗粮", "猫粮", "猫砂",
    "宠物剃毛", "宠物修毛", "宠物秤", "宠物饮水", "宠物吹水", "宠物指甲", "宠物梳",
    "熊掌", "斑马线", "燕尾", "凤尾", "孔雀蓝", "象牙白", "咖啡", "苹果手机", "苹果数据线",
    "草莓味", "柠檬味", "蜜桃味", "棒球螺旋", "棒球减压", "足球气筒", "打气筒", "球针",
    "credit card", "business card", "sd card", "tf card", "sim card", "memory card",
    "card holder", "card wallet", "card slot", "card reader", "capture card", "daq card",
    "display case", "storage box", "mp5 player", "music player", "carplay", "gooseneck",
    "honeycomb", "butterfly nut", "butterfly valve", "alligator clip", "crocodile clip",
    "monkey wrench", "duckbill", "piggy bank box", "bullnose", "horse power", "horsepower",
    "cat eye", "dog clip", "fisheye", "fishbone", "pet clipper", "pet scale", "pet trimmer",
    "microfiber", "nylon", "macaron", "khaki", "mocha", "ivory",
)


def mask_false_positives(text: str) -> str:
    s = text or ""
    low = s.lower()
    for term in FALSE_POS_EXCLUSIONS:
        if term.isascii():
            if term in low:
                s = re.sub(re.escape(term), " ", s, flags=re.I)
                low = s.lower()
        else:
            if term in s:
                s = s.replace(term, " ")
    return s


COMPLIANCE_KEYWORDS: Dict[str, re.Pattern[str]] = {
    "animal_creature": re.compile(
        r"动物|恐龙|霸王龙|三角龙|独角兽|小熊|泰迪熊|暴力熊|北极熊|熊猫|小猫|猫咪|招财猫|"
        r"小狗|狗狗|柯基|柴犬|哈士奇|兔子|小兔|垂耳兔|鸭子|小鸭|可达鸭|大鹅|小鸡|小鸟|猫头鹰|"
        r"鲨鱼玩具|鲸鱼|海豚|章鱼|八爪鱼|乌龟|青蛙|蜥蜴|变色龙|蛇玩具|鳄鱼|河马|长颈鹿|羊驼|"
        r"狮子|老虎|大象|猴子|小猪|绵羊|小牛|小马|梅花鹿|狐狸|企鹅|蜜蜂|蝴蝶玩具|螃蟹|龙虾|"
        r"蜗牛|松鼠|仓鼠|考拉|刺猬|海豹|卡皮巴拉|水豚|拉布布|labubu|三丽鸥|库洛米|美乐蒂|"
        r"玉桂狗|帕恰狗|布丁狗|凯蒂猫|hello\s*kitty|皮卡丘|宝可梦|pokemon|迪士尼|米奇|米妮|"
        r"史迪奇|奥特曼|海绵宝宝|派大星|蜡笔小新|哆啦A梦|龙猫|毛绒玩具|毛绒公仔|公仔|萌宠|卡通|神龙|"
        r"\b(animal|animals|dinosaur|dino|t-?rex|unicorn|teddy ?bear|bear ?toy|panda|kitty|puppy|"
        r"rabbit|bunny|duckling|cute ?duck|duck ?toy|goose ?toy|owl|shark ?toy|whale|dolphin|"
        r"octopus|squid|turtle|tortoise|frog|lizard|gecko|chameleon|crocodile|hippo|giraffe|alpaca|"
        r"llama|lion|tiger|elephant|monkey|piggy|sheep|fox|penguin|hedgehog|hamster|koala|squirrel|"
        r"capybara|labubu|sanrio|kuromi|melody|cinnamoroll|pikachu|pokemon|stitch|mickey|minnie|"
        r"spongebob|ultraman|doraemon|totoro|plush|plushie|stuffed ?toy|cartoon|kawaii ?pet|cat ?paw)\b",
        re.I,
    ),
    "face_on_object": re.compile(
        r"独眼|单眼|大眼|瞪眼|眨眼|搞怪眼|活动眼|怪兽|小怪兽|怪物|小黄人|精灵|小精灵|"
        r"南瓜|南瓜灯|万圣节|幽灵|鬼屋|爬鬼|恐怖鬼|骷髅|骷髅头|骨架|僵尸|丧尸|恶魔|撒旦|外星人|"
        r"笑脸|哭脸|表情包|emoji|鬼脸|吐舌|萌脸|卡通脸|人脸苹果|人脸|"
        r"\b(one[- ]?eye|one[- ]?eyed|cyclops|big[- ]?eye|googly ?eye|minion|minions|monster|"
        r"monsters|alien|pumpkin|jack[- ]?o[- ]?lantern|halloween|ghost|spooky|skull|skeleton|"
        r"zombie|demon|devil|vampire|smiley|smile ?face|emoji|kawaii ?face|cute ?face|goblin|witch|grimace)\b",
        re.I,
    ),
    "statue_doll": re.compile(
        r"手办|雕像|雕塑|佛像|如来|菩萨|观音|神像|财神|关公|弥勒|土地公|芭比|洋娃娃|娃娃|"
        r"人偶|玩偶|布偶|木偶|盲盒|兵人|石膏像|塑像|铜像|圣诞老人|天使摆件|小天使|矮人|假人|模特头|"
        r"\b(statue|sculpture|figurine|action ?figure|anime ?figure|doll|dolls|barbie|puppet|"
        r"blind ?box|buddha|bodhisattva|idol|deity|mannequin|santa ?claus|angel ?figurine|"
        r"bobblehead|gnome|elf|fairy|bust ?statue|soldier ?figure|minifigure)\b",
        re.I,
    ),
    "human_print_product": re.compile(
        r"明星|爱豆|泰星|韩星|偶像|写真|海报|应援|球星|球星卡|代言|杨幂|肖战|王一博|蔡徐坤|"
        r"4eve|blackpink|bts|twice|newjeans|stray ?kids|男团|女团|二次元|动漫人物|美女|女神|性感|辣妹|人物画|人像|"
        r"\b(celebrity|photocard|photo ?card|k-?pop|4eve|bts|blackpink|poster|anime|manga|waifu|"
        r"portrait|messi|ronaldo|neymar|mbappe|haaland|nba|premier ?league|topps|panini|footballer|idol ?lamp)\b",
        re.I,
    ),
    "cards_gambling": re.compile(
        r"球星卡|卡牌|集换卡|游戏卡|扑克|扑克牌|德州扑克|麻将|麻将牌|骰子|色子|赌博|赌具|"
        r"筹码|轮盘|老虎机|刮刮卡|抽卡|塔罗|塔罗牌|占卜|桌游|三国杀|游戏王|奥特曼卡|宝可梦卡|万智牌|狼人杀|剧本杀|宾果|"
        r"\b(trading ?card|football ?card|soccer ?card|sports ?card|topps|panini|poker|playing ?cards?|"
        r"mahjong|dice|die ?set|casino|gambl(?:e|ing)|roulette|slot ?machine|poker ?chips?|tarot|"
        r"uno|yu-?gi-?oh|tcg|ccg|bingo|lotto|lottery|scratch ?card|board ?game)\b",
        re.I,
    ),
}

EDUCATIONAL_CARD_RE = re.compile(
    r"闪存卡|识字卡|学习卡|早教卡|数学|加减乘除|\b(flash ?cards?|math ?fidget|learning ?cards?|alphabet ?cards?)\b",
    re.I,
)

# ---------------------------------------------------------------------------
# 6 Independent Binary SigLIP Prompt Heads (Positive + Hard Negatives)
# Each positive entry is (short_tag, prompt_text) so we report WHY it fired!
# ---------------------------------------------------------------------------
BINARY_SIGLIP_HEADS: Dict[str, Dict[str, Any]] = {
    "factory": {
        "scale": 38.0,
        "bias": -0.004,
        "pos": [
            ("factory_building", "exterior photo of a Chinese factory building industrial warehouse complex"),
            ("workshop_line", "interior of an industrial manufacturing factory workshop production assembly line"),
            ("machinery", "factory workers operating CNC machines or injection molding machinery inside a plant"),
            ("warehouse_boxes", "large warehouse filled with stacked cardboard shipping cartons and pallets"),
            ("certificate_doc", "official paper certificate business license ISO CE compliance document with red stamp"),
            ("test_report", "printed laboratory quality test report patent certificate document page"),
            ("office_team", "corporate office meeting room company reception lobby or staff group photo"),
            ("exhibition_booth", "trade show exhibition booth showroom shelves displaying company sign"),
            ("shipping_truck", "cargo truck loading cardboard boxes logistics shipping dock warehouse"),
        ],
        "neg": [
            "a clean studio product photograph of a single item on a white background",
            "a close-up photograph of a consumer product or kitchen tool or toy for sale",
            "an e-commerce product listing photo showing product dimensions and parts",
            "a colorful toy or gadget or car model photographed closely",
            "an electronic device power tool or automotive part on a clean surface",
            "kitchen cookware frying pan kettle or household utensil product photo",
        ],
    },
    "animal_creature": {
        "scale": 38.0,
        "bias": -0.006,
        "pos": [
            ("plush_animal", "a cute stuffed plush animal toy like a bear cat dog rabbit duck panda or capybara"),
            ("dinosaur_dragon", "a toy dinosaur dragon or unicorn creature figurine"),
            ("cartoon_animal", "a product shaped like a cartoon animal with animal ears snout paws or tail"),
            ("animal_print", "a mat cup box or product printed with cartoon animals like panda bear cat dog duck or frog"),
            ("sea_animal", "a toy shark fish whale dolphin octopus turtle frog or crab creature"),
            ("real_animal", "a photograph showing a real pet dog cat bird fish horse or wild animal"),
            ("sanrio_pokemon", "a cute Japanese cartoon mascot character toy like pikachu kuromi hello kitty labubu or stitch"),
            ("insect_bird", "a toy butterfly bee bird owl duck chicken penguin or flamingo"),
        ],
        "neg": [
            "a plain mechanical tool wrench screwdriver drill or hardware metal part",
            "a plain kitchen pan pot kettle knife spatula or electronic appliance with no animal",
            "a realistic toy car truck race car or toy gun with no animal or character",
            "an industrial electrical relay circuit board cable sensor or car spare part",
            "a plain solid-color smooth mat box storage case or geometric fidget toy with no animal",
            "a printed factory certificate cardboard box or warehouse shelf",
        ],
    },
    "face_on_object": {
        "scale": 40.0,
        "bias": -0.005,
        "pos": [
            ("one_eyed_monster", "a one-eyed cartoon monster cyclops minion or toy with a single big eyeball"),
            ("pumpkin_face", "a Halloween pumpkin jack-o-lantern with carved eyes nose and smiling or scary mouth"),
            ("kawaii_object_face", "a cute squishy toy fruit food cup cloud star or object with drawn cartoon eyes and mouth"),
            ("googly_eyes", "a novelty toy or everyday object with plastic googly eyes big cartoon eyes or face"),
            ("smiley_face", "a product ball squishy pillow or toy featuring a smiley face emoji or funny grimace face"),
            ("ghost_halloween", "a spooky Halloween ghost phantom monster or alien creature toy with glowing eyes"),
            ("skull_skeleton", "a skull skeleton zombie demon devil or scary monster face decoration or toy"),
            ("eyeball_toy", "a toy or squishy shaped like a creepy eyeball or multi-eyed alien creature"),
        ],
        "neg": [
            "a plain realistic fruit vegetable or food item with no eyes and no face",
            "a plain smooth metal plastic or silicone kitchen utensil tool or container with no eyes",
            "a plain electronic device switch LED light sensor circuit board or appliance",
            "a realistic die-cast toy car vehicle truck or toy blaster rifle",
            "a solid plain geometric ball cube block or storage box without any eyes or face",
            "a real human person using a home appliance or holding a product",
        ],
    },
    "statue_doll": {
        "scale": 38.0,
        "bias": -0.006,
        "pos": [
            ("action_figure", "a plastic action figure anime figurine superhero soldier or collectible character model"),
            ("doll_toy", "a toy doll Barbie baby doll rag doll or dress-up human figurine"),
            ("statue_sculpture", "a decorative statue sculpture bust or carved human or deity figurine"),
            ("religious_idol", "a Buddha statue deity idol god figurine angel statue or lucky cat statue"),
            ("blind_box_figure", "a miniature blind box chibi character figurine or bobblehead toy"),
            ("santa_gnome", "a Santa Claus snowman gnome elf or fairy decorative figurine"),
            ("mannequin_head", "a plastic mannequin head torso or human body sculpture model"),
        ],
        "neg": [
            "an empty transparent acrylic display cabinet or aluminum storage toolbox with no dolls",
            "a plain power tool massage gun kitchen mixer kettle stove or electronic gadget",
            "a realistic toy car truck train airplane or toy gun blaster",
            "a metal bolt cable relay industrial switch or automotive spare part",
            "a flat printed packaging box document certificate or plain household mat",
            "a plain geometric fidget toy keyboard clicker or squishy with no human body shape",
        ],
    },
    "human_print_product": {
        "scale": 38.0,
        "bias": -0.006,
        "pos": [
            ("football_card", "a football soccer or sports trading card or tin box printed with athlete player portraits"),
            ("celebrity_poster", "a poster photocard banner or gift box printed with a celebrity singer or idol photo"),
            ("idol_nightlight", "an acrylic 3D LED night light engraved with a pop star idol band or human portrait"),
            ("human_print_item", "a pillow mug keychain sticker bag or t-shirt printed with a human or anime character face"),
            ("box_celebrity", "a retail product box prominently printed with a movie star or model spokesperson portrait"),
            ("anime_print_item", "a product card sticker lamp or accessory decorated with anime manga character illustrations"),
        ],
        "neg": [
            "a plain product box with only text logo and picture of an appliance or tool",
            "a clean studio photograph of a hardware tool kitchen pot kettle or car part",
            "a realistic die-cast toy car vehicle model in a plain box without human portraits",
            "a plain transparent phone grip wallet bag or silicone mat with no human picture",
            "a live photograph of an appliance sitting on a kitchen countertop with no portrait print",
            "a simple geometric LED light bulb or flashlight with no engraved person",
        ],
    },
    "cards_gambling": {
        "scale": 38.0,
        "bias": -0.006,
        "pos": [
            ("playing_cards", "a deck of playing cards poker cards fanned out with hearts spades diamonds or clubs"),
            ("trading_cards", "collectible trading cards football cards Topps Panini card pack booster box or game cards"),
            ("dice_set", "gaming dice cube with dots polyhedral dice or casino dice cup"),
            ("mahjong_tiles", "Chinese mahjong tiles game set arranged on a table"),
            ("casino_gambling", "casino poker chips roulette wheel slot machine or gambling table game"),
            ("tarot_cards", "mystical tarot cards oracle fortune telling card deck"),
            ("board_game_cards", "colored card game deck like UNO or board game playing cards"),
        ],
        "neg": [
            "a green electronic PCI circuit board data acquisition module or computer hardware card",
            "an empty leather card holder wallet slim pouch or aluminum tool case",
            "a kitchen appliance cookware pan knife massage gun or home tool",
            "a toy car truck toy gun blaster water balloon or squishy ball",
            "an industrial electrical relay switch socket sensor or car accessory",
            "a paper quality certificate business license or shipping invoice document",
        ],
    },
}

# ---------------------------------------------------------------------------
# Stdlib XLSX Reader (supports both inlineStr and sharedStrings)
# ---------------------------------------------------------------------------
_XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_COL_RE = re.compile(r"^([A-Z]+)")


def _col_idx(ref: str) -> int:
    m = _COL_RE.match(ref or "A1")
    s = m.group(1) if m else "A"
    n = 0
    for ch in s:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def load_xlsx_sheets(path: pathlib.Path, want: Set[str]) -> Dict[str, List[List[str]]]:
    out: Dict[str, List[List[str]]] = {}
    with zipfile.ZipFile(path, "r") as z:
        names = set(z.namelist())
        strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            t_tag = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"
            for si_el in root.findall("m:si", _XLSX_NS):
                strings.append("".join(t.text or "" for t in si_el.iter(t_tag)))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rid_map = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels}
        rid_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        t_tag = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"

        for sh in wb.findall(".//m:sheet", _XLSX_NS):
            sname = sh.attrib.get("name", "")
            if sname not in want:
                continue
            target = rid_map[sh.attrib[rid_attr]].lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target not in names:
                continue
            root = ET.fromstring(z.read(target))
            rows: List[List[str]] = []
            for row_el in root.findall(".//m:sheetData/m:row", _XLSX_NS):
                vals: Dict[int, str] = {}
                mx = -1
                for c_el in row_el.findall("m:c", _XLSX_NS):
                    ci = _col_idx(c_el.attrib.get("r", "A1"))
                    mx = max(mx, ci)
                    ctype = c_el.attrib.get("t", "")
                    if ctype == "s":
                        v_el = c_el.find("m:v", _XLSX_NS)
                        val = strings[int(v_el.text)] if (v_el is not None and v_el.text) else ""
                    elif ctype == "inlineStr":
                        val = "".join(x.text or "" for x in c_el.iter(t_tag))
                    else:
                        v_el = c_el.find("m:v", _XLSX_NS)
                        val = v_el.text if (v_el is not None and v_el.text) else ""
                    vals[ci] = val
                if mx >= 0:
                    rows.append([vals.get(i, "") for i in range(mx + 1)])
            out[sname] = rows
    return out


# ---------------------------------------------------------------------------
# Variant Parsing & Text Pre-Scan Helpers (Rule #3: Variant-level exclusion)
# ---------------------------------------------------------------------------
def split_variants(raw_zh: str, raw_en: str = "") -> List[str]:
    """Split a concatenated 1688 variant string into clean individual option labels."""
    items: List[str] = []
    seen: Set[str] = set()
    for txt in (raw_zh,):
        s = (txt or "").strip()
        if not s:
            continue
        # 1688 sheet commonly joins variants with `-`, `|`, `、`, `;`, `\n`, or ` / `
        parts = re.split(r"[\r\n|;；、]+|(?<!\d)-(?!\d)|\s+/\s+", s)
        for p in parts:
            t = p.strip(" -–—·•,，:：")
            if len(t) < 2 or len(t) > 90:
                continue
            kl = t.lower()
            if kl not in seen:
                seen.add(kl)
                items.append(t)
    if not items and raw_en:
        parts = re.split(r"[\r\n|;]+|\s+-\s+|\s+/\s+", raw_en.strip())
        for p in parts:
            t = p.strip(" -–—·•,")
            if len(t) >= 2 and t.lower() not in seen:
                seen.add(t.lower())
                items.append(t)
    return items[:120]


def scan_text_compliance(text: str) -> Dict[str, List[str]]:
    """Return {category: [unique matched keywords]} after false-positive masking."""
    cleaned = mask_false_positives(text)
    hits: Dict[str, List[str]] = {}
    for cat, rx in COMPLIANCE_KEYWORDS.items():
        found = []
        seen = set()
        for m in rx.finditer(cleaned):
            tok = m.group(0).strip()
            tl = tok.lower()
            if tok and tl not in seen:
                seen.add(tl)
                found.append(tok)
        if found:
            hits[cat] = found[:8]
    return hits


def scan_factory_text(text: str) -> List[str]:
    found: List[str] = []
    seen: Set[str] = set()
    for m in FACTORY_OCR_RE.finditer(text or ""):
        tok = m.group(0).strip()
        tl = tok.lower()
        if tok and tl not in seen:
            seen.add(tl)
            found.append(tok)
    return found[:8]


# ---------------------------------------------------------------------------
# html.7z DOM & Embedded 1688 JSON Section Parser
# ---------------------------------------------------------------------------
_GALLERY_JSON_RE = re.compile(
    r'"(?:offerImgList|imageList|fullPathImageURI|originalImageURI|images)"\s*:\s*(\[[^\]]{0,25000}\]|"[^"]{10,400}")',
    re.I,
)
_SKU_PAIR_RE_A = re.compile(
    r'"(?:name|value|propName|specName)"\s*:\s*"([^"\\]{1,80})"[^\{\}]{0,260}"(?:imageUrl|imgUrl|image)"\s*:\s*"((?:https?:)?\\?/\\?/[^"\\]{10,400})"',
    re.I,
)
_SKU_PAIR_RE_B = re.compile(
    r'"(?:imageUrl|imgUrl|image)"\s*:\s*"((?:https?:)?\\?/\\?/[^"\\]{10,400})"[^\{\}]{0,260}"(?:name|value|propName|specName)"\s*:\s*"([^"\\]{1,80})"',
    re.I,
)
_IMG_TAG_RE = re.compile(r"<img\b[^>]{0,1600}>", re.I)
_ATTR_URL_RE = re.compile(r"""(?:src|data-lazyload-src|data-src|data-original)\s*=\s*["']([^"']+)["']""", re.I)
_ATTR_ALT_RE = re.compile(r"""(?:alt|title)\s*=\s*["']([^"']{1,120})["']""", re.I)
_ATTR_CLS_RE = re.compile(r"""class\s*=\s*["']([^"']{1,200})["']""", re.I)

_FACTORY_CTX_RE = re.compile(
    r"验厂|深度验厂|工厂档案|工厂实拍|企业相册|公司档案|实力商家|超级工厂|资质证书|荣誉证书|营业执照|"
    r"factory[-_]|deep[-_]?auth|auth[-_]?doc|company[-_]?album|company[-_]?profile|cert[-_]?img|vr[-_]?factory|shop[-_]?cert",
    re.I,
)
_REVIEW_CTX_RE = re.compile(
    r"rate[-_]?img|rate[-_]?pic|comment[-_]?img|buyer[-_]?review|feed[-_]?img|evaluation|买家评价|商品评价|回头客说",
    re.I,
)
_GALLERY_CTX_RE = re.compile(
    r"detail[-_]?gallery|main[-_]?img|preview[-_]?img|gallery[-_]?item|od-gallery|swipe[-_]?img",
    re.I,
)
_VARIANT_CTX_RE = re.compile(
    r"sku[-_]?item|sku[-_]?img|prop[-_]?img|feature[-_]?img|selector[-_]?img|spec[-_]?img",
    re.I,
)
_DETAIL_CTX_RE = re.compile(
    r"desc[-_]?img|detail[-_]?desc|content[-_]?detail|richtext|offer[-_]?detail|description[-_]?img",
    re.I,
)

# Priority order when an image URL appears in multiple places of the same HTML
_ROLE_PRIORITY = {
    "gallery": 6,
    "variant": 5,
    "factory_section": 4,
    "review": 3,
    "detail_top": 2,
    "detail_mid": 1,
    "detail_bottom": 1,
    "unknown": 0,
}


def _unescape_json_url(u: str) -> str:
    return html_lib.unescape((u or "").replace("\\/", "/").replace("\\u002F", "/").strip())


def parse_single_html(content: str, target_keys: Set[str]) -> Dict[str, Dict[str, Any]]:
    """
    Extract DOM/JSON section role + exact skuProps variant label for URLs in `target_keys`.
    Returns {loose_key: {"role": str, "variant_label": str, "detail_pos": float, "alt": str}}.
    """
    info: Dict[str, Dict[str, Any]] = {}

    def _set_role(key: str, role: str, variant_label: str = "", alt: str = "") -> None:
        if key not in target_keys:
            return
        cur = info.get(key)
        if cur is None:
            cur = {"role": role, "variant_label": "", "detail_pos": -1.0, "alt": ""}
            info[key] = cur
        elif _ROLE_PRIORITY.get(role, 0) > _ROLE_PRIORITY.get(cur["role"], 0):
            cur["role"] = role
        if variant_label and not cur["variant_label"]:
            cur["variant_label"] = variant_label[:80]
        if alt and not cur["alt"]:
            cur["alt"] = alt[:80]

    # 1) Embedded JSON gallery lists
    for m in _GALLERY_JSON_RE.finditer(content):
        chunk = _unescape_json_url(m.group(1))
        for um in ALICDN_URL_RE.finditer(chunk):
            _set_role(loose_image_key(um.group(1)), "gallery")

    # 2) Embedded JSON SKU variant image <-> label pairs
    for rx, name_first in ((_SKU_PAIR_RE_A, True), (_SKU_PAIR_RE_B, False)):
        for m in rx.finditer(content):
            if name_first:
                vname, raw_u = m.group(1), m.group(2)
            else:
                raw_u, vname = m.group(1), m.group(2)
            u = _unescape_json_url(raw_u)
            if "alicdn.com" not in u.lower():
                continue
            try:
                vlabel = json.loads(f'"{vname}"') if "\\u" in vname else vname
            except Exception:
                vlabel = vname
            vlabel = html_lib.unescape(vlabel).strip()
            _set_role(loose_image_key(u), "variant", variant_label=vlabel)

    # 3) Walk <img> tags in DOM order with surrounding context window
    detail_seq: List[str] = []
    detail_seen: Set[str] = set()
    n_len = len(content)
    for m in _IMG_TAG_RE.finditer(content):
        tag = m.group(0)
        um = _ATTR_URL_RE.search(tag)
        if not um:
            continue
        u = _unescape_json_url(um.group(1))
        if "alicdn.com" not in u.lower():
            continue
        key = loose_image_key(u)
        if key not in target_keys:
            continue
        am = _ATTR_ALT_RE.search(tag)
        alt = html_lib.unescape(am.group(1)).strip() if am else ""
        cm = _ATTR_CLS_RE.search(tag)
        cls = cm.group(1) if cm else ""

        ctx_start = max(0, m.start() - 480)
        ctx_end = min(n_len, m.end() + 180)
        ctx = cls + " " + alt + " " + content[ctx_start:ctx_end]

        if _REVIEW_CTX_RE.search(ctx) or "-rate." in u.lower():
            _set_role(key, "review", alt=alt)
        elif _FACTORY_CTX_RE.search(ctx) or "cbucrm" in u.lower():
            _set_role(key, "factory_section", alt=alt)
        elif _GALLERY_CTX_RE.search(cls):
            _set_role(key, "gallery", alt=alt)
        elif _VARIANT_CTX_RE.search(cls):
            _set_role(key, "variant", variant_label=alt, alt=alt)
        elif _DETAIL_CTX_RE.search(ctx) or "_620x10000" in u.lower() or key not in info:
            if key not in detail_seen:
                detail_seen.add(key)
                detail_seq.append(key)
            if alt:
                _set_role(key, "unknown", alt=alt)

    # 4) Assign positional detail roles (top / mid / bottom)
    nd = len(detail_seq)
    if nd > 0:
        for i, key in enumerate(detail_seq):
            pos = i / float(max(1, nd - 1)) if nd > 1 else 0.0
            cur = info.get(key)
            if cur is None:
                cur = {"role": "unknown", "variant_label": "", "detail_pos": pos, "alt": ""}
                info[key] = cur
            else:
                cur["detail_pos"] = pos
            if cur["role"] == "unknown":
                if nd >= 4 and pos >= 0.72:
                    cur["role"] = "detail_bottom"
                elif pos <= 0.30:
                    cur["role"] = "detail_top"
                else:
                    cur["role"] = "detail_mid"
    return info


def extract_html_roles_from_7z(
    archive_path: pathlib.Path,
    file_to_target_keys: Dict[str, Set[str]],
) -> Tuple[Dict[Tuple[str, str], Dict[str, Any]], Dict[str, int]]:
    """
    Extract DOM/JSON image roles from `html.7z` using system `7z` / `7za` / `7zr` binary.
    Gracefully returns empty dict if `7z` is unavailable in the local environment.
    """
    stats = {"html_files_parsed": 0, "urls_tagged": 0, "variants_mapped": 0, "skipped_no_7z": 0}
    if not archive_path.is_file():
        print(
            f"[html] Archive not found ({archive_path}); skipping DOM section extraction. "
            "Factory/compliance tagging falls back to image+OCR evidence only. "
            "Restore html.7z (7.2 MB, kept in git history) to re-enable DOM parsing.",
            flush=True,
        )
        return {}, stats

    sevenz = shutil.which("7z") or shutil.which("7za") or shutil.which("7zr")
    if not sevenz:
        print("[html] `7z` binary not found in PATH; skipping DOM section extraction (runs on GitHub Actions).", flush=True)
        stats["skipped_no_7z"] = 1
        return {}, stats

    t0 = time.time()
    result: Dict[Tuple[str, str], Dict[str, Any]] = {}
    want_names = set(file_to_target_keys.keys())

    with tempfile.TemporaryDirectory(prefix="audit_html_") as tmpdir:
        print(f"[html] Extracting {archive_path} with {sevenz} ...", flush=True)
        proc = subprocess.run(
            [sevenz, "x", "-y", f"-o{tmpdir}", str(archive_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        if proc.returncode != 0:
            print(f"[html] WARNING: 7z exited with {proc.returncode}: {proc.stderr[:300]}", flush=True)
            return {}, stats

        # Index extracted HTML files by basename
        extracted_map: Dict[str, pathlib.Path] = {}
        for p in pathlib.Path(tmpdir).rglob("*"):
            if p.is_file() and p.suffix.lower() in (".html", ".htm"):
                extracted_map[p.name] = p

        for fname in sorted(want_names):
            hp = extracted_map.get(fname)
            if hp is None:
                continue
            try:
                raw = hp.read_bytes()
                try:
                    txt = raw.decode("utf-8", errors="ignore")
                except Exception:
                    txt = raw.decode("gb18030", errors="ignore")
                per = parse_single_html(txt, file_to_target_keys[fname])
                stats["html_files_parsed"] += 1
                for k, v in per.items():
                    result[(fname, k)] = v
                    stats["urls_tagged"] += 1
                    if v.get("variant_label"):
                        stats["variants_mapped"] += 1
            except Exception as exc:
                print(f"[html] Warn parsing {fname[:40]}: {exc}", flush=True)

    print(
        f"[html] Parsed {stats['html_files_parsed']}/{len(want_names)} HTML files in {time.time()-t0:.1f}s "
        f"({stats['urls_tagged']} URLs tagged, {stats['variants_mapped']} exact SKU variant labels).",
        flush=True,
    )
    return result, stats


# ---------------------------------------------------------------------------
# ML Models (loaded lazily inside `shard` / `retry-errors`)
# ---------------------------------------------------------------------------
class YoloMultiClassDetector:
    """Pure onnxruntime YOLOv8/YOLO11 detector for person (0), 10 animal classes (14–23), teddy bear (77)."""

    def __init__(self, model_path: str, input_size: int = 640, intra_threads: int = 2):
        _require_cv_np()
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, intra_threads)
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self.sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name
        in_shape = self.sess.get_inputs()[0].shape
        if len(in_shape) == 4 and isinstance(in_shape[2], int) and isinstance(in_shape[3], int):
            self.input_size = int(in_shape[2])
        else:
            self.input_size = input_size
        self.target_ids = sorted(COCO_AUDIT_CLASSES.keys())

    def _letterbox(self, img_bgr: Any) -> Tuple[Any, float, int, int]:
        sz = self.input_size
        h, w = img_bgr.shape[:2]
        scale = min(sz / float(w), sz / float(h))
        nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        resized = cv2.resize(img_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((sz, sz, 3), 114, dtype=np.uint8)
        px = (sz - nw) // 2
        py = (sz - nh) // 2
        canvas[py : py + nh, px : px + nw] = resized
        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        blob = (rgb.astype(np.float32) / 255.0).transpose(2, 0, 1)[None, ...]
        return blob, scale, px, py

    def detect(self, img_bgr: Any, conf_thr: float = 0.22) -> Dict[str, Any]:
        h, w = img_bgr.shape[:2]
        blob, scale, px, py = self._letterbox(img_bgr)
        out = self.sess.run(None, {self.input_name: blob})[0]
        if out.ndim == 3:
            out = out[0]

        best_by_cls: Dict[str, float] = {}
        animal_max = 0.0
        teddy_max = 0.0
        person_max = 0.0
        boxes: List[Tuple[int, int, int, int, float, int]] = []

        if out.ndim == 2 and out.shape[1] == 6:
            for row in out:
                sc = float(row[4])
                cid = int(round(float(row[5])))
                if cid not in COCO_AUDIT_CLASSES or sc < conf_thr:
                    continue
                x1 = int(np.clip((row[0] - px) / scale, 0, w))
                y1 = int(np.clip((row[1] - py) / scale, 0, h))
                x2 = int(np.clip((row[2] - px) / scale, 0, w))
                y2 = int(np.clip((row[3] - py) / scale, 0, h))
                if (x2 - x1) < 18 or (y2 - y1) < 18:
                    continue
                boxes.append((x1, y1, x2, y2, sc, cid))
        else:
            preds = out.T if out.shape[0] < out.shape[1] else out
            if preds.shape[1] >= 4 + 78:
                sub = preds[:, [4 + cid for cid in self.target_ids]]
                row_max = sub.max(axis=1)
                mask = row_max >= conf_thr
                if np.any(mask):
                    sel = preds[mask]
                    sel_sub = sub[mask]
                    for r_idx in range(sel.shape[0]):
                        loc_i = int(sel_sub[r_idx].argmax())
                        sc = float(sel_sub[r_idx, loc_i])
                        cid = self.target_ids[loc_i]
                        cx, cy, bw, bh = sel[r_idx, 0], sel[r_idx, 1], sel[r_idx, 2], sel[r_idx, 3]
                        x1 = int(np.clip((cx - bw * 0.5 - px) / scale, 0, w))
                        y1 = int(np.clip((cy - bh * 0.5 - py) / scale, 0, h))
                        x2 = int(np.clip((cx + bw * 0.5 - px) / scale, 0, w))
                        y2 = int(np.clip((cy + bh * 0.5 - py) / scale, 0, h))
                        if (x2 - x1) >= 18 and (y2 - y1) >= 18:
                            boxes.append((x1, y1, x2, y2, sc, cid))

        for _, _, _, _, sc, cid in boxes:
            cname = COCO_AUDIT_CLASSES[cid]
            if sc > best_by_cls.get(cname, 0.0):
                best_by_cls[cname] = sc
            if cid in COCO_ANIMAL_IDS:
                animal_max = max(animal_max, sc)
            elif cid == 77:
                teddy_max = max(teddy_max, sc)
            elif cid == 0:
                person_max = max(person_max, sc)

        # Keep top non-overlapping animal/teddy boxes for focused crop classification
        animal_boxes = sorted(
            [b for b in boxes if b[5] in COCO_ANIMAL_IDS or b[5] == 77],
            key=lambda x: x[4],
            reverse=True,
        )
        kept_boxes: List[Tuple[int, int, int, int, float, int]] = []
        for b in animal_boxes:
            if all(si.box_iou(b[:4], kb[:4]) < 0.45 for kb in kept_boxes):
                kept_boxes.append(b)
                if len(kept_boxes) >= 2:
                    break

        return {
            "best_by_cls": best_by_cls,
            "animal_max": animal_max,
            "teddy_max": teddy_max,
            "person_max": person_max,
            "animal_boxes": kept_boxes,
        }


class OpenClipMultiAuditClassifier:
    """6 independent binary positive-vs-negative SigLIP/CLIP classifiers sharing one image forward pass."""

    def __init__(
        self,
        model_name: str = "ViT-B-16-SigLIP-256",
        pretrained: str = "webli",
        intra_threads: int = 2,
    ):
        _require_cv_np()
        import open_clip
        import torch
        from PIL import Image

        self.torch = torch
        self.PILImage = Image
        torch.set_num_threads(max(1, intra_threads))

        attempts = [(model_name, pretrained)]
        if (model_name, pretrained) != ("ViT-B-32", "laion2b_s34b_b79k"):
            attempts.append(("ViT-B-32", "laion2b_s34b_b79k"))
        if (model_name, pretrained) != ("ViT-B-32", "openai"):
            attempts.append(("ViT-B-32", "openai"))

        model = None
        preprocess = None
        tokenizer = None
        loaded_name = ""
        last_err: Optional[Exception] = None
        for mname, mpre in attempts:
            try:
                print(f"[clip] Loading {mname} ({mpre}) ...", flush=True)
                model, _, preprocess = open_clip.create_model_and_transforms(mname, pretrained=mpre)
                model.eval()
                tokenizer = open_clip.get_tokenizer(mname)
                loaded_name = f"{mname}:{mpre}"
                break
            except Exception as exc:
                print(f"[clip] Failed {mname} ({mpre}): {exc}", flush=True)
                last_err = exc
        if model is None or preprocess is None or tokenizer is None:
            raise RuntimeError(f"Unable to load any CLIP/SigLIP model: {last_err}")

        self.model = model
        self.preprocess = preprocess
        self.loaded_name = loaded_name
        self.is_siglip = "siglip" in loaded_name.lower()

        self.heads: Dict[str, Dict[str, Any]] = {}
        with torch.no_grad():
            for hname, cfg in BINARY_SIGLIP_HEADS.items():
                pos_tags = [t for t, _ in cfg["pos"]]
                pos_txts = [p for _, p in cfg["pos"]]
                neg_txts = list(cfg["neg"])

                pe = model.encode_text(tokenizer(pos_txts))
                pe = pe / pe.norm(dim=-1, keepdim=True).clamp(min=1e-6)
                ne = model.encode_text(tokenizer(neg_txts))
                ne = ne / ne.norm(dim=-1, keepdim=True).clamp(min=1e-6)

                # CLIP cosine margins are ~1.4x wider than SigLIP; adjust gently on fallback
                scale = float(cfg["scale"]) if self.is_siglip else float(cfg["scale"]) * 0.72
                self.heads[hname] = {
                    "pos_tags": pos_tags,
                    "pos_embs": pe.cpu().numpy().astype(np.float32),
                    "neg_embs": ne.cpu().numpy().astype(np.float32),
                    "scale": scale,
                    "bias": float(cfg["bias"]),
                }
        print(f"[clip] Ready: {loaded_name} with {len(self.heads)} independent binary heads.", flush=True)

    def encode_crops(self, crops_bgr: Sequence[Any], batch_size: int = 8) -> Any:
        if not crops_bgr:
            return np.zeros((0, 1), dtype=np.float32)
        tensors = []
        for c in crops_bgr:
            rgb = cv2.cvtColor(c, cv2.COLOR_BGR2RGB)
            tensors.append(self.preprocess(self.PILImage.fromarray(rgb)))
        out_chunks = []
        with self.torch.no_grad():
            for i in range(0, len(tensors), batch_size):
                bt = self.torch.stack(tensors[i : i + batch_size], dim=0)
                emb = self.model.encode_image(bt)
                emb = emb / emb.norm(dim=-1, keepdim=True).clamp(min=1e-6)
                out_chunks.append(emb.cpu().numpy().astype(np.float32))
        return np.concatenate(out_chunks, axis=0)

    def score_embeddings(self, embs: Any) -> Tuple[Dict[str, float], Dict[str, str]]:
        """Aggregate MAX binary sigmoid probability across all crops for each independent head."""
        scores: Dict[str, float] = {k: 0.0 for k in self.heads}
        tags: Dict[str, str] = {k: "" for k in self.heads}
        if embs.shape[0] == 0:
            return scores, tags

        for hname, h in self.heads.items():
            ps = embs @ h["pos_embs"].T  # (M, P)
            ns = embs @ h["neg_embs"].T  # (M, N)

            for r in range(ps.shape[0]):
                p_row = ps[r]
                n_row = ns[r]
                best_pi = int(p_row.argmax())
                p_max = float(p_row[best_pi])
                if p_row.size >= 2:
                    p_top2 = float(np.partition(p_row, -2)[-2:].mean())
                else:
                    p_top2 = p_max
                p_agg = 0.65 * p_max + 0.35 * p_top2

                n_max = float(n_row.max())
                if n_row.size >= 2:
                    n_top2 = float(np.partition(n_row, -2)[-2:].mean())
                else:
                    n_top2 = n_max
                n_agg = 0.60 * n_max + 0.40 * n_top2

                margin = p_agg - n_agg + h["bias"]
                z = max(-20.0, min(20.0, h["scale"] * margin))
                prob = 1.0 / (1.0 + math.exp(-z))
                if prob > scores[hname]:
                    scores[hname] = prob
                    tags[hname] = h["pos_tags"][best_pi]
        return scores, tags


class ProductAuditEngine:
    """Runs YOLO multi-class + YuNet printed-face + adaptive-crop binary SigLIP on one image."""

    def __init__(
        self,
        model_dir: str,
        clip_model: str = "ViT-B-16-SigLIP-256",
        clip_pretrained: str = "webli",
        yolo_conf: float = 0.22,
        yunet_conf: float = 0.58,
        intra_threads: int = 2,
    ):
        _require_cv_np()
        self.yolo_conf = yolo_conf
        self.yunet_conf = yunet_conf

        ym = si.ensure_model_file("yolo11n.onnx", model_dir, min_bytes=1_000_000)
        if not ym:
            ym = si.ensure_model_file("yolov8n.onnx", model_dir, min_bytes=1_000_000)
        self.yolo = YoloMultiClassDetector(ym, intra_threads=intra_threads) if ym else None

        fm = si.ensure_model_file("face_detection_yunet_2023mar.onnx", model_dir, min_bytes=100_000)
        self.yunet = si.YuNetFaceDetector(fm, score_thr=yunet_conf) if fm else None

        self.clip = OpenClipMultiAuditClassifier(
            model_name=clip_model,
            pretrained=clip_pretrained,
            intra_threads=intra_threads,
        )

    @staticmethod
    def _center_crop(img_bgr: Any, frac: float = 0.72) -> Any:
        h, w = img_bgr.shape[:2]
        cw, ch = max(32, int(w * frac)), max(32, int(h * frac))
        x1 = (w - cw) // 2
        y1 = (h - ch) // 2
        return img_bgr[y1 : y1 + ch, x1 : x1 + cw]

    @staticmethod
    def _grid_2x2(img_bgr: Any, overlap: float = 0.08) -> List[Any]:
        h, w = img_bgr.shape[:2]
        mx, my = w // 2, h // 2
        ox, oy = int(w * overlap), int(h * overlap)
        return [
            img_bgr[0 : min(h, my + oy), 0 : min(w, mx + ox)],
            img_bgr[0 : min(h, my + oy), max(0, mx - ox) : w],
            img_bgr[max(0, my - oy) : h, 0 : min(w, mx + ox)],
            img_bgr[max(0, my - oy) : h, max(0, mx - ox) : w],
        ]

    def scan_image(self, img_bgr: Any, priority_tile: bool = False) -> Dict[str, Any]:
        h, w = img_bgr.shape[:2]
        slices = si.slice_tall_image(img_bgr, max_width=1280, max_slices=8)

        yolo_best_cls: Dict[str, float] = {}
        yolo_animal_max = 0.0
        yolo_teddy_max = 0.0
        yolo_person_max = 0.0
        face_count = 0
        face_max_conf = 0.0

        base_crops: List[Any] = []
        extra_crops: List[Any] = []

        for s_idx, sl in enumerate(slices):
            base_crops.append(sl)
            sh, sw = sl.shape[:2]
            if len(slices) == 1 and min(sh, sw) >= 240:
                base_crops.append(self._center_crop(sl, 0.72))

            if self.yolo is not None:
                yr = self.yolo.detect(sl, conf_thr=self.yolo_conf)
                for cn, sc in yr["best_by_cls"].items():
                    if sc > yolo_best_cls.get(cn, 0.0):
                        yolo_best_cls[cn] = sc
                yolo_animal_max = max(yolo_animal_max, yr["animal_max"])
                yolo_teddy_max = max(yolo_teddy_max, yr["teddy_max"])
                yolo_person_max = max(yolo_person_max, yr["person_max"])
                for x1, y1, x2, y2, _, _ in yr["animal_boxes"]:
                    pad_x = int((x2 - x1) * 0.15)
                    pad_y = int((y2 - y1) * 0.15)
                    crop = sl[max(0, y1 - pad_y) : min(sh, y2 + pad_y), max(0, x1 - pad_x) : min(sw, x2 + pad_x)]
                    if crop.size > 0 and len(extra_crops) < 2:
                        extra_crops.append(crop)

            if self.yunet is not None:
                # 2x2 face tiling only on single/first slice of large images for speed
                use_tile = priority_tile and s_idx == 0 and max(sh, sw) >= 520
                faces = self.yunet.detect_faces(sl, enable_tile_pass=use_tile)
                face_count += len(faces)
                for _, _, _, _, fsc in faces:
                    face_max_conf = max(face_max_conf, float(fsc))

        embs = self.clip.encode_crops(base_crops + extra_crops, batch_size=8)
        scores, tags = self.clip.score_embeddings(embs)

        # Adaptive 2x2 tile pass for variant collages / small toys / subtle eyes (e.g. one-eyed squishy)
        max_comp = max(
            scores["animal_creature"],
            scores["face_on_object"],
            scores["statue_doll"],
            scores["human_print_product"],
            scores["cards_gambling"],
        )
        if (
            len(slices) == 1
            and min(h, w) >= 520
            and ((priority_tile and max_comp >= 0.30) or (max_comp >= 0.40))
            and max_comp < 0.72
        ):
            t_crops = self._grid_2x2(slices[0], overlap=0.08)
            t_embs = self.clip.encode_crops(t_crops, batch_size=4)
            t_scores, t_tags = self.clip.score_embeddings(t_embs)
            for k in ("animal_creature", "face_on_object", "statue_doll", "human_print_product", "cards_gambling"):
                if t_scores[k] > scores[k]:
                    scores[k] = t_scores[k]
                    tags[k] = t_tags[k]

        yolo_label_str = ",".join(
            f"{cn}:{sc:.2f}" for cn, sc in sorted(yolo_best_cls.items(), key=lambda x: -x[1])
        )
        # Keep the single strongest tag for quick reading + per-head tag dict
        top_comp_key = max(
            ("animal_creature", "face_on_object", "statue_doll", "human_print_product", "cards_gambling"),
            key=lambda k: scores[k],
        )
        best_tag = f"{top_comp_key}:{tags[top_comp_key]}" if scores[top_comp_key] >= 0.35 else ""
        if scores["factory"] >= 0.45 and scores["factory"] > scores[top_comp_key]:
            best_tag = f"factory:{tags['factory']}"

        return {
            "width": w,
            "height": h,
            "slices_scanned": len(slices),
            "factory_score": round(scores["factory"], 4),
            "factory_tag": tags["factory"],
            "animal_score": round(scores["animal_creature"], 4),
            "animal_tag": tags["animal_creature"],
            "face_object_score": round(scores["face_on_object"], 4),
            "face_object_tag": tags["face_on_object"],
            "statue_doll_score": round(scores["statue_doll"], 4),
            "statue_doll_tag": tags["statue_doll"],
            "human_print_score": round(scores["human_print_product"], 4),
            "human_print_tag": tags["human_print_product"],
            "cards_gambling_score": round(scores["cards_gambling"], 4),
            "cards_gambling_tag": tags["cards_gambling"],
            "yolo_classes": yolo_label_str,
            "yolo_animal_max": round(yolo_animal_max, 4),
            "yolo_teddy_max": round(yolo_teddy_max, 4),
            "yolo_person_max": round(yolo_person_max, 4),
            "yunet_face_count": face_count,
            "yunet_face_max": round(face_max_conf, 4),
            "best_visual_tag": best_tag,
        }


# ---------------------------------------------------------------------------
# Subcommand: prepare (Stdlib-only!)
# ---------------------------------------------------------------------------
def cmd_prepare(args: argparse.Namespace) -> None:
    t0 = time.time()
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1) Load unique_image_links.csv (ONLY these 8,877 rows — no extra 204 products!)
    input_path = pathlib.Path(args.input)
    with input_path.open("r", encoding="utf-8-sig", newline="") as f:
        raw_rows = list(csv.DictReader(f))
    if args.max_images and args.max_images > 0:
        raw_rows = raw_rows[: args.max_images]
    total_rows = len(raw_rows)
    print(f"[prepare] Loaded {total_rows} rows from {input_path}", flush=True)

    # 2) Load .xlsx product metadata + cross-product image repetition
    xlsx_path = find_default_xlsx(args.xlsx)
    prod_meta_by_file: Dict[str, Dict[str, Any]] = {}
    url_to_offers: Dict[str, Set[str]] = collections.defaultdict(set)
    key_to_offers: Dict[str, Set[str]] = collections.defaultdict(set)

    if xlsx_path is not None:
        print(f"[prepare] Reading XLSX metadata: {xlsx_path.name} ...", flush=True)
        sheets = load_xlsx_sheets(xlsx_path, {"পণ্য তালিকা", "ছবির লিংক"})
        for r in sheets.get("পণ্য তালিকা", [])[1:]:
            if len(r) < 11:
                continue
            fn = r[10].strip()
            if not fn:
                continue
            cat = r[0].strip() if len(r) > 0 else ""
            t_zh = r[1].strip() if len(r) > 1 else ""
            price = r[2].strip() if len(r) > 2 else ""
            sales = r[3].strip() if len(r) > 3 else ""
            v_zh = r[5].strip() if len(r) > 5 else ""
            sp_zh = r[6].strip() if len(r) > 6 else ""
            ship = r[7].strip() if len(r) > 7 else ""
            t_en = r[11].strip() if len(r) > 11 else ""
            v_en = r[13].strip() if len(r) > 13 else ""
            sp_en = r[14].strip() if len(r) > 14 else ""
            oid = r[18].strip() if len(r) > 18 else ""

            title_hits = scan_text_compliance(f"{t_zh} {t_en}")
            spec_hits = scan_text_compliance(f"{sp_zh} {sp_en}")
            variants_list = split_variants(v_zh, v_en)
            matched_variants: List[str] = []
            variant_hits: Dict[str, List[str]] = collections.defaultdict(list)
            for vl in variants_list:
                vh = scan_text_compliance(vl)
                if vh:
                    cats_tag = ",".join(sorted(vh.keys()))
                    matched_variants.append(f"{vl} [{cats_tag}]")
                    for ck, kws in vh.items():
                        for kw in kws:
                            if kw not in variant_hits[ck]:
                                variant_hits[ck].append(kw)
            # Also scan English variant text as fallback if ZH had none
            if not variant_hits and v_en:
                evh = scan_text_compliance(v_en)
                for ck, kws in evh.items():
                    variant_hits[ck].extend(kws)

            is_edu_card = bool(EDUCATIONAL_CARD_RE.search(f"{t_zh} {t_en}"))
            prod_meta_by_file[fn] = {
                "file_name": fn,
                "offer_id": oid,
                "category": cat,
                "title_zh": t_zh,
                "title_en": t_en,
                "price_cny": price,
                "sales": sales,
                "ship_area": ship,
                "variants_zh": v_zh,
                "variants_en": v_en,
                "variants_list": variants_list,
                "specs_zh": sp_zh[:400],
                "title_hits": title_hits,
                "variant_hits": dict(variant_hits),
                "spec_hits": spec_hits,
                "matched_variants": matched_variants[:30],
                "is_edu_card": is_edu_card,
            }

        for r in sheets.get("ছবির লিংক", [])[1:]:
            if len(r) < 3:
                continue
            fn = r[0].strip()
            u = norm_url(r[2])
            if not u:
                continue
            oid = (prod_meta_by_file.get(fn, {}).get("offer_id") or fn).strip()
            url_to_offers[u].add(oid)
            key_to_offers[loose_image_key(u)].add(oid)
        print(f"[prepare] Loaded {len(prod_meta_by_file)} product records from XLSX.", flush=True)
    else:
        print("[prepare] WARNING: No .xlsx found; continuing with filenames only.", flush=True)

    # 3) Load previous image_scan_report.csv (to reuse OCR + woman scores — zero duplicate OCR!)
    prev_by_fc: Dict[Tuple[str, str], Dict[str, str]] = {}
    prev_by_canon: Dict[str, Dict[str, str]] = {}
    if args.prev_scan_report and pathlib.Path(args.prev_scan_report).is_file():
        with pathlib.Path(args.prev_scan_report).open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                fn = (r.get("file name") or "").strip()
                c = norm_url(r.get("canonical_url") or r.get("img link") or "")
                if not c:
                    continue
                if fn:
                    prev_by_fc[(fn, c)] = r
                prev_by_canon.setdefault(c, r)
        print(f"[prepare] Loaded {len(prev_by_canon)} cached OCR/woman records from {args.prev_scan_report}", flush=True)
    elif pathlib.Path(args.cleaning_report).is_file():
        # Lightweight fallback if prev_scan_report isn't present (e.g. local text-only test)
        with pathlib.Path(args.cleaning_report).open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                u = norm_url(r.get("Original URL") or "")
                st = (r.get("Status") or "").strip().lower()
                if u and st in ("cleaned", "no_chinese"):
                    prev_by_canon[u] = {
                        "has_chinese": "true" if st == "cleaned" else "false",
                        "has_korean": "false",
                        "cjk_scripts": "chinese" if st == "cleaned" else "none",
                        "chinese_text": (r.get("Erased Chinese Text") or "").strip(),
                        "cleaned_jsdelivr_url": (r.get("Final URL (jsDelivr if modified)") or "").strip(),
                        "has_woman": "unscanned",
                        "woman_score": "0",
                        "child_girl_score": "0",
                        "person_label": "",
                        "detected_by": "",
                    }
        print(f"[prepare] Fallback loaded {len(prev_by_canon)} rows from {args.cleaning_report}", flush=True)

    # 4) Load known_women_links.csv (44 adult women + 5 child girls)
    known_women_map: Dict[str, str] = {}
    if pathlib.Path(args.known_women).is_file():
        with pathlib.Path(args.known_women).open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                c = norm_url(r.get("canonical_url") or r.get("original_url") or "")
                cat = (r.get("category") or "woman").strip().lower()
                if c:
                    known_women_map[c] = "true" if cat == "woman" else "child_girl"

    # 5) Load manual_review_edits.csv (368 verified user edits — highest priority, preserved verbatim!)
    edits_by_fc: Dict[Tuple[str, str], Dict[str, str]] = {}
    edits_by_canon: Dict[str, Dict[str, str]] = {}
    notable_cjk_exceptions: List[Dict[str, str]] = []
    if args.manual_edits and pathlib.Path(args.manual_edits).is_file():
        with pathlib.Path(args.manual_edits).open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                fn = (r.get("file name") or "").strip()
                c = norm_url(r.get("canonical_url") or r.get("img link") or "")
                if not c:
                    continue
                if fn:
                    edits_by_fc[(fn, c)] = r
                edits_by_canon[c] = r
                if (r.get("cjk_scripts") or "") not in ("", "none") and (r.get("has_chinese") or "") == "false":
                    notable_cjk_exceptions.append({
                        "row_id": r.get("row_id", ""),
                        "file_name": fn,
                        "has_woman": r.get("has_woman", ""),
                        "cjk_scripts": r.get("cjk_scripts", ""),
                        "chinese_char_count": r.get("chinese_char_count", "0"),
                        "chinese_text": (r.get("chinese_text") or "")[:90],
                    })
        print(f"[prepare] Loaded {len(edits_by_canon)} manual review edits from {args.manual_edits}", flush=True)

    # 6) Extract DOM section roles + SKU variant image labels from html.7z (if `7z` available)
    file_to_target_keys: Dict[str, Set[str]] = collections.defaultdict(set)
    for r in raw_rows:
        fn = (r.get("file name") or "").strip()
        u = (r.get("img link") or "").strip()
        if fn and u:
            file_to_target_keys[fn].add(loose_image_key(u))

    html_roles: Dict[Tuple[str, str], Dict[str, Any]] = {}
    html_stats = {"html_files_parsed": 0, "urls_tagged": 0, "variants_mapped": 0, "skipped_no_7z": 0}
    if not args.skip_html_archive:
        html_roles, html_stats = extract_html_roles_from_7z(pathlib.Path(args.html_archive), file_to_target_keys)

    # 7) Build rows_index.csv (all 8,877 rows) & deduplicated tasks.jsonl
    rows_index: List[Dict[str, Any]] = []
    seen_canon: Dict[str, Dict[str, Any]] = {}
    tasks: List[Dict[str, Any]] = []

    url_type_counts = collections.Counter()
    role_counts = collections.Counter()
    skipped_icons = 0
    dedup_saved = 0

    for idx, r in enumerate(raw_rows, 1):
        fn = (r.get("file name") or "").strip()
        orig_u = (r.get("img link") or "").strip()
        canon = norm_url(orig_u)
        lkey = loose_image_key(orig_u)
        pm = prod_meta_by_file.get(fn, {})

        url_type, url_reason = classify_url_pattern(orig_u)
        url_type_counts[url_type] += 1

        # Cross-product distinct offerId count (max of exact canonical & loose key)
        o_exact = url_to_offers.get(canon, set())
        o_loose = key_to_offers.get(lkey, set())
        offer_repeat_cnt = max(len(o_exact), len(o_loose), 1)
        # Also detect seller id
        sm = SELLER_ID_RE.search(orig_u)
        seller_id = sm.group(1) if sm else ""

        hinfo = html_roles.get((fn, lkey), {})
        dom_role = hinfo.get("role", "unknown")
        role_counts[dom_role] += 1
        sku_variant_label = hinfo.get("variant_label", "")
        sku_variant_hits = scan_text_compliance(sku_variant_label) if sku_variant_label else {}

        # Merge previous OCR/woman + manual edits (edits take top priority!)
        prev = prev_by_fc.get((fn, canon)) or prev_by_canon.get(canon) or {}
        edit = edits_by_fc.get((fn, canon)) or edits_by_canon.get(canon)

        has_woman = prev.get("has_woman", "unscanned") or "unscanned"
        woman_score = prev.get("woman_score", "0") or "0"
        child_girl_score = prev.get("child_girl_score", "0") or "0"
        has_chinese = prev.get("has_chinese", "unscanned") or "unscanned"
        has_korean = prev.get("has_korean", "false") or "false"
        cjk_scripts = prev.get("cjk_scripts", "none") or "none"
        chinese_text = (prev.get("chinese_text") or "").strip()
        cleaned_url = (prev.get("cleaned_jsdelivr_url") or "").strip()
        prev_w = prev.get("width", "")
        prev_h = prev.get("height", "")
        manual_edited = "false"

        if canon in known_women_map and has_woman == "unscanned":
            has_woman = known_women_map[canon]
            woman_score = "1.0" if has_woman == "true" else "0.0"

        if edit is not None:
            has_woman = (edit.get("has_woman") or has_woman).strip()
            has_chinese = (edit.get("has_chinese") or has_chinese).strip()
            if edit.get("woman_score"):
                woman_score = edit["woman_score"]
            if edit.get("child_girl_score"):
                child_girl_score = edit["child_girl_score"]
            if edit.get("chinese_text") and not chinese_text:
                chinese_text = edit["chinese_text"].strip()
            if edit.get("cjk_scripts") and cjk_scripts == "none":
                cjk_scripts = edit["cjk_scripts"].strip()
            if edit.get("width") and not prev_w:
                prev_w = edit["width"]
            if edit.get("height") and not prev_h:
                prev_h = edit["height"]
            manual_edited = "true"

        ocr_factory_kws = scan_factory_text(chinese_text)
        ocr_comp_hits = scan_text_compliance(chinese_text)

        is_alias = canon in seen_canon
        is_skip_icon = url_type in ("ui_icon", "gif_icon")

        rows_index.append({
            "row_id": idx,
            "file name": fn,
            "offer_id": pm.get("offer_id", ""),
            "category": pm.get("category", ""),
            "img link": orig_u,
            "canonical_url": canon,
            "loose_key": lkey,
            "is_dedup_alias": "true" if is_alias else "false",
            "seller_id": seller_id,
            "url_type": url_type,
            "url_reason": url_reason,
            "dom_role": dom_role,
            "sku_variant_label": sku_variant_label,
            "sku_variant_hits_json": json.dumps(sku_variant_hits, ensure_ascii=False) if sku_variant_hits else "",
            "offer_repeat_count": offer_repeat_cnt,
            "has_woman": has_woman,
            "woman_score": woman_score,
            "child_girl_score": child_girl_score,
            "has_chinese": has_chinese,
            "has_korean": has_korean,
            "cjk_scripts": cjk_scripts,
            "chinese_text": chinese_text[:360],
            "cleaned_jsdelivr_url": cleaned_url,
            "prev_width": prev_w,
            "prev_height": prev_h,
            "manual_edited": manual_edited,
            "ocr_factory_kws": ",".join(ocr_factory_kws),
            "ocr_comp_hits_json": json.dumps(ocr_comp_hits, ensure_ascii=False) if ocr_comp_hits else "",
        })

        if is_alias:
            dedup_saved += 1
            # Upgrade priority_tile if another file containing same canonical URL is a toy
            if pm.get("category", "") in TILE_PRIORITY_CATEGORIES:
                seen_canon[canon]["priority_tile"] = True
            continue

        if is_skip_icon:
            skipped_icons += 1
            seen_canon[canon] = {"skip": True, "priority_tile": False}
            continue

        task = {
            "canonical_url": canon,
            "download_url": orig_u,
            "url_type": url_type,
            "dom_role": dom_role,
            "category": pm.get("category", ""),
            "priority_tile": pm.get("category", "") in TILE_PRIORITY_CATEGORIES,
        }
        seen_canon[canon] = task
        tasks.append(task)

    # Save manifest artifacts
    si.write_csv_bom(out_dir / "rows_index.csv", list(rows_index[0].keys()) if rows_index else ["row_id"], rows_index)
    with (out_dir / "tasks.jsonl").open("w", encoding="utf-8") as f:
        for t in tasks:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    # Save product metadata only for HTML files present in unique_image_links.csv
    present_files = sorted(set(r["file name"] for r in rows_index))
    filtered_meta = {
        fn: prod_meta_by_file.get(fn, {
            "file_name": fn, "offer_id": "", "category": "", "title_zh": fn.rsplit(".", 1)[0],
            "title_en": "", "price_cny": "", "sales": "", "ship_area": "",
            "variants_zh": "", "variants_en": "", "variants_list": [], "specs_zh": "",
            "title_hits": {}, "variant_hits": {}, "spec_hits": {}, "matched_variants": [], "is_edu_card": False,
        })
        for fn in present_files
    }
    (out_dir / "product_meta.json").write_text(json.dumps(filtered_meta, ensure_ascii=False), encoding="utf-8")

    prep_stats = {
        "total_rows": total_rows,
        "unique_html_files": len(present_files),
        "unique_offer_ids": len({v["offer_id"] for v in filtered_meta.values() if v.get("offer_id")}),
        "unique_canonical_urls": len(seen_canon),
        "dedup_saved": dedup_saved,
        "skipped_icons": skipped_icons,
        "tasks_to_scan": len(tasks),
        "url_type_counts": dict(url_type_counts),
        "dom_role_counts": dict(role_counts),
        "html_stats": html_stats,
        "manual_edits_loaded": len(edits_by_canon),
        "prev_scan_reused": len(prev_by_canon),
        "notable_cjk_exceptions": notable_cjk_exceptions,
        "elapsed_sec": round(time.time() - t0, 2),
    }
    (out_dir / "prepare_stats.json").write_text(json.dumps(prep_stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[prepare] Done in {prep_stats['elapsed_sec']}s | rows={total_rows}, files={len(present_files)}, "
        f"offers={prep_stats['unique_offer_ids']}, tasks={len(tasks)}, dedup={dedup_saved}, icons_skipped={skipped_icons}",
        flush=True,
    )


# ---------------------------------------------------------------------------
# Subcommand: shard (ML visual scan — NO OCR!)
# ---------------------------------------------------------------------------
SHARD_FIELDS = [
    "canonical_url", "status", "error", "width", "height", "slices_scanned",
    "factory_score", "factory_tag",
    "animal_score", "animal_tag",
    "face_object_score", "face_object_tag",
    "statue_doll_score", "statue_doll_tag",
    "human_print_score", "human_print_tag",
    "cards_gambling_score", "cards_gambling_tag",
    "yolo_classes", "yolo_animal_max", "yolo_teddy_max", "yolo_person_max",
    "yunet_face_count", "yunet_face_max", "best_visual_tag",
]


def _flush_shard(path: pathlib.Path, rows: List[Dict[str, Any]]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    si.write_csv_bom(tmp, SHARD_FIELDS, rows)
    tmp.replace(path)


def _run_visual_tasks(
    my_tasks: List[Dict[str, Any]],
    out_csv: pathlib.Path,
    engine: ProductAuditEngine,
    dl_workers: int = 12,
    timeout: int = 18,
    retries: int = 3,
    label: str = "shard",
) -> None:
    _require_cv_np()
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, Any]] = []
    done_urls: Set[str] = set()

    if out_csv.is_file():
        with out_csv.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("canonical_url") and r.get("status") != "error":
                    results.append(r)
                    done_urls.add(r["canonical_url"])

    todo = [t for t in my_tasks if t["canonical_url"] not in done_urls]
    print(f"[{label}] Total={len(my_tasks)}, resumed={len(done_urls)}, todo={len(todo)}", flush=True)
    if not todo:
        _flush_shard(out_csv, results)
        return

    t0 = time.time()
    errs = 0
    chunk_size = max(16, dl_workers * 3)
    sess = si.make_http_session(retries=retries, pool_size=max(16, dl_workers * 2))

    def _blank_err(cu: str, err_msg: str, status: str = "error", iw: Any = "", ih: Any = "") -> Dict[str, Any]:
        return {
            "canonical_url": cu, "status": status, "error": err_msg,
            "width": iw, "height": ih, "slices_scanned": 0,
            "factory_score": 0, "factory_tag": "",
            "animal_score": 0, "animal_tag": "",
            "face_object_score": 0, "face_object_tag": "",
            "statue_doll_score": 0, "statue_doll_tag": "",
            "human_print_score": 0, "human_print_tag": "",
            "cards_gambling_score": 0, "cards_gambling_tag": "",
            "yolo_classes": "", "yolo_animal_max": 0, "yolo_teddy_max": 0, "yolo_person_max": 0,
            "yunet_face_count": 0, "yunet_face_max": 0, "best_visual_tag": "",
        }

    def _fetch(t: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Any], str]:
        du = t["download_url"]
        if du.startswith("//"):
            du = "https:" + du
        fb = [t["canonical_url"]] if t["canonical_url"] != du else []
        img_bgr, err = si.download_image(sess, du, fb, timeout=float(timeout))
        return t, img_bgr, err

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, dl_workers)) as pool:
            for start in range(0, len(todo), chunk_size):
                batch = todo[start : start + chunk_size]
                futs = [pool.submit(_fetch, t) for t in batch]
                for fut in concurrent.futures.as_completed(futs):
                    t, img, err = fut.result()
                    cu = t["canonical_url"]
                    if err or img is None:
                        errs += 1
                        results.append(_blank_err(cu, err or "decode_failed"))
                        continue
                    ih, iw = img.shape[:2]
                    if ih < 45 and iw < 45:
                        results.append(_blank_err(cu, "", status="skipped_tiny", iw=iw, ih=ih))
                        continue
                    try:
                        sr = engine.scan_image(img, priority_tile=bool(t.get("priority_tile")))
                        results.append({"canonical_url": cu, "status": "ok", "error": "", **sr})
                    except Exception as exc:
                        errs += 1
                        results.append(_blank_err(cu, f"scan_exc:{str(exc)[:120]}", iw=iw, ih=ih))

                done_now = len(results) - len(done_urls)
                el = max(0.1, time.time() - t0)
                print(
                    f"[{label}] {done_now}/{len(todo)} ({done_now/el:.2f} img/s) | errors={errs}",
                    flush=True,
                )
                if done_now % 80 < chunk_size:
                    _flush_shard(out_csv, results)
    finally:
        sess.close()
        _flush_shard(out_csv, results)
        print(f"[{label}] Flushed {len(results)} rows to {out_csv}", flush=True)


def cmd_shard(args: argparse.Namespace) -> None:
    manifest_dir = pathlib.Path(args.manifest_dir)
    tasks_path = manifest_dir / "tasks.jsonl"
    all_tasks = [json.loads(line) for line in tasks_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    my_tasks = [t for i, t in enumerate(all_tasks) if (i % args.total_shards) == args.shard_index]

    threads = args.cpu_threads if args.cpu_threads > 0 else max(1, min(4, os.cpu_count() or 2))
    engine = ProductAuditEngine(
        model_dir=args.model_dir,
        clip_model=args.clip_model,
        clip_pretrained=args.clip_pretrained,
        yolo_conf=args.yolo_conf,
        yunet_conf=args.yunet_conf,
        intra_threads=threads,
    )
    _run_visual_tasks(
        my_tasks=my_tasks,
        out_csv=pathlib.Path(args.out_csv),
        engine=engine,
        dl_workers=args.download_workers,
        timeout=args.timeout,
        retries=args.retries,
        label=f"shard-{args.shard_index}/{args.total_shards}",
    )


def cmd_retry_errors(args: argparse.Namespace) -> None:
    prev_report = pathlib.Path(args.prev_report)
    if not prev_report.is_file():
        raise FileNotFoundError(f"Previous report not found: {prev_report}")

    with prev_report.open("r", encoding="utf-8-sig", newline="") as f:
        prev_rows = list(csv.DictReader(f))

    err_tasks: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for r in prev_rows:
        if r.get("audit_status") != "error":
            continue
        cu = (r.get("canonical_url") or norm_url(r.get("img link", ""))).strip()
        if not cu or cu in seen:
            continue
        seen.add(cu)
        err_tasks.append({
            "canonical_url": cu,
            "download_url": (r.get("img link") or cu).strip(),
            "url_type": r.get("url_type", ""),
            "dom_role": r.get("dom_role", "unknown"),
            "category": r.get("category", ""),
            "priority_tile": r.get("category", "") in TILE_PRIORITY_CATEGORIES,
        })

    out_csv = pathlib.Path(args.out_csv)
    if not err_tasks:
        print("[retry-errors] 0 error rows to retry!", flush=True)
        _flush_shard(out_csv, [])
        return

    threads = args.cpu_threads if args.cpu_threads > 0 else max(1, min(4, os.cpu_count() or 2))
    engine = ProductAuditEngine(
        model_dir=args.model_dir,
        clip_model=args.clip_model,
        clip_pretrained=args.clip_pretrained,
        yolo_conf=args.yolo_conf,
        yunet_conf=args.yunet_conf,
        intra_threads=threads,
    )
    _run_visual_tasks(
        my_tasks=err_tasks,
        out_csv=out_csv,
        engine=engine,
        dl_workers=max(4, args.download_workers // 2),
        timeout=max(25, args.timeout),
        retries=max(4, args.retries),
        label="retry-errors",
    )


# ---------------------------------------------------------------------------
# Scoring & Tiering Logic (Option ক: non-destructive review tiers + Rule #3)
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


def evaluate_factory_tier(
    url_type: str,
    dom_role: str,
    offer_repeat: int,
    ocr_factory_kws: str,
    factory_score: float,
    factory_thr: float,
    has_visual: bool,
) -> Tuple[str, str]:
    """
    Non-destructive review tier for factory/certificate/review/repeated images (Option ক):
      ui_icon | review_thumb | factory_high | factory_maybe | product_photo
    """
    reasons: List[str] = []
    if url_type in ("ui_icon", "gif_icon"):
        return "ui_icon", f"url:{url_type}"
    if url_type == "review_rate" or dom_role == "review":
        if url_type == "review_rate":
            reasons.append("url:buyer_review_rate")
        if dom_role == "review":
            reasons.append("dom:review_section")
        return "review_thumb", "; ".join(reasons)

    points = 0
    if url_type == "cbucrm":
        points += 3
        reasons.append("url:cbucrm")
    elif url_type == "ciroom":
        points += 3
        reasons.append("url:1688ciroom")
    elif url_type == "auth_doc":
        # Note: some av-auth-doc images are real product photos (e.g. #2401 wooden spatula), so keep as maybe unless boosted
        points += 1
        reasons.append("url:av_auth_doc")
    elif url_type == "ui_banner":
        points += 2
        reasons.append("url:ui_banner")

    if dom_role == "factory_section":
        points += 3
        reasons.append("dom:factory_section")
    elif dom_role == "detail_bottom":
        reasons.append("dom:detail_bottom")

    if offer_repeat >= 3:
        points += 2
        reasons.append(f"repeat:{offer_repeat}_offers")
    elif offer_repeat == 2:
        reasons.append("repeat:2_offers")

    kws = [k for k in (ocr_factory_kws or "").split(",") if k]
    if len(kws) >= 2:
        points += 3
        reasons.append(f"ocr:{','.join(kws[:4])}")
    elif len(kws) == 1:
        points += 1
        reasons.append(f"ocr:{kws[0]}")

    if has_visual:
        if factory_score >= factory_thr:
            points += 3
            reasons.append(f"siglip:{factory_score:.2f}")
        elif factory_score >= max(0.36, factory_thr - 0.14):
            points += 1
            reasons.append(f"siglip_maybe:{factory_score:.2f}")
            if dom_role == "detail_bottom":
                points += 1
            if offer_repeat >= 2:
                points += 1

    # Protect gallery/variant images slightly unless strong direct signal
    if dom_role in ("gallery", "variant") and url_type == "cib_product" and points < 4:
        if points >= 2:
            return "factory_maybe", "; ".join(reasons)
        return "product_photo", "; ".join(reasons)

    if points >= 3:
        return "factory_high", "; ".join(reasons)
    if points >= 1 or offer_repeat >= 2:
        if points >= 1:
            return "factory_maybe", "; ".join(reasons)
    return "product_photo", "; ".join(reasons)


def audit_live_products_csv_readonly(
    products_csv: pathlib.Path,
    three_groups_csv: pathlib.Path,
    known_women_path: pathlib.Path,
    manual_edits_path: pathlib.Path,
    unique_rows: List[Dict[str, Any]],
    prod_meta: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Read-only empty-image check for live `data/products.csv` (691 rows) — ZERO extra downloads."""
    if not products_csv.is_file():
        return []

    woman_canons: Set[str] = set()
    woman_local_files: Set[str] = set()
    if known_women_path.is_file():
        with known_women_path.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if (r.get("category") or "").strip().lower() == "woman":
                    c = norm_url(r.get("canonical_url") or r.get("original_url") or "")
                    if c:
                        woman_canons.add(c)
                    lf = (r.get("local_cleaned_file") or "").strip()
                    if lf:
                        woman_local_files.add(pathlib.Path(lf).name)

    if manual_edits_path.is_file():
        with manual_edits_path.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if (r.get("has_woman") or "").strip() == "true":
                    c = norm_url(r.get("canonical_url") or r.get("img link") or "")
                    if c:
                        woman_canons.add(c)

    # Also include high-confidence non-edited woman rows from unique_rows
    for r in unique_rows:
        if r.get("has_woman") == "true":
            woman_canons.add(r["canonical_url"])

    # Index clean backup URLs by HTML file and by canonical URL
    clean_by_file: Dict[str, List[str]] = collections.defaultdict(list)
    url_to_files: Dict[str, Set[str]] = collections.defaultdict(set)
    for r in unique_rows:
        fn = r["file name"]
        cu = r["canonical_url"]
        url_to_files[cu].add(fn)
        if (
            r.get("has_woman") not in ("true", "maybe")
            and r.get("factory_tier") not in ("factory_high", "review_thumb", "ui_icon")
        ):
            clean_by_file[fn].append(r["img link"])

    # Map title/URL -> offerIds from three_groups_products_cleaned.csv for helpful diagnosis
    tg_offers_by_name: Dict[str, List[str]] = {}
    if three_groups_csv.is_file():
        with three_groups_csv.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                nm = (r.get("Product Name") or "").strip().lower()[:60]
                oids = sorted(set(OFFER_ID_URL_RE.findall(" ".join(r.values()))))
                if nm and oids:
                    tg_offers_by_name[nm] = oids

    # Resolve cleaned-image filename -> original canonical URL
    local_to_orig_canon: Dict[str, str] = {}
    if known_women_path.is_file():
        with known_women_path.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                lf = (r.get("local_cleaned_file") or "").strip()
                c = norm_url(r.get("canonical_url") or r.get("original_url") or "")
                if lf and c:
                    local_to_orig_canon[pathlib.Path(lf).name] = c

    out: List[Dict[str, Any]] = []
    img_cols = [f"Image {i}" for i in range(1, 6)]
    with products_csv.open("r", encoding="utf-8-sig", newline="") as f:
        for idx, r in enumerate(csv.DictReader(f), 1):
            urls = [(r.get(c) or "").strip() for c in img_cols if (r.get(c) or "").strip()]
            if not urls:
                continue
            rem = [
                u for u in urls
                if norm_url(u) not in woman_canons
                and not any(ln in u for ln in woman_local_files)
            ]
            if len(rem) < len(urls) and len(rem) <= 2:
                # Find backup clean images in unique_image_links.csv
                matched_files: Set[str] = set()
                for u in urls:
                    cu = norm_url(u)
                    matched_files.update(url_to_files.get(cu, set()))
                    for ln, oc in local_to_orig_canon.items():
                        if ln in u:
                            matched_files.update(url_to_files.get(oc, set()))
                backups: List[str] = []
                for mf in sorted(matched_files):
                    for bu in clean_by_file.get(mf, []):
                        if bu not in backups:
                            backups.append(bu)
                sku = (r.get("SKU") or "").strip()
                pname = (r.get("Product Name") or "").strip()
                oids = tg_offers_by_name.get(pname.lower()[:60], [])
                risk = "EMPTY_0" if len(rem) == 0 else ("LOW_1" if len(rem) == 1 else "LOW_2")
                out.append({
                    "source": "data/products.csv",
                    "id_or_sku": sku or f"row_{idx}",
                    "offer_id": ";".join(oids),
                    "file_or_product": pname[:120],
                    "category": (r.get("Category") or "").strip(),
                    "total_links": len(urls),
                    "removed_woman": len(urls) - len(rem),
                    "remaining_after_woman": len(rem),
                    "remaining_after_factory": len(rem),
                    "remaining_after_all": len(rem),
                    "risk_level": risk,
                    "backup_clean_count": len(backups),
                    "backup_sample_urls": " | ".join(backups[:5]),
                    "note": (
                        f"unique_image_links.csv-এ {len(backups)}টি বিকল্প পরিষ্কার ছবি আছে"
                        if backups else "html.7z/.xlsx-এ নেই — 1688 থেকে বিকল্প ছবি লাগবে বা হাইড করুন"
                    ),
                })
    return out


# ---------------------------------------------------------------------------
# Subcommand: merge (Stdlib-only!)
# ---------------------------------------------------------------------------
def cmd_merge(args: argparse.Namespace) -> None:
    manifest_dir = pathlib.Path(args.manifest_dir)
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    with (manifest_dir / "rows_index.csv").open("r", encoding="utf-8-sig", newline="") as f:
        rows_index = list(csv.DictReader(f))
    prod_meta: Dict[str, Dict[str, Any]] = json.loads((manifest_dir / "product_meta.json").read_text(encoding="utf-8"))
    prep_stats: Dict[str, Any] = json.loads((manifest_dir / "prepare_stats.json").read_text(encoding="utf-8"))

    # Load all shard CSVs (and optional base/retry CSVs)
    vis_by_canon: Dict[str, Dict[str, str]] = {}
    shards_dir = pathlib.Path(args.shards_dir) if args.shards_dir else None

    if args.prev_report and pathlib.Path(args.prev_report).is_file():
        with pathlib.Path(args.prev_report).open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                cu = (r.get("canonical_url") or "").strip()
                if cu and r.get("audit_status") in ("ok", "skipped_tiny", "error"):
                    vis_by_canon[cu] = {
                        "canonical_url": cu,
                        "status": r.get("audit_status", "text_only"),
                        "error": r.get("audit_error", ""),
                        **{k: r.get(k, "") for k in SHARD_FIELDS if k not in ("canonical_url", "status", "error")},
                    }

    shard_files: List[pathlib.Path] = []
    if shards_dir and shards_dir.exists():
        shard_files = sorted(shards_dir.rglob("*.csv"))
    for sf in shard_files:
        with sf.open("r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                cu = (r.get("canonical_url") or "").strip()
                if not cu:
                    continue
                prev = vis_by_canon.get(cu)
                # Prefer non-error results over error results
                if prev is None or (prev.get("status") == "error" and r.get("status") != "error") or r.get("status") == "ok":
                    vis_by_canon[cu] = r

    has_any_visual = any(v.get("status") == "ok" for v in vis_by_canon.values())
    f_thr = float(args.factory_threshold)
    c_hi = float(args.compliance_high_threshold)
    c_mb = float(args.compliance_maybe_threshold)

    print(
        f"[merge] rows={len(rows_index)}, shard_files={len(shard_files)}, "
        f"visual_records={len(vis_by_canon)}, thresholds=(fac={f_thr}, hi={c_hi}, mb={c_mb})",
        flush=True,
    )

    image_rows: List[Dict[str, Any]] = []
    by_file_rows: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)

    for r in rows_index:
        fn = r["file name"]
        is_first_of_file = fn not in by_file_rows
        cu = r["canonical_url"]
        pm = prod_meta.get(fn, {})
        url_type = r["url_type"]
        dom_role = r["dom_role"]
        offer_rep = _i(r.get("offer_repeat_count"), 1)
        ocr_fac = r.get("ocr_factory_kws", "")
        sku_vl = r.get("sku_variant_label", "")
        sku_vh: Dict[str, List[str]] = json.loads(r["sku_variant_hits_json"]) if r.get("sku_variant_hits_json") else {}
        ocr_ch: Dict[str, List[str]] = json.loads(r["ocr_comp_hits_json"]) if r.get("ocr_comp_hits_json") else {}

        v = vis_by_canon.get(cu)
        if url_type in ("ui_icon", "gif_icon"):
            a_status, a_err = "skipped_icon", ""
            has_vis = False
        elif v is not None:
            a_status = v.get("status", "ok")
            a_err = v.get("error", "")
            has_vis = a_status == "ok"
        else:
            a_status, a_err = "text_only", ""
            has_vis = False

        w_px = (v.get("width") if v else "") or r.get("prev_width", "")
        h_px = (v.get("height") if v else "") or r.get("prev_height", "")
        fac_sc = _f(v.get("factory_score") if v else 0)
        ani_sc = _f(v.get("animal_score") if v else 0)
        face_sc = _f(v.get("face_object_score") if v else 0)
        stat_sc = _f(v.get("statue_doll_score") if v else 0)
        hpr_sc = _f(v.get("human_print_score") if v else 0)
        crd_sc = _f(v.get("cards_gambling_score") if v else 0)
        y_ani = _f(v.get("yolo_animal_max") if v else 0)
        y_ted = _f(v.get("yolo_teddy_max") if v else 0)
        y_per = _f(v.get("yolo_person_max") if v else 0)
        y_cls = (v.get("yolo_classes") if v else "") or ""
        yn_cnt = _i(v.get("yunet_face_count") if v else 0)
        yn_max = _f(v.get("yunet_face_max") if v else 0)
        best_vtag = (v.get("best_visual_tag") if v else "") or ""

        fac_tier, fac_reasons = evaluate_factory_tier(
            url_type=url_type,
            dom_role=dom_role,
            offer_repeat=offer_rep,
            ocr_factory_kws=ocr_fac,
            factory_score=fac_sc,
            factory_thr=f_thr,
            has_visual=has_vis,
        )

        # Combine visual + YOLO + YuNet + SKU variant keyword + OCR keyword per compliance category
        comp_flags_hi: List[str] = []
        comp_flags_mb: List[str] = []
        comp_reasons: List[str] = []

        def _check_cat(
            cat_key: str,
            vis_sc: float,
            vis_tag: str,
            extra_hi: bool = False,
            extra_mb: bool = False,
            extra_note: str = "",
        ) -> str:
            kw_sku = sku_vh.get(cat_key, [])
            kw_ocr = ocr_ch.get(cat_key, [])
            reasons_local: List[str] = []
            if kw_sku:
                reasons_local.append(f"sku_kw:{','.join(kw_sku[:3])}")
            if kw_ocr:
                reasons_local.append(f"ocr_kw:{','.join(kw_ocr[:3])}")
            if extra_note:
                reasons_local.append(extra_note)
            if has_vis and vis_sc >= c_mb:
                reasons_local.append(f"siglip:{vis_sc:.2f}({vis_tag})" if vis_tag else f"siglip:{vis_sc:.2f}")

            tier = "none"
            if (
                (has_vis and vis_sc >= c_hi)
                or extra_hi
                or kw_sku
                or (kw_ocr and has_vis and vis_sc >= c_mb * 0.85)
                or (len(kw_ocr) >= 2 and not has_vis)
            ):
                tier = "high"
                comp_flags_hi.append(cat_key)
            elif (has_vis and vis_sc >= c_mb) or extra_mb or kw_ocr:
                tier = "maybe"
                comp_flags_mb.append(cat_key)

            if tier != "none" and reasons_local:
                comp_reasons.append(f"{cat_key}[{';'.join(reasons_local)}]")
            return tier

        # Suppress compliance false hits on clear UI icons/factory certs unless text matches
        skip_vis_comp = fac_tier in ("ui_icon",)
        t_animal = _check_cat(
            "animal_creature",
            0.0 if skip_vis_comp else ani_sc,
            (v.get("animal_tag") if v else "") or "",
            extra_hi=(not skip_vis_comp and (y_ani >= 0.48 or y_ted >= 0.45)),
            extra_mb=(not skip_vis_comp and (y_ani >= 0.25 or y_ted >= 0.25)),
            extra_note=(
                f"yolo:animal={y_ani:.2f}" if y_ani >= 0.25 else (f"yolo:teddy={y_ted:.2f}" if y_ted >= 0.25 else "")
            ),
        )
        t_face = _check_cat(
            "face_on_object",
            0.0 if skip_vis_comp else face_sc,
            (v.get("face_object_tag") if v else "") or "",
        )
        t_statue = _check_cat(
            "statue_doll",
            0.0 if skip_vis_comp else stat_sc,
            (v.get("statue_doll_tag") if v else "") or "",
        )
        t_hprint = _check_cat(
            "human_print_product",
            0.0 if skip_vis_comp else hpr_sc,
            (v.get("human_print_tag") if v else "") or "",
            extra_mb=(not skip_vis_comp and yn_cnt >= 2 and yn_max >= 0.72 and hpr_sc >= max(0.32, c_mb - 0.08)),
            extra_note=(f"yunet:{yn_cnt}faces({yn_max:.2f})" if yn_cnt >= 2 and hpr_sc >= 0.32 else ""),
        )
        t_cards = _check_cat(
            "cards_gambling",
            0.0 if skip_vis_comp else crd_sc,
            (v.get("cards_gambling_tag") if v else "") or "",
        )

        # Product-level title/variant hits attached cleanly for single-CSV loading inside product_audit_tool.html
        p_title_hits = pm.get("title_hits") or {}
        p_var_hits = pm.get("variant_hits") or {}

        out_row = {
            "row_id": r["row_id"],
            "file name": fn,
            "offer_id": pm.get("offer_id", ""),
            "category": pm.get("category", ""),
            "title_zh": (pm.get("title_zh") or "")[:180],
            "title_en": (pm.get("title_en") or "")[:180],
            "price_cny": pm.get("price_cny", ""),
            "img link": r["img link"],
            "canonical_url": cu,
            "is_dedup_alias": r["is_dedup_alias"],
            "seller_id": r["seller_id"],
            "width": w_px,
            "height": h_px,
            "url_type": url_type,
            "dom_role": dom_role,
            "sku_variant_label": sku_vl,
            "offer_repeat_count": offer_rep,
            "factory_tier": fac_tier,
            "factory_score": f"{fac_sc:.4f}",
            "factory_tag": (v.get("factory_tag") if v else "") or "",
            "factory_reasons": fac_reasons,
            "animal_tier": t_animal,
            "animal_score": f"{ani_sc:.4f}",
            "face_object_tier": t_face,
            "face_object_score": f"{face_sc:.4f}",
            "statue_doll_tier": t_statue,
            "statue_doll_score": f"{stat_sc:.4f}",
            "human_print_tier": t_hprint,
            "human_print_score": f"{hpr_sc:.4f}",
            "cards_gambling_tier": t_cards,
            "cards_gambling_score": f"{crd_sc:.4f}",
            "compliance_max_score": f"{max(ani_sc, face_sc, stat_sc, hpr_sc, crd_sc):.4f}",
            "compliance_flags_high": ",".join(comp_flags_hi),
            "compliance_flags_maybe": ",".join(comp_flags_mb),
            "compliance_reasons": " | ".join(comp_reasons)[:360],
            "yolo_classes": y_cls,
            "yunet_face_count": yn_cnt,
            "best_visual_tag": best_vtag,
            "product_title_flags": ",".join(sorted(p_title_hits.keys())),
            "product_variant_flags": ",".join(sorted(p_var_hits.keys())),
            "product_matched_variants": " || ".join(pm.get("matched_variants") or [])[:450],
            "product_all_variants": (" || ".join((pm.get("variants_list") or [])[:80])) if is_first_of_file else "",
            "is_edu_card": "true" if pm.get("is_edu_card") else "false",
            "has_woman": r["has_woman"],
            "woman_score": r["woman_score"],
            "has_chinese": r["has_chinese"],
            "has_korean": r["has_korean"],
            "cjk_scripts": r["cjk_scripts"],
            "chinese_text": r["chinese_text"],
            "cleaned_jsdelivr_url": r["cleaned_jsdelivr_url"],
            "manual_edited": r["manual_edited"],
            "audit_status": a_status,
            "audit_error": a_err,
        }
        image_rows.append(out_row)
        by_file_rows[fn].append(out_row)

    # ------------------------------------------------------------------
    # Roll up to product-level summary (958 HTML files) + Rule #3 logic
    # ------------------------------------------------------------------
    prod_rows_out: List[Dict[str, Any]] = []
    empty_audit_rows: List[Dict[str, Any]] = []

    for fn in sorted(by_file_rows.keys()):
        items = by_file_rows[fn]
        pm = prod_meta.get(fn, {})
        n_total = len(items)

        n_woman = sum(1 for x in items if x["has_woman"] == "true")
        n_woman_mb = sum(1 for x in items if x["has_woman"] == "maybe")
        n_fac_hi = sum(1 for x in items if x["factory_tier"] == "factory_high")
        n_fac_mb = sum(1 for x in items if x["factory_tier"] == "factory_maybe")
        n_rev = sum(1 for x in items if x["factory_tier"] == "review_thumb")
        n_icon = sum(1 for x in items if x["factory_tier"] == "ui_icon")
        n_rep = sum(1 for x in items if _i(x["offer_repeat_count"]) >= 2)
        n_cjk = sum(1 for x in items if x["has_chinese"] == "true")
        n_err = sum(1 for x in items if x["audit_status"] == "error")

        # Remaining image counts across progressive removal stages
        rem_w = sum(1 for x in items if x["has_woman"] != "true")
        rem_wf = sum(
            1 for x in items
            if x["has_woman"] != "true" and x["factory_tier"] not in ("factory_high", "review_thumb", "ui_icon")
        )
        prod_photos = [x for x in items if x["factory_tier"] not in ("factory_high", "review_thumb", "ui_icon")]
        flagged_hi_imgs = [x for x in prod_photos if x["compliance_flags_high"]]
        flagged_mb_imgs = [x for x in prod_photos if (not x["compliance_flags_high"]) and x["compliance_flags_maybe"]]

        rem_all = sum(
            1 for x in items
            if x["has_woman"] != "true"
            and x["factory_tier"] not in ("factory_high", "review_thumb", "ui_icon")
            and not x["compliance_flags_high"]
        )

        # Aggregate max scores & category flags
        cat_keys = ("animal_creature", "face_on_object", "statue_doll", "human_print_product", "cards_gambling")
        score_cols = {
            "animal_creature": "animal_score",
            "face_on_object": "face_object_score",
            "statue_doll": "statue_doll_score",
            "human_print_product": "human_print_score",
            "cards_gambling": "cards_gambling_score",
        }
        tier_cols = {
            "animal_creature": "animal_tier",
            "face_on_object": "face_object_tier",
            "statue_doll": "statue_doll_tier",
            "human_print_product": "human_print_tier",
            "cards_gambling": "cards_gambling_tier",
        }

        title_hits = pm.get("title_hits") or {}
        var_hits = pm.get("variant_hits") or {}
        spec_hits = pm.get("spec_hits") or {}

        max_scores = {ck: max((_f(x[score_cols[ck]]) for x in prod_photos), default=0.0) for ck in cat_keys}
        hi_img_cnt = {ck: sum(1 for x in prod_photos if x[tier_cols[ck]] == "high") for ck in cat_keys}
        mb_img_cnt = {ck: sum(1 for x in prod_photos if x[tier_cols[ck]] == "maybe") for ck in cat_keys}

        p_flags_hi: List[str] = []
        p_flags_mb: List[str] = []
        p_reasons: List[str] = []
        for ck in cat_keys:
            r_parts = []
            if ck in title_hits:
                r_parts.append(f"title:{','.join(title_hits[ck][:3])}")
            if ck in var_hits:
                r_parts.append(f"variant:{','.join(var_hits[ck][:3])}")
            if ck in spec_hits:
                r_parts.append(f"spec:{','.join(spec_hits[ck][:2])}")
            if hi_img_cnt[ck] > 0:
                r_parts.append(f"img_hi:{hi_img_cnt[ck]}(max={max_scores[ck]:.2f})")
            elif mb_img_cnt[ck] > 0:
                r_parts.append(f"img_mb:{mb_img_cnt[ck]}(max={max_scores[ck]:.2f})")

            if ck in title_hits or hi_img_cnt[ck] > 0 or ck in var_hits:
                p_flags_hi.append(ck)
            elif ck in spec_hits or mb_img_cnt[ck] > 0:
                p_flags_mb.append(ck)
            if r_parts:
                p_reasons.append(f"{ck}[{';'.join(r_parts)}]")

        # Collect excluded variants & images per Rule #3
        excl_variants: List[str] = list(pm.get("matched_variants") or [])
        for x in flagged_hi_imgs:
            sv = x.get("sku_variant_label", "").strip()
            if sv and not any(ev.startswith(sv) for ev in excl_variants):
                excl_variants.append(f"{sv} [{x['compliance_flags_high']}]")
        excl_img_urls = [x["img link"] for x in flagged_hi_imgs]

        # Decide suggested_action (honoring Rule #3: partial variant hits KEEP the product!)
        n_pp = max(1, len(prod_photos))
        hi_ratio = len(flagged_hi_imgs) / float(n_pp)
        if title_hits and not (pm.get("is_edu_card") and set(title_hits.keys()) == {"cards_gambling"}):
            # Whole product title itself names an excluded item
            prod_has_vis = any(x["audit_status"] == "ok" for x in prod_photos)
            if len(prod_photos) >= 4 and len(flagged_hi_imgs) == 0 and prod_has_vis and var_hits:
                suggested = "exclude_variants_only"
            else:
                suggested = "exclude_product"
        elif hi_ratio >= 0.60 and len(flagged_hi_imgs) >= 2:
            suggested = "exclude_product"
        elif len(flagged_hi_imgs) == 1 and len(prod_photos) == 1:
            suggested = "exclude_product"
        elif flagged_hi_imgs or var_hits:
            suggested = "exclude_variants_only"
        elif p_flags_mb or (pm.get("is_edu_card") and "cards_gambling" in title_hits):
            suggested = "maybe_review"
        else:
            suggested = "clean"

        # Top 4 representative thumbnails (flagged images first, else gallery first)
        ranked_thumbs = sorted(
            items,
            key=lambda x: (
                0 if x["compliance_flags_high"] else (1 if x["compliance_flags_maybe"] else 2),
                -_f(x["compliance_max_score"]),
                0 if x["dom_role"] == "gallery" else (1 if x["dom_role"] == "variant" else 2),
                _i(x["row_id"]),
            ),
        )
        top_thumbs = " | ".join(x["img link"] for x in ranked_thumbs[:4])

        prod_rows_out.append({
            "file name": fn,
            "offer_id": pm.get("offer_id", ""),
            "category": pm.get("category", ""),
            "title_zh": (pm.get("title_zh") or "")[:200],
            "title_en": (pm.get("title_en") or "")[:200],
            "price_cny": pm.get("price_cny", ""),
            "total_links": n_total,
            "woman_links": n_woman,
            "woman_maybe_links": n_woman_mb,
            "chinese_links": n_cjk,
            "factory_high_links": n_fac_hi,
            "factory_maybe_links": n_fac_mb,
            "review_thumb_links": n_rev,
            "icon_links": n_icon,
            "repeated_links": n_rep,
            "flagged_high_images": len(flagged_hi_imgs),
            "flagged_maybe_images": len(flagged_mb_imgs),
            "remaining_after_woman": rem_w,
            "remaining_after_factory": rem_wf,
            "remaining_after_all": rem_all,
            "animal_max": f"{max_scores['animal_creature']:.4f}",
            "face_object_max": f"{max_scores['face_on_object']:.4f}",
            "statue_doll_max": f"{max_scores['statue_doll']:.4f}",
            "human_print_max": f"{max_scores['human_print_product']:.4f}",
            "cards_gambling_max": f"{max_scores['cards_gambling']:.4f}",
                    "flags_high": ",".join(p_flags_hi),
                    "flags_maybe": ",".join(p_flags_mb),
                    "is_edu_card": "true" if pm.get("is_edu_card") else "false",
                    "suggested_action": suggested,
                    # v1 সিদ্ধান্তalis রেখে দিই যাতে তুলনা করা যায়
                    "suggested_action_v1": suggested,
                    "reasons": " | ".join(p_reasons)[:450],
            "total_variants": len(pm.get("variants_list") or []),
            "all_variants": " || ".join((pm.get("variants_list") or [])[:80]),
            "excluded_variants": " || ".join(excl_variants[:30]),
            "excluded_image_urls": " | ".join(excl_img_urls[:30]),
            "sample_thumbs": top_thumbs,
            "errors": n_err,
        })

        # Empty / low-link safety audit (report rows that drop to <= 2 OR already <= 1)
        if rem_all <= 2 or rem_wf <= 2 or rem_w <= 2:
            if rem_w == 0 or rem_wf == 0 or rem_all == 0:
                risk = "EMPTY_0"
            elif rem_w == 1 or rem_wf == 1 or rem_all == 1:
                risk = "LOW_1"
            else:
                risk = "LOW_2"
            parts_note = []
            if n_total == 1:
                parts_note.append("মূল ফাইলেই মাত্র ১টি ছবি")
            if n_woman > 0:
                parts_note.append(f"মহিলা:{n_woman}")
            if n_fac_hi + n_rev > 0:
                parts_note.append(f"ফ্যাক্টরি/রিভিউ:{n_fac_hi+n_rev}")
            if n_icon > 0:
                parts_note.append(f"UIআইকন:{n_icon}")
            if flagged_hi_imgs:
                parts_note.append(f"কমপ্লায়েন্স:{len(flagged_hi_imgs)}")
            empty_audit_rows.append({
                "source": "unique_image_links.csv",
                "id_or_sku": pm.get("offer_id", "") or fn[:28],
                "offer_id": pm.get("offer_id", ""),
                "file_or_product": fn,
                "category": pm.get("category", ""),
                "total_links": n_total,
                "removed_woman": n_woman,
                "remaining_after_woman": rem_w,
                "remaining_after_factory": rem_wf,
                "remaining_after_all": rem_all,
                "risk_level": risk,
                "backup_clean_count": 0,
                "backup_sample_urls": "",
                "note": ", ".join(parts_note) if parts_note else "কম ছবি",
            })

    # ------------------------------------------------------------------
    # v2 সিদ্ধান্ত (নতুন নিয়ম): soft লেবেল কখনো বাদ নয় + ম্যানুয়াল লক
    # ------------------------------------------------------------------
    v2_stats: Dict[str, Any] = {}
    if getattr(args, "rules", "v1") == "v2":
        import audit_rules as ar  # লোকাল ইমপোর্ট — v1 ব্যবহারে কোনো প্রভাব নেই

        locked = ar.ManualLock.load(args.decisions_csv)
        by_offer: Dict[str, List[Dict[str, Any]]] = {}
        for im in image_rows:
            o = str(im.get("offer_id") or "").strip()
            if o:
                by_offer.setdefault(o, []).append(im)

        changed = 0
        v2_changes: List[Dict[str, Any]] = []
        for p in prod_rows_out:
            offer = str(p.get("offer_id") or "").strip()
            pm_row = prod_meta.get(p["file name"], {}) or {}
            d = ar.decide_product_v2(
                offer_id=offer,
                file_name=p["file name"],
                title_en=p.get("title_en", ""),
                title_zh=p.get("title_zh", ""),
                image_rows=by_offer.get(offer, []),
                title_hits=pm_row.get("title_hits") or {},
                variant_hits=pm_row.get("variant_hits") or {},
                is_edu_card=str(p.get("is_edu_card", "false")) == "true",
                manual_lock=locked,
                hard_ratio_exclude=float(getattr(args, "hard_ratio", 0.70)),
            )
            old = p.get("suggested_action", "")
            new = d["decision"]
            if old != new:
                changed += 1
                v2_changes.append(
                    {"file name": p["file name"], "offer_id": offer, "title": p.get("title_en", ""),
                     "v1": old, "v2": new, "why": " | ".join(d["reasons"])}
                )
            p["suggested_action_v2"] = new
            p["v2_reasons"] = " | ".join(d["reasons"])[:450]
            p["v2_is_manual"] = "true" if d["is_manual"] else "false"
            p["v2_hard_ratio"] = f"{d['hard_ratio']:.4f}"
            p["v2_soft_count"] = str(d["soft_count"])
            p["v2_empty_risk"] = "true" if d["empty_risk"] else "false"
            if d["excluded_urls"]:
                p["excluded_image_urls"] = " | ".join(d["excluded_urls"][:30])
            if d["excluded_variants"]:
                p["excluded_variants"] = " || ".join(d["excluded_variants"][:30])
            # v2 = চূড়ান্ত সিদ্ধান্ত
            p["suggested_action"] = new

        # ম্যানুয়াল লক কভারেজ মাপা
        all_keys = {str(p.get("offer_id") or "").strip() for p in prod_rows_out}
        all_keys |= {p["file name"] for p in prod_rows_out}
        lock_hit = len([o for o in locked.offers() if o in all_keys])
        v2_stats = {
            "rules": "v2",
            "manual_locked_total": len(locked),
            "manual_locked_matched": lock_hit,
            "changed_rows": changed,
            "decisions_csv": str(args.decisions_csv),
            "changes": v2_changes[:200],
            "final_counts": {},
        }
        for p in prod_rows_out:
            k = p.get("suggested_action", "")
            v2_stats["final_counts"][k] = v2_stats["final_counts"].get(k, 0) + 1
        si.write_csv_bom(
            out_dir / "v2_decision_changes.csv",
            ["file name", "offer_id", "title", "v1", "v2", "why"],
            v2_changes,
        )
        print(f"[v2] rules applied — changed {changed} rows, manual locks matched {lock_hit}/{len(locked)}", flush=True)

    # Add read-only live data/products.csv empty-image audit (ZERO extra downloads!)
    live_empty = audit_live_products_csv_readonly(
        products_csv=pathlib.Path(args.products_csv),
        three_groups_csv=pathlib.Path(args.three_groups_csv),
        known_women_path=pathlib.Path(args.known_women),
        manual_edits_path=pathlib.Path(args.manual_edits),
        unique_rows=image_rows,
        prod_meta=prod_meta,
    )
    empty_audit_rows.extend(live_empty)
    risk_ord = {"EMPTY_0": 0, "LOW_1": 1, "LOW_2": 2}
    empty_audit_rows.sort(key=lambda x: (0 if x["source"] == "data/products.csv" else 1, risk_ord.get(x["risk_level"], 9), _i(x["remaining_after_woman"])))

    # ------------------------------------------------------------------
    # Write full UTF-8-BOM CSV bundle
    # ------------------------------------------------------------------
    img_hdr = list(image_rows[0].keys()) if image_rows else ["row_id"]
    prod_hdr = list(prod_rows_out[0].keys()) if prod_rows_out else ["file name"]
    empty_hdr = [
        "source", "id_or_sku", "offer_id", "file_or_product", "category",
        "total_links", "removed_woman", "remaining_after_woman", "remaining_after_factory",
        "remaining_after_all", "risk_level", "backup_clean_count", "backup_sample_urls", "note",
    ]

    si.write_csv_bom(out_dir / "image_audit_report.csv", img_hdr, image_rows)
    si.write_csv_bom(out_dir / "product_compliance_summary.csv", prod_hdr, prod_rows_out)

    fac_all = sorted(
        [x for x in image_rows if x["factory_tier"] in ("factory_high", "factory_maybe", "review_thumb") or _i(x["offer_repeat_count"]) >= 2],
        key=lambda x: ({"factory_high": 0, "review_thumb": 1, "factory_maybe": 2}.get(x["factory_tier"], 3), -_f(x["factory_score"])),
    )
    fac_hi = [x for x in image_rows if x["factory_tier"] == "factory_high"]
    fac_mb = [x for x in image_rows if x["factory_tier"] == "factory_maybe"]
    rev_th = [x for x in image_rows if x["factory_tier"] == "review_thumb"]
    rep_rows = sorted([x for x in image_rows if _i(x["offer_repeat_count"]) >= 2], key=lambda x: (-_i(x["offer_repeat_count"]), x["canonical_url"]))
    err_rows = [x for x in image_rows if x["audit_status"] == "error"]

    si.write_csv_bom(out_dir / "factory_images_report.csv", img_hdr, fac_all)
    si.write_csv_bom(out_dir / "factory_high_links.csv", img_hdr, fac_hi)
    si.write_csv_bom(out_dir / "factory_maybe_links.csv", img_hdr, fac_mb)
    si.write_csv_bom(out_dir / "review_thumb_links.csv", img_hdr, rev_th)
    si.write_csv_bom(out_dir / "repeated_across_products.csv", img_hdr, rep_rows)
    si.write_csv_bom(out_dir / "audit_errors.csv", img_hdr, err_rows)

    def _prod_for(ck: str) -> List[Dict[str, Any]]:
        s_col = {
            "animal_creature": "animal_max",
            "face_on_object": "face_object_max",
            "statue_doll": "statue_doll_max",
            "human_print_product": "human_print_max",
            "cards_gambling": "cards_gambling_max",
        }[ck]
        hits = [
            p for p in prod_rows_out
            if ck in p["flags_high"].split(",") or ck in p["flags_maybe"].split(",")
        ]
        hits.sort(key=lambda p: (0 if ck in p["flags_high"].split(",") else 1, -_f(p[s_col])))
        return hits

    f_animal = _prod_for("animal_creature")
    f_face = _prod_for("face_on_object")
    f_statue = _prod_for("statue_doll")
    f_hprint = _prod_for("human_print_product")
    f_cards = _prod_for("cards_gambling")
    clean_prods = [p for p in prod_rows_out if p["suggested_action"] == "clean"]
    excl_whole = [p for p in prod_rows_out if p["suggested_action"] == "exclude_product"]
    excl_part = [p for p in prod_rows_out if p["suggested_action"] == "exclude_variants_only"]
    maybe_prods = [p for p in prod_rows_out if p["suggested_action"] == "maybe_review"]

    si.write_csv_bom(out_dir / "flagged_animal_creature.csv", prod_hdr, f_animal)
    si.write_csv_bom(out_dir / "flagged_face_on_object.csv", prod_hdr, f_face)
    si.write_csv_bom(out_dir / "flagged_statue_doll.csv", prod_hdr, f_statue)
    si.write_csv_bom(out_dir / "flagged_human_print.csv", prod_hdr, f_hprint)
    si.write_csv_bom(out_dir / "flagged_cards_gambling.csv", prod_hdr, f_cards)
    si.write_csv_bom(out_dir / "clean_products.csv", prod_hdr, clean_prods)
    si.write_csv_bom(out_dir / "empty_products_audit.csv", empty_hdr, empty_audit_rows)

    # Copy offline review HTML tool right into bundle directory if present
    tool_src = pathlib.Path("product_audit_tool.html")
    if tool_src.is_file():
        shutil.copy2(tool_src, out_dir / "product_audit_tool.html")

    # Summary Markdown (Bengali)
    u_empty_w = sum(1 for x in empty_audit_rows if x["source"] == "unique_image_links.csv" and _i(x["remaining_after_woman"]) == 0)
    u_empty_wf = sum(1 for x in empty_audit_rows if x["source"] == "unique_image_links.csv" and _i(x["remaining_after_factory"]) == 0)
    u_empty_all = sum(1 for x in empty_audit_rows if x["source"] == "unique_image_links.csv" and _i(x["remaining_after_all"]) == 0)
    live_empty_0 = sum(1 for x in live_empty if x["risk_level"] == "EMPTY_0")
    live_low_1 = sum(1 for x in live_empty if x["risk_level"] == "LOW_1")

    hs = prep_stats.get("html_stats") or {}
    mode_lbl = "ভিজ্যুয়াল + টেক্সট + HTML DOM" if has_any_visual else "শুধু টেক্সট + URL + HTML DOM (`text_only`)"

    md = [
        "# প্রোডাক্ট ও ফ্যাক্টরি ইমেজ অডিট সামারি",
        "",
        f"- **স্ক্যান মোড:** {mode_lbl}",
        f"- **মোট ইমেজ রো (`unique_image_links.csv` — কোনো বাড়তি ছবি নয়):** **{len(image_rows)}** (`{len(prod_rows_out)}` HTML ফাইল, `{prep_stats.get('unique_offer_ids', 0)}` ইউনিক 1688 `offerId`)",
        f"- **`html.7z` পার্স:** {hs.get('html_files_parsed', 0)} ফাইল | {hs.get('urls_tagged', 0)} URL সেকশন ট্যাগড | {hs.get('variants_mapped', 0)} এক্স্যাক্ট SKU ভ্যারিয়েন্ট ম্যাপড",
        f"- **আগের রিপোর্ট ও এডিট:** `{prep_stats.get('prev_scan_reused', 0)}` OCR/মহিলা রেকর্ড রিইউজড + **`{prep_stats.get('manual_edits_loaded', 0)}` ম্যানুয়াল এডিট সংরক্ষিত**",
        f"- **থ্রেশহোল্ড:** `factory={f_thr:.2f}`, `compliance_high={c_hi:.2f}`, `compliance_maybe={c_mb:.2f}`",
        "",
        "## ১. ফ্যাক্টরি, সার্টিফিকেট ও রিভিউ ছবি *(অপশন ক: শুধু ট্যাগ করা — রিভিউ করে ১ ক্লিকে বাদ দিন)*",
        "",
        "| ক্যাটাগরি | লিংক সংখ্যা | ফাইল |",
        "| :--- | ---: | :--- |",
        f"| 🏭 ফ্যাক্টরি / সার্টিফিকেট — নিশ্চিত (`factory_high`) | **{len(fac_hi)}** | `factory_high_links.csv` |",
        f"| 🤔 ফ্যাক্টরি — সন্দেহজনক (`factory_maybe`) | **{len(fac_mb)}** | `factory_maybe_links.csv` |",
        f"| 💬 ক্রেতা রিভিউ থাম্বনেইল (`-rate.`) | **{len(rev_th)}** | `review_thumb_links.csv` |",
        f"| 🔁 একাধিক ভিন্ন পণ্যে (`≥2 offerId`) রিপিট | **{len(rep_rows)}** | `repeated_across_products.csv` |",
        f"| ❌ ডাউনলোড / স্ক্যান এরর | **{len(err_rows)}** | `audit_errors.csv` |",
        "",
        "## ২. পণ্য কমপ্লায়েন্স অডিট (`958` HTML ফাইল)",
        "",
        "| ক্যাটাগরি | ফ্ল্যাগড পণ্য | ফাইল |",
        "| :--- | ---: | :--- |",
        f"| 🐾 প্রাণী / কার্টুন প্রাণী (`animal_creature`) | **{len(f_animal)}** | `flagged_animal_creature.csv` |",
        f"| 👁️ একচোখা / কুমড়া / চোখ-মুখ আঁকা (`face_on_object`) | **{len(f_face)}** | `flagged_face_on_object.csv` |",
        f"| 🗿 মূর্তি / পুতুল / ফিগার (`statue_doll`) | **{len(f_statue)}** | `flagged_statue_doll.csv` |",
        f"| 🧑 মানুষ / তারকা প্রিন্ট পণ্য (`human_print_product`) | **{len(f_hprint)}** | `flagged_human_print.csv` |",
        f"| 🃏 কার্ড / জুয়া / ডাইস (`cards_gambling`) | **{len(f_cards)}** | `flagged_cards_gambling.csv` |",
        "",
        "### প্রস্তাবিত সিদ্ধান্ত *(নিয়ম ৩: আংশিক ভ্যারিয়েন্ট হলে শুধু ছবি+ভ্যারিয়েন্ট বাদ, পণ্য থাকবে)*",
        f"- 🚫 **পুরো পণ্য বাদ (`exclude_product`):** **{len(excl_whole)}**",
        f"- ✂️ **শুধু নির্দিষ্ট ছবি ও ভ্যারিয়েন্ট বাদ (`exclude_variants_only`):** **{len(excl_part)}**",
        f"- 🤔 **সন্দেহজনক — দ্রুত দেখুন (`maybe_review`):** **{len(maybe_prods)}**",
        f"- ✅ **পরিষ্কার (`clean`):** **{len(clean_prods)}** (`clean_products.csv`)",
        "",
        "## ৩. ফাঁকা-পণ্য সেফটি অডিট (`empty_products_audit.csv`)",
        f"- **`unique_image_links.csv` (`0` লিংক বাকি):** মহিলা বাদে **{u_empty_w}** | মহিলা+ফ্যাক্টরি বাদে **{u_empty_wf}** | সব ফ্ল্যাগড বাদে **{u_empty_all}**",
        f"- **`data/products.csv` (রিড-অনলি, বাড়তি ডাউনলোড ছাড়া):** `0` ছবি = **{live_empty_0}** | মাত্র `1` ছবি = **{live_low_1}**",
    ]

    notables = prep_stats.get("notable_cjk_exceptions") or []
    if notables:
        md += [
            "",
            "## ৪. ম্যানুয়াল এডিট অডিট নোট *(আপনার সিদ্ধান্ত অপরিবর্তিত রাখা হয়েছে)*",
            "আগে চাইনিজ OCR ধরা পড়েছিল কিন্তু `manual_review_edits.csv`-এ `has_chinese=false` করা রো:",
        ]
        for nt in notables[:10]:
            md.append(
                f"- `#{nt['row_id']}` (woman=`{nt['has_woman']}`, {nt['chinese_char_count']} অক্ষর): `{nt['chinese_text'][:60]}`"
            )

    md_text = "\n".join(md) + "\n"
    (out_dir / "audit_summary.md").write_text(md_text, encoding="utf-8")
    print(md_text, flush=True)


# ---------------------------------------------------------------------------
# Subcommand: empty-audit (standalone quick stdlib check)
# ---------------------------------------------------------------------------
def cmd_empty_audit(args: argparse.Namespace) -> None:
    tmp_out = pathlib.Path(args.out_dir)
    tmp_out.mkdir(parents=True, exist_ok=True)
    # Run lightweight text_only prepare + merge reusing provided paths
    prep_ns = argparse.Namespace(
        input=args.input,
        xlsx=args.xlsx,
        html_archive=args.html_archive,
        skip_html_archive=args.skip_html_archive,
        prev_scan_report=args.prev_scan_report,
        cleaning_report=args.cleaning_report,
        known_women=args.known_women,
        manual_edits=args.manual_edits,
        out_dir=str(tmp_out / "manifest"),
        max_images=0,
    )
    cmd_prepare(prep_ns)
    merge_ns = argparse.Namespace(
        manifest_dir=str(tmp_out / "manifest"),
        shards_dir="",
        prev_report="",
        out_dir=str(tmp_out / "bundle"),
        factory_threshold=0.58,
        compliance_high_threshold=0.60,
        compliance_maybe_threshold=0.42,
        products_csv=args.products_csv,
        three_groups_csv=args.three_groups_csv,
        known_women=args.known_women,
        manual_edits=args.manual_edits,
    )
    cmd_merge(merge_ns)


# ---------------------------------------------------------------------------
# CLI Parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="1688 Product Compliance, Factory Image & Empty-Product Auditor")
    sub = p.add_subparsers(dest="command", required=True)

    # prepare
    pp = sub.add_parser("prepare", help="Parse XLSX + html.7z + previous OCR + manual edits into shard tasks")
    pp.add_argument("--input", default=DEFAULT_INPUT_CSV)
    pp.add_argument("--xlsx", default="")
    pp.add_argument("--html-archive", default=DEFAULT_HTML_ARCHIVE)
    pp.add_argument("--skip-html-archive", action="store_true")
    pp.add_argument("--prev-scan-report", default="")
    pp.add_argument("--cleaning-report", default=DEFAULT_CLEANING_REPORT)
    pp.add_argument("--known-women", default=DEFAULT_KNOWN_WOMEN)
    pp.add_argument("--manual-edits", default=DEFAULT_MANUAL_EDITS)
    pp.add_argument("--out-dir", default="audit_work/manifest")
    pp.add_argument("--max-images", type=int, default=0)

    # shard
    ps = sub.add_parser("shard", help="Run visual factory + 5-category compliance scan on one shard (NO OCR)")
    ps.add_argument("--manifest-dir", default="audit_work/manifest")
    ps.add_argument("--shard-index", type=int, required=True)
    ps.add_argument("--total-shards", type=int, required=True)
    ps.add_argument("--out-csv", required=True)
    ps.add_argument("--model-dir", default=si.DEFAULT_MODEL_DIR)
    ps.add_argument("--clip-model", default="ViT-B-16-SigLIP-256")
    ps.add_argument("--clip-pretrained", default="webli")
    ps.add_argument("--yolo-conf", type=float, default=0.22)
    ps.add_argument("--yunet-conf", type=float, default=0.58)
    ps.add_argument("--download-workers", type=int, default=12)
    ps.add_argument("--timeout", type=int, default=18)
    ps.add_argument("--retries", type=int, default=3)
    ps.add_argument("--cpu-threads", type=int, default=0)

    # merge
    pm = sub.add_parser("merge", help="Merge shard results and write 16-file report bundle + summary")
    pm.add_argument("--manifest-dir", default="audit_work/manifest")
    pm.add_argument("--shards-dir", default="")
    pm.add_argument("--prev-report", default="")
    pm.add_argument("--out-dir", default="audit_work/bundle")
    pm.add_argument("--factory-threshold", type=float, default=0.58)
    pm.add_argument("--compliance-high-threshold", type=float, default=0.60)
    pm.add_argument("--compliance-maybe-threshold", type=float, default=0.42)
    pm.add_argument("--products-csv", default=DEFAULT_PRODUCTS_CSV)
    pm.add_argument("--three-groups-csv", default=DEFAULT_THREE_GROUPS_CSV)
    pm.add_argument("--known-women", default=DEFAULT_KNOWN_WOMEN)
    pm.add_argument("--manual-edits", default=DEFAULT_MANUAL_EDITS)
    # ---- v2 নিয়ম (soft লেবেল কখনো বাদ নয় + ম্যানুয়াল লক) ----
    pm.add_argument(
        "--rules",
        choices=["v1", "v2"],
        default="v2",
        help="সিদ্ধান্তের নিয়ম: v1=পুরোনো (soft লেবেলেও বাদ), v2=নতুন (সুপারিশ করা)",
    )
    pm.add_argument(
        "--decisions-csv",
        default=DEFAULT_DECISIONS_CSV,
        help="আপনার হাতে দেওয়া সিদ্ধান্ত (lock) — v2-এ কখনো বদলাবে না",
    )
    pm.add_argument(
        "--hard-ratio",
        type=float,
        default=0.70,
        help="hard লেবেল (blind box, trading card) শতকরা কত ছবিতে থাকলে পুরো পণ্য বাদ (default 0.70)",
    )

    # retry-errors
    pr = sub.add_parser("retry-errors", help="Retry failed image URLs from a previous image_audit_report.csv")
    pr.add_argument("--prev-report", required=True)
    pr.add_argument("--out-csv", required=True)
    pr.add_argument("--model-dir", default=si.DEFAULT_MODEL_DIR)
    pr.add_argument("--clip-model", default="ViT-B-16-SigLIP-256")
    pr.add_argument("--clip-pretrained", default="webli")
    pr.add_argument("--yolo-conf", type=float, default=0.22)
    pr.add_argument("--yunet-conf", type=float, default=0.58)
    pr.add_argument("--download-workers", type=int, default=8)
    pr.add_argument("--timeout", type=int, default=28)
    pr.add_argument("--retries", type=int, default=4)
    pr.add_argument("--cpu-threads", type=int, default=0)

    # empty-audit (text-only all-in-one)
    pe = sub.add_parser("empty-audit", help="Quick stdlib-only text+URL+HTML+empty-product audit (0 downloads)")
    pe.add_argument("--input", default=DEFAULT_INPUT_CSV)
    pe.add_argument("--xlsx", default="")
    pe.add_argument("--html-archive", default=DEFAULT_HTML_ARCHIVE)
    pe.add_argument("--skip-html-archive", action="store_true")
    pe.add_argument("--prev-scan-report", default="")
    pe.add_argument("--cleaning-report", default=DEFAULT_CLEANING_REPORT)
    pe.add_argument("--known-women", default=DEFAULT_KNOWN_WOMEN)
    pe.add_argument("--manual-edits", default=DEFAULT_MANUAL_EDITS)
    pe.add_argument("--products-csv", default=DEFAULT_PRODUCTS_CSV)
    pe.add_argument("--three-groups-csv", default=DEFAULT_THREE_GROUPS_CSV)
    pe.add_argument("--out-dir", default="audit_work/text_only")

    return p


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "prepare":
        cmd_prepare(args)
    elif args.command == "shard":
        cmd_shard(args)
    elif args.command == "merge":
        cmd_merge(args)
    elif args.command == "retry-errors":
        cmd_retry_errors(args)
    elif args.command == "empty-audit":
        cmd_empty_audit(args)
    else:
        parser.error(f"Unknown command: {args.command}")


if __name__ == "__main__":
    main()
