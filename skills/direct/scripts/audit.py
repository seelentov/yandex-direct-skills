#!/usr/bin/env python3
"""Аудит снимка кабинета: только то, что можно посчитать. Выводы и приоритеты остаются за специалистом.

  audit.py DIR [--target-cpa 500] [--md]     DIR создают yd.py snapshot или browser.py snapshot

Каждая находка содержит цифры-доказательства и ссылку на правило. Чужих «средних по рынку» здесь нет:
эффективность сравнивается с целевым CPA пользователя, а без него с остальными кампаниями этого же кабинета.
"""
import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

import facts as rules
import phrases
import stats
from lint_ads import from_snapshot, lint

HELP = "https://yandex.ru/support/direct/ru/"
LEVELS = ["высокий", "средний", "низкий"]
MICRO = 1e6
LIMIT = rules.values()


def load(folder, name):
    path = folder / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def facts(c):
    """Один вид для кампании из API и из браузера."""
    b = c.get("Browser")
    if b:  # заполнены могут быть не все поля: снимок бывает собран вручную (references/data.md)
        p, goal, kind = b.get("platforms") or {}, b.get("goal_id"), b.get("strategy") or ""
        return {"search": bool(p.get("search")), "network": bool(p.get("network") or p.get("context")), "type": kind,
                "conversions": "CONVERS" in kind or bool(goal), "pay_for_conversion": bool(b.get("pay_for_conversion")),
                "budget": b.get("week_budget"), "target": b.get("target"), "goals": (b.get("goals") or []) + ([goal] if goal else []),
                "counters": b.get("counters", ["?"]), "restarted": (b.get("strategy_restarted") or "")[:10]}
    inner = next((c[k] for k in ("UnifiedCampaign", "TextCampaign") if c.get(k)), None)
    if inner is None:
        return None  # смарт, медийные и другие типы: их настроек в снимке нет
    strategy = inner.get("BiddingStrategy") or {}
    out = {"type": None, "budget": None, "target": None, "conversions": False, "pay_for_conversion": False, "restarted": ""}
    goals = [g["GoalId"] for g in phrases.items(inner.get("PriorityGoals"))]
    for place in ("Search", "Network"):
        s = strategy.get(place) or {}
        kind = s.get("BiddingStrategyType")
        out[place.lower()] = bool(kind) and kind != "SERVING_OFF"
        if not out[place.lower()] or kind == "NETWORK_DEFAULT" or out["type"]:
            continue
        params = next((v for v in s.values() if isinstance(v, dict) and ("WeeklySpendLimit" in v or "GoalId" in v)), {})
        out.update(type=kind, conversions=any(x in kind for x in ("CONVERSION", "CPA", "CRR", "PROFIT")),
                   pay_for_conversion=kind.startswith("PAY_FOR_CONVERSION"),
                   budget=params["WeeklySpendLimit"] / MICRO if params.get("WeeklySpendLimit") else None)
        for key in ("AverageCpa", "Cpa"):
            if params.get(key):
                out["target"] = {"type": "AVG_CPA", "value": params[key] / MICRO}
        if params.get("GoalId"):
            goals.append(params["GoalId"])
    return {**out, "goals": goals, "counters": phrases.items(inner.get("CounterIds"))}


def audit(folder, target_cpa=None):
    folder = Path(folder)
    meta = load(folder, "meta") or {}
    camps = load(folder, "campaigns")
    by_hand = camps is None
    if by_hand:  # есть только отчёты: кампании с показами считаем включёнными, настроек не знаем
        path = folder / "reports" / "campaign.tsv"
        if not path.exists():
            raise ValueError(f"{folder}: нет ни campaigns.json, ни reports/campaign.tsv. Что нужно для аудита: references/data.md")
        camps = [{"Id": int(r["CampaignId"]), "Name": r["CampaignName"], "State": "ON" if r["Impressions"] else "OFF"}
                 for r in stats.group([r for r in stats.load(path) if r["CampaignId"].isdigit()], ["CampaignId", "CampaignName"])]
    groups, ads, keywords = (load(folder, n) or [] for n in ("adgroups", "ads", "keywords"))
    found, skipped, attention = [], [], []

    def add(level, area, title, evidence, action, rule, objects=()):
        found.append({"priority": level, "area": area, "title": title, "evidence": evidence, "action": action,
                      "rule": HELP + rule if rule else None, "objects": list(objects)[:30], "objects_total": len(objects)})

    def report(name):
        path = folder / "reports" / f"{name}.tsv"
        if path.exists():
            return [r for r in stats.load(path) if r["CampaignId"].isdigit()]
        skipped.append(f"нет отчёта {name}: проверки по нему не выполнялись")
        return []
    days = 28
    if meta.get("date_from"):
        days = (dt.date.fromisoformat(meta["date_to"]) - dt.date.fromisoformat(meta["date_from"])).days + 1
    weeks = days / 7
    info = {c["Id"]: facts(c) for c in camps}
    names = {**{int(r["CampaignId"]): r["CampaignName"] for r in report("campaign")}, **{c["Id"]: c["Name"] for c in camps}}
    active = {c["Id"] for c in camps if c.get("State") == "ON"}
    on = [c for c in camps if c.get("State") == "ON"]
    if len(meta.get("goals") or []) > 1:
        attention.append(f"конверсии сложены по {len(meta['goals'])} целям. Если один покупатель достигает нескольких (корзина и заказ), CPA занижен: "
                         "повтори снимок с одной денежной целью через --goals")
    money = {c.get("Currency") for c in camps} - {None, "RUB"}
    if money:
        attention.append(f"валюта кабинета {', '.join(sorted(money))}: знак ₽ в отчёте условный, рублёвые минимумы не применяй")
    for part, reason in (meta.get("failed") or {}).items():
        skipped.append(f"{part}: не выгружено ({reason[:120]})")
    if meta.get("suspicious"):
        attention.append(f"поля пусты у всех объектов: {', '.join(meta['suspicious'])}. Похоже, Директ изменил формат: сверь с экраном, проверкам по ним не верь")
    if camps and not on:
        attention.append("ни одной включённой кампании. Если на экране они есть, изменился формат данных")
    odd = [c["Name"] for c in on if info[c["Id"]] is None]
    if by_hand:
        skipped.append("настройки кампаний: снимок собран только из отчётов")
    elif odd:
        skipped.append(f"настройки кампаний других типов: {', '.join(odd)}")
    by_campaign = {int(r["CampaignId"]): r for r in stats.group(report("campaign"), ["CampaignId"])}
    zero = {"Cost": 0, "Clicks": 0, "Conversions": 0, "Impressions": 0, "CPA": None}
    total = stats.add_rates({m: sum(r[m] for r in by_campaign.values()) for m in stats.NUMERIC[:4]})

    # --- статистика кампаний ---
    if (folder / "reports" / "campaign.tsv").exists():
        silent = [c for c in on if not by_campaign.get(c["Id"], zero)["Impressions"]]
        if silent:
            add("высокий", "показы", "Кампании включены, но показов нет", f"{len(silent)} кампаний без показов за {days} дн.",
                "Разобрать причину по скиллу direct-diagnose: модерация, баланс, расписание, ставки, спрос", "troubleshooting/shows",
                [c["Name"] for c in silent])
        for f in stats.waste(stats.load(folder / "reports" / "campaign.tsv"), ["CampaignId"])["proven"]:
            cid = int(f["CampaignId"])
            add("высокий" if cid in active else "низкий", "эффективность",
                f"«{names.get(cid, cid)}»{'' if cid in active else ' (сейчас остановлена)'}: расход без конверсий",
                f"{f['Cost']} ₽, {f['Clicks']:.0f} кликов, 0 конверсий; при среднем CR кабинета шанс такого {100 * f['zero_chance']:.1f}%",
                "Сначала проверить, что цель кампании вообще срабатывает (direct-metrika), затем запросы и посадочную", "statistics/metrika", [cid])
        base = target_cpa or total["CPA"]
        for cid, r in by_campaign.items():
            if cid in active and base and r["CPA"] and r["Conversions"] >= 10 and r["CPA"] > 1.5 * base:
                add("средний", "эффективность", f"«{names.get(cid, cid)}»: CPA выше {'целевого' if target_cpa else 'среднего по кабинету'}",
                    f"CPA {r['CPA']} ₽ против {base} ₽, {r['Conversions']:.0f} конверсий, {r['Cost']} ₽",
                    "Найти причину через stats.py compare и срезы (запросы, устройства, площадки). Цели у кампаний могут быть разной ценности",
                    "", [cid])
    # --- стратегии ---
    for c in [c for c in on if info[c["Id"]]]:
        f, r, title = info[c["Id"]], by_campaign.get(c["Id"], zero), f"«{c['Name']}»"
        started = c.get("StartDate") or ""
        age = weeks
        if started and meta.get("date_to"):
            age = min(weeks, max(1, (dt.date.fromisoformat(meta["date_to"]) - dt.date.fromisoformat(started)).days + 1) / 7)
        per_week = r["Conversions"] / max(age, 1)
        if f["conversions"] and by_campaign and per_week < LIMIT["weekly_conversions"]:
            add("средний", "стратегия", f"{title}: стратегии не хватает конверсий для обучения",
                f"около {per_week:.1f} конверсии в неделю, рекомендация Директа от {LIMIT['weekly_conversions']}",
                "Объединить кампании в пакетную стратегию или временно оптимизироваться по более частой цели", "troubleshooting/conversions", [c["Id"]])
        if f["budget"] and f["pay_for_conversion"] and f["target"] and f["target"]["value"] and f["budget"] < LIMIT["budget_in_cpa"] * f["target"]["value"]:
            add("высокий", "стратегия", f"{title}: бюджет меньше рекомендуемых {LIMIT['budget_in_cpa']} цен конверсии",
                f"недельный бюджет {f['budget']:.0f} ₽, цена конверсии {f['target']['value']:.0f} ₽",
                f"Поднять бюджет до {LIMIT['budget_in_cpa'] * f['target']['value']:.0f} ₽ или выбрать цель дешевле", "strategies/average-cpa-conversions", [c["Id"]])
        spend = r["Cost"] / max(age, 1)
        if f["budget"] and spend >= 0.9 * f["budget"]:
            add("низкий", "бюджет", f"{title}: бюджет расходуется почти полностью", f"≈{spend:.0f} ₽ в неделю из {f['budget']:.0f} ₽",
                "Если CPA устраивает, это кандидат на рост бюджета (не чаще раза в 2–3 недели)", "strategies/week-budget", [c["Id"]])
        if f["search"] and f["network"]:
            add("низкий", "структура", f"{title}: Поиск и РСЯ в одной кампании", "включены оба места показа",
                "Сравнить CPA по AdNetworkType; для управления площадками и бюджетом удобнее отдельная кампания", "keywords/negative-keywords", [c["Id"]])
        if not f["counters"]:
            add("высокий", "аналитика", f"{title}: не видно счётчика Метрики", "в настройках нет счётчика",
                "Подключить счётчик и цели: без них стратегии оптимизируют только клики", "statistics/metrika", [c["Id"]])
        elif not [g for g in f["goals"] if g > 100]:
            add("средний", "аналитика", f"{title}: нет своей цели", "только служебные цели или ни одной",
                "Добавить ключевую цель с ценностью", "statistics/metrika", [c["Id"]])
        if f["restarted"] and meta.get("date_to") and f["restarted"] > str(dt.date.fromisoformat(meta["date_to"]) - dt.timedelta(days=14)):
            add("низкий", "стратегия", f"{title}: стратегия недавно перезапускалась", f"перезапуск {f['restarted']}",
                "Пока идёт обучение (1–2 недели), крупных правок не вносить", "troubleshooting/conversions", [c["Id"]])

    # --- содержимое активных кампаний ---
    live_groups = [g for g in groups if g["CampaignId"] in active]
    live_ads = [a for a in ads if a["CampaignId"] in active and a.get("State", "ON") in ("ON", "OFF", None)]
    label = {g["Id"]: f"{names.get(g['CampaignId'])} / {g['Name']}" for g in groups}
    if live_groups:
        empty = [g for g in live_groups if g["Id"] not in {a["AdGroupId"] for a in ads}]
        if empty:
            add("средний", "объявления", "Группы без объявлений", f"{len(empty)} из {len(live_groups)} групп", "Добавить объявления или архивировать группы",
                "unified-performance-campaign/create-comb-ad", [label[g["Id"]] for g in empty])
    rejected = [a for a in live_ads if a.get("Status") == "REJECTED" or re.search("REJECT|DENIED|MODERATION", str((a.get("Browser") or {}).get("status")))]
    if rejected:
        add("высокий", "модерация", "Есть объявления с проблемами модерации", f"{len(rejected)} объявлений", "Разобрать по скиллу direct-moderation",
            "moderation/adv-rules", [a["Id"] for a in rejected])
    issues = {}
    for ad in from_snapshot(folder) if ads and keywords else []:
        if ad["campaign_id"] in active:
            for i in lint(ad):
                issues.setdefault((i["level"], i["field"].split()[0], re.sub(r"[\d«].*", "", i["message"])), []).append(ad["id"])
    few = {f: set(v) for (level, f, _), v in issues.items() if level == "hint"}
    if few:
        add("средний", "объявления", "Комбинаторные объявления заполнены не полностью",
            f"неполный набор заголовков у {len(few.get('заголовок', ()))}, текстов у {len(few.get('текст', ()))} из {len(live_ads)} объявлений",
            f"Дописать до {LIMIT['titles']} разных заголовков и {LIMIT['texts']} текстов (direct-ads)", "unified-performance-campaign/create-comb-ad", sorted(set().union(*few.values())))
    for (level, field, message), where in issues.items():
        if level != "hint":
            add("средний" if level == "error" else "низкий", "объявления", f"{field}: {message.strip(' :')}", f"{len(where)} объявлений",
                "Подробности: lint_ads.py --snapshot", "unified-performance-campaign/create-comb-ad", where)
    bare = [a["Id"] for a in live_ads if a.get("ResponsiveAd") and not (phrases.items(a["ResponsiveAd"]["AdImages"]) if isinstance(
        a["ResponsiveAd"].get("AdImages"), dict) else a["ResponsiveAd"].get("AdImages"))]
    if bare:
        add("низкий", "объявления", "Объявления без изображений", f"{len(bare)} из {len(live_ads)}", f"Добавить до {LIMIT['images']} изображений; для РСЯ это обязательно на практике",
            "efficiency/images", bare)
    tracked = {g["Id"] for g in groups if g.get("TrackingParams")} | {c["Id"] for c in camps if (c.get("UnifiedCampaign") or c.get("TextCampaign") or {}).get("TrackingParams")}
    href = lambda a: (a.get("ResponsiveAd") or a.get("TextAd") or {}).get("Href") or ""
    no_utm = [a["Id"] for a in live_ads if href(a) and "utm_" not in href(a)
              and not {a["AdGroupId"], a["CampaignId"]} & tracked]
    if no_utm:
        add("низкий", "аналитика", "Ссылки без UTM-меток", f"{len(no_utm)} из {len(live_ads)} объявлений: меток нет ни в ссылке, ни в параметрах группы",
            "Для Метрики хватает yclid, но CRM и сквозной аналитике нужны метки", "statistics/url-tags", no_utm)

    # --- фразы ---
    live_keys = [k for k in keywords if k["CampaignId"] in active and not k["Keyword"].startswith("---")]
    seen, heads = {}, phrases.families(w["form"] for k in live_keys for w in phrases.parse(k["Keyword"])["words"])
    for k in live_keys:
        seen.setdefault(phrases.identity(phrases.parse(k["Keyword"]), heads), []).append(k)
    twins = [v for v in seen.values() if len({k["AdGroupId"] for k in v}) > 1]
    if twins:
        add("средний", "семантика", "Одна фраза в нескольких группах", f"{len(twins)} фраз повторяются в активных кампаниях",
            "Оставить фразу в одной группе: объявления одного рекламодателя вытесняют друг друга", "keywords/keywords",
            [f"{v[0]['Keyword']}: " + "; ".join(sorted({label.get(k["AdGroupId"], "?") for k in v})) for v in twins])
    if keywords and groups:
        cross = [o for o in phrases.snapshot_overlaps(folder) if o["group_id"] in {g["Id"] for g in live_groups}]
        if cross:
            affected = len({o["group_id"] for o in cross})
            soon = dt.date.today() < dt.date(2027, 2, 1)
            add("высокий" if any(o["result"] == "полное" for o in cross) else "средний", "минус-фразы", "Минус-фразы пересекаются с ключевыми",
                f"пересечений: {len(cross)}, групп: {affected}, точных: {sum(o['result'] == 'полное' for o in cross)}",
                ("С 1 февраля 2027 такие минус-фразы перестанут" if soon else "Такие минус-фразы не") + " действовать на всю группу вместе с автотаргетингом: "
                "уточнить минус-фразу или убрать её (direct-negatives)", "keywords/negative-keywords",
                [f"-{o['negative']} ({o['source']}) × {o['keywords'][0]} [{o['campaign']} / {o['group']}]" for o in cross])
    if "negative_sets" in (meta.get("missing") or []):
        skipped.append("быстрые ссылки, наборы минус-фраз, корректировки ставок и параметры URL уровня кампании в браузерном снимке не видны: проверь их на экране кампании")

    # --- запросы ---
    queries = [r for r in report("query") if int(r["CampaignId"]) in active]
    if queries:
        cats = {r["TargetingCategory"]: r for r in stats.group(queries, ["TargetingCategory"])}
        exact = cats.get("EXACT")
        for name, r in cats.items():
            if name in ("EXACT", "UNDEFINED", "") or not exact or not exact["CR"] or r["Cost"] <= 0 or exact["Conversions"] < stats.MIN_CONVERSIONS:
                continue
            chance = (1 - min(exact["CR"], 99.9) / 100) ** r["Clicks"]
            if (r["CPA"] and exact["CPA"] and r["Conversions"] >= 5 and r["CPA"] > 2 * exact["CPA"]) or (not r["Conversions"] and chance <= stats.RARE):
                add("средний", "автотаргетинг", f"Категория запросов {name} заметно дороже целевых",
                    f"CPA {r['CPA'] or 'нет конверсий'} против {exact['CPA']} ₽ у EXACT; {r['Cost']} ₽, {r['Clicks']:.0f} кликов",
                    "Посмотреть запросы категории по кампаниям; отключать её там, где она не окупается", "impression-criteria/autotargeting-upc", [name])
        words = [g for g in stats.ngrams(queries, 1) if g["evidence"] == "достаточно" and g["Cost"] > 0]
        if words:
            add("средний", "минус-фразы", "Слова в запросах тратят бюджет без конверсий",
                f"слов: {len(words)}; примеры: " + ", ".join(f"{g['ngram']} ({g['Cost']} ₽)" for g in words[:5]),
                "Прочитать сами запросы и минусовать только нецелевые: слово может обозначать основной товар", "keywords/negative-keywords",
                [g["ngram"] for g in words])
    # --- площадки ---
    places = [r for r in report("placement") if int(r["CampaignId"]) in active and r["AdNetworkType"] == "AD_NETWORK"]
    if places:
        w = stats.waste(places, ["Placement"])
        if w["proven"]:
            add("средний", "РСЯ", "Площадки с расходом без конверсий", f"{len(w['proven'])} площадок, {w['proven_cost']} ₽; случайно таких набралось бы около {w['expected_by_chance']['rows']}",
                "Яндекс не советует массовые запреты: стратегия сама снижает ставки. Отключать точечно (direct-yan)",
                "efficiency/content-websites", [p["Placement"] for p in w["proven"]])

    if target_cpa is None:
        skipped.append("не задан целевой CPA: кампании сравнивались между собой (--target-cpa)")
    skipped.append("не проверяется автоматически: посадочные страницы, корректность срабатывания целей, качество лидов, смысл текстов")
    found.sort(key=lambda f: LEVELS.index(f["priority"]))
    return {"period": [meta.get("date_from"), meta.get("date_to")], "totals": total, "active_campaigns": len(on), "campaigns": len(camps),
            "attention": attention, "findings": found, "not_checked": skipped}


def markdown(r):
    t = r["totals"]
    cell = lambda v: "н/д" if v is None else v
    out = [f"# Аудит Яндекс Директа, {r['period'][0]} — {r['period'][1]}", "",
           f"Активных кампаний {r['active_campaigns']} из {r['campaigns']}. Расход {t['Cost']} ₽, кликов {t['Clicks']:.0f}, "
           f"конверсий {t['Conversions']:.0f}, CPA {cell(t['CPA'])} ₽, CR {cell(t['CR'])}%.", ""]
    out += [f"> Внимание: {a}\n" for a in r["attention"]]
    for level in LEVELS:
        part = [f for f in r["findings"] if f["priority"] == level]
        if part:
            out += [f"## Приоритет: {level}", ""]
        for f in part:
            out += [f"### {f['title']}", f"- Факты: {f['evidence']}", f"- Что сделать: {f['action']}"]
            out += [f"- Правило: {f['rule']}"] if f["rule"] else []
            if f["objects"]:
                more = f" и ещё {f['objects_total'] - 8}" if f["objects_total"] > 8 else ""
                out.append("- Где: " + "; ".join(str(o) for o in f["objects"][:8]) + more)
            out.append("")
    return "\n".join(out + ["## Что не проверялось", ""] + [f"- {s}" for s in r["not_checked"]])


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("dir")
    a.add_argument("--target-cpa", type=float)
    a.add_argument("--md", action="store_true", help="отчёт в markdown вместо JSON")
    o = a.parse_args()
    try:
        result = audit(o.dir, o.target_cpa)
        print(markdown(result) if o.md else json.dumps(result, ensure_ascii=False, indent=1))
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"Ошибка: {e!r}")
