"""Rows a statement takes over from an export must carry the statement's balances."""
import json
import sys
from pathlib import Path

from etl import db
from etl.contract import BalanceConvention, ParsedRow, ParsedStatement
from etl.reconcile import reconcile_account
from scripts import repair_statement_overlap as repair

CLOSING = {"closing_balance": "180.00"}


def _row(index, date, description, amount, raw=None, balance=None):
    return ParsedRow(index=index, date=date, description=description, amount=amount,
                     balance=balance, raw=raw or {})


def _statement(rows):
    return ParsedStatement(source_file="feb.pdf", source_type="bankwest", rows=rows,
                           balance_convention=BalanceConvention.OWING)


def test_export_balance_is_replaced_by_the_statements():
    row = _row(0, "2026-02-03", "CAFE", -50.0, raw=dict(CLOSING))
    raw = {"Balance": "-150.00", "balance": "-150.00"}
    out = repair.adopted_raw(raw, "feb.csv", _statement([row]), row)
    assert out == {"Balance": "-150.00", "original_source_file": "feb.csv", **CLOSING}


def test_statement_running_balance_is_used_when_printed():
    row = _row(0, "2026-02-03", "CAFE", -50.0, balance=150.0)
    out = repair.adopted_raw({"balance": "-150.00"}, "feb.csv", _statement([row]), row)
    assert out["balance"] == "150.00"


def test_first_original_file_is_kept():
    row = _row(0, "2026-02-03", "CAFE", -50.0)
    out = repair.adopted_raw({"original_source_file": "first.csv"}, "second.csv", _statement([row]), row)
    assert out["original_source_file"] == "first.csv"


def test_adopting_export_rows_still_reconciles(tmp_path, monkeypatch):
    """End to end: a statement half covered by a CSV reconciles after --apply."""
    path = tmp_path / "ledger.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(repair, "ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    config = tmp_path / "config"
    config.mkdir()
    (config / "categories.yaml").write_text("categories:\n  - name: Transfers\n  - name: Uncategorized\n")
    (config / "accounts.yaml").write_text("accounts: []\n")

    conn = db.get_connection(path)
    db.init_db(conn)
    db.load_categories_from_config(conn, config / "categories.yaml")
    card = db.ensure_account(conn, "Test Card", "bankwest", account_type="credit")

    def add(date, description, amount, source_file, raw):
        db.insert_transaction(
            conn, account_id=card, date=date, description=description, amount=amount,
            original_amount=None, original_currency=None, fee=0.0, category_id=None,
            category_confidence=None, reference_id=None, source_type="bankwest",
            dedup_hash=f"{source_file}-{description}", source_file=source_file, raw_data=json.dumps(raw))

    add("2026-01-10", "GROCER", -100.0, "jan.pdf", {"closing_balance": "100.00"})
    add("2026-02-04", "CAFE EXPORT TEXT", -50.0, "feb.csv", {"balance": "-150.00"})
    conn.commit()
    conn.close()

    statement = _statement([_row(0, "2026-02-03", "CAFE", -50.0, raw=dict(CLOSING)),
                            _row(1, "2026-02-20", "BOOKS", -30.0, raw=dict(CLOSING))])

    class Parser:
        def parse_statement(self, _path):
            return statement

    monkeypatch.setitem(repair.PARSERS, "bankwest", Parser)
    monkeypatch.setattr(sys, "argv", ["repair", "--account", "Test Card", "--source", "bankwest",
                                      str(Path("feb.pdf")), "--apply"])
    repair.main()

    conn = db.get_connection(path)
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 3
    assert reconcile_account(conn, card, "Test Card", "credit").anchor_drifts == []
    conn.close()
