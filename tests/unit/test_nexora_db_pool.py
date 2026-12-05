from core.nexora_workspace import db


class FakeConnection:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakePool:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.opened = False
        self.returned = []

    def open(self, wait=False):
        self.opened = True

    def getconn(self, timeout):
        return FakeConnection()

    def putconn(self, connection):
        self.returned.append(connection)

    def close(self):
        pass


def test_database_connection_is_reused_through_bounded_pool(monkeypatch):
    import sys
    from types import SimpleNamespace

    fake_pools = []

    def pool_factory(**kwargs):
        pool = FakePool(**kwargs)
        fake_pools.append(pool)
        return pool

    monkeypatch.setitem(sys.modules, 'psycopg_pool', SimpleNamespace(ConnectionPool=pool_factory))
    monkeypatch.setattr(db, '_POOL', None)
    monkeypatch.setattr(db, '_POOL_URL', None)
    monkeypatch.setattr(db, '_LEASED', {})
    monkeypatch.setenv('NEXORA_DB_POOL_MAX', '6')

    connection = db.get_connection('postgresql://example.invalid/nexora')
    assert fake_pools[0].opened is True
    assert fake_pools[0].kwargs['max_size'] == 6
    assert fake_pools[0].kwargs['max_waiting'] == 100
    assert fake_pools[0].kwargs['min_size'] == 1

    db.release_connection(connection)
    assert fake_pools[0].returned == [connection]
    assert connection.closed is False
