#!/usr/bin/env python3
"""Проверка объявлений до отправки на модерацию: лимиты, символы, частые причины отказа, слабые наборы.

  lint_ads.py ads.json          один объект или список: {"titles": [], "texts": [], "href": "", "display_path": "",
                                "sitelinks": [{"title": "", "description": "", "href": ""}], "callouts": [], "keywords": []}
  lint_ads.py --snapshot DIR    объявления из снимка кабинета

error: Директ не примет. warning: риск отказа модерации или потери показов. hint: можно усилить.
Лимиты берутся из facts.json; сверить со справкой: facts.py check
"""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import facts
from phrases import STOP, families, related

LIMIT = facts.values()

EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
PHONE = re.compile(r"(?<!\d)(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.\w{2,}")
SUPERLATIVE = re.compile(r"\b(лучш\w*|сам(?:ый|ая|ое|ые|ых|ого|ой)\s+\w+|№\s?1|номер один|единственн\w*|дешевле всех|гарантир\w*|100\s?%)", re.I)
PUNCT = re.compile(r"[.,!?;:\"«»()—–…-]")
CAPS = re.compile(r"\b[А-ЯЁ]{6,}\b")


def words(text):
    return re.findall(r"[\w-]+", text)


def lint(ad):
    out = []

    def add(level, field, message):
        out.append({"level": level, "field": field, "message": message})
    titles, texts = ad.get("titles") or [], ad.get("texts") or []
    links, callouts = ad.get("sitelinks") or [], ad.get("callouts") or []
    for name, rows, limit, longest, maximum in (("заголовок", titles, LIMIT["title_chars"], LIMIT["title_word"], LIMIT["titles"]),
                                              ("текст", texts, LIMIT["text_chars"], LIMIT["text_word"], LIMIT["texts"])):
        if not rows:
            add("error", name, "нет ни одного варианта")
        if len(rows) > maximum:
            add("error", name, f"вариантов {len(rows)}, максимум {maximum}")
        seen, heads = {}, families(w for text in rows for w in words(text.lower()))
        for i, text in enumerate(rows, 1):
            field = f"{name} {i}"
            # в тексте часть знаков препинания не входит в лимит символов
            length = len(text) - min(LIMIT["text_punctuation"], len(PUNCT.findall(text))) if name == "текст" else len(text)
            if length > limit:
                add("error", field, f"{length} символов, максимум {limit}: «{text}»")
            for w in words(text):
                if len(w) > longest:
                    add("error", field, f"слово «{w}» длиннее {longest} символов")
            if PHONE.search(text) or EMAIL.search(text):
                add("error", field, "телефон или почта в тексте запрещены: их место в профиле Яндекс Бизнеса")
            if CAPS.search(text):
                add("warning", field, f"слово заглавными «{CAPS.search(text).group()}»: допустимы только аббревиатуры и знаки")
            if EMOJI.search(text):
                add("warning", field, "эмодзи обычно не проходит модерацию")
            if re.search(r"[!?]{2,}|\.{4,}", text):
                add("warning", field, "повторяющиеся знаки препинания")
            if SUPERLATIVE.search(text):
                add("warning", field, f"«{SUPERLATIVE.search(text).group()}» требует подтверждения на сайте или документа")
            key = " ".join(sorted(heads[w] for w in words(text.lower()) if w not in STOP))
            if key in seen:
                add("warning", field, f"почти повторяет вариант {seen[key]}: комбинаторике нечего выбирать")
            seen.setdefault(key, i)
    if len(links) > LIMIT["sitelinks"]:
        add("error", "быстрые ссылки", f"{len(links)} штук, максимум {LIMIT['sitelinks']}")
    domain = (urlsplit(ad.get("href") or "").hostname or "").lower().replace("www.", "")
    names, hrefs = set(), set()
    for i, link in enumerate(links, 1):
        field, title, desc = f"быстрая ссылка {i}", link.get("title", ""), link.get("description") or ""
        if not title or len(title) > LIMIT["sitelink_title"]:
            add("error", field, f"название {len(title)} символов, нужно от 1 до {LIMIT['sitelink_title']}")
        if len(desc) > LIMIT["sitelink_description"]:
            add("error", field, f"описание {len(desc)} символов, максимум {LIMIT['sitelink_description']}")
        if re.search(r"[!?\[\]\n]", title + desc) or EMOJI.search(title + desc):
            add("error", field, "с 13.11.2026 запрещены ! ? [ ], перенос строки и эмодзи")
        if title.lower() in names or link.get("href") in hrefs:
            add("error", field, "повторяет другую быструю ссылку")
        names.add(title.lower())
        hrefs.add(link.get("href"))
        host = (urlsplit(link.get("href") or "").hostname or "").lower().replace("www.", "")
        if domain and host and host != domain:
            add("warning", field, f"домен {host} отличается от {domain}: можно только соцсети и Маркет")
        if not desc:
            add("hint", field, "нет описания: с ним объявление занимает больше места")
    if len(callouts) > LIMIT["callouts"]:
        add("error", "уточнения", f"{len(callouts)} штук, максимум {LIMIT['callouts']}")
    for c in callouts:
        if len(c) > LIMIT["callout_chars"]:
            add("error", "уточнения", f"«{c}»: {len(c)} символов, максимум {LIMIT['callout_chars']}")
    path = ad.get("display_path") or ""
    if len(path) > LIMIT["display_path"] or re.search(r"[^\w№/%#-]", path) or "_" in path:
        add("error", "отображаемая ссылка", f"до {LIMIT['display_path']} символов: буквы, цифры, - № / % #")
    if ad.get("href") and not ad["href"].startswith(("http://", "https://")):
        add("error", "ссылка", "нужен полный адрес с https://")
    if titles and len(titles) < 5 and not ad.get("legacy"):
        add("hint", "заголовок", f"{len(titles)} из {LIMIT['titles']}: чем больше разных вариантов, тем больше сочетаний проверит Директ")
    if texts and len(texts) < LIMIT["texts"] and not ad.get("legacy"):
        add("hint", "текст", f"{len(texts)} из {LIMIT['texts']}")
    keys = {w for k in ad.get("keywords") or [] for w in words(k.lower()) if w not in STOP}
    if keys and not any(related(k, w) for k in keys for t in titles for w in words(t.lower())):
        add("warning", "заголовок", "ни в одном заголовке нет слов из ключевых фраз группы")
    return out


def from_snapshot(folder):
    folder = Path(folder)
    keys = {}
    for k in json.loads((folder / "keywords.json").read_text(encoding="utf-8")):
        if not k["Keyword"].startswith("---"):
            keys.setdefault(k["AdGroupId"], []).append(k["Keyword"])
    for a in json.loads((folder / "ads.json").read_text(encoding="utf-8")):
        old = a.get("TextAd")
        if old:
            yield {"id": a["Id"], "campaign_id": a["CampaignId"], "group_id": a["AdGroupId"], "legacy": True, "titles": [old.get("Title") or ""],
                   "texts": [old.get("Text") or ""], "href": old.get("Href"), "keywords": keys.get(a["AdGroupId"], [])}
        r = a.get("ResponsiveAd")
        if r:
            strings = lambda rows: [x if isinstance(x, str) else x.get("Title") or x.get("Text") or "" for x in rows or []]
            yield {"id": a["Id"], "campaign_id": a["CampaignId"], "group_id": a["AdGroupId"], "titles": strings(r.get("Titles")),
                   "texts": strings(r.get("Texts")), "href": r.get("Href"), "display_path": r.get("DisplayUrlPath"),
                   "keywords": keys.get(a["AdGroupId"], [])}


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("file", nargs="?")
    a.add_argument("--snapshot")
    o = a.parse_args()
    if bool(o.file) == bool(o.snapshot):
        a.error("нужен файл или --snapshot DIR")
    ads = list(from_snapshot(o.snapshot)) if o.snapshot else json.loads(Path(o.file).read_text(encoding="utf-8"))
    ads = ads if isinstance(ads, list) else [ads]
    report = [{"ad": ad.get("id") or i, "group_id": ad.get("group_id"), "issues": lint(ad)} for i, ad in enumerate(ads, 1)]
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return int(any(x["level"] == "error" for r in report for x in r["issues"]))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as e:
        sys.exit(f"Ошибка: {e}")
