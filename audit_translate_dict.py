#!/usr/bin/env python3
"""Wholesale/promo Chinese -> erase only (None). Feature Chinese -> English."""
WHOLESALE_TOKENS = [
    '源头工厂','源头厂','源头','工厂','厂家','厂商','厂货',
    '跨境','外贸','电商','跨境电商','跨境专供','外贸专供','跨境批发','国内各跨境平台',
    '支持','支持定制','可定制','定制','订制','小单定制','支持小单','贴牌','贴标','可贴牌','打样','支持打样',
    '现货','现货速发','大量现货','现货充足','库存','代发','一件代发','贴标代发',
    '量大价优','量大从优','量大直找','起订','起','箱起',
    '认证','3C认证','认证齐全','验厂','支持验厂','资质','手续齐全','出口资质',
    '品质保障','正品','官方正品','原装正品','全新原装','正品保证','质量可靠','品质',
    '批发','直销','厂家直销','专供','供应','货源','一手货源','欢迎','咨询','联系','客服',
    '退换','售后','质保','保修','免费','包邮','送','赠','礼品','礼盒','样品包邮',
    '新品','爆款','热卖','热销','新款','推荐','甄选','优选','精选','严选','官方','旗舰',
    '公司','有限公司','厂','商行','贸易','电子商务','经营','服务','合作','洽谈','下单',
    '超级工厂','实力商家','诚信经营','服务至上','专业生产','一站式','资质齐全','可开发票','开票',
    '年','第','月产量','台','设备','员工','车间','生产线','起批','最低',
]

FEATURE_TO_EN = {
    # === car / toy ===
    '产品详解':'Product Details','全车窗玻璃':'Full window glass','后车盖可开启':'Openable rear',
    '3档开关':'3-speed switch','2档开关':'2-speed switch','3档位开关':'3-mode switch',
    '按压方向盘触发':'Press wheel to activate','前车盖可开启':'Openable hood',
    '灯光音效':'Light & sound','后视镜可折叠':'Foldable mirrors','前格栅会亮':'Glowing grille',
    '尾灯可常亮':'Rear light on','四轮减震':'4-wheel suspension','后轮回力':'Pull-back rear wheels',
    '车门均可开启':'Openable doors','前轮可转向':'Steering front wheels','大灯可常亮':'Headlight on',
    '柔和灯光':'Soft lights','仿真音效':'Realistic sound','细节展示':'Detail view',
    '引擎细节展示':'Engine details','车尾细节展示':'Rear details','车轮细节':'Wheel details',
    '漂移过弯':'Drift cornering','合金材质':'Alloy body','合金车壳':'Alloy shell',
    '回力功能':'Pull-back action','金属车身':'Metal body','炫酷造型':'Cool design',
    '弹射':'Launch','竞速':'Racing','高速':'High speed','遥控':'Remote control',
    '四驱漂移控灯':'4WD drift + lights','无極变速':'Stepless speed','正版':'Genuine',
    '声光按键':'Light & sound button','声效':'Sound effect','音乐':'Music','惯性':'Inertia',
    '灯光':'Lights','音效':'Sound','防滑手柄':'Non-slip handle','高韧性':'High toughness',
    # === squeeze toy ===
    '捏捏乐':'Squishy toy','减压神器':'Stress relief','柔软慢回弹':'Soft slow rebound',
    '舒适解压':'Comfort relief','释放压力':'Relieve stress','趣味解压':'Fun relief',
    '甄选材质':'Premium material','放心玩':'Safe to play','可爱造型':'Cute shape',
    '趣味收藏':'Fun to collect','触感舒适':'Comfortable touch','萌趣可爱':'Adorable',
    '随时随地玩':'Play anywhere','6款造型':'6 styles','全套':'Full set','万圣节系列':'Halloween series',
    # === oral care ===
    '电动牙刷':'Electric toothbrush','革新技术':'Innovative tech','60°超大摆幅':'60° wide swing',
    '扫振频率':'Sonic frequency','植毛工艺':'Tufting process','产品材质':'Material',
    '防水级别':'Waterproof rating','进口杜邦刷丝':'DuPont bristles','无铜植毛工艺':'Copper-free tufting',
    '圆磨':'Round-polished','马达':'Motor','扫振伺服电机':'Sonic servo motor','噪声':'Noise',
    # === mop / cleaning ===
    '免手洗':'Hands-free wash','强力吸水':'Strong absorbency','持久耐用':'Long lasting',
    '静电除尘':'Static dust removal','除螨杀菌':'Anti-mite & sterilize','去污湿巾':'Cleaning wipes',
    '折叠省空间':'Foldable','随用随取':'Ready to use','轻松收纳':'Easy storage',
    # === kettle / kitchen ===
    '快速沸腾':'Fast boiling','双层防烫':'Double-layer anti-scald','蓝灯保温':'Blue = keep warm',
    '红灯煮水':'Red = boiling','食品级接触用':'Food-grade','大容量':'Large capacity',
    '不锈钢':'Stainless steel','加厚材质':'Thickened','环保材质':'Eco-friendly',
    '操作简单':'Easy to use','一键出泡':'One-touch foam','多种规格':'Multiple sizes',
    '优质电机':'Premium motor','强劲电机':'Powerful motor','强劲动力':'Powerful',
    '小巧便携':'Compact','无线便携':'Wireless & portable','一机多用':'Multi-purpose',
    '持久续航':'Long battery life','高压冲洗':'High-pressure wash','快速换气':'Fast ventilation',
    '厨卫高效换气':'High-efficiency ventilation','高清数显':'HD display',
    '自动断电保护':'Auto power-off','安全防干烧':'Dry-burn protection',
    '全球通用电压':'Universal voltage','智能控温':'Smart temp control','精准控温':'Precise temp control',
    '健康耐用':'Durable','省时省力':'Saves time','加厚':'Thickened','多功能':'Multi-function',
    # === fa / massage ===
    '全身适用':'Full-body use','口袋级放松':'Pocket relaxation','深层舒缓肌肉':'Deep muscle relief',
    '六档调速':'6-speed','长效续航':'Long battery','迷你款':'Mini','大推力':'High thrust',
    '多档调节':'Multi-level','多按摩头':'Multiple heads','击打深度':'Impact depth',
    '冷热双控':'Hot & cold','恒温热敷':'Constant heat','震动按摩':'Vibration massage',
    # === misc ===
    '3D打印':'3D printing','一体成型':'One-piece','立体光效':'3D light effect','幻彩':'Colorful',
    '智能':'Smart','静音':'Quiet','省电':'Power saving','升级':'Upgraded',
}

def translate(zh: str):
    """Return English string or None (means: erase only, draw nothing)."""
    s = zh.strip()
    if not s:
        return None
    # exact hit first
    if s in FEATURE_TO_EN:
        return FEATURE_TO_EN[s]
    # wholesale?
    if any(t in s for t in WHOLESALE_TOKENS):
        # if it ALSO contains a feature, keep the feature part
        for k, v in FEATURE_TO_EN.items():
            if k in s and k != s:
                return v
        return None
    # try longest dictionary match inside
    best = None
    for k, v in FEATURE_TO_EN.items():
        if k in s and (best is None or len(k) > best[0]):
            best = (len(k), v)
    if best:
        return best[1]
    return None   # unknown -> erase only (safe)

def is_wholesale(zh: str) -> bool:
    return any(t in (zh or '') for t in WHOLESALE_TOKENS)
