#!/usr/bin/env python3
"""Лимиты и числовые правила Директа. Скрипты берут их отсюда, а не из кода.

  facts.py                     все значения с источниками
  facts.py check [--save]      сверить с живой справкой; --save принимает новые значения
  facts.py set КЛЮЧ ЧИСЛО      исправить вручную, если формулировка в справке поменялась

Поправки хранятся в ~/.yandex-direct-skills/facts.json и переживают обновление набора.
"""
import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

HELP = "https://yandex.ru/support/direct/ru/"
FACTS = json.loads(Path(__file__).with_name("facts.json").read_text(encoding="utf-8"))
OWN = Path(os.environ.get("YD_FACTS") or Path.home() / ".yandex-direct-skills" / "facts.json")


def own():
    return json.loads(OWN.read_text(encoding="utf-8")) if OWN.exists() else {}


def values():
    return {**{k: f["value"] for k, f in FACTS.items()}, **{k: v for k, v in own().items() if k in FACTS}}


def save(changes):
    OWN.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    OWN.write_text(json.dumps({**own(), **changes}, ensure_ascii=False, indent=1), encoding="utf-8")


NUMBERS = {w: i for i, w in enumerate("одного двух трех четырех пяти шести семи восьми девяти десяти".split(), 1)}


def plain(markdown):
    return re.sub(r"\s+", " ", re.sub(r"&nbsp;|&#160;|\*\*|\u00a0", " ", re.sub(r"\]\([^)]*\)", "]", markdown)))


def find(quote, page_text):
    """Число, которое стоит в справке на месте {}. None, если такой фразы больше нет."""
    before, after = (re.escape(plain(part)) for part in quote.split("{}"))
    m = re.search(before + r"(\d[\d ]*\d|\d|" + "|".join(NUMBERS) + ")" + after, plain(page_text).replace("ё", "е"), re.I)
    return NUMBERS.get(m.group(1).lower()) or int(m.group(1).replace(" ", "")) if m else None


def fetch(page):
    req = urllib.request.Request(f"{HELP}{page}.md", headers={"User-Agent": "Mozilla/5.0"})
    return urllib.request.urlopen(req, timeout=30).read().decode("utf-8")


def check(fetch=fetch):
    out, pages, now = {"changed": {}, "unconfirmed": {}, "confirmed": 0}, {}, values()
    for key, f in FACTS.items():
        if f["page"] not in pages:
            try:
                pages[f["page"]] = fetch(f["page"])
            except OSError as e:
                pages[f["page"]] = ""
                print(f"{HELP}{f['page']}: {e}", file=sys.stderr)
        live = find(f["quote"], pages[f["page"]]) if f["quote"] else None
        if live is None:
            out["unconfirmed"][key] = f"{now[key]} {f['what']}: прочитай {HELP}{f['page']}"
        elif live != now[key]:
            out["changed"][key] = {"was": now[key], "now": live, "what": f["what"], "page": HELP + f["page"]}
        else:
            out["confirmed"] += 1
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("cmd", nargs="?", choices=["check", "set"])
    a.add_argument("args", nargs="*")
    a.add_argument("--save", action="store_true")
    o = a.parse_args()
    if o.cmd == "set":
        if len(o.args) != 2 or o.args[0] not in FACTS or not o.args[1].isdigit():
            a.error("нужно: set КЛЮЧ ЧИСЛО; ключи: " + ", ".join(FACTS))
        save({o.args[0]: int(o.args[1])})
    if o.cmd == "check":
        result = check()
        if o.save:
            save({k: v["now"] for k, v in result["changed"].items()})
        return json.dumps(result, ensure_ascii=False, indent=1)
    return "\n".join(f"{k} = {v} {FACTS[k]['what']} · {HELP}{FACTS[k]['page']}" for k, v in values().items())


if __name__ == "__main__":
    try:
        print(main())
    except (OSError, ValueError) as e:
        sys.exit(f"Ошибка: {e}")
