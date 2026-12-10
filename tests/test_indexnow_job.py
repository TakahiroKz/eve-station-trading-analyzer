"""Aviso diario a IndexNow (scheduler/indexnow_job.py): solo URLs nuevas, una vez al día, sin red en las pruebas."""
import sqlite3
from datetime import datetime, timedelta, timezone

from scheduler.indexnow_job import BATCH, run_indexnow, sitemap_urls
from tests.conftest import seed_item

T0 = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)


class Recorder:
    def __init__(self, status=200, fail=False):
        self.batches, self.status, self.fail = [], status, fail

    def __call__(self, urls):
        self.batches.append(list(urls))
        if self.fail:
            raise OSError("red caída")
        return self.status


def _known(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return {r[0] for r in conn.execute("SELECT url FROM indexnow_url")}
    finally:
        conn.close()


def test_first_run_records_a_baseline_without_sending(tmp_path):
    db = str(tmp_path / "m.db")
    post = Recorder()

    result = run_indexnow(db, now=T0, urls_fn=lambda: ["https://x/a", "https://x/b"], post_fn=post)

    assert post.batches == []
    assert result["baseline"] == 2 and result["sent"] == 0
    assert _known(db) == {"https://x/a", "https://x/b"}


def test_only_new_urls_are_sent_and_at_most_once_a_day(tmp_path):
    db = str(tmp_path / "m.db")
    run_indexnow(db, now=T0, urls_fn=lambda: ["https://x/a"], post_fn=Recorder())
    urls = lambda: ["https://x/a", "https://x/b", "https://x/c"]  # noqa: E731
    post = Recorder()

    assert run_indexnow(db, now=T0 + timedelta(hours=1), urls_fn=urls, post_fn=post) == {"skipped": True}
    assert post.batches == []

    result = run_indexnow(db, now=T0 + timedelta(days=1), urls_fn=urls, post_fn=post)

    assert post.batches == [["https://x/b", "https://x/c"]]
    assert result["sent"] == 2 and result["failed"] == 0
    assert _known(db) == {"https://x/a", "https://x/b", "https://x/c"}

    post2 = Recorder()
    run_indexnow(db, now=T0 + timedelta(days=2), urls_fn=urls, post_fn=post2)
    assert post2.batches == []          # nada nuevo, nada que enviar


def test_a_failed_send_is_retried_the_next_day(tmp_path):
    db = str(tmp_path / "m.db")
    run_indexnow(db, now=T0, urls_fn=lambda: ["https://x/a"], post_fn=Recorder())
    urls = lambda: ["https://x/a", "https://x/b"]  # noqa: E731

    for day, post in ((1, Recorder(fail=True)), (2, Recorder(status=429))):
        result = run_indexnow(db, now=T0 + timedelta(days=day), urls_fn=urls, post_fn=post)
        assert result["failed"] == 1 and "https://x/b" not in _known(db)

    ok = Recorder()
    run_indexnow(db, now=T0 + timedelta(days=10), urls_fn=urls, post_fn=ok)
    assert ok.batches == [["https://x/b"]] and "https://x/b" in _known(db)


def test_large_sets_go_in_protocol_sized_batches(tmp_path):
    db = str(tmp_path / "m.db")
    run_indexnow(db, now=T0, urls_fn=lambda: ["https://x/seed"], post_fn=Recorder())
    many = [f"https://x/{i}" for i in range(BATCH + 5)]
    post = Recorder()

    run_indexnow(db, now=T0 + timedelta(days=1), urls_fn=lambda: many, post_fn=post)

    assert [len(b) for b in post.batches] == [BATCH, 5]


def test_urls_come_from_the_same_sitemap_the_site_serves(client):
    http, db_path = client
    seed_item(db_path, 34, "Tritanium", "DESCARTADO")

    urls = sitemap_urls()

    assert "https://evemarket-analyzer.online/items/34-tritanium" in urls
    assert "https://evemarket-analyzer.online/" in urls
    assert len(urls) == len(set(urls))
