"""১০টি প্রোটোটাইপের জন্যআসল OCR বাক্স বানাও (remove_chinese_text.py এর ফাংশন ব্যবহার করে)"""
import sys, json, pathlib, numpy as np
sys.path.insert(0, '.')
import remove_chinese_text as R
from rapidocr_onnxruntime import RapidOCR
import cv2

eng = RapidOCR()
meta = json.load(open('proto/meta.json', encoding='utf-8'))
out = {}
for m in meta:
    p = pathlib.Path(m['local'])
    img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
    res = R.run_ocr_padded(eng, img)
    regions = R.select_chinese_regions(res)
    H, W = img.shape[:2]
    regs = []
    for reg in regions:
        poly = np.asarray(reg['poly'], dtype=np.float32).reshape(-1, 2)
        xs, ys = poly[:,0], poly[:,1]
        bw, bh = float(xs.max()-xs.min()), float(ys.max()-ys.min())
        if bw < 8 or bh < 8:
            continue
        regs.append({
            'text': reg['text'],
            'bbox': [float(xs.min()), float(ys.min()), bw, bh],
            'poly': poly.tolist(),
            'char_h': float(min(bw, bh)),
        })
    out[m['url']] = {'filename': m['local'].split('/')[-1], 'size': [W, H], 'regions': regs}
    print(f"{m['label']:24s} regions={len(regs):3d}")

pathlib.Path('proto/text_boxes_real.json').write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
print(f"\nTOTAL: {sum(len(v['regions']) for v in out.values())} regions / {len(out)} images")
