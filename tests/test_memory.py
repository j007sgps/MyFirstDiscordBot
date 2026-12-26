import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from services.memory import MemoryStore


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "chat.db"
        self.store = MemoryStore(self.path)

    def test_backlog_summarizes_oldest_and_preserves_other_rows(self):
        for index in range(85):
            self.store.add(1, 10, f"turn {index}")
        self.store.add(2, 20, "other channel")
        rows, summary, version = self.store.batch(1)
        self.assertEqual(rows[0][2], "turn 0")
        self.assertEqual(rows[-1][2], "turn 29")
        self.store.add(1, 10, "arrived during generation")
        self.assertTrue(self.store.commit_batch(1, rows, "summary", version))
        remaining = self.store.recent(1, 100)
        self.assertEqual(len(remaining), 56)
        self.assertEqual(remaining[0][2], "turn 30")
        self.assertEqual(remaining[-1][2], "arrived during generation")
        self.assertEqual(self.store.recent(2)[0][2], "other channel")

    def test_clear_during_generation_cannot_resurrect_summary(self):
        self.store.add(1, 10, "old")
        rows, _, version = self.store.batch(1)
        self.store.clear(1)
        self.store.add(1, 10, "new")
        self.assertFalse(self.store.commit_batch(1, rows, "stale", version))
        self.assertEqual(self.store.summary(1), "")
        self.assertEqual(self.store.recent(1)[0][2], "new")

    def test_manual_summary_and_duplicate_tasks_do_not_overwrite(self):
        self.store.add(1, 10, "old")
        rows, _, version = self.store.batch(1)
        self.store.save_summary(1, "owner's correction")
        self.assertFalse(self.store.commit_batch(1, rows, "stale", version))
        self.assertEqual(self.store.summary(1), "owner's correction")
        rows, _, version = self.store.batch(1)
        self.assertTrue(self.store.commit_batch(1, rows, "fresh", version))
        self.assertFalse(self.store.commit_batch(1, rows, "duplicate", version))
        self.assertEqual(self.store.summary(1), "fresh")

    def test_empty_output_preserves_history(self):
        self.store.add(1, 10, "important")
        rows, _, version = self.store.batch(1)
        self.assertFalse(self.store.commit_batch(1, rows, "  ", version))
        self.assertEqual(len(self.store.recent(1)), 1)

    def test_original_schema_migrates_without_losing_history(self):
        old_path = Path(self.directory.name) / "legacy.db"
        with closing(sqlite3.connect(old_path)) as conn:
            conn.execute("CREATE TABLE history(id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER, message TEXT, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("INSERT INTO history(channel_id, message) VALUES (1, '[name]: original')")
            conn.execute("CREATE TABLE summaries(channel_id INTEGER PRIMARY KEY, summary_text TEXT)")
            conn.execute("INSERT INTO summaries VALUES (1, 'original summary')")
            conn.commit()
        migrated = MemoryStore(old_path)
        self.assertEqual(migrated.recent(1)[0][1:], (None, "[name]: original"))
        self.assertEqual(migrated.summary(1), "original summary")
        migrated.remember_user(42, "社畜測試")
        self.assertEqual(migrated.user_name(42), "社畜測試")

    def test_user_names_persist_across_reopen_and_survive_clear(self):
        self.store.add_turn(1, 10, "hi", 99, "yo", display_name="きぜつ")
        self.store.add_turn(1, 11, "ramen", 99, "nice", display_name="夜食君")
        self.store.clear(1)
        reopened = MemoryStore(self.path)
        self.assertEqual(reopened.user_name(10), "きぜつ")
        self.assertEqual(reopened.user_names([10, 11, 999, None]), {10: "きぜつ", 11: "夜食君"})
        reopened.add_turn(2, 10, "renamed", 99, "ok", display_name="改名後")
        self.assertEqual(reopened.user_name(10), "改名後")

    def test_update_summary_if_unchanged_atomic_check(self):
        self.store.add(1, 10, "old")
        rows, _, version = self.store.batch(1)
        self.assertFalse(self.store.update_summary_if_unchanged(1, "wrong", "new"))
        self.assertTrue(self.store.update_summary_if_unchanged(1, "", "manual"))
        self.assertFalse(self.store.update_summary_if_unchanged(1, "", "stale"))
        self.assertFalse(self.store.commit_batch(1, rows, "compressed", version))
        self.assertEqual(self.store.summary(1), "manual")

    def test_recent_with_timestamps_keeps_legacy_recent_shape(self):
        self.store.add(1, 10, "first")
        self.store.add(1, 99, "second")
        self.assertEqual([len(row) for row in self.store.recent(1)], [3, 3])
        rows = self.store.recent_with_timestamps(1)
        self.assertEqual([len(row) for row in rows], [4, 4])
        self.assertEqual([row[2] for row in rows], ["first", "second"])
        self.assertTrue(all(row[3] for row in rows))
