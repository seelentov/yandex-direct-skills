#!/usr/bin/env python3
"""Разбор отчётов Директа: TSV из yd.py/browser.py и CSV, скачанный из Мастера отчётов.

  stats.py total FILE [--by CampaignName]        сводка по срезу
  stats.py waste FILE --by Query                 строки без конверсий: где данных уже хватает для вывода, а где нет
  stats.py ngrams QUERY_FILE [--n 1|2|3]         какие слова в запросах тратят деньги без конверсий
  stats.py compare BEFORE AFTER [--by ...]       что изменилось и за счёт чего вырос CPA: цена клика или конверсия

Если столбцы названы непривычно: --map "Траты=Cost" --map "Запрос пользователя=Query".

Вывод о «сливе» строится на вероятности: если при обычном CR той же кампании получить 0 конверсий на стольких
кликах можно лишь с шансом до 5%, строка получает evidence «достаточно», иначе «мало данных». В кампаниях, где
меньше 5 конверсий, CR неизвестен: там надо разбираться с кампанией, а не со словами.
"""
import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

from phrases import STOP, families

NUMERIC = ("Impressions", "Clicks", "Cost", "Conversions", "Revenue")
ALIASES = {
    "показы": "Impressions", "клики": "Clicks", "расход": "Cost", "конверсии": "Conversions", "доход": "Revenue",
    "поисковый запрос": "Query", "название кампании": "CampaignName", "кампания": "CampaignName", "№ кампании": "CampaignId",
    "название группы": "AdGroupName", "группа": "AdGroupName", "№ группы": "AdGroupId", "площадка": "Placement",
    "название площадки": "Placement", "тип площадки": "AdNetworkType", "категория запроса": "TargetingCategory",
    "тип условия показа": "CriterionType", "условие показа": "Criterion", "фраза": "Criterion", "ключевая фраза": "Criterion", "тип соответствия": "MatchType", "устройство": "Device",
    "тип устройства": "Device", "пол": "Gender", "возраст": "Age", "дата": "Date", "№ объявления": "AdId",
}


MAP = {}  # соответствия столбцов от пользователя, --map


def num(value):
    text = re.sub(r"[\s\u00a0\u202f]", "", str(value if value is not None else "")).strip("\"'")
    text = re.sub(r"(?<=\d)(%|[^\d\w.,-]|[^\W\d_]{1,4}\.?)$", "", text)  # знак валюты, «руб.», %
    if text in ("", "-", "--", "–", "—"):
        return 0.0  # так Директ пишет «нет данных»
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):
        text = text.replace(",", "")  # 12,345.60: запятая делит тысячи
    try:
        return float(text.replace(",", "."))
    except ValueError:
        raise ValueError(f"не понимаю число «{value}»")


def column(name):
    clean = re.sub(r"\s+", " ", name.replace("\ufeff", "").strip().strip('"'))
    if clean in MAP:
        return MAP[clean]
    if clean.startswith("Conversions"):
        return "Conversions"  # Conversions_<цель>_<модель>: столбцы по целям складываются
    key = re.sub(r"\s*[,(].*$|\s*₽$", "", clean.lower()).strip()  # «Расход, ₽», «Расход (руб.)», «Расход, $»
    return ALIASES.get(key, clean)


def load(path):
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251")
    rows = [r for r in text.splitlines() if r.strip()]
    # над таблицей в выгрузке бывают строки с названием и периодом: ищем заголовок по метрикам
    for i, line in enumerate(rows[:15]):
        sep = max("\t;,", key=line.count)
        # API отдаёт TSV без кавычек-ограничителей, кавычка там часть текста
        quoting = csv.QUOTE_NONE if sep == "\t" and not line.startswith('"') else csv.QUOTE_MINIMAL
        names = [column(c) for c in next(csv.reader([line], delimiter=sep, quoting=quoting))]
        if "Clicks" in names:
            break
    else:
        raise ValueError(f"{path}: не нашёл заголовков со столбцом «Клики». Первая строка: {rows[0][:200] if rows else 'пусто'}. Задай соответствие: --map \"Имя в файле=Clicks\"")
    absent = [m for m in ("Cost", "Impressions") if m not in names]
    if absent:
        raise ValueError(f"{path}: нет столбцов {', '.join(absent)} (расход и показы); есть: {', '.join(names)}. Задай соответствие: --map \"Имя в файле=Cost\"")
    out, broken = [], 0
    for cells in csv.reader(io.StringIO("\n".join(rows[i + 1:])), delimiter=sep, quoting=quoting):
        texts = [c.strip().lower() for c, name in zip(cells, names) if name not in NUMERIC and c.strip() not in ("", "-", "--")]
        if texts and texts[0] in ("итого", "всего", "total") and not any(re.search("[a-zа-я]", t) for t in texts[1:]):
            continue
        if len(cells) != len(names):
            broken += 1
            continue
        row = {}
        for name, value in zip(names, cells):
            row[name] = row.get(name, 0) + num(value) if name in NUMERIC else value.strip()
        out.append(row)
    if broken:
        print(f"{path}: пропущено строк с другим числом столбцов: {broken}", file=sys.stderr)
    return out


def add_rates(r):
    r["CPA"] = round(r["Cost"] / r["Conversions"], 2) if r["Conversions"] else None
    r["CPC"] = round(r["Cost"] / r["Clicks"], 2) if r["Clicks"] else None
    r["CR"] = round(100 * r["Conversions"] / r["Clicks"], 2) if r["Clicks"] else None
    r["CTR"] = round(100 * r["Clicks"] / r["Impressions"], 2) if r["Impressions"] else None
    r["Cost"] = round(r["Cost"], 2)
    return r


def group(rows, by):
    out = {}
    for r in rows:
        missing = [b for b in by if b not in r]
        if missing:
            raise ValueError(f"нет столбца {', '.join(missing)}; есть: {', '.join(r)}")
        g = out.setdefault(tuple(r[b] for b in by), {**{b: r[b] for b in by}, **dict.fromkeys(NUMERIC[:4], 0)})
        for m in NUMERIC[:4]:
            g[m] += r.get(m) or 0
    return sorted((add_rates(g) for g in out.values()), key=lambda g: -g["Cost"])


MIN_CONVERSIONS = 5
RARE = 0.05


def campaign_cr(rows, by):
    """CR каждой кампании; для среза по самим кампаниям и для файла без кампаний берём общий CR."""
    key = "CampaignId" if rows and "CampaignId" in rows[0] else "CampaignName"
    whole = not rows or key not in rows[0] or set(by) <= {"CampaignId", "CampaignName"}
    sums = {}
    for r in rows:
        s = sums.setdefault(None if whole else r[key], [0, 0])
        s[0] += r["Clicks"]
        s[1] += r.get("Conversions") or 0
    rates = {c: conv / clicks if clicks and conv >= MIN_CONVERSIONS else None for c, (clicks, conv) in sums.items()}
    return lambda r: rates[None if whole else r[key]]


def zero_chance(rows, cr):
    """Вероятность получить 0 конверсий на этих кликах. None, если CR неизвестен хотя бы для половины кликов."""
    known = [(r["Clicks"], cr(r)) for r in rows if cr(r) is not None]
    if not known or 2 * sum(c for c, _ in known) < sum(r["Clicks"] for r in rows):
        return None
    p = 1.0
    for clicks, rate in known:
        p *= max(0.0, 1 - rate) ** clicks
    return p


def verdict(p):
    return "CR неизвестен" if p is None else "достаточно" if p <= RARE else "мало данных"


def waste(rows, by):
    groups, cr, parts = group(rows, by), campaign_cr(rows, by), {}
    for r in rows:
        parts.setdefault(tuple(r[b] for b in by), []).append(r)
    zero = [g for g in groups if not g["Conversions"] and g["Cost"] > 0]
    for g in zero:
        p = zero_chance(parts[tuple(g[b] for b in by)], cr)
        g["zero_chance"], g["evidence"] = None if p is None else round(p, 3), verdict(p)
    sure = [g for g in zero if g["evidence"] == "достаточно"]
    total = add_rates({m: sum(g[m] for g in groups) for m in NUMERIC[:4]})
    # при сотнях строк часть нулей редкая, но случайная: столько таких строк ожидалось бы и без всякой проблемы
    chances = [(g, zero_chance(parts[tuple(g[b] for b in by)], cr)) for g in groups]
    lucky = [(g["Cost"], p) for g, p in chances if p is not None and p <= RARE]
    return {"total": total, "zero_conversion_cost": round(sum(g["Cost"] for g in zero), 2),
            "proven_cost": round(sum(g["Cost"] for g in sure), 2),
            "expected_by_chance": {"rows": round(sum(p for _, p in lucky), 1), "cost": round(sum(c * p for c, p in lucky), 2)},
            "proven": sure, "unproven_top": [g for g in zero if g["evidence"] != "достаточно"][:20]}


def ngrams(rows, n):
    out, cr, tokens = {}, campaign_cr(rows, ["Query"]), lambda q: [w for w in re.findall(r"[\w-]+", q.lower()) if w not in STOP]
    heads = families(w for r in rows for w in tokens(r["Query"]))
    for r in rows:
        words = tokens(r["Query"])
        seen = set()
        for i in range(len(words) - n + 1):
            part = words[i:i + n]
            key = tuple(heads[w] for w in part)
            if key in seen:
                continue
            seen.add(key)
            g = out.setdefault(key, {"forms": {}, "rows": [], "queries": 0, **dict.fromkeys(NUMERIC[:4], 0)})
            g["forms"][" ".join(part)] = g["forms"].get(" ".join(part), 0) + 1
            g["queries"] += 1
            g["rows"].append(r)
            for m in NUMERIC[:4]:
                g[m] += r.get(m) or 0
    result = []
    for g in out.values():
        forms = sorted(g.pop("forms").items(), key=lambda f: -f[1])
        part = g.pop("rows")
        campaigns = sorted({r.get("CampaignName", "") for r in part if r["Clicks"]})
        result.append({"ngram": forms[0][0], "forms": [f for f, _ in forms[1:6]], **add_rates(g), "campaigns": campaigns[:5],
                       "evidence": "есть конверсии" if g["Conversions"] else verdict(zero_chance(part, cr))})
    return sorted((g for g in result if g["Clicks"]), key=lambda g: (g["evidence"] != "достаточно", -g["Cost"]))


def compare(before, after, by):
    a, b = ({tuple(g[x] for x in by): g for g in group(rows, by)} for rows in (before, after))
    empty = dict.fromkeys(NUMERIC[:4], 0)
    out = []
    for key in {**a, **b}:
        x, y = a.get(key) or add_rates(dict(empty)), b.get(key) or add_rates(dict(empty))
        row = {**dict(zip(by, key)), "cost": [x["Cost"], y["Cost"]], "conversions": [x["Conversions"], y["Conversions"]],
               "cpa": [x["CPA"], y["CPA"]], "cpc": [x["CPC"], y["CPC"]], "cr": [x["CR"], y["CR"]]}
        if all(p["Conversions"] and p["Clicks"] and p["Cost"] for p in (x, y)):
            # CPA = CPC / CR, поэтому изменение раскладывается на два множителя
            click = (y["Cost"] / y["Clicks"]) / (x["Cost"] / x["Clicks"])
            conv = (x["Conversions"] / x["Clicks"]) / (y["Conversions"] / y["Clicks"])
            row["cpa_change"] = {"всего": f"×{click * conv:.2f}", "из-за цены клика": f"×{click:.2f}", "из-за конверсии": f"×{conv:.2f}"}
            if min(x["Conversions"], y["Conversions"]) < 10:
                row["note"] = "меньше 10 конверсий в одном из периодов, разница может быть случайной"
        out.append(row)
    return sorted(out, key=lambda r: -abs(r["cost"][1] - r["cost"][0]))


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("cmd", choices=["total", "waste", "ngrams", "compare"])
    a.add_argument("files", nargs="+")
    a.add_argument("--by", default="CampaignName", help="столбцы через запятую")
    a.add_argument("--n", type=int, default=1, choices=[1, 2, 3])
    a.add_argument("--limit", type=int, default=50)
    a.add_argument("--filter", action="append", default=[], metavar="COL=VALUE")
    a.add_argument("--map", action="append", default=[], metavar="ИМЯ=СТОЛБЕЦ", help="как понимать столбец файла: \"Траты=Cost\"")
    o = a.parse_args()
    MAP.update(m.rsplit("=", 1) for m in o.map if "=" in m)
    data = [load(f) for f in o.files]
    for f in o.filter:
        col, _, value = f.partition("=")
        data = [[r for r in rows if r.get(col) == value] for rows in data]
    by = o.by.split(",")
    if o.cmd == "compare":
        if len(data) != 2:
            a.error("compare: нужны два файла, до и после")
        return compare(*data, by)[:o.limit]
    rows = [r for part in data for r in part]
    if o.cmd == "ngrams":
        return ngrams(rows, o.n)[:o.limit]
    if o.cmd == "waste":
        res = waste(rows, by)
        res["proven"] = res["proven"][:o.limit]
        return res
    return group(rows, by)[:o.limit]


if __name__ == "__main__":
    try:
        json.dump(main(), sys.stdout, ensure_ascii=False, indent=1)
        print()
    except (OSError, ValueError, KeyError, csv.Error) as e:
        sys.exit(f"Ошибка: {e}")
