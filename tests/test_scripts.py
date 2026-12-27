"""python3 -m unittest discover tests"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills/direct/scripts"))
os.environ.update(YD_TOKEN="test", YD_RETRY_DELAY="0")

import audit  # noqa: E402
import browser  # noqa: E402
import calc  # noqa: E402
import facts  # noqa: E402
import lint_ads  # noqa: E402
import phrases  # noqa: E402
import stats  # noqa: E402
import yd  # noqa: E402


# Директ будущего: у кампаний пропало поле StatusPayment, у отчётов BounceRate
WSDL = """<w:definitions xmlns:w="http://schemas.xmlsoap.org/wsdl/" xmlns:x="http://www.w3.org/2001/XMLSchema"><w:types><x:schema>
<x:simpleType name="CampaignFieldEnum"><x:restriction>%s</x:restriction></x:simpleType>
<x:element name="GetRequest"><x:complexType><x:sequence><x:element name="FieldNames" type="ns:CampaignFieldEnum" minOccurs="1" maxOccurs="unbounded"/>
</x:sequence></x:complexType></x:element></x:schema></w:types>
<w:portType><w:operation name="get"/><w:operation name="launch"/></w:portType></w:definitions>""" % "".join(
    f'<x:enumeration value="{v}"/>' for v in ("Id", "Name", "State", "Type"))
REPORTS_XSD = """<x:schema xmlns:x="http://www.w3.org/2001/XMLSchema"><x:element name="ReportDefinition"><x:complexType><x:sequence>
<x:element name="FieldNames" type="r:FieldEnum"/></x:sequence></x:complexType></x:element>
<x:simpleType name="FieldEnum"><x:restriction>%s</x:restriction></x:simpleType></x:schema>""" % "".join(f'<x:enumeration value="{v}"/>' for v in (
    "Date CampaignId CampaignName AdGroupId AdGroupName AdNetworkType CriterionType Criterion TargetingCategory MatchType Query Placement "
    "Impressions Clicks Cost Ctr AvgCpc Conversions").split())


class FakeApi(BaseHTTPRequestHandler):
    calls, reports = [], 0

    def do_GET(self):
        name = self.path.rsplit("/", 1)[1]
        body = {"campaigns?wsdl": WSDL, "reports.xsd": REPORTS_XSD, "general.xsd": '<x:schema xmlns:x="http://www.w3.org/2001/XMLSchema"/>'}.get(name)
        self.reply(200 if body else 404, body or "")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        service = self.path.rsplit("/", 1)[1]
        FakeApi.calls.append((service, body, dict(self.headers)))
        if service == "reports":
            FakeApi.reports += 1
            if FakeApi.reports % 2:  # сначала «в очереди», потом готово
                return self.reply(201, "")
            fields = [f if f != "Conversions" else "Conversions_1_AUTO" for f in body["params"]["FieldNames"]]
            return self.reply(200, "\t".join(fields) + "\n" + "\t".join("1" for _ in fields) + "\n")
        if service == "down":
            return self.reply(502, "")
        if service == "redirect":
            self.send_response(302)
            self.send_header("Location", "/stolen")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        if service == "broken":
            return self.reply(200, json.dumps({"error": {"error_code": 53, "error_string": "Ошибка авторизации", "error_detail": ""}}))
        if service == "ads" and body["method"] == "add":
            return self.reply(200, json.dumps({"result": {"AddResults": [{"Id": 1}, {"Errors": [{"Code": 5005, "Message": "Текст"}]}]}}))
        key = {"campaigns": "Campaigns", "adgroups": "AdGroups", "ads": "Ads", "keywords": "Keywords", "bidmodifiers": "BidModifiers",
               "negativekeywordsharedsets": "NegativeKeywordSharedSets"}[service]
        offset = body["params"].get("Page", {}).get("Offset", 0)
        result = {key: []}
        if service == "campaigns":  # две страницы
            result[key] = [{"Id": offset + i, "Name": "К", "State": "ON"} for i in range(1, 13)]
            if not offset:
                result["LimitedBy"] = 12
        self.reply(200, json.dumps({"result": result}))

    def reply(self, status, text):
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeApi)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        yd.BASE = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeApi.calls.clear()

    def run_cli(self, *argv):
        sys.argv = ["yd.py", *argv]
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            return yd.main()

    def test_write_needs_flag(self):
        res = self.run_cli("call", "campaigns", "suspend", '{"SelectionCriteria": {"Ids": [1]}}')
        self.assertTrue(res["dry_run"])
        self.assertEqual(FakeApi.calls, [])

    def test_every_write_method_is_gated(self):
        for method in ("add", "update", "delete", "suspend", "resume", "archive", "unarchive", "moderate", "set", "setBids", "setAuto", "addOffers"):
            self.assertTrue(self.run_cli("call", "campaigns", method, "{}").get("dry_run"), method)
        with self.assertRaisesRegex(yd.ApiError, "только с методом get"):
            self.run_cli("call", "campaigns", "suspend", "{}", "--write", "--all", "Campaigns")
        self.assertEqual(FakeApi.calls, [])

    def test_headers(self):
        with patch.dict(os.environ, YD_CLIENT_LOGIN="client"), contextlib.redirect_stderr(io.StringIO()):
            yd.call("campaigns", "get", {})
            yd.fetch_report(yd.report_body("query", "2026-12-01", "2026-12-07"))
        for _, _, headers in FakeApi.calls:
            self.assertEqual((headers["Authorization"], headers["Client-Login"]), ("Bearer test", "client"))
        self.assertEqual(FakeApi.calls[-1][2]["Returnmoneyinmicros"], "false")

    def test_write_is_not_repeated(self):
        for method, times in (("get", 4), ("add", 1)):
            FakeApi.calls.clear()
            with self.assertRaises(yd.ApiError):
                yd.call("down", method, {})
            self.assertEqual(len(FakeApi.calls), times)

    def test_token_stays_home(self):
        with self.assertRaisesRegex(yd.ApiError, "302"):
            yd.call("redirect", "get", {})
        self.assertEqual([c[0] for c in FakeApi.calls], ["redirect"])
        with patch.dict(os.environ, YD_TOKEN="SECRET\nlogin"), self.assertRaises(yd.ApiError) as e:
            yd.token()
        self.assertNotIn("SECRET", str(e.exception))

    def test_live_schema(self):
        self.assertEqual(yd.describe_type("campaigns")["methods"], ["get", "launch"])
        self.assertIn("Id | Name | State | Type", yd.describe_type("campaigns", "get")["get"]["FieldNames"])
        with self.assertRaisesRegex(yd.ApiError, "launch"):  # ошибка подсказывает, что есть на самом деле
            yd.describe_type("campaigns", "add")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            params, dropped = yd.fit("campaigns", {"FieldNames": ["Id", "StatusPayment"], "TextCampaignFieldNames": ["Settings"]})
            names = yd.report_body("campaign", "2026-12-01", "2026-12-07")["params"]["FieldNames"]
        self.assertEqual(params, {"FieldNames": ["Id"]})
        self.assertEqual(dropped, ["campaigns.FieldNames.StatusPayment", "campaigns.TextCampaignFieldNames.Settings"])
        self.assertIn("StatusPayment", err.getvalue())
        self.assertNotIn("BounceRate", names)
        with patch.object(yd, "PRESETS", {"x": ("CUSTOM_REPORT", ["Gone"])}), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(yd.ApiError, "adapt.md"):
                yd.report_body("x", "2026-12-01", "2026-12-07")

    def test_snapshot_survives_a_broken_part(self):
        real = yd.get_all
        broken = lambda service, *a: (_ for _ in ()).throw(KeyError("AdGroups")) if service == "adgroups" else real(service, *a)
        with tempfile.TemporaryDirectory() as d, patch.object(yd, "get_all", broken), contextlib.redirect_stderr(io.StringIO()):
            meta = yd.snapshot(d, 7, [1])
            self.assertEqual(list(meta["failed"]), ["adgroups"])
            self.assertEqual(meta["counts"]["campaigns"], 24)
            self.assertTrue(any("adgroups: не выгружено" in x for x in audit.audit(d)["not_checked"]))

    def test_partial_write_error_is_reported(self):
        with self.assertRaisesRegex(yd.ApiError, r"AddResults\[1\]: 5005"):
            self.run_cli("call", "ads", "add", "{}", "--write")

    def test_api_error(self):
        with self.assertRaisesRegex(yd.ApiError, "53"):
            yd.call("broken", "get", {})

    def test_snapshot_pages_and_chunks(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            Path(d, "negative_sets.json").write_text("[1]")  # остаток прошлого снимка
            meta = yd.snapshot(d, 7, [1])
            offsets = [c[1]["params"]["Page"]["Offset"] for c in FakeApi.calls if c[0] == "campaigns"]
            self.assertEqual(offsets, [0, 12])
            self.assertEqual(meta["counts"]["campaigns"], 24)
            chunk = [c[1]["params"]["SelectionCriteria"]["CampaignIds"] for c in FakeApi.calls if c[0] == "adgroups"]
            self.assertEqual([len(c) for c in chunk], [10, 10, 4])
            self.assertEqual(stats.load(Path(d) / "reports/query.tsv")[0]["Conversions"], 1)
            audit.audit(d)

    def test_report_name_depends_on_params(self):
        a, b = (yd.report_body("query", "2026-12-01", to, [1])["params"] for to in ("2026-12-07", "2026-12-08"))
        self.assertNotEqual(a["ReportName"], b["ReportName"])
        self.assertNotIn("AdNetworkType", a["FieldNames"])


class Guard(unittest.TestCase):
    def test_guard(self):
        grid, v6 = "https://direct.yandex.ru/web-api/grid/api?operationName=X", "https://direct.yandex.ru/api/v6/"
        for method, url, body in [
            ("POST", grid, '{"query":"query Campaigns{a}"}'), ("POST", v6 + "campaigns:listAndBriefs", "{}"),
            ("POST", v6 + "ads:getTotalStats", "{}"), ("GET", "https://direct.yandex.ru/dna/grid/campaigns/", ""),
            ("POST", "https://mc.yandex.ru/watch/1", "x"), ("POST", grid, '[{"query":"query A{a}"},{"query":"fragment F on X{b} query B{b}"}]'),
            ("GET", "https://direct.yandex.ru/registered/main.pl?cmd=ForecastByWords", ""), ("POST", "https://example.com/", "{}"),
        ]:
            self.assertFalse(browser.is_mutation(method, url, body), url)
        for method, url, body in [
            ("POST", grid, '{"query":"mutation Save($i:X!){a}"}'), ("POST", grid, '{"query":"\\n  mutation {a}"}'),
            ("POST", grid, '{"query":"fragment F on X{a} mutation Save{a}"}'), ("POST", grid, ""),
            ("POST", grid, json.dumps({"query": "fragment F on C {id}\n\nmutation Save {a}"})),
            ("POST", grid, '[{"query":"query A{a}"},{"operationName":"Save","extensions":{"persistedQuery":{}}}]'),
            ("POST", grid, '[{"query":"query A{a}"},{"query":"mutation S @x {a}"}]'),
            ("POST", grid, '{"operationName":"Save","variables":{"query":"{x"}}'),
            ("POST", v6 + "ads:listAndDelete", "{}"), ("POST", v6 + "ads:getOrCreate", "{}"),
            ("GET", "https://direct.yandex.ru/registered/main.pl?a=1;cmd=payCamp", ""),
            ("GET", "https://direct.yandex.ru/registered/main.pl?%63md=moveCamp", ""),
            ("DELETE", "https://metrika.yandex.ru/management/v1/counter/1/goal/2", ""),
            ("POST", v6 + "campaigns:stop", "{}"), ("POST", v6 + "campaigns:batchUpdate", "{}"), ("PATCH", v6 + "campaigns/1", "{}"),
            ("DELETE", v6 + "ads/1", ""), ("GET", "https://direct.yandex.ru/registered/main.pl?cmd=stopCamp&cid=1", ""),
            ("POST", "https://direct.yandex.ru/unknown/endpoint", "{}"),
        ]:
            self.assertTrue(browser.is_mutation(method, url, body), (url, body))


    def test_acts_by_visible_names(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("нет Playwright")
        html = """<nav><button onclick="document.querySelector('main').hidden=false">Аналитика</button></nav><main hidden>
        <label>Фраза <input></label><button>Период <input type=radio aria-label="Период"></button><a href="#1">Отчёт</a> <a href="#2">Отчёт</a>
        <a download="q.csv" href="data:text/csv,a">Выгрузить</a></main>"""
        with tempfile.TemporaryDirectory() as d, sync_playwright() as p, contextlib.redirect_stderr(io.StringIO()):
            b = p.chromium.launch(channel="chromium")
            page = b.new_page()
            page.set_content(html)
            self.assertNotIn("Выгрузить", browser.screen(page))
            for text in ("click:Аналитика", "fill:Фраза=окна", "click:Период", "click:Отчёт#2", "download:Выгрузить"):
                browser.step(page, None, text, f"{d}/q.csv")
            self.assertTrue(page.url.endswith("#2"))
            self.assertIn("окна", browser.screen(page, "фраза"))
            self.assertEqual(Path(d, "q.csv").read_text(), "a")
            with self.assertRaisesRegex(browser.Stop, "(?s)нескольким.*#1.*#2"):
                browser.step(page, None, "click:Отчёт", None)
            with self.assertRaisesRegex(browser.Stop, "(?s)нет «Статистика».*Аналитика"):  # раздел переименовали: видно, что есть вместо него
                browser.step(page, None, "click:Статистика", None)
            b.close()

    def test_broken_shortcut_points_to_the_general_way(self):
        with patch.dict(os.environ, YD_NO_SHORTCUTS="1"), self.assertRaises(browser.Stop) as e:
            browser.fetch_report(None, None, None, "query", "2026-12-01", "2026-12-07")
        self.assertEqual(e.exception.code, 4)
        self.assertIn("adapt.md", str(e.exception))

    def test_real_browser_blocks(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("нет Playwright")
        log = io.StringIO()
        send = "([m, u, b]) => fetch(u, {method: m, body: b, mode: 'no-cors'}).catch(() => 0)"
        with tempfile.TemporaryDirectory() as d, patch.object(browser, "PROFILE", Path(d) / "p"), contextlib.redirect_stderr(log):
            with sync_playwright() as p:
                ctx, page = browser.launch(p, False, False)
                # домен .invalid не существует: даже пропущенный запрос никуда не уйдёт
                page.evaluate(send, ["POST", "https://direct.yandex.invalid/web-api/grid/api?op=Bad", '{"query":"mutation A{a}"}'])
                page.evaluate(send, ["POST", "https://direct.yandex.invalid/web-api/grid/api?op=Good", '{"query":"query A{a}"}'])
                ctx.close()
        self.assertIn("op=Bad", log.getvalue())
        self.assertNotIn("op=Good", log.getvalue())


class Phrases(unittest.TestCase):
    def test_examples_from_help(self):
        # таблицы со страницы https://yandex.ru/support/direct/ru/keywords/negative-keywords
        for key, neg, full in [
            ("купить автомобиль", "купить автомобиль", True), ("купить автомобиль", "автомобиль", True),
            ("купить красный автомобиль", "купить автомобиль", True), ("купить красный автомобиль", "автомобиль купить", True),
            ("купить красный автомобиль", "купить недорого", False), ("купить автомобиль", "красный автомобиль", False),
            ("купить автомобиль", "купить автомобиль в кредит", False), ("купить автомобиль", "купить машину", False),
            ("купить !собаку", "!собаку", True), ("купить !собаку", "!собак", False), ("работа +на дому", "+на", True),
            ('"купить автомобиль"', '"купить автомобиль"', True), ('"купить красный автомобиль"', '"купить автомобиль"', False),
        ]:
            self.assertEqual(phrases.overlap(key, neg), "полное" if full else None, (key, neg))

    def test_missed_before(self):
        for key, neg in [("установка пластиковых окон", "окна"), ("авиабилеты в сочи", "авиабилет"), ("адвокат по разводам", "адвокаты"),
                         ("кредиты онлайн", "кредит"), ("претензия образец", "образцы"), ("ремонт кухонь", "кухня")]:
            self.assertIsNotNone(phrases.overlap(key, neg), (key, neg))
        for key, neg in [("торт на заказ", "заказать"), ("работа в москве", "работать"), ("купить (пуховик|куртку)", "пуховик куртка"),
                         ("билеты [из москвы в париж]", "[москва париж]"), ("[купить красный автомобиль]", "[купить автомобиль]"),
                         ("[париж москва]", "[москва париж]")]:
            self.assertIsNone(phrases.overlap(key, neg), (key, neg))
        self.assertEqual(phrases.overlap("билеты [москва париж]", "[москва париж]"), "полное")
        self.assertEqual(phrases.overlap("купить собаку", "!собаку"), "проверить")
        self.assertEqual(phrases.overlap("купить (пуховик|куртку)", "куртка"), "полное")

    def test_shared_sets(self):
        for kind in ("UnifiedCampaign", "TextCampaign"):
            with tempfile.TemporaryDirectory() as d:
                save = lambda n, x: Path(d, f"{n}.json").write_text(json.dumps(x), encoding="utf-8")
                save("campaigns", [{"Id": 1, "Name": "К", kind: {"NegativeKeywordSharedSetIds": {"Items": [9]}}}])
                save("adgroups", [{"Id": 2, "CampaignId": 1, "Name": "Г"}])
                save("keywords", [{"AdGroupId": 2, "Keyword": "окна цена"}])
                save("negative_sets", [{"Id": 9, "Name": "Н", "NegativeKeywords": ["цена"]}])
                self.assertEqual([o["source"] for o in phrases.snapshot_overlaps(d)], ["набор «Н»"], kind)

    def test_word_forms(self):
        self.assertEqual(phrases.overlap("договор аренды квартиры", "квартира"), "полное")
        self.assertEqual(phrases.overlap("работа на дому", "на"), "проверить")
        self.assertIsNone(phrases.overlap("окна -дешево", "дешево"))

    def test_clean(self):
        r = phrases.clean(["купить окна", "окна купить", "[окна купить]", "а б в г д е ж з", '"окна'])
        self.assertEqual(r["count"], 4)
        self.assertEqual(len(r["problems"]), 3)
        different = ["окна с установкой", "окна без установки", "торт заказ", "торт заказать"]
        self.assertEqual(phrases.clean(different)["kept"], different)


class Numbers(unittest.TestCase):
    def test_ui_csv(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "r.csv"
            f.write_text('Отчёт за декабрь\n"Название кампании";"Поисковый запрос";"Расход, ₽";"Показы";"Клики";"Конверсии"\n'
                         '"Итого";"";"1 100,50";"9";"9";"9"\n"А";"окна, двери";"1 000,50";"10";"5";"-"\n', encoding="utf-8-sig")
            rows = stats.load(f)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["Cost"], rows[0]["Query"], rows[0]["Conversions"]), (1000.5, "окна, двери", 0))

    def test_ui_csv_with_commas(self):  # заголовок настоящей выгрузки Мастера отчётов
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "r.csv"
            f.write_text('Тип условия показа,Поисковый запрос,№ Кампании,Ключевая фраза,"Расход, ₽",Показы,Клики,Конверсии,"CR, %","CPA, ₽"\n'
                         'Итого,,,,20.5,3,2,1,50.00,20.50\nАвтотаргетинг,"окна, двери",1,,20.5,3,2,1,50.00,20.50\n', encoding="utf-8")
            rows = stats.load(f)
        self.assertEqual([(r["Query"], r["CampaignId"], r["Cost"], r["Clicks"]) for r in rows], [("окна, двери", "1", 20.5, 2)])

    def test_waste_uses_own_campaign(self):
        row = lambda c, q, clicks, conv: {"CampaignId": c, "Query": q, "Clicks": clicks, "Conversions": conv, "Cost": 10.0, "Impressions": 100}
        rows = [row("1", "а", 100, 20), row("1", "б", 40, 0), row("1", "в", 3, 0), row("2", "г", 500, 0)]
        res = stats.waste(rows, ["Query"])
        self.assertEqual([r["Query"] for r in res["proven"]], ["б"])
        self.assertEqual({r["Query"]: r["evidence"] for r in res["unproven_top"]}, {"в": "мало данных", "г": "CR неизвестен"})

    def test_numbers(self):
        for text, value in [("1 234,5", 1234.5), ("12,345.60", 12345.6), ("1,234", 1234), ("15.90 ₽", 15.9), ("--", 0), ("", 0), ("3%", 3)]:
            self.assertEqual(stats.num(text), value, text)
        with self.assertRaises(ValueError):
            stats.num("много")
        for name in ("Расход, $", "Расход (руб.)", "Расход, ₸", "Расход"):
            self.assertEqual(stats.column(name), "Cost")

    def test_totals_row_is_not_a_query(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "r.tsv"
            f.write_text("Query\tClicks\tImpressions\tCost\nвсего за 99 рублей\t1\t1\t900\nитого\t1\t1\t900\n", encoding="utf-8")
            self.assertEqual([r["Query"] for r in stats.load(f)], ["всего за 99 рублей"])
            f.write_text("Query\tClicks\tImpressions\nа\t1\t1\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Cost"):
                stats.load(f)

    def test_ngrams_and_compare(self):
        row = lambda q, clicks, conv, cost=10.0: {"CampaignId": "1", "CampaignName": "К", "Query": q, "Clicks": clicks,
                                                  "Conversions": conv, "Cost": cost, "Impressions": 100}
        grams = {g["ngram"]: g for g in stats.ngrams([row("купить окна", 100, 20), row("окон бесплатно", 60, 0), row("окну даром", 2, 0)], 1)}
        self.assertEqual((grams["бесплатно"]["evidence"], grams["даром"]["evidence"]), ("достаточно", "мало данных"))
        self.assertEqual(grams["окна"]["Clicks"], 162)
        change = stats.compare([row("а", 100, 10, 1000.0)], [row("а", 100, 5, 2000.0)], ["CampaignName"])[0]["cpa_change"]
        self.assertEqual(change, {"всего": "×4.00", "из-за цены клика": "×2.00", "из-за конверсии": "×2.00"})
        stats.compare([row("а", 0, 1)], [row("а", 90000, 1)], ["CampaignName"])

    def test_unknown_columns(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(stats.MAP, {"Траты": "Cost", "Что искали": "Query", "Нажатия": "Clicks"}):
            f = Path(d) / "r.csv"
            f.write_text("Что искали;Нажатия;Показы;Траты\nокна;2;9;30,5\n", encoding="utf-8")
            self.assertEqual(stats.load(f), [{"Query": "окна", "Clicks": 2.0, "Impressions": 9.0, "Cost": 30.5}])

    def test_facts_follow_the_help(self):
        self.assertEqual(facts.find("до {} заголовков", "Добавьте **до&nbsp;9** заголовков"), 9)
        self.assertEqual(facts.find("символов — {} без", "символов — 25 000 без учета"), 25000)
        self.assertEqual(facts.find("до {} быстрых ссылок", "до восьми быстрых ссылок"), 8)
        self.assertIsNone(facts.find("до {} заголовков", "сколько угодно заголовков"))
        pages = lambda page: " ".join(f["quote"].replace("{}", "9" if k == "titles" else str(f["value"])) + " ." for k, f in facts.FACTS.items() if f["page"] == page)
        result = facts.check(pages)
        self.assertEqual((list(result["changed"]), result["changed"]["titles"]["now"]), (["titles"], 9))
        with tempfile.TemporaryDirectory() as d, patch.object(facts, "OWN", Path(d) / "x" / "facts.json"):
            facts.save({"titles": 9})
            self.assertEqual((facts.values()["titles"], facts.values()["texts"]), (9, 3))

    def test_audit_from_reports_only(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "reports").mkdir()
            (Path(d) / "reports/campaign.tsv").write_text(
                "CampaignId\tCampaignName\tImpressions\tClicks\tCost\tConversions\n1\tА\t900\t300\t900\t30\n2\tБ\t900\t300\t900\t0\n", encoding="utf-8")
            result = audit.audit(d)
        self.assertEqual((result["active_campaigns"], result["totals"]["CPA"]), (2, 60.0))
        self.assertIn("«Б»: расход без конверсий", [f["title"] for f in result["findings"]])
        self.assertTrue(any("только из отчётов" in x for x in result["not_checked"]))

    def test_calc(self):
        self.assertEqual(calc.sample(3, 20)["кликов_на_вариант"], 13911)
        self.assertEqual(calc.ab(1000, 0, 1000, 50)["вывод"], "разница значима")
        with self.assertRaises(ValueError):
            calc.unit(5000, 40, -3)
        self.assertEqual(calc.unit(5000, 40, 3, 50)["max_цена_клика"], 30)
        self.assertEqual(calc.ab(1000, 30, 1000, 50)["вывод"], "разница значима")
        self.assertIn("рано", calc.ab(100, 3, 100, 9)["вывод"])


class Ads(unittest.TestCase):
    def test_lint(self):
        good = {"titles": ["Окна под ключ за 3 дня"], "texts": ["Замер бесплатно. Договор и гарантия 5 лет."], "href": "https://a.ru"}
        self.assertFalse([i for i in lint_ads.lint(good) if i["level"] != "hint"])
        bad = {"titles": ["О" * 57, "ОКНАОКНА лучшие"], "texts": ["Звоните +7 900 000-00-00"], "display_path": "a_b",
               "sitelinks": [{"title": "Цены!", "href": "https://b.ru/1"}], "href": "https://a.ru"}
        fields = {(i["level"], i["field"]) for i in lint_ads.lint(bad)}
        for expected in [("error", "заголовок 1"), ("warning", "заголовок 2"), ("error", "текст 1"), ("error", "быстрая ссылка 1"),
                         ("warning", "быстрая ссылка 1"), ("error", "отображаемая ссылка")]:
            self.assertIn(expected, fields)


class Audit(unittest.TestCase):
    def test_api_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "reports").mkdir()
            save = lambda n, x: (root / f"{n}.json").write_text(json.dumps(x), encoding="utf-8")
            save("meta", {"date_from": "2026-11-29", "date_to": "2026-12-26"})
            save("campaigns", [{"Id": 1, "Name": "Окна", "State": "ON", "StartDate": "2026-01-01", "NegativeKeywords": {"Items": ["цена"]},
                 "UnifiedCampaign": {"CounterIds": {"Items": [5]}, "PriorityGoals": {"Items": [{"GoalId": 777}]}, "BiddingStrategy": {
                     "Search": {"BiddingStrategyType": "PAY_FOR_CONVERSION", "PayForConversion": {"Cpa": 500000000, "GoalId": 777, "WeeklySpendLimit": 1000000000}},
                     "Network": {"BiddingStrategyType": "SERVING_OFF"}}}}])
            save("adgroups", [{"Id": 2, "CampaignId": 1, "Name": "Г"}])
            save("ads", [{"Id": 3, "CampaignId": 1, "AdGroupId": 2, "State": "ON", "Status": "REJECTED", "ResponsiveAd": {
                "Titles": [{"Title": "Окна"}], "Texts": [{"Text": "Цена от завода"}], "Href": "https://a.ru", "AdImages": None}}])
            save("keywords", [{"Id": 4, "CampaignId": 1, "AdGroupId": 2, "Keyword": "окна цена"}])
            (root / "reports/campaign.tsv").write_text("CampaignId\tCampaignName\tAdNetworkType\tImpressions\tClicks\tCost\tConversions\n"
                                                       "1\tОкна\tSEARCH\t1000\t100\t3900\t4\n", encoding="utf-8")
            result = audit.audit(root)
        titles = " ".join(f["title"] for f in result["findings"])
        for part in ("меньше рекомендуемых 10 цен", "не хватает конверсий", "пересекаются", "модерации", "почти полностью"):
            self.assertIn(part, titles)
        self.assertNotIn("счётчика", titles)
        self.assertIn("Окна", audit.markdown(result))


    def test_browser_snapshot(self):
        camp = {"id": "1", "display_name": "Окна", "status": "ACTIVE", "start_date": "2026-01-01", "minus_phrases": ["цена"],
                "effective_platforms": {"search": True, "network": True}, "grid_strategy_type": "OPTIMIZE_CONVERSIONS",
                "strategy_view": {"type": "AUTOBUDGET_AVG_CPA", "goal_id": "777", "metrika_counter_ids": ["5"], "pay_for_conversion_enabled": True,
                                  "budget": {"week_budget": {"budget": {"amount_micros": "500000000"}}},
                                  "optimization_parameter": {"type": "AVG_CPA", "avg_cpa": {"avg_cpa": {"amount_micros": "90000000"}}}}}
        key = lambda i, content: {"id": i, "campaign_id": "1", "ad_group_id": "2", "status": "ACTIVE", "content": content}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "reports").mkdir()
            save = lambda n, x: (root / f"{n}.json").write_text(json.dumps(x), encoding="utf-8")
            save("meta", {"date_from": "2026-11-29", "date_to": "2026-12-26", "goals": ["1", "2"], "missing": ["negative_sets"]})
            save("campaigns", [browser.to_campaign(camp), {"Id": 8, "Name": "Смарт", "State": "ON", "Type": "SMART_CAMPAIGN"}])
            save("adgroups", [browser.to_group({"id": "2", "campaign_id": "1", "display_name": "Г"})])
            save("ads", [browser.to_ad({"id": "3", "campaign_id": "1", "ad_group_id": "2", "titles": ["Окна"], "bodies": ["Т"], "href": "https://a.ru"})])
            save("keywords", [browser.to_keyword(key("4", {"type": "PHRASE", "phrase": {"phrase": "окна цена", "minus_words": []}})),
                              browser.to_keyword(key("5", {"type": "RELEVANCE_MATCH", "relevance_match": {"categories": ["EXACT"]}}))])
            (root / "reports/campaign.tsv").write_text("CampaignId\tCampaignName\tImpressions\tClicks\tCost\tConversions\n", encoding="utf-8")
            result = audit.audit(root)
        titles = " ".join(f["title"] for f in result["findings"])
        for part in ("показов нет", "меньше рекомендуемых 10 цен", "Поиск и РСЯ", "пересекаются", "UTM"):
            self.assertIn(part, titles)
        self.assertNotIn("счётчика", titles)
        self.assertIn("2 целям", result["attention"][0])
        self.assertIn("Смарт", " ".join(result["not_checked"]))


class Skills(unittest.TestCase):
    def test_skill_files(self):
        for path in sorted((ROOT / "skills").glob("*/SKILL.md")):
            text = path.read_text(encoding="utf-8")
            head = text.split("---")[1]
            self.assertIn(f"name: {path.parent.name}\n", head, path)
            # без кавычек двоеточие в описании ломает строгий YAML, и установщики молча пропускают скилл
            json.loads(__import__("re").search(r"^description: (.*)$", head, __import__("re").M).group(1))
            self.assertLess(len(head.split("description:")[1].strip()), 1024, path)
            self.assertLess(text.count("\n"), 500, path)
            for link in __import__("re").findall(r"`((?:\.\./[\w-]+/|references/|scripts/)[\w./-]+\.(?:md|py))", text):
                self.assertTrue((path.parent / link).exists(), f"{path}: {link}")


if __name__ == "__main__":
    unittest.main()
