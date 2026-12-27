#!/usr/bin/env python3
"""Расчёты, в которых легко ошибиться в уме.

  calc.py unit --price 5000 --margin 40 [--cr 3] [--close 50]      предельные CPA, ДРР и цена клика, минимальный бюджет
        --margin  % цены, остающийся после себестоимости и переменных расходов, до рекламы
        --close   % заявок, которые становятся продажами (для интернет-магазина 100)
        --keep    % маржи, который хочется оставить себе после рекламы (по умолчанию 0: точка безубыточности)
  calc.py ab CLICKS_A CONV_A CLICKS_B CONV_B                       значима ли разница конверсии
  calc.py sample --cr 3 --lift 20                                  сколько кликов нужно на вариант теста
"""
import argparse
import json
import math
import sys


def unit(price, margin, cr=None, close=100.0, keep=0.0):
    if not (price > 0 and 0 < margin <= 100 and 0 < close <= 100 and 0 <= keep < 100 and (cr is None or 0 < cr <= 100)):
        raise ValueError("нужны cr от 0 до 100, price > 0, margin и close от 0 до 100, keep от 0 до 100")
    ad_share = margin * (1 - keep / 100)
    cpa = price * ad_share / 100 * close / 100
    out = {"max_cpa_заявки": round(cpa, 2), "max_cpa_продажи": round(price * ad_share / 100, 2), "max_ДРР_%": round(ad_share, 2),
           # справка Директа: 10 конверсий в неделю для обучения; при оплате за конверсии бюджет не меньше 10 CPA
           "недельный_бюджет_для_обучения": round(max(300, 10 * cpa), 2)}
    if cr:
        out["max_цена_клика"] = round(cpa * cr / 100, 2)
        out["кликов_на_10_конверсий"] = math.ceil(1000 / cr)
    return out


def phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def ab(clicks_a, conv_a, clicks_b, conv_b):
    if min(clicks_a, clicks_b) <= 0 or not 0 <= conv_a <= clicks_a or not 0 <= conv_b <= clicks_b:
        raise ValueError("клики больше нуля, конверсий не больше кликов")
    a, b = conv_a / clicks_a, conv_b / clicks_b
    pool = (conv_a + conv_b) / (clicks_a + clicks_b)
    se = math.sqrt(pool * (1 - pool) * (1 / clicks_a + 1 / clicks_b))
    p = 2 * (1 - phi(abs(b - a) / se)) if se else 1.0
    half = 1.96 * math.sqrt(a * (1 - a) / clicks_a + b * (1 - b) / clicks_b)
    few = min(clicks_a, clicks_b) * pool < 10  # ожидаемое число конверсий при равных вариантах
    return {"cr_a_%": round(100 * a, 2), "cr_b_%": round(100 * b, 2), "разница_%": round(100 * (b / a - 1), 1) if a else None,
            "95%_интервал_разницы_пп": [round(100 * (b - a - half), 2), round(100 * (b - a + half), 2)], "p": round(p, 4),
            "вывод": "мало конверсий, вывод делать рано" if few else "разница значима" if p < 0.05 else "значимой разницы нет"}


def sample(cr, lift):
    """Кликов на вариант: двусторонний тест, значимость 5%, мощность 80%."""
    a, b = cr / 100, cr / 100 * (1 + lift / 100)
    if not (0 < a < 1 and 0 < b < 1) or a == b:
        raise ValueError("cr от 0 до 100, lift не ноль, итоговая конверсия меньше 100%")
    n = (1.96 + 0.8416) ** 2 * (a * (1 - a) + b * (1 - b)) / (a - b) ** 2
    return {"кликов_на_вариант": math.ceil(n), "конверсий_на_вариант": math.ceil(n * a)}


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = a.add_subparsers(dest="cmd", required=True)
    u = s.add_parser("unit")
    for name, required, default in (("price", True, None), ("margin", True, None), ("cr", False, None), ("close", False, 100.0), ("keep", False, 0.0)):
        u.add_argument(f"--{name}", type=float, required=required, default=default)
    t = s.add_parser("ab")
    for name in ("clicks_a", "conv_a", "clicks_b", "conv_b"):
        t.add_argument(name, type=int)
    n = s.add_parser("sample")
    n.add_argument("--cr", type=float, required=True); n.add_argument("--lift", type=float, required=True)
    o = vars(a.parse_args())
    return {"unit": unit, "ab": ab, "sample": sample}[o.pop("cmd")](**o)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=1))
    except ValueError as e:
        sys.exit(f"Ошибка: {e}")
