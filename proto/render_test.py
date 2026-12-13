#!/usr/bin/env python3
"""Prototype: render English into detected blank boxes."""
import json
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

# বাংলা মন্তব্য: আপনার ৯০০টি ছবির সবচেয়ে বেশি আসা শব্দের English অভিধান (wholesale বাদ)
DICT = {
    "源头工厂": None, "源头": None, "工厂": None, "厂家": None, "源头厂家": None,
    "跨境": None, "跨境电商": None, "跨境专供": None, "外贸专供": None,
    "支持": None, "支持定制": None, "可定制": None, "定制": None, "小单定制": None,
    "现货": None, "现货速发": None, "大量现货": None, "量大价优": None, "量大从优": None,
    "代发": None, "一件代发": None, "贴牌": None, "贴标代发": None, "超级工厂": None,
    "认证": None, "3C认证": None, "品质保障": None, "验厂": None, "支持验厂": None,
    "批发": None, "直销": None, "厂家直销": None, "新品": None, "爆款": None, "热卖": None,
    # --- features (translate!) ---
    "快速沸腾": "Fast Boiling",
    "电动连发水枪": "Electric Auto Water Gun",
    "双层防烫": "Double-layer anti-scald",
    "无线便携": "Wireless & Portable",
    "一机多用": "Multi-purpose",
    "持久续航": "Long Battery Life",
    "高压冲洗": "High-pressure wash",
    "大容量": "Large Capacity",
    "不锈钢": "Stainless Steel",
    "加厚材质": "Thickened material",
    "环保材质": "Eco-friendly material",
    "操作简单": "Easy to operate",
    "一键出泡": "One-touch foam",
    "多种规格": "Multiple sizes",
    "优质电机": "Premium motor",
    "强劲电机": "Powerful motor",
    "强劲动力": "Powerful",
    "快速换气": "Fast ventilation",
    "小巧便携": "Compact & portable",
    "高清数显": "HD display",
    "自动断电保护": "Auto power-off",
    "安全防干烧": "Dry-burn protection",
    "全球通用电压": "Universal voltage",
    "全身适用": "Full-body use",
    "舒适解压": "Comfort relief",
    "柔软慢回弹": "Soft slow rebound",
    "萌趣可爱": "Cute design",
    "触感舒适": "Comfortable touch",
    "减压神器": "Stress relief",
    "3D打印": "3D Printing",
    "全车窗玻璃": "Full window glass",
    "四轮减震": "4-wheel suspension",
    "灯光音效": "Light & sound",
    "后视镜可折叠": "Foldable mirrors",
    "前轮可转向": "Steering front wheels",
    "车门均可开启": "Openable doors",
    "合金材质": "Alloy body",
    "回力功能": "Pull-back action",
    "仿真音效": "Realistic sound",
    "柔和灯光": "Soft lights",
    "细节展示": "Details",
    "产品详解": "Product Details",
    "60°超大摆幅": "60° wide swing",
    "扫振频率": "Sonic frequency",
    "革新技术": "Innovative tech",
    "持久耐用": "Durable",
    "健康耐用": "Healthy & durable",
    "智能控温": "Smart temp control",
    "精准控温": "Precise temp control",
    "免手洗": "Hands-free wash",
    "强力吸水": "Strong absorbency",
    "防滑手柄": "Non-slip handle",
    "省时省力": "Saves time & effort",
}

def pick_font_size(draw, text, box_w, box_h, max_size=None):
    """largest font that fits box with 3px padding"""
    pad = 3
    avail_w = box_w - pad*2
    avail_h = box_h - pad*2
    for size in range(min(avail_h, max_size or avail_h), 8, -1):
        f = ImageFont.truetype(FONT_BOLD, size)
        bbox = draw.textbbox((0, 0), text, font=f)
        tw = bbox[2] - bbox[0]; th = bbox[3] - bbox[1]
        if tw <= avail_w and th <= avail_h:
            return f, bbox
    return ImageFont.truetype(FONT_BOLD, 9), draw.textbbox((0,0), text, font=ImageFont.truetype(FONT_BOLD, 9))

def text_color_for(bg_rgb):
    """pick black or white based on bg luminance"""
    lum = 0.299*bg_rgb[0] + 0.587*bg_rgb[1] + 0.114*bg_rgb[2]
    return (20, 20, 25) if lum > 140 else (250, 250, 250)

def draw_english(im: Image.Image, bars: list, translations: list):
    """Draw translations into detected bars; return image and per-bar results."""
    out = im.copy()
    dr = ImageDraw.Draw(out)
    a = np.asarray(im.convert('RGB'))
    results = []
    for bar, txt in zip(bars, translations):
        if not txt: 
            results.append({"bar": bar, "text": None}); continue
        x, y, w, h = bar['x'], bar['y'], bar['w'], bar['h']
        # bg colour = median of inner area
        crop = a[y+2:y+h-2, x+2:x+w-2].reshape(-1, 3)
        bg = tuple(int(v) for v in np.median(crop, axis=0))
        col = text_color_for(bg)
        f, bbox = pick_font_size(dr, txt, w, h)
        tw = bbox[2]-bbox[0]; th = bbox[3]-bbox[1]
        tx = x + (w - tw)//2 - bbox[0]
        ty = y + (h - th)//2 - bbox[1]
        dr.text((tx, ty), txt, font=f, fill=col)
        results.append({"bar": bar, "text": txt, "font": f.size, "color": col})
    return out, results

def main():
    m = json.load(open('proto/meta.json', encoding='utf-8'))[0]
    im = Image.open(m['local']).convert('RGB')
    bars = [
        {'x':51,'y':311,'w':256,'h':31},
        {'x':48,'y':348,'w':259,'h':31},
        {'x':48,'y':383,'w':264,'h':32},
        {'x':48,'y':422,'w':259,'h':29},
    ]
    trans = ["OEM / ODM", "Wireless & Portable", "Multi-purpose", "Long Battery Life"]
    out, results = draw_english(im, bars, trans)
    out.save('proto/out/00_A-rendered.png')
    for r in results:
        print(r)

if __name__ == '__main__':
    main()
