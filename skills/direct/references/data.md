# Какие данные нужны

Скрипты работают с папкой простых файлов. Обычно её создаёт `snapshot`, но подойдёт любой источник: API, экран, выгрузка, ручной ввод. Имена ниже это внутренний формат набора, от Директа он не зависит.

## Отчёты: `reports/*.tsv`

Таблица с табуляцией и строкой заголовков. Обязательны `Clicks`, `Cost`, `Impressions`, желательны `Conversions`.

| Файл | Срез | Что даст |
|---|---|---|
| `campaign.tsv` | `CampaignId`, `CampaignName` | расход без конверсий, сравнение CPA, кампании без показов. **Минимум для аудита** |
| `query.tsv` | + `Query`, `TargetingCategory` | слова и категории без отдачи |
| `criteria.tsv` | + `AdGroupId`, `Criterion` | эффективность фраз |
| `placement.tsv` | + `Placement` | площадки РСЯ |

Конверсии бери по одной денежной цели. Расход без НДС. Период целыми неделями, обычно 28 дней.

CSV из интерфейса переименовывать не нужно, если работаешь через `stats.py`: русские названия он понимает, остальные задай через `--map`. Чтобы файл прочитал `audit.py`, приведи столбцы к именам из таблицы.

## Настройки: `*.json`, списки объектов

Без них аудит разберёт только статистику и честно перечислит, что не проверил.

- `campaigns.json`: `Id`, `Name`, `State` (`ON`, если включена), `StartDate`, `NegativeKeywords: {"Items": []}` и блок `Browser` с тем, что удалось узнать:

```json
{"Id": 1, "Name": "Окна", "State": "ON", "NegativeKeywords": {"Items": ["бесплатно"]},
 "Browser": {"platforms": {"search": true, "network": false}, "strategy": "OPTIMIZE_CONVERSIONS", "week_budget": 9000,
             "target": {"type": "AVG_CPA", "value": 900}, "pay_for_conversion": true, "goals": [111], "counters": [222]}}
```

- `adgroups.json`: `Id`, `CampaignId`, `Name`, `NegativeKeywords`.
- `ads.json`: `Id`, `CampaignId`, `AdGroupId`, `ResponsiveAd: {"Titles": [], "Texts": [], "Href": "", "AdImages": []}`.
- `keywords.json`: `Id`, `CampaignId`, `AdGroupId`, `Keyword`. Автотаргетинг записан как `---autotargeting`.
- `negative_sets.json`: `Id`, `Name`, `NegativeKeywords`.
- `meta.json`: `date_from`, `date_to`, `goals`.

Чего не знаешь, не выдумывай: пропусти поле. Собранное с экрана перепроверь выборочно на 3–5 объектах.
