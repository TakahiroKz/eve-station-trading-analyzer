"""El último saldo leído sustituye al actual cuando EVE no responde (si no, se reclasificaban miles de ítems)."""
import sqlite3
from datetime import datetime, timedelta, timezone

from ingestion.wallet import balance_or_last_known

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def test_a_fresh_balance_is_used_and_remembered(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    assert balance_or_last_known(conn, 500.0, NOW) == (500.0, None)
    assert balance_or_last_known(conn, 700.0, NOW) == (700.0, None)
    assert balance_or_last_known(conn, None, NOW + timedelta(minutes=5)) == (700.0, NOW)
    assert not conn.in_transaction                     # no write lock left open during the screening


def test_a_zero_balance_is_a_real_balance(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    balance_or_last_known(conn, 0.0, NOW)
    assert balance_or_last_known(conn, None, NOW) == (0.0, NOW)


def test_an_old_or_missing_balance_is_not_used(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    assert balance_or_last_known(conn, None, NOW) == (None, None)
    balance_or_last_known(conn, 500.0, NOW)
    assert balance_or_last_known(conn, None, NOW + timedelta(hours=24)) == (500.0, NOW)
    assert balance_or_last_known(conn, None, NOW + timedelta(hours=24, seconds=1)) == (None, None)
