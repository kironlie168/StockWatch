"""CD公卖盘点加推送_SQL版 · 主流程 62–73 及 module.check_timeliness。"""

import re
import unicodedata
from datetime import date

# 整合英语、法语、西班牙语和波兰语的月份映射（包含全称、缩写及常见变格）
MONTHS = {
    # 英语 (English)
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
    # 法语 (French)
    "janvier": 1,
    "février": 2,
    "fevrier": 2,
    "mars": 3,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "août": 8,
    "aout": 8,
    "septembre": 9,
    "octobre": 10,
    "novembre": 11,
    "décembre": 12,
    "decembre": 12,
    # 西班牙语 (Spanish - 包含全称及常见缩写)
    "enero": 1,
    "ene": 1,
    "febrero": 2,
    "feb": 2,
    "marzo": 3,
    "mar": 3,
    "abril": 4,
    "abr": 4,
    "mayo": 5,
    "may": 5,
    "junio": 6,
    "jun": 6,
    "julio": 7,
    "jul": 7,
    "agosto": 8,
    "ago": 8,
    "septiembre": 9,
    "setiembre": 9,
    "sep": 9,
    "sept": 9,
    "octubre": 10,
    "oct": 10,
    "noviembre": 11,
    "nov": 11,
    "diciembre": 12,
    "dic": 12,
    # 波兰语 (Polish - 包含全称、缩写及属格变格)
    "styczeń": 1,
    "stycznia": 1,
    "sty": 1,
    "luty": 2,
    "lutego": 2,
    "lut": 2,
    "marzec": 3,
    "marca": 3,
    "mar": 3,
    "kwiecień": 4,
    "kwietnia": 4,
    "kwi": 4,
    "maj": 5,
    "czerwiec": 6,
    "czerwca": 6,
    "cze": 6,
    "lipiec": 7,
    "lipca": 7,
    "lip": 7,
    "sierpień": 8,
    "sierpnia": 8,
    "sie": 8,
    "wrzesień": 9,
    "września": 9,
    "wrz": 9,
    "październik": 10,
    "października": 10,
    "paź": 10,
    "listopad": 11,
    "listopada": 11,
    "lis": 11,
    "grudzień": 12,
    "grudnia": 12,
    "gru": 12,
}


def check_timeliness(raw, window_days=5, today=None):
    today = today or date.today()

    # 初始化返回结果
    result = {
        "免费时效": None,
        "Pro时效": None,
        "今天": today.isoformat(),
        "日期明细": [],
    }

    if raw is None:
        return {"错误": "没有传入时效日期"}

    # 统一将输入转化为列表处理
    if isinstance(raw, (list, tuple)):
        raw_list = [str(x) for x in raw if x is not None and str(x).strip() != ""]
    else:
        text_str = str(raw).strip()
        if not text_str:
            return {"错误": "没有传入时效日期"}
        raw_list = [text_str]

    # 正则：匹配 "数字 + 月份"（兼容英、法、西、波兰语的各种特殊带音标或变音字符）
    pattern = (
        r"(\d{1,2})(?:er|st|nd|rd|th)?\s*\.?\s+"
        r"(?:of\s+|de\s+)?"
        r"([a-zàâäéèêëîïôöùûüçáéíóúñąćęłńóśźż]+)"
    )

    matches_data = []

    # 遍历列表中的每一个元素提取日期
    for item in raw_list:
        text = item.lower()
        found_matches = re.findall(pattern, text, re.IGNORECASE)
        for match in found_matches:
            day_text, month_text = match
            month = MONTHS.get(month_text.lower())
            if month is None:
                continue

            try:
                day = int(day_text)
                date_tuple = (day, month)
                # 避免同一字符串重复添加相同的日期
                if date_tuple not in matches_data:
                    matches_data.append(date_tuple)
            except ValueError:
                continue

    if not matches_data:
        return {"错误": "未识别到有效英、法、西、波兰文日期", "原始输入": raw}

    # 依次为找到的日期赋予时效标签（支持1个或多个日期）
    labels = ["免费时效", "Pro时效"]
    for i, (day, month) in enumerate(matches_data):
        if i >= len(labels):
            label = f"其他时效{i + 1}"
        else:
            label = labels[i]

        try:
            target = date(today.year, month, day)
            # 没有年份时，过去的日期按下一年处理
            if target < today:
                target = date(today.year + 1, month, day)
        except ValueError:
            continue

        days_left = (target - today).days

        # 包含今天和窗口最后一天
        within = 0 <= days_left <= window_days

        if label == "免费时效":
            result["免费时效"] = within
        elif label == "Pro时效":
            result["Pro时效"] = within

        result["日期明细"].append(
            {
                "类型": label,
                "日期": target.isoformat(),
                "距离今天的天数": days_left,
                "窗口内": within,
            }
        )

    if not result["日期明细"]:
        return {"错误": "日期解析失败", "原始输入": raw}

    return result


RECOGNIZED = (
    "in stock",
    "en stock",
    "disponible",
    "available",
    "out of stock",
    "unavailable",
    "indisponible",
    "no disponible",
    "agotado",
    "rupture",
    "temporairement",
    "temporarily",
)
NEGATIVE = (
    "out of stock",
    "unavailable",
    "not available",
    "indisponible",
    "no disponible",
    "agotado",
    "rupture",
    "temporairement",
    "temporarily",
    "esaurito",
    "non disponibile",
    "pas disponible",
    "non disponible",
)
LIMITED = (
    "left in stock",
    "more on the way",
    "order soon",
    "low stock",
    "almost gone",
    "only ",
    "plus que",
    "il ne reste",
    "quedan",
    "nur noch",
    "restant",
)
POSITIVE = (
    "in stock",
    "en stock",
    "disponible",
    "auf lager",
    "disponibile",
    "available",
)


def stock(text):
    """沿用老盘点的可识别检查、否定词优先级和余量预警。"""
    t = str(text or "").strip().lower()
    if not any(k in t for k in RECOGNIZED):
        return None
    return not any(k in t for k in NEGATIVE + LIMITED) and any(k in t for k in POSITIVE)


def delivery(text, days, today=None):
    if type(days) is not int or not 1 <= days <= 60:
        return None
    result = check_timeliness(text, days, today)
    if "错误" in result:
        return None
    return bool(result["免费时效"] or result["Pro时效"])


def plain(text):
    return " ".join(
        "".join(
            c
            for c in unicodedata.normalize("NFKD", str(text or "").casefold())
            if not unicodedata.combining(c)
        ).split()
    )


def amazon_shipper(value):
    """True 为 Amazon 发货，False 为明确的其他发货方，None 为无法确认。"""
    if isinstance(value, str) and value.strip() == "Amazon":
        return True
    name = plain(value).strip(" .:")
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9 &'.+_-]{1,79}", name)
        or not re.search("[a-z]", name)
        or re.search(r"indisponible|inconnu|non precise|voir |details|livraison|expedi|vendeur|vendu|retours|chargement|information|selection|disponible|en savoir", name)
        or name in ("unknown", "n.a", "aucun", "null", "none", "non renseigne", "en stock", "non communique")
        or re.search(r"\b(?:ajouter|acheter|panier|gratuit|gratuite|emballage|paiement|cadeau|impossible|erreur|adresse|stock|indetermine|non defini)\b", name)
    ):
        return None
    return False
