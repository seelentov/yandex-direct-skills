#!/usr/bin/env python3
"""Браузерный режим: Playwright Chromium с отдельным профилем.

В Яндекс входит человек (команда login), дальше скрипт работает без окна.
Запросы, которые меняют кабинет, блокируются, пока явно не передан --write.

  login                      открыть окно, дождаться ручного входа и закрыть его
  status                     проверить, жива ли сессия
  text URL [--out F]         текст страницы
  shot URL FILE.png          снимок страницы
  capture URL DIR            сохранить JSON-ответы, которые грузит страница
  run SCRIPT.py [ARGS...]    выполнить def main(page, goto, args) из файла
  report PRESET --out F.tsv  отчёт с теми же столбцами, что у yd.py report
  snapshot DIR               список кампаний и отчёты для audit.py

Профиль: $YD_BROWSER_PROFILE или ~/.yandex-direct-skills/profile
Коды выхода: 0 готово, 1 ошибка, 2 нужен вход, 3 капча
"""
import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from yd import prepare

HOME = "https://direct.yandex.ru/dna/grid/campaigns/"
PROFILE = Path(os.environ.get("YD_BROWSER_PROFILE") or Path.home() / ".yandex-direct-skills" / "profile")
# Разрешённое чтение перечислено явно, всё незнакомое считается записью
READ_CMD = re.compile(r"(show|forecast|wordstat|campaigns?$|report|ajaxget)", re.I)
READ_VERB = re.compile(r"/api/v\d+/[\w/-]+:(list|listAndBriefs|get|batchGet|batchGetAndBriefs|getTotalStats|search|count|suggest)$")
READ_PATHS = ("/web-api/public/captchapgrd", "/web-api/statistics/downloadStatisticsFileReport", "/feedback/survey/suitable")

# Мастер отчётов: столбец отчёта -> столбец в формате API Директа
MEASURES = {"Shows": "Impressions", "Clicks": "Clicks", "Sum": "Cost", "Agoalnum": "Conversions"}
CAMPAIGN = {"Campaign": {"Campaign": "CampaignId", "CampName": "CampaignName"}}
GROUP = {"Adgroup": {"AdgroupId": "AdGroupId", "AdgroupName": "AdGroupName"}}
NETWORK = {"Targettype": {"Targettype": "AdNetworkType"}}
PRESETS = {
    "campaign": {**CAMPAIGN, **NETWORK},
    "criteria": {**CAMPAIGN, **GROUP, **NETWORK, "CriterionType": {"CriterionType": "CriterionType"},
                 "OriginalPhrase": {"OriginalPhrase": "Criterion"}},
    "query": {**CAMPAIGN, **GROUP, "CriterionType": {"CriterionType": "CriterionType"},
              "OriginalPhrase": {"OriginalPhrase": "Criterion"},
              "TargetingCategory": {"TargetingCategory": "TargetingCategory"}, "MatchType": {"MatchType": "MatchType"},
              "SearchQuery": {"SearchQuery": "Query"}},
    "placement": {**CAMPAIGN, **NETWORK, "PageGroup": {"PageGroup": "Placement"}},
    "device": {**CAMPAIGN, **NETWORK, "DeviceType": {"DeviceType": "Device"}},
    "demography": {**CAMPAIGN, "Gender": {"Gender": "Gender"}, "Age": {"Age": "Age"}},
    "region": {**CAMPAIGN, "PhysicalRegion": {"PhysicalRegionId": "LocationOfPresenceId", "PhysicalRegionName": "LocationOfPresenceName"}},
    "ad": {**CAMPAIGN, **GROUP, **NETWORK, "Banner": {"Banner": "AdId"}},
}
PAGE = 1000


class Stop(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def graphql_reads(body):
    """True, если каждая операция в теле запроса видна целиком и ни одна не меняет данные."""
    try:
        operations = json.loads(body)
    except ValueError:
        return False
    operations = operations if isinstance(operations, list) else [operations]
    texts = [o.get("query") if isinstance(o, dict) else None for o in operations]
    # слово mutation в имени поля тоже заблокирует запрос: лишняя блокировка безопаснее пропуска
    return bool(texts) and all(isinstance(t, str) and t.strip() and not re.search(r"\b(mutation|subscription)\b", t) for t in texts)


def is_mutation(method, url, body=""):
    """Может ли запрос изменить кабинет. Разрешены только известные операции чтения, остальное считается записью."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not re.search(r"(^|\.)yandex\.", host):
        return False
    if method in ("DELETE", "PUT", "PATCH"):
        return True
    if not re.search(r"(^|\.)direct\.yandex\.", host):
        return False
    commands = [v for text in (parts.query, "" if body.lstrip().startswith(("{", "[")) else body)
                for k, v in parse_qsl(text.replace(";", "&"), keep_blank_values=True) if k.lower() == "cmd"]
    if any(not READ_CMD.match(c) for c in commands):
        return True
    if method in ("GET", "HEAD", "OPTIONS"):
        return False
    if parts.path.startswith("/web-api/grid/api"):
        return not graphql_reads(body)
    if commands:  # старые страницы вроде прогноза отправляют формы на чтение
        return False
    return not (READ_VERB.search(parts.path) or parts.path.endswith(READ_PATHS))


def launch(p, headed, write):
    PROFILE.mkdir(parents=True, exist_ok=True, mode=0o700)
    ctx = p.chromium.launch_persistent_context(
        str(PROFILE), channel="chromium", headless=not headed, locale="ru-RU",
        viewport={"width": 1600, "height": 1000}, accept_downloads=True)
    if not write:
        def guard(route):
            r = route.request
            if is_mutation(r.method, r.url, (r.post_data_buffer or b"").decode("utf-8", "ignore")):
                print(f"Заблокировано изменение кабинета (нужен --write): {r.url[:160]}", file=sys.stderr)
                return route.abort()
            route.continue_()
        ctx.route(re.compile(r"https://([\w-]+\.)*yandex\."), guard)
    return ctx, (ctx.pages[0] if ctx.pages else ctx.new_page())


def has_session(ctx):
    return any(c["name"] == "Session_id" and len(c["value"]) > 20 for c in ctx.cookies("https://direct.yandex.ru"))


def make_goto(page, default_wait):
    def goto(url, wait=default_wait):
        page.goto(url, wait_until="commit", timeout=60000)  # тяжёлые страницы Директа иногда не доходят до load
        page.wait_for_timeout(wait)
        if "showcaptcha" in page.url:
            raise Stop("Яндекс показал капчу. Запусти login: её должен решить человек.", 3)
        if re.search(r"passport\.yandex|sso\.|/auth\b", page.url):
            raise Stop("Сессии нет или она истекла. Запусти login: войти должен человек.", 2)
    return goto


def login(p, timeout):
    ctx, page = launch(p, headed=True, write=True)
    page.goto(HOME, wait_until="commit")
    print("Войди в Яндекс в открывшемся окне. Окно закроется само.", file=sys.stderr)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ctx.pages:
            raise Stop("Окно закрыли до завершения входа.", 2)
        page = ctx.pages[-1]
        if has_session(ctx) and re.match(r"https://direct\.yandex\.", page.url):
            page.wait_for_timeout(3000)
            ctx.close()
            return {"loggedIn": True, "profile": str(PROFILE)}
        page.wait_for_timeout(1500)
    ctx.close()
    raise Stop("Время ожидания входа вышло.", 2)


def capture(page, goto, url, folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    responses = []
    page.on("response", lambda r: responses.append(r) if "json" in r.headers.get("content-type", "") else None)
    goto(url)
    index = []
    for r in list(responses):
        try:
            body = r.body()
        except Exception:  # тело уже выгружено браузером
            continue
        name = f"{len(index) + 1:03}.json"
        (folder / name).write_bytes(body)
        index.append({"file": name, "bytes": len(body), "url": r.url[:200]})
    return index


def number(value):
    return "0" if value in (None, "") else value


def normalize(column, value):
    if value is None:
        return ""
    if column == "CriterionType":
        return value.replace("_CRITERION_TYPE", "")
    if column == "AdNetworkType":
        return "SEARCH" if "SEARCH" in value else "AD_NETWORK"
    return str(value).replace("\t", " ").replace("\n", " ")


def report_state(base, preset, date_from, date_to, goals, campaigns, vat):
    dims = PRESETS[preset]
    attrs = [a for d in dims.values() for a in d]
    axis = {"selectedDimensions": list(dims), "selectedDimensionAttributes": attrs,
            "selectedMeasures": list(MEASURES), "allLevelMeasures": list(MEASURES)}

    def cond(attribute, op, **value):
        return {"filterAttribute": {"measure": None, "dimensionAttribute": attribute}, "filterOperator": op, "filterValue": value}
    groups = [[cond("Date", "Ge", rawType="Date", dateValue=date_from)], [cond("Date", "Le", rawType="Date", dateValue=date_to)]]
    for attribute, values in (("GoalId", goals), ("Campaign", campaigns)):
        if values:
            groups.append([cond(attribute, "Eq", rawType="Long", longValue=v) for v in values])
    place = {"query": "YANDEX_SEARCH", "placement": "YANDEX_AD_NETWORK"}.get(preset)
    if place:  # в этих двух отчётах фильтр по месту показа обязателен
        groups.append([cond("Targettype", "Eq", rawType="Targettype", targettype=place)])
    kind = {"query": "SearchQueriesReport", "placement": "PagesReport"}.get(preset, "MasterReport")
    return {**base, "reportStateId": "0", "reportType": kind, "axes": [axis], "withNds": vat, "cubeReportPresentation": None,
            "filters": [{"disjunctions": [{"disjuncts": g} for g in groups]}]}


def fetch_report(ctx, page, goto, preset, date_from, date_to, goals=(), campaigns=(), vat=False):
    """Берём запрос, который шлёт сам Мастер отчётов, и повторяем его с нужными столбцами, датами и страницами."""
    url = "https://direct.yandex.ru/dna/reports/" + {"query": "library/search-queries", "placement": "library/pages"}.get(preset, "wizard")
    with page.expect_request(lambda r: "operationName=CubeReportFacts" in r.url, timeout=90000) as info:
        goto(url)
    request = info.value
    body = json.loads(request.post_data)
    query = body["variables"]["input"]
    query["reportState"] = report_state(query["reportState"], preset, date_from, date_to, goals, campaigns, vat)
    order = {"descending": True, "measure": "Sum", "row": None, "orderByValue": "VALUE"}
    headers = {k: v for k, v in request.all_headers().items() if not k.startswith(":") and k not in ("content-length", "cookie", "host")}
    columns = [c for d in PRESETS[preset].values() for c in d.values()]
    rows, offset, total = [], 0, 0
    while True:
        query["reportSubquery"] = {"dimensions": list(PRESETS[preset])[-1:], "orderBy": order,
                                   "uncollapseAll": False, "limit": PAGE, "offset": offset}
        answer = ctx.request.post(request.url, data=json.dumps(body), headers=headers, timeout=120000).json()
        report = ((answer.get("data") or {}).get("client") or {}).get("cubeQueryReport")
        if not report:
            raise Stop(f"Мастер отчётов ответил ошибкой: {json.dumps(answer, ensure_ascii=False)[:500]}")
        axis = report["axes"][0]["values"]
        part = axis[1] if len(axis) > 1 else []
        for r in part:
            values = [normalize(c, v) for c, v in zip(columns, r)] + [number(v) for v in r[len(columns):]]
            rows.append(values)
        if offset == 0 and axis and axis[0]:
            total = axis[0][0][len(columns) + 1]
        if len(part) < PAGE - 1:  # строка «Итого» занимает одно место на первой странице
            break
        offset += PAGE
    clicks = sum(int(r[len(columns) + 1]) for r in rows)
    if clicks != int(total or 0):
        print(f"Внимание: в строках {clicks} кликов, а в итоге Яндекса {total}. Отчёт неполный или строки повторяются", file=sys.stderr)
    return "\n".join("\t".join(r) for r in [columns + list(MEASURES.values())] + rows) + "\n"


def rub(money):
    return int(money["amount_micros"]) / 1e6 if money and money.get("amount_micros") else None


def to_campaign(c):
    s = c.get("strategy_view") or {}
    opt = s.get("optimization_parameter") or {}
    target = opt.get(opt.get("type", "").lower()) or {}
    return {"Id": int(c["id"]), "Name": c["display_name"], "StartDate": c.get("start_date"), "EndDate": c.get("end_date"),
            "State": {"ACTIVE": "ON", "STOPPED": "SUSPENDED"}.get(c.get("status"), c.get("status")),
            "NegativeKeywords": {"Items": c.get("minus_phrases") or []},
            "ExcludedSites": {"Items": c.get("forbidden_domains") or []},
            "Browser": {
                "product": c.get("product_type"), "platforms": c.get("effective_platforms") or {},
                "strategy": c.get("grid_strategy_type"), "strategy_type": s.get("type"),
                "week_budget": rub(((s.get("budget") or {}).get("week_budget") or {}).get("budget")),
                "target": {"type": opt["type"], "value": next((rub(v) for v in target.values() if isinstance(v, dict)), None)}
                if opt.get("type") else None,
                "pay_for_conversion": bool(s.get("pay_for_conversion_enabled")), "attribution": s.get("attribution_model"),
                "goal_id": int(s.get("goal_id") or 0) or None, "counters": s.get("metrika_counter_ids") or [],
                "goals": [int(g["goal_id"]) for g in s.get("meaningful_goals") or []],
                "strategy_restarted": s.get("last_bidder_restart_time"), "flags": c.get("flags") or {},
                "status": c.get("aggregated_status") or {}}}


def to_group(g):
    return {"Id": int(g["id"]), "CampaignId": int(g["campaign_id"]), "Name": g.get("display_name"), "Type": g.get("type"),
            "RegionIds": [int(r) for r in g.get("region_ids") or []], "TrackingParams": g.get("tracking_params", ""),
            "NegativeKeywords": {"Items": g.get("minus_phrases") or []}, "Browser": {"status": g.get("aggregated_status") or {}}}


def to_ad(a):
    return {"Id": int(a["id"]), "CampaignId": int(a["campaign_id"]), "AdGroupId": int(a["ad_group_id"]), "Type": a.get("type"),
            "ResponsiveAd": {"Titles": a.get("titles") or [], "Texts": a.get("bodies") or [], "Href": a.get("href"),
                             "DisplayUrlPath": a.get("display_href"), "SitelinkSetId": int(a.get("sitelink_set_id") or 0) or None,
                             "AdImages": a.get("images") or [], "VideoExtensions": a.get("creatives") or [],
                             "AdExtensions": (a.get("callouts_inheritance") or {}).get("effective_callout_ids") or [],
                             "BusinessId": int(a.get("permalink_id") or 0) or None},
            "Browser": {"status": a.get("aggregated_status") or {}, "moderation": a.get("moderation_flags") or []}}


def to_keyword(k):
    content = k.get("content") or {}
    row = {"Id": int(k["id"]), "CampaignId": int(k["campaign_id"]), "AdGroupId": int(k["ad_group_id"]), "State": k.get("status")}
    if content.get("type") == "RELEVANCE_MATCH":
        rm = content.get("relevance_match") or {}
        return {**row, "Keyword": "---autotargeting", "Browser": {"mode": rm.get("mode"), "brief": rm.get("brief"),
                "categories": rm.get("categories") or [], "brands": rm.get("brand_options") or []}}
    phrase = content.get("phrase") or {}
    text = phrase.get("phrase", "") + "".join(f" -{w}" for w in phrase.get("minus_words") or [])
    return {**row, "Keyword": text.strip(), "Type": content.get("type")}


GROUP_MASK = "id,campaign_id,type,display_name,region_ids,aggregated_status,minus_phrases,tracking_params"
AD_MASK = ("id,type,titles,bodies,campaign_id,ad_group_id,aggregated_status,href,images,display_href,moderation_flags,"
           "permalink_id,sitelink_set_id,callouts_inheritance.effective_callout_ids,creatives")
KEYWORD_MASK = "id,ad_group_id,campaign_id,content,status"


def entities(ctx, page, goto):
    """Кампании, группы, объявления и фразы в форме ответов API (данные берём из тех же запросов, что и страница)."""
    with page.expect_request(lambda r: "campaigns:listAndBriefs" in r.url, timeout=90000) as info:
        goto(HOME)
    request = info.value
    headers = {k: v for k, v in request.all_headers().items() if not k.startswith(":") and k not in ("content-length", "cookie", "host")}
    base = request.url.split("campaigns:")[0]

    def load(service, select, mask):
        rows, body = [], {"select": select, "page_size": 100, "read_mask": mask}
        while True:
            answer = ctx.request.post(f"{base}{service}:list", data=json.dumps(body), headers=headers, timeout=120000).json()
            if "error" in answer:
                raise Stop(f"{service}: {json.dumps(answer['error'], ensure_ascii=False)[:400]}")
            rows += answer.get(service, [])
            if not answer.get("next_page_token"):
                return rows
            body["page_token"] = answer["next_page_token"]
    out = {"campaigns": [to_campaign(c) for c in load("campaigns", {}, "*") if c.get("status") != "ARCHIVED"],
           "adgroups": [], "ads": [], "keywords": []}
    live = "grid_aggregated_status = \"GRID_AGGREGATED_STATUS_NOT_ARCHIVED\""
    ids = [str(c["Id"]) for c in out["campaigns"]]
    for i in range(0, len(ids), 20):
        part = {"campaign_ids": ids[i:i + 20]}
        out["adgroups"] += [to_group(g) for g in load("ad_groups", {**part, "filter": live}, GROUP_MASK)]
        out["ads"] += [to_ad(a) for a in load("ads", {**part, "filter": live}, AD_MASK)]
        out["keywords"] += [to_keyword(k) for k in load("keywords", part, KEYWORD_MASK)]
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("cmd", choices=["login", "status", "text", "shot", "capture", "run", "report", "snapshot"])
    a.add_argument("args", nargs="*")
    a.add_argument("--wait", type=int, default=6000, help="пауза после загрузки, мс")
    a.add_argument("--timeout", type=int, default=600, help="ожидание входа, с")
    a.add_argument("--out", help="файл для text")
    yesterday = dt.date.today() - dt.timedelta(days=1)
    a.add_argument("--from", dest="date_from", default=str(yesterday - dt.timedelta(days=27)))
    a.add_argument("--to", dest="date_to", default=str(yesterday))
    a.add_argument("--goals", default="", help="id целей через запятую; без них конверсии считаются по всем целям")
    a.add_argument("--campaigns", default="", help="id кампаний через запятую")
    a.add_argument("--vat", action="store_true", help="расход с НДС; по умолчанию без НДС, как бюджеты и цены в интерфейсе")
    a.add_argument("--headed", action="store_true", help="показать окно")
    a.add_argument("--write", action="store_true", help="разрешить изменения в кабинете")
    o = a.parse_args()
    need = {"text": 1, "shot": 2, "capture": 2, "run": 1, "report": 1, "snapshot": 1}.get(o.cmd, 0)
    if len(o.args) < need:
        a.error(f"{o.cmd}: не хватает аргументов")
    if o.cmd == "report" and o.args[0] not in PRESETS:
        a.error(f"отчёты: {', '.join(PRESETS)}")
    goals, campaigns = ([x.strip() for x in v.split(",") if x.strip()] for v in (o.goals, o.campaigns))
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise Stop("Нет Playwright. Установи: python3 -m pip install playwright && python3 -m playwright install chromium")

    with sync_playwright() as p:
        if o.cmd == "login":
            return login(p, o.timeout)
        ctx, page = launch(p, o.headed, o.write)
        goto = make_goto(page, o.wait)
        try:
            if o.cmd == "status":
                if not has_session(ctx):
                    raise Stop("Сессии нет. Запусти login: войти должен человек.", 2)
                goto(HOME)
                return {"loggedIn": True, "url": page.url, "title": page.title()}
            if o.cmd == "text":
                goto(o.args[0])
                text = page.evaluate("document.body.innerText")
                if o.out:
                    Path(o.out).write_text(text, encoding="utf-8")
                    return {"file": o.out, "chars": len(text)}
                return text
            if o.cmd == "shot":
                goto(o.args[0])
                page.screenshot(path=o.args[1], full_page=True)
                return {"file": str(Path(o.args[1]).resolve())}
            if o.cmd == "capture":
                return capture(page, goto, *o.args[:2])
            if o.cmd == "report":
                text = fetch_report(ctx, page, goto, o.args[0], o.date_from, o.date_to, goals, campaigns, o.vat)
                if not o.out:
                    return text.rstrip("\n")
                Path(o.out).write_text(text, encoding="utf-8")
                return {"file": o.out, "rows": text.count("\n") - 1}
            if o.cmd == "snapshot":
                folder = Path(o.args[0])
                prepare(folder)
                data = entities(ctx, page, goto)
                if campaigns:
                    keep = {int(c) for c in campaigns}
                    data = {name: [r for r in rows if (r["Id"] if name == "campaigns" else r["CampaignId"]) in keep] for name, rows in data.items()}
                camps = data["campaigns"]
                for name, rows in data.items():
                    (folder / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
                counts = {name: len(rows) for name, rows in data.items()}
                if not goals:
                    goals = sorted({str(g) for c in camps for g in c["Browser"]["goals"] + [c["Browser"]["goal_id"] or 0] if g > 100})
                for preset in ("campaign", "criteria", "query", "placement"):
                    text = fetch_report(ctx, page, goto, preset, o.date_from, o.date_to, goals, campaigns, o.vat)
                    (folder / "reports" / f"{preset}.tsv").write_text(text, encoding="utf-8")
                    counts[f"report_{preset}"] = text.count("\n") - 1
                meta = {"source": "browser", "date_from": o.date_from, "date_to": o.date_to, "goals": goals, "vat": o.vat, "counts": counts,
                        "missing": ["negative_sets", "bidmodifiers"]}  # эти данные страница не отдаёт списком
                (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
                return meta
            spec = importlib.util.spec_from_file_location("user_script", o.args[0])
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.main(page, goto, o.args[1:])
        finally:
            ctx.close()


if __name__ == "__main__":
    try:
        result = main()
        if result is not None:
            print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=1))
    except Stop as e:
        print(e, file=sys.stderr)
        sys.exit(e.code)
