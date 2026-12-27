# Работа через браузер

Используй, когда нет токена или данных нет в API: баланс, журнал изменений, Мастер кампаний, рекомендации, прогноз, управление пересечениями.

## Чтение

```bash
python3 scripts/browser.py report query --from 2026-12-01 --to 2026-12-14 --goals 111 --out q.tsv
python3 scripts/browser.py text  "https://direct.yandex.ru/dna/grid/campaigns/"
python3 scripts/browser.py shot  "https://direct.yandex.ru/dna/campaigns-edit?campaigns-ids=ID" screen.png
python3 scripts/browser.py capture URL ПАПКА       # JSON-ответы страницы
```

Отчёты и снимок повторяют запросы самого интерфейса, поэтому цифры совпадают с экраном. Это внутренний интерфейс Яндекса, он может измениться без предупреждения. Если команда сломалась, переходи к `text`, `shot` или скачай CSV кнопкой «Скачать» (`files.md`).

| Экран | Адрес |
|---|---|
| Кампании | `https://direct.yandex.ru/dna/grid/campaigns/` |
| Группы, объявления, фразы | `/dna/grid/groups`, `/dna/grid/banners`, `/dna/grid/phrases` с `?campaigns-ids=ID` |
| Редактирование кампании | `/dna/campaigns-edit?campaigns-ids=ID` |
| Библиотека отчётов | `/dna/reports/library` |
| Поисковые запросы, площадки | `/dna/reports/library/search-queries`, `/dna/reports/library/pages` |
| Мастер отчётов | `/dna/reports/wizard` |

## Свой сценарий

`run` выполняет функцию `main(page, goto, args)` на объекте страницы Playwright:

```python
def main(page, goto, args):
    goto("https://direct.yandex.ru/dna/grid/campaigns/")
    return page.locator("body").inner_text()[:2000]
```

## Изменения

1. Покажи пользователю точное изменение и получи «да».
2. Напиши сценарий, который заполняет форму, делает скриншот и **не нажимает «Сохранить»**. Запусти без `--write`. Покажи скриншот.
3. После подтверждения запусти тот же сценарий с сохранением и флагом `--write`.
4. Открой страницу заново и проверь значение.

Ищи элементы по тексту и роли (`get_by_role`, `get_by_text`): классы в Директе генерируются и меняются. Если кнопка не найдена однозначно, остановись и спроси.

Без `--write` запросы, похожие на изменение, блокируются, а в stderr появляется строка «Заблокировано». Интерфейс сам шлёт такие служебные запросы (`SetUserSettings`, `AdvTargetInfo`), это нормально. Блокировка страхует от ошибки, но не заменяет согласие: она узнаёт запросы по форме и не видит запросы, отправленные в обход страницы через `page.context.request`.

Не обходи капчу и не ускоряй перебор страниц: риск блокировки несёт аккаунт пользователя.
