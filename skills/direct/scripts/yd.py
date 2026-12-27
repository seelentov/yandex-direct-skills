#!/usr/bin/env python3
"""Клиент API Яндекс Директа (v5/v501). Только стандартная библиотека.

  yd.py check                                какой режим доступен: API, браузер или только файлы
  yd.py call SERVICE METHOD [JSON|@FILE]     вызов API; методы записи без --write только печатают запрос
  yd.py report PRESET [--goals 1,2] [...]    отчёт в TSV: campaign, criteria, query, placement, device, demography, region, ad
  yd.py snapshot DIR [--goals 1,2]           выгрузить кабинет для audit.py
  yd.py describe SERVICE [ИМЯ]               что API умеет сейчас: методы, поля и допустимые значения из живой схемы (без токена)
  yd.py docs СЛОВА                           найти страницы официальной справки (отдают чистый markdown)

Имена полей в пресетах сверяются с живой схемой перед запросом: исчезнувшее поле пропускается с предупреждением.

Токен: $YD_TOKEN или файл ~/.yandex-direct-skills/token (chmod 600). Клиент агентства: $YD_CLIENT_LOGIN.
"""
import argparse
import datetime as dt
import functools
import hashlib
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from http.client import HTTPException
from pathlib import Path

BASE = os.environ.get("YD_API_BASE", "https://api.direct.yandex.com/json")
VERSION = os.environ.get("YD_API_VERSION", "v501")
XS = "{http://www.w3.org/2001/XMLSchema}"
TOKEN_FILE = Path.home() / ".yandex-direct-skills" / "token"
READ_METHODS = {"get", "getGeoRegions", "check", "checkCampaigns", "checkDictionaries", "hasSearchVolume", "deduplicate"}
RETRY_CODES = {52, 56, 1000, 1002}  # сервер недоступен, частота запросов, временная ошибка

COMMON = ["Impressions", "Clicks", "Cost", "Ctr", "AvgCpc", "BounceRate", "Conversions"]
PRESETS = {
    "campaign": ("CAMPAIGN_PERFORMANCE_REPORT", ["CampaignId", "CampaignName", "AdNetworkType"]),
    "criteria": ("CRITERIA_PERFORMANCE_REPORT",
                 ["CampaignId", "CampaignName", "AdGroupId", "AdGroupName", "AdNetworkType", "CriterionType", "Criterion"]),
    "query": ("SEARCH_QUERY_PERFORMANCE_REPORT",
              ["CampaignId", "CampaignName", "AdGroupId", "AdGroupName", "CriterionType", "Criterion",
               "TargetingCategory", "MatchType", "Query"]),
    "placement": ("CUSTOM_REPORT", ["CampaignId", "CampaignName", "AdNetworkType", "Placement"]),
    "device": ("CUSTOM_REPORT", ["CampaignId", "CampaignName", "AdNetworkType", "Device"]),
    "demography": ("CUSTOM_REPORT", ["CampaignId", "CampaignName", "Gender", "Age"]),
    "region": ("CUSTOM_REPORT", ["CampaignId", "CampaignName", "LocationOfPresenceName"]),
    "ad": ("AD_PERFORMANCE_REPORT", ["CampaignId", "CampaignName", "AdGroupId", "AdGroupName", "AdId", "AdNetworkType"]),
}


class ApiError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Перенаправление унесло бы токен на другой адрес."""
    def redirect_request(self, *args):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def token():
    value = read_token()
    if not re.fullmatch(r"[\w.~+/=-]+", value):
        raise ApiError("Токен содержит лишние символы или строки. Сохрани его заново: references/access.md")
    return value


def read_token():
    if os.environ.get("YD_TOKEN"):
        return os.environ["YD_TOKEN"].strip()
    if TOKEN_FILE.exists():
        if stat.S_IMODE(TOKEN_FILE.stat().st_mode) & 0o077:
            print(f"Файл токена читают другие пользователи. Выполни: chmod 600 {TOKEN_FILE}", file=sys.stderr)
        return TOKEN_FILE.read_text().strip()
    raise ApiError("Нет токена API. Используй браузерный режим (browser.py) или файлы; как получить токен: references/access.md")


def http(url, body, headers=None):
    h = {"Authorization": f"Bearer {token()}", "Accept-Language": "ru", "Content-Type": "application/json; charset=utf-8"}
    if os.environ.get("YD_CLIENT_LOGIN"):
        h["Client-Login"] = os.environ["YD_CLIENT_LOGIN"]
    h.update(headers or {})
    req = urllib.request.Request(url, json.dumps(body, ensure_ascii=False).encode(), h)
    try:
        with OPENER.open(req, timeout=300) as r:
            return r.status, r.headers, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, HTTPException, OSError) as e:
        raise ApiError(f"Нет связи с API: {getattr(e, 'reason', e)}")


def parse_error(text):
    try:
        return json.loads(text).get("error")
    except (ValueError, AttributeError):
        return None


def describe(err):
    return f"Ошибка {err.get('error_code')}: {err.get('error_string')}. {err.get('error_detail')} (request_id {err.get('request_id')})"


@functools.lru_cache(maxsize=None)
def schema(service, version=VERSION):
    """{имя: узел} типов сервиса из живой схемы API и список методов. Токен не нужен."""
    root = BASE.rsplit("/json", 1)[0]
    types, methods = {}, []
    for name in ("general.xsd", "reports.xsd" if service == "reports" else f"{service}?wsdl"):
        try:
            tree = ET.fromstring(OPENER.open(f"{root}/{version}/{name}", timeout=30).read())
        except (OSError, HTTPException, ET.ParseError) as e:
            raise ApiError(f"Не получил схему {name}: {e}")
        for block in [tree] if tree.tag == XS + "schema" else tree.iter(XS + "schema"):
            types.update({node.get("name"): node for node in block if node.get("name")})
        methods += [n.get("name") for port in tree.iter("{http://schemas.xmlsoap.org/wsdl/}portType") for n in port]
    return types, methods


def local(name):
    return (name or "").split(":")[-1]


def enum(node):
    return [v.get("value") for v in node.iter(XS + "enumeration")] if node is not None else []


def fields(types, node):
    out = {}
    for ext in node.iter(XS + "extension"):
        if local(ext.get("base")) in types:
            out.update(fields(types, types[local(ext.get("base"))]))
    for e in node.iter(XS + "element"):
        if e is not node:
            out[e.get("name") or local(e.get("ref"))] = e
    return out


def describe_type(service, name="", version=VERSION):
    types, methods = schema(service, version)
    if not name:
        return {"service": service, "version": version, "methods": methods or None, "types": sorted(types)}
    node = types.get(name)
    if node is None:
        node = types.get(name[:1].upper() + name[1:] + "Request")
    if node is None:
        raise ApiError(f"В схеме {service} нет «{name}». Есть методы: {', '.join(methods)}; типы: {', '.join(sorted(types))}")
    if enum(node):
        return {name: enum(node)}
    out = {}
    for field, e in fields(types, node).items():
        kind = local(e.get("type")) or "вложенная структура"
        notes = [kind] + ["список"] * (e.get("maxOccurs") not in (None, "1")) + ["обязательно"] * (e.get("minOccurs") != "0")
        values = enum(types.get(kind))
        out[field] = ", ".join(notes) + (": " + " | ".join(values) if values else "")
    return {name: out}


def fit(service, params, version=VERSION):
    """Убрать из запроса поля, которых в живой схеме больше нет. Возвращает (параметры, список убранного)."""
    try:
        types, _ = schema(service, version)
        known = fields(types, types["ReportDefinition" if service == "reports" else "GetRequest"])
    except (ApiError, KeyError) as e:
        print(f"Поля не сверены со схемой ({e}), отправляю как есть", file=sys.stderr)
        return params, []
    out, dropped = {}, []
    for key, value in params.items():
        if not key.endswith("FieldNames"):
            out[key] = value
            continue
        allowed = enum(types.get(local(known[key].get("type")))) if key in known else []
        keep = [v for v in value if v in allowed]
        dropped += [f"{service}.{key}.{v}" for v in value if v not in allowed]
        if keep:
            out[key] = keep
    if dropped:
        print(f"В API больше нет полей: {', '.join(dropped)}. Найди замену: yd.py describe {service}", file=sys.stderr)
    return out, dropped


def call(service, method, params, version=VERSION):
    """Один вызов. v501 видит Единые перфоманс-кампании; v5 показывает их как текстово-графические."""
    for attempt in range(4):
        status, headers, text = http(f"{BASE}/{version}/{service}", {"method": method, "params": params})
        err = parse_error(text)
        if err is None and status == 200:
            if headers.get("Units"):
                print(f"Баллы (расход/остаток/лимит): {headers['Units']}", file=sys.stderr)
            return json.loads(text)["result"]
        # запись не повторяем: после таймаута непонятно, создался ли объект
        retry = method in READ_METHODS and (status >= 500 or (err and int(err.get("error_code", 0)) in RETRY_CODES))
        if not retry or attempt == 3:
            raise ApiError(describe(err) if err else f"HTTP {status}: {text[:300]}")
        time.sleep(float(os.environ.get("YD_RETRY_DELAY", 3)) * (attempt + 1))


def get_all(service, params, key, version=VERSION):
    """get со всеми страницами: API отдаёт до 10 000 объектов и LimitedBy, если есть ещё."""
    items, offset = [], 0
    while True:
        res = call(service, "get", {**params, "Page": {"Limit": 10000, "Offset": offset}}, version)
        items += res.get(key, [])
        if not res.get("LimitedBy"):
            return items
        offset = res["LimitedBy"]


def item_errors(result):
    out = []
    for key, rows in result.items():
        if isinstance(rows, list):
            for i, row in enumerate(rows):
                for e in (row.get("Errors") or []) if isinstance(row, dict) else []:
                    out.append(f"{key}[{i}]: {e.get('Code')} {e.get('Message')}. {e.get('Details', '')}")
    return out


def report_body(preset, date_from, date_to, goals=(), attribution="AUTO", daily=False, campaigns=(), vat=False, custom=None):
    kind, dims = custom or PRESETS[preset]
    if len(goals) > 10:
        raise ApiError("API принимает не больше 10 целей в одном отчёте")
    criteria = {"DateFrom": date_from, "DateTo": date_to}
    if campaigns:
        criteria["Filter"] = [{"Field": "CampaignId", "Operator": "IN", "Values": [str(c) for c in campaigns]}]
    metrics = [m for m in COMMON if not (preset == "query" and m == "BounceRate")]
    names = (["Date"] if daily else []) + dims + metrics
    names = fit("reports", {"FieldNames": names})[0].get("FieldNames", [])
    lost = {"Clicks", "Cost"} - set(names)
    if lost or not set(dims) & set(names):
        raise ApiError(f"В отчётах API больше нет нужных полей ({', '.join(sorted(lost) or dims)}). Порядок действий: references/adapt.md")
    params = {"SelectionCriteria": criteria, "FieldNames": names,
              "ReportType": kind, "DateRangeType": "CUSTOM_DATE", "Format": "TSV",
              "IncludeVAT": "YES" if vat else "NO"}
    if goals:
        params["Goals"] = [str(g) for g in goals]
        params["AttributionModels"] = [attribution]
    # имя зависит от параметров: повторный запрос находит тот же отчёт в очереди
    digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:12]
    params["ReportName"] = f"yds-{preset}-{digest}"
    return {"params": params}


def fetch_report(body, timeout=1800):
    headers = {"processingMode": "auto", "returnMoneyInMicros": "false", "skipReportHeader": "true", "skipReportSummary": "true"}
    deadline, failures = time.time() + timeout, 0
    while time.time() < deadline:
        status, h, text = http(f"{BASE}/{VERSION}/reports", body, headers)
        if status == 200 and parse_error(text) is None:
            return text
        err = parse_error(text)
        busy = err and int(err.get("error_code", 0)) in RETRY_CODES
        failures += status >= 500
        if failures > 3:
            raise ApiError(f"Сервер отчётов отвечает {status}. Сократи период или число столбцов и повтори")
        if status not in (201, 202) and status < 500 and not busy:
            raise ApiError(describe(err) if err else f"HTTP {status}: {text[:300]}")
        time.sleep(float(os.environ.get("YD_RETRY_DELAY") or max(10, int(h.get("retryIn") or 10))))
    raise ApiError("Отчёт не построился за отведённое время, повтори команду: очередь сохранится")


def chunks(seq, n):
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def prepare(folder):
    """Убрать файлы прошлого снимка, чтобы старые данные не смешались с новыми."""
    (folder / "reports").mkdir(parents=True, exist_ok=True)
    names = ["meta", "campaigns", "adgroups", "ads", "keywords", "bidmodifiers", "negative_sets"]
    for path in [folder / f"{n}.json" for n in names] + [folder / "reports" / f"{p}.tsv" for p in PRESETS]:
        if path.exists():
            path.unlink()


def suspicious(data):
    """Поля, пустые у всех объектов: скорее всего, их переименовали, а не очистили сразу везде."""
    must = {"campaigns": ("Name", "State"), "adgroups": ("Name", "CampaignId"), "ads": ("CampaignId", "AdGroupId"), "keywords": ("Keyword", "AdGroupId")}
    return [f"{name}.{field}" for name, names in must.items() for field in names if data.get(name) and not any(r.get(field) for r in data[name])]


class Parts:
    """Снимок по частям: сбой одной части не отменяет остальные, а попадает в meta.json."""
    def __init__(self, folder):
        self.folder, self.counts, self.failed = Path(folder), {}, {}
        prepare(self.folder)

    def add(self, name, load):
        try:
            data = load()
        except Exception as e:  # чужой формат ломается как угодно, причина уходит в отчёт
            if getattr(e, "code", 1) in (2, 3):
                raise  # нужен человек: вход или капча
            self.failed[name] = f"{type(e).__name__}: {e}"[:300]
            return None
        if isinstance(data, str):
            (self.folder / "reports" / f"{name}.tsv").write_text(data, encoding="utf-8")
            self.counts[f"report_{name}"] = max(0, data.count("\n") - 1)
        else:
            (self.folder / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            self.counts[name] = len(data)
        return data

    def finish(self, **meta):
        meta = {**meta, "counts": self.counts, "failed": self.failed}
        (self.folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        if self.failed or meta.get("suspicious"):
            print("Снимок неполный: failed и suspicious в meta.json. Добери эти части сам, порядок в references/adapt.md", file=sys.stderr)
        return meta


def snapshot(folder, days, goals):
    parts, dropped = Parts(folder), []

    def rows(service, params, key):
        params, gone = fit(service, params)
        dropped.extend(x for x in gone if x not in dropped)
        return get_all(service, params, key)

    camps = parts.add("campaigns", lambda: rows("campaigns", {
        "SelectionCriteria": {"States": ["ON", "OFF", "SUSPENDED", "ENDED"]},
        "FieldNames": ["Id", "Name", "Type", "State", "Status", "StatusPayment", "Currency", "StatusClarification", "StartDate",
                       "EndDate", "NegativeKeywords", "ExcludedSites", "TimeTargeting"],
        "UnifiedCampaignFieldNames": ["CounterIds", "Settings", "BiddingStrategy", "PriorityGoals", "TrackingParams",
                                      "AttributionModel", "PackageBiddingStrategy", "NegativeKeywordSharedSetIds"],
        "TextCampaignFieldNames": ["CounterIds", "Settings", "BiddingStrategy", "PriorityGoals", "AttributionModel",
                                   "TrackingParams", "NegativeKeywordSharedSetIds"],
    }, "Campaigns"))
    if camps is None:
        raise ApiError(f"Не прочитал кампании: {parts.failed['campaigns']}")
    ids, data = [c["Id"] for c in camps], {"campaigns": camps}
    specs = {
        "adgroups": ("AdGroups", {"FieldNames": ["Id", "CampaignId", "Name", "Status", "Type", "RegionIds", "NegativeKeywords",
                                                 "NegativeKeywordSharedSetIds", "TrackingParams", "ServingStatus"]}),
        "ads": ("Ads", {"FieldNames": ["Id", "CampaignId", "AdGroupId", "Type", "Subtype", "State", "Status", "StatusClarification"],
                        "ResponsiveAdFieldNames": ["Titles", "Texts", "AdImages", "VideoExtensions", "Href", "DisplayUrlPath",
                                                   "SitelinkSetId", "AdExtensions", "BusinessId"],
                        "TextAdFieldNames": ["Title", "Title2", "Text", "Href", "SitelinkSetId", "AdExtensions", "AdImageHash"]}),
        "keywords": ("Keywords", {"FieldNames": ["Id", "CampaignId", "AdGroupId", "Keyword", "State", "Status", "ServingStatus"],
                                  "AutotargetingSettingsCategoriesFieldNames": ["Exact", "Narrow", "Alternative", "Accessory", "Broader"],
                                  "AutotargetingSettingsBrandOptionsFieldNames": ["WithoutBrands", "WithAdvertiserBrand", "WithCompetitorsBrand"]}),
        "bidmodifiers": ("BidModifiers", {"FieldNames": ["Id", "CampaignId", "AdGroupId", "Level", "Type"]}),
    }
    for service, (key, params) in specs.items():
        extra = {"Levels": ["CAMPAIGN", "AD_GROUP"]} if service == "bidmodifiers" else {}
        data[service] = parts.add(service, lambda: [  # лимит API: 10 кампаний на запрос
            r for part in chunks(ids, 10) for r in rows(service, {"SelectionCriteria": {"CampaignIds": part, **extra}, **params}, key)])
    parts.add("negative_sets", lambda: rows(
        "negativekeywordsharedsets", {"FieldNames": ["Id", "Name", "NegativeKeywords", "Associated"]}, "NegativeKeywordSharedSets"))

    if not goals:
        found = []
        for c in camps:
            block = c.get("UnifiedCampaign") or c.get("TextCampaign") or {}
            for g in (block.get("PriorityGoals") or {}).get("Items", []):
                if g["GoalId"] not in found and g["GoalId"] > 100:  # 12 и 13 служебные: «вовлечённые сессии» и т. п.
                    found.append(g["GoalId"])
        goals = found[:10]
        if len(found) > 10:
            print(f"Целей {len(found)}, в отчёты вошли первые 10. Задай нужные через --goals", file=sys.stderr)
    end = dt.date.today() - dt.timedelta(days=1)
    start = end - dt.timedelta(days=days - 1)
    for preset in ("campaign", "criteria", "query", "placement") if ids else ():
        parts.add(preset, lambda: fetch_report(report_body(preset, str(start), str(end), goals)))
    return parts.finish(source="api", date_from=str(start), date_to=str(end), goals=goals, attribution="AUTO", vat=False,
                        dropped_fields=dropped, suspicious=suspicious(data))


def check():
    out = {"api": False, "browser": False}
    try:
        res = call("campaigns", "get", {"SelectionCriteria": {}, "FieldNames": ["Id"], "Page": {"Limit": 1}})
        out.update(api=True, campaigns_visible=bool(res.get("Campaigns")))
    except ApiError as e:
        out["api_reason"] = str(e)
    try:
        import playwright  # noqa: F401
        profile = Path(os.environ.get("YD_BROWSER_PROFILE") or Path.home() / ".yandex-direct-skills" / "profile")
        out["browser"] = "профиль есть, проверь сессию: browser.py status" if profile.exists() else "нужен вход: browser.py login"
    except ImportError:
        out["browser_reason"] = "нет Playwright: python3 -m pip install playwright && python3 -m playwright install chromium"
    out["mode"] = "api" if out["api"] else "browser" if out["browser"] else "files"
    return out


def docs(words):
    """Поиск по оглавлениям официальной справки: у каждой страницы есть markdown-версия."""
    words = [w.lower() for w in words]
    hits = []
    for url in ("https://yandex.ru/support/direct/ru/llms.txt", "https://yandex.ru/dev/direct/doc/ru/llms.txt",
                "https://yandex.ru/support/metrica/ru/llms.txt"):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            lines = urllib.request.urlopen(req, timeout=30).read().decode("utf-8").splitlines()
        except OSError as e:
            print(f"{url}: {e}. Ищи обычным веб-поиском: site:yandex.ru/support/direct", file=sys.stderr)
            continue
        for line in lines:
            score = sum(w in line.lower() for w in words)
            if score and line.startswith("- ["):
                hits.append((score, line[2:]))
    hits.sort(key=lambda h: -h[0])
    return "\n".join(h[1] for h in hits[:15]) or "Ничего не найдено, попробуй другие слова"


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = a.add_subparsers(dest="cmd", required=True)
    s.add_parser("check")
    c = s.add_parser("call")
    c.add_argument("service"); c.add_argument("method"); c.add_argument("params", nargs="?", default="{}")
    c.add_argument("--write", action="store_true", help="выполнить запись (только после согласия пользователя)")
    c.add_argument("--version", default=VERSION, help="версия API, например v5 или v501")
    c.add_argument("--all", metavar="KEY", help="для get: собрать все страницы, KEY — имя массива в ответе (Campaigns, Ads...)")
    yesterday = dt.date.today() - dt.timedelta(days=1)
    r = s.add_parser("report")
    r.add_argument("preset", choices=sorted(PRESETS) + ["custom"])
    r.add_argument("--fields", default="", help="для custom: срезы через запятую, имена из describe reports FieldEnum")
    r.add_argument("--type", default="CUSTOM_REPORT", help="для custom: тип из describe reports ReportTypeEnum")
    r.add_argument("--from", dest="date_from", default=str(yesterday - dt.timedelta(days=27)))
    r.add_argument("--to", dest="date_to", default=str(yesterday))
    r.add_argument("--goals", default=""); r.add_argument("--attribution", choices=["AUTO", "LSCCD", "FCCD", "LC"], default="AUTO")
    r.add_argument("--campaigns", default=""); r.add_argument("--daily", action="store_true")
    r.add_argument("--vat", action="store_true", help="расход с НДС; по умолчанию без НДС"); r.add_argument("--out")
    n = s.add_parser("snapshot")
    n.add_argument("dir"); n.add_argument("--days", type=int, default=28); n.add_argument("--goals", default="")
    e = s.add_parser("describe"); e.add_argument("service"); e.add_argument("name", nargs="?", default=""); e.add_argument("--version", default=VERSION)
    d = s.add_parser("docs"); d.add_argument("words", nargs="+")
    o = a.parse_args()
    ids = lambda text: [int(x) for x in text.split(",") if x.strip()]

    if o.cmd == "check":
        return check()
    if o.cmd == "describe":
        return describe_type(o.service, o.name, o.version)
    if o.cmd == "docs":
        return docs(o.words)
    if o.cmd == "snapshot":
        return snapshot(o.dir, o.days, ids(o.goals))
    if o.cmd == "report":
        custom = (o.type, [f.strip() for f in o.fields.split(",") if f.strip()]) if o.preset == "custom" else None
        if custom and not custom[1]:
            raise ApiError("для custom укажи --fields; список: yd.py describe reports FieldEnum")
        text = fetch_report(report_body(o.preset, o.date_from, o.date_to, ids(o.goals), o.attribution, o.daily,
                                        ids(o.campaigns), o.vat, custom))
        if not o.out:
            return text.rstrip("\n")
        Path(o.out).write_text(text, encoding="utf-8")
        return {"file": o.out, "rows": max(0, text.count("\n") - 1)}
    raw = Path(o.params[1:]).read_text(encoding="utf-8") if o.params.startswith("@") else o.params
    params = json.loads(raw)
    if o.method not in READ_METHODS and not o.write:
        print("Это запись в кабинет. Запрос НЕ отправлен: покажи его пользователю и повтори с --write после согласия.", file=sys.stderr)
        return {"dry_run": True, "url": f"{BASE}/{o.version}/{o.service}", "method": o.method, "params": params}
    if o.all:
        if o.method != "get":
            raise ApiError("--all работает только с методом get")
        return get_all(o.service, params, o.all, o.version)
    result = call(o.service, o.method, params, o.version)
    errors = item_errors(result)
    if errors:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        raise ApiError("Часть объектов не обработана:\n" + "\n".join(errors))
    return result


if __name__ == "__main__":
    try:
        res = main()
        print(res if isinstance(res, str) else json.dumps(res, ensure_ascii=False, indent=1))
    except (ApiError, ValueError, OSError) as e:
        print(e, file=sys.stderr)
        sys.exit(1)
