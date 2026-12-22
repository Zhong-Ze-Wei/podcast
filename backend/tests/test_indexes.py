from app import ensure_indexes


class RecordingCollection:
    def __init__(self):
        self.indexes = []

    def create_index(self, *args, **kwargs):
        self.indexes.append((args, kwargs))

    def list_indexes(self):
        return []

    def drop_index(self, name):
        pass


class RecordingDB:
    def __init__(self):
        self.feeds = RecordingCollection()
        self.users = RecordingCollection()
        self.episodes = RecordingCollection()
        self.transcripts = RecordingCollection()
        self.daily_reports = RecordingCollection()
        self.daily_notes = RecordingCollection()
        self.summaries = RecordingCollection()
        self.prompt_templates = RecordingCollection()
        self.tasks = RecordingCollection()
        self.asr_workers = RecordingCollection()
        self.briefings = RecordingCollection()
        self.user_episode_states = RecordingCollection()
        self.user_feed_states = RecordingCollection()
        self.briefing_reports = RecordingCollection()
        self.briefing_favorites = RecordingCollection()


def test_tasks_completed_at_ttl_index_is_created():
    db = RecordingDB()

    ensure_indexes(db)

    assert any(
        args == ("completed_at",) and kwargs.get("expireAfterSeconds") == 7 * 24 * 60 * 60
        for args, kwargs in db.tasks.indexes
    )


def test_daily_lookups_are_indexed():
    db = RecordingDB()
    ensure_indexes(db)
    assert (("date",), {}) in db.daily_reports.indexes
    assert (("key",), {}) in db.daily_notes.indexes


def test_keep_existing_unique_daily_index_in_place():
    db = RecordingDB()
    db.daily_reports.list_indexes = lambda: [{"key": {"date": 1}, "unique": True}]
    ensure_indexes(db)
    assert (("date",), {}) not in db.daily_reports.indexes
