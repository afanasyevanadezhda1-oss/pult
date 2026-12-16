"""Обновление данных: python run.py [источники] [флаги]

Примеры:
  python run.py wb 2025-12 2026-11     -- выкупы WB за период
  python run.py wb-returns             -- возвраты и размеры (90 дней)
  python run.py wb-fbs               -- остатки на своих складах WB
  python run.py wb-stocks              -- остатки на складах WB (N запросов, бережно)
  python run.py ozon 2025-12 2026-11   -- отчёты о реализации
  python run.py ms <имя склада>        -- остатки МойСклада
  python run.py fabric [--price=450 --mpi=2.5 --waste=10 --stock=4 --lead=8]
                                  -- заказ ткани, параметры хранятся в базе
  python run.py report                 -- собрать Excel-отчёт
  python run.py orders-all [N]         -- все заказы WB+Ozon за N дней (90)
  python run.py all                    -- обновить ВСЁ и отправить в облако
"""
from __future__ import annotations

import sys

import db


def main(argv):
    conn = db.connect()
    what = argv[0] if argv else "help"
    args = argv[1:]
    refresh = "--refresh" in args
    rest = [a for a in args if not a.startswith("--")]

    if what[0] == "wb" and what != "wb-stocks" and what != "wb-returns":
        import sources.wb as wb
        if len(rest) < 2:
            raise SystemExit("укажите период: python run.py wb 2025-12 2026-11")
        nmids = wb.load_nmids(conn, refresh)
        wb.load_sales(conn, rest[0], rest[1], refresh, nmids)
    elif what == "wb-returns":
        import sources.wb as wb
        wb.load_returns_sizes(conn, refresh)
    elif what in ("ozon-stocks", "ozon-остатки"):
        import sources.ozon as oz
        oz.load_stocks(conn, refresh)
    elif what == "wb-fbs":
        import sources.wb as wb
        wb.load_stocks_fbs(conn, refresh)
    elif what == "wb-stocks":
        import sources.wb as wb
        top = 30
        for a in args:
            if a.startswith("--top="):
                top = int(a.split("=", 1)[1])
            elif a == "--top-all":
                top = 0
        wb.load_stocks(conn, refresh, top)
    elif what == "ozon":
        import sources.ozon as oz
        if len(rest) < 2:
            raise SystemExit("укажите период: python run.py ozon 2025-12 2026-11")
        oz.load(conn, rest[0], rest[1], refresh)
    elif what == "ms":
        import sources.moysklad as ms
        ms.load(conn, rest[0] if rest else None, refresh)
    elif what == "penalties":
        import sources.wb_penalties as wp
        days = 30
        for a in args:
            if a.isdigit():
                days = int(a)
        wp.fetch(conn, days, refresh)
    elif what == "orders":
        import sources.orders as so
        days = 30
        for a in rest:
            if a.isdigit():
                days = int(a)
        so.fetch(conn, days, refresh)
    elif what == "orders-all":
        import sources.orders_all as oa
        days = 90
        for a in rest:
            if a.isdigit():
                days = int(a)
        oa.fetch(conn, days, refresh)
    elif what == "all":
        _update_all(conn, refresh)
    elif what == "overdue":
        import sources.orders as so
        snap = db.latest(conn, "orders")
        if not snap:
            raise SystemExit("Заказов нет — сначала: python run.py orders")
        items = so.with_timer(conn, snap)
        late = [x for x in items if x["overdue"]]
        print(f"снимок {snap}: заказов {len(items)}, просрочено {len(late)}")
        for x in late[:30]:
            print(f"  {x['marketplace']:<12} {x['timer']:<24} "
                  f"{x['warehouse']:<22} {x['order_id']}")
    elif what == "report":
        import report
        path = report.build(conn)
        print(f"отчёт: {path}")
    elif what in ("help", "--help", "-h"):
        print(__doc__ or """Пульт — команды:
  python run.py wb [N]            продажи WB за N дней
  python run.py wb-returns        возвраты WB
  python run.py wb-stocks         остатки WB (топ-30 артикулов)
  python run.py ozon [MONTH]      продажи Ozon за месяц
  python run.py ms                остатки МойСклада
  python run.py penalties [N]     штрафы WB за N дней
  python run.py orders [N]        неотправленные заказы за N дней
  python run.py orders-all [N]   все заказы WB+Ozon за N дней
  python run.py all              обновить всё и отправить в облако
  python run.py overdue           список просроченных заказов
  python run.py report            Excel-отчёт
  python run.py check             состояние базы
""")
    elif what == "fabric":
        import calc
        mapping = {"price": "fabric.price", "mpi": "fabric.mpi",
                   "waste": "fabric.waste_pct", "stock": "fabric.stock_weeks",
                   "lead": "fabric.lead_weeks", "width": "fabric.width",
                   "name": "fabric.name"}
        known = set()
        for a in args:
            if not a.startswith("--") or "=" not in a:
                raise SystemExit(f"ожидается --параметр=значение: {a}")
            k, v = a[2:].split("=", 1)
            k = k.lower()
            if k not in mapping:
                raise SystemExit(
                    f"неизвестный параметр --{k}. Доступны: {', '.join(sorted(mapping))}")
            db.set_setting(conn, mapping[k], v)
            known.add(k)
        if known:
            print(f"сохранено: {', '.join('--' + k for k in sorted(known))}")

        d = calc.fabric_order(conn)
        pr = d["params"]
        print(f"\nткань: {pr['name']}")
        print(f"  метраж на изделие: {pr['meters_per_item']} м "
              f"(рулон {pr['width_cm']} см)")
        print(f"  потери при раскрое: {pr['waste_pct']} %")
        print(f"  страховой запас {pr['stock_weeks']} нед, "
              f"поставка {pr['lead_weeks']} нед")
        print(f"  цена за метр: "
              + (f"{pr['price']:,.0f} ₽".replace(",", " ") if d["price_set"]
                 else "НЕ ЗАДАНА — сумма не считается"))

        t = d["totals"]
        if not d["by_article"]:
            print("\n  нет продаж за полные месяцы — считать нечего")
        else:
            print(f"\n  база прогноза: {', '.join(d['base_months'])}")
            print(f"  прогноз на {len(d['horizon'])} мес.: "
                  f"{t['forecast']:,} шт".replace(",", " "))
            print(f"  к пошиву: {t['items']:,} шт".replace(",", " "))
            print(f"  нужно ткани: {t['meters']:,.1f} м".replace(",", " "))
            if d["price_set"]:
                print(f"  сумма заказа: "
                      f"{t['amount']:,.0f} ₽".replace(",", " "))
        print("\n  поменять: python run.py fabric --price=450 --mpi=2.5 "
              "--waste=10 --stock=4 --lead=8")
        print("  детали по артикулам: лист «Заказ ткани» в отчёте")
    elif what in ("push", "отправить"):
        import data_sync

        print("\n  отправка данных в облако...")
        r = data_sync.push()
        if not r["ok"]:
            print(f"  НЕ ОТПРАВЛЕНО: {r['reason']}")
            print("  проверьте github_token и github_repo в secrets.json")
        else:
            print(f"  отправлено: {r['size_raw'] / 1024 / 1024:.1f} МБ → "
                  f"{r['size_packed'] / 1024:.0f} КБ "
                  f"(сжатие в {1 / r['ratio']:.0f} раз)")
        return
    elif what in ("pull", "получить"):
        import data_sync

        print("\n  получение данных из облака...")
        r = data_sync.pull(force=True)
        if not r["ok"]:
            print(f"  НЕ ПОЛУЧЕНО: {r['reason']}")
        else:
            print(f"  получено, база на {r['updated'][:16]}")
        return
    elif what == "check":
        _check(conn)
        return
    else:
        raise SystemExit(f"неизвестная команда: {what}")
    _check(conn)


def _update_all(conn, refresh: bool) -> None:
    """Обновить всё и отправить данные в облако.

    Каждый источник сам бережёт квоты площадок: месячные отчёты и дневные
    снимки в тот же день не перезапрашиваются (ключ загрузки), штрафы WB —
    не чаще раза в сутки, фин-детализация WB кэшируется по месяцам.
    Флаг --refresh заставляет перечитать принудительно.
    """
    from datetime import date, timedelta

    import sources.ozon as oz
    import sources.orders as so
    import sources.orders_all as oa
    import sources.wb as wb
    import sources.wb_penalties as wp

    today = date.today()
    m0 = today.replace(day=1)                       # текущий месяц
    prev = (m0 - timedelta(days=1)).replace(day=1)  # предыдущий

    def step(name, fn):
        try:
            fn()
        except SystemExit as e:
            print(f"  [{name}] пропущено: {e}")
        except Exception as e:
            print(f"  [{name}] ОШИБКА: {type(e).__name__}: {e}")

    print("\n=== ПРОДАЖИ ===")
    step("WB продажи", lambda: wb.load_sales(
        conn, prev.strftime("%Y-%m"), m0.strftime("%Y-%m"), refresh))
    step("WB возвраты и размеры", lambda: wb.load_returns_sizes(conn, refresh))
    step("Ozon продажи", lambda: oz.load(
        conn, prev.strftime("%Y-%m"), m0.strftime("%Y-%m"), refresh))

    print("\n=== ОСТАТКИ ===")
    step("WB остатки", lambda: wb.load_stocks(conn, refresh))
    step("WB свои склады", lambda: wb.load_stocks_fbs(conn, refresh))
    step("Ozon остатки", lambda: oz.load_stocks(conn, refresh))

    print("\n=== ШТРАФЫ И ЗАКАЗЫ ===")
    step("Штрафы WB", lambda: wp.fetch(conn, 30, refresh))
    step("Неотправленные заказы", lambda: so.fetch(conn, 30, refresh))
    step("Все заказы", lambda: oa.fetch(conn, 90, refresh))

    print("\n=== ОТПРАВКА В ОБЛАКО ===")
    import data_sync
    r = data_sync.push("обновлено: py run.py all")
    if not r["ok"]:
        print(f"  НЕ ОТПРАВЛЕНО: {r['reason']}")
        print("  проверь github_token и github_repo в secrets.json")
    else:
        print(f"  отправлено: {r['size_packed'] / 1024:.0f} КБ")


def _check(conn):
    """Что есть в базе — короткая сводка состояния."""
    print("\n— состояние базы —")
    for label, sql in (
        ("WB продажи", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                       "MIN(month) m1, MAX(month) m2 FROM wb_sales"),
        ("WB возвраты", "SELECT COUNT(*) n, NULL a, NULL m1, NULL m2 "
                        "FROM wb_returns"),
        ("Ozon продажи", "SELECT COUNT(*) n, COUNT(DISTINCT offer_id) a, "
                         "MIN(month) m1, MAX(month) m2 FROM ozon_sales"),
        ("Остатки WB", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                       "MAX(snapshot) m1, NULL m2 FROM stocks_wb"),
        ("Остатки МС", "SELECT COUNT(*) n, COUNT(DISTINCT sku) a, "
                       "MAX(snapshot) m1, NULL m2 FROM stocks_ms"),
        ("Размеры", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                    "MAX(period_end) m1, NULL m2 FROM wb_sizes"),
        ("Штрафы", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                   "MIN(day) m1, MAX(day) m2 FROM penalties"),
        ("Заказы", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                   "MAX(snapshot) m1, NULL m2 FROM orders"),
        ("Заказы (все)", "SELECT COUNT(*) n, COUNT(DISTINCT article) a, "
                   "MAX(snapshot) m1, NULL m2 FROM orders_all "
                   "WHERE snapshot=(SELECT MAX(snapshot) FROM orders_all)"),
    ):
        r = conn.execute(sql).fetchone()
        rng = (f"{r['m1']}...{r['m2']}" if r["m1"] and r["m2"]
               else (r["m1"] or "-"))
        print(f"  {label:15} строк {r['n']:>8}   артикулов {r['a'] or 0:>5}   {rng}")
    bad = conn.execute("SELECT COUNT(*) n FROM ozon_months "
                       "WHERE status='bad'").fetchone()["n"]
    if bad:
        print(f"  ВНИМАНИЕ: месяцев с подозрительными данными: {bad}")


if __name__ == "__main__":
    main(sys.argv[1:])
