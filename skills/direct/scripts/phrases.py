#!/usr/bin/env python3
"""Ключевые и минус-фразы: пересечения, лимиты, дубли.

  phrases.py overlap --snapshot DIR                    все группы снимка (yd.py snapshot или browser.py snapshot)
  phrases.py overlap --keywords F --negatives F        списки: одна фраза на строку
  phrases.py clean FILE [--negatives]                  дубли с точностью до словоформ, лимиты, ошибки операторов

С 1 февраля 2027 минус-фраза, целиком входящая в ключевую, перестаёт действовать на всю группу, включая автотаргетинг:
https://yandex.ru/support/direct/ru/keywords/negative-keywords
"""
import argparse
import json
import re
import sys
from pathlib import Path

import facts

LIMIT = facts.values()

STOP = set("""а без более бы был была были было быть в вам вас ведь весь вместо во вот все всего всех вы где да для до его
ее если есть еще же за здесь и из или им их к как ко когда кто ли либо мне может мы на над надо наш не него нее нет ни них но ну о об
однако он она они оно от очень по под при про с со так также такой там те тем то того тоже той только том ты у уже хотя чего
чей чем что чтобы чье чья эта эти это я""".split())
# shortcut: сравнение окончаний вместо словаря, не видит «ребёнок/дети» и «бегу/бежать»; для точного разбора подключить pymorphy3
NOUN = set("""а я о е и ы у ю ь й ой ей ою ею ом ем ам ям ах ях ами ями ов ев ий ия ие ии ию ием иям иях иями ый ая ое ые
ого его ому ему ым им ых их ыми ими ую юю яя ее ье ья ью ьи ьев ьям ьями ьях""".split()) | {""}
VERB = set("""и й ть ти ить ать ять еть уть ю лю у ешь ишь ет ит ем им ете ите ут ют ат ят л ла ло ли ал ала али ало ил ила или ило
ел ела ели ять ял яла яли ает яет ают яют аю яю аем ует уют уем ую йте ться тся""".split())


def bare(word):
    """Слово без беглой гласной: окон → окн, образец → образц."""
    w = word.rstrip("ь")
    return w[:-2] + w[-1] if len(w) > 3 and w[-2] in "оеь" and w[-1] not in "аеиоуыэюя" else word


def related(a, b):
    """Формы одного слова? Возвращает длину общей основы или 0."""
    if a == b:
        return max(len(a), 4)
    if not re.search("[а-я]", a + b):
        return 0
    for x, y in ((a, b), (bare(a), b), (a, bare(b))):
        n = 0
        while n < min(len(x), len(y)) and x[n] == y[n]:
            n += 1
        # окончание можно отделить в разных местах: «пластиков|ых» и «пластиков|ые», «москв|а» и «москв|е»
        for cut in range(n, 2, -1):
            ends = {x[cut:], y[cut:]}
            if ends <= NOUN or ends <= VERB:
                return cut
    return 0


def families(words):
    """{форма: главная форма} для списка слов, чтобы складывать статистику словоформ."""
    out, heads = {}, {}
    for w in sorted(set(words), key=lambda x: (len(x), x)):
        bucket = heads.setdefault(w[:2], [])
        out[w] = next((h for h in bucket if related(h, w)), w)
        if out[w] == w:
            bucket.append(w)
    return out


def parse(phrase):
    """Слова фразы с операторами. Минус-слова внутри ключевой фразы (-слово) отбрасываются."""
    text = phrase.strip().lower().replace("ё", "е")
    quoted = text.startswith('"') and text.endswith('"') and len(text) > 1
    words, in_order = [], False
    for m in re.finditer(r"\[|\]|(?<!\S)-[!+]?[\w.]+|[!+]?[\w]+(?:[-.'][\w]+)*", text):
        t = m.group(0)
        if t in "[]":
            in_order = t == "["
        elif not t.startswith("-"):
            op = t[0] if t[0] in "!+" else ""
            words.append({"op": op, "form": t.lstrip("!+"), "ordered": in_order})
    return {"quoted": quoted, "words": words, "count": len(words)}


def variants(phrase):
    """Раскрыть (а|б) в отдельные фразы, как это делает Директ."""
    m = re.search(r"\(([^()]*)\)", phrase)
    if not m:
        return [phrase]
    return [v for part in m.group(1).split("|") for v in variants(phrase[:m.start()] + part + phrase[m.end():])]


def overlap(keyword, negative):
    """'полное' | 'проверить' | None. «Проверить»: справка не описывает такой случай или формы слов похожи, но не наверняка."""
    found = {overlap_one(k, n) for k in variants(keyword) for n in variants(negative)}
    return next((r for r in ("полное", "проверить") if r in found), None)


def overlap_one(keyword, negative):
    k, n = parse(keyword), parse(negative)
    significant = [w for w in n["words"] if w["op"] or w["ordered"] or w["form"] not in STOP]
    needed = significant or n["words"]
    if not needed or not k["words"]:
        return None
    if n["quoted"] and n["count"] != k["count"]:
        return None  # кавычки фиксируют число слов
    sure = bool(significant) and n["quoted"] <= k["quoted"]
    for w in needed:
        same = [(x, related(x["form"], w["form"])) for x in k["words"] if related(x["form"], w["form"])]
        if w["op"]:  # «!» фиксирует форму, «+» учитывает стоп-слово
            same = [(x, size) for x, size in same if x["form"] == w["form"]]
            sure = sure and any(x["op"] for x, _ in same)
        if not same:
            return None
        sure = sure and any(size >= 4 for _, size in same)
    ordered = [w["form"] for w in n["words"] if w["ordered"]]
    if ordered:
        size, places = len(ordered), []
        for i in range(k["count"] - size + 1):
            part = k["words"][i:i + size]
            if all(related(x["form"], form) for x, form in zip(part, ordered)):
                places.append(all(x["ordered"] for x in part))
        if not places:
            return None  # внутри [] важны порядок, соседство и стоп-слова
        sure = sure and any(places)
    return "полное" if sure else "проверить"


def load(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def items(block):
    return (block or {}).get("Items") or []


def negatives_by_group(folder):
    """{id группы: [(минус-фраза, источник)]} с учётом кампании, группы и библиотечных наборов."""
    folder = Path(folder)
    sets = {s["Id"]: s for s in load(folder / "negative_sets.json")}
    camps = {c["Id"]: c for c in load(folder / "campaigns.json")}

    def own(obj, label):
        inner = obj.get("UnifiedCampaign") or obj.get("TextCampaign") or obj
        out = [(n, label) for n in items(obj.get("NegativeKeywords"))]
        for set_id in items(inner.get("NegativeKeywordSharedSetIds")):
            s = sets.get(set_id, {})
            out += [(n, f"набор «{s.get('Name')}»") for n in s.get("NegativeKeywords") or []]
        return out
    return {g["Id"]: own(g, "группа") + own(camps.get(g["CampaignId"], {}), "кампания") for g in load(folder / "adgroups.json")}


def snapshot_overlaps(folder):
    folder = Path(folder)
    names = {c["Id"]: c["Name"] for c in load(folder / "campaigns.json")}
    keys = {}
    for k in load(folder / "keywords.json"):
        if not k["Keyword"].startswith("---autotargeting"):
            keys.setdefault(k["AdGroupId"], []).append(k["Keyword"])
    negatives, out = negatives_by_group(folder), []
    for g in load(folder / "adgroups.json"):
        for neg, source in negatives[g["Id"]]:
            hits = [(k, overlap(k, neg)) for k in keys.get(g["Id"], [])]
            hits = [(k, v) for k, v in hits if v]
            if hits:
                out.append({"campaign": names.get(g["CampaignId"]), "group_id": g["Id"], "group": g["Name"], "negative": neg,
                            "source": source, "result": "полное" if any(v == "полное" for _, v in hits) else "проверить",
                            "keywords": [k for k, _ in hits]})
    return out


def identity(parsed, heads):
    """Ключ для поиска дублей: порядок и словоформы не важны, операторы и предлоги важны («с установкой» и «без установки»)."""
    return parsed["quoted"], tuple(sorted(w["op"] + (w["form"] if w["op"] == "!" else heads[w["form"]]) for w in parsed["words"]))


def clean(phrases, negatives=False):
    heads = families(w["form"] for p in phrases for w in parse(p)["words"])
    seen, keep, problems = {}, [], []
    for raw in phrases:
        text = re.sub(r"\s+", " ", raw.strip().lstrip("-") if negatives else raw.strip())
        if not text:
            continue
        p = parse(text)
        if p["count"] > LIMIT["keyword_words"]:
            problems.append({"phrase": text, "problem": f"{p['count']} слов, максимум {LIMIT['keyword_words']}"})
        if text.count('"') % 2 or text.count("[") != text.count("]") or text.count("(") != text.count(")"):
            problems.append({"phrase": text, "problem": "непарные операторы"})
        if any(len(w["form"]) > LIMIT["keyword_word_chars"] for w in p["words"]):
            problems.append({"phrase": text, "problem": f"слово длиннее {LIMIT['keyword_word_chars']} символов"})
        if p["words"] and all(w["form"] in STOP and not w["op"] for w in p["words"]):
            problems.append({"phrase": text, "problem": "только стоп-слова без «+» или «!»"})
        key = text if re.search(r"[\[(]", text) else identity(p, heads)  # внутри скобок порядок важен
        if key in seen:
            problems.append({"phrase": text, "problem": f"дубль «{seen[key]}»"})
            continue
        seen[key] = text
        keep.append(text)
    chars = sum(len(re.sub(r"\s", "", t)) for t in keep)
    out = {"kept": keep, "problems": problems, "count": len(keep), "chars_without_spaces": chars}
    if negatives:
        out["fits"] = {f"{where} ({LIMIT[key]})": chars <= LIMIT[key] for where, key in (("группа или набор", "negatives_group_chars"), ("кампания", "negatives_campaign_chars"))}
    elif len(keep) > LIMIT["keywords_per_group"]:
        problems.append({"phrase": "", "problem": f"{len(keep)} фраз, в группу помещается {LIMIT['keywords_per_group']}"})
    return out


def lines(path):
    return [x for x in Path(path).read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = a.add_subparsers(dest="cmd", required=True)
    o = s.add_parser("overlap")
    o.add_argument("--snapshot"); o.add_argument("--keywords"); o.add_argument("--negatives")
    c = s.add_parser("clean")
    c.add_argument("file"); c.add_argument("--negatives", action="store_true")
    v = a.parse_args()
    if v.cmd == "clean":
        return clean(lines(v.file), v.negatives)
    if v.snapshot:
        return snapshot_overlaps(v.snapshot)
    if not (v.keywords and v.negatives):
        a.error("нужен --snapshot DIR или пара --keywords и --negatives")
    keys = [k for k in lines(v.keywords)]
    out = []
    for n in lines(v.negatives):
        n = n.strip().lstrip("-")
        hits = [(k, overlap(k, n)) for k in keys]
        if any(r for _, r in hits):
            out.append({"negative": n, "result": "полное" if any(r == "полное" for _, r in hits) else "проверить",
                        "keywords": [k for k, r in hits if r]})
    return out


if __name__ == "__main__":
    try:
        json.dump(main(), sys.stdout, ensure_ascii=False, indent=1)
        print()
    except (OSError, ValueError) as e:
        sys.exit(str(e))
