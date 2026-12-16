"""SQLite-style named rows over a durable libSQL connection."""
from urllib.parse import urlsplit


class NamedCursor:
    def __init__(self, cursor):
        self.cursor = cursor
        self.columns = [column[0] for column in cursor.description or ()]

    @property
    def rowcount(self):
        return self.cursor.rowcount

    def fetchone(self):
        row = self.cursor.fetchone()
        return dict(zip(self.columns, row, strict=True)) if row is not None else None

    def fetchall(self):
        return [dict(zip(self.columns, row, strict=True)) for row in self.cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class NamedConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, parameters=()):
        return NamedCursor(self.connection.execute(sql, parameters))

    def executescript(self, sql):
        self.connection.executescript(sql)

    def executemany(self, sql, parameters):
        self.connection.executemany(sql, parameters)

    def close(self):
        self.connection.close()

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, exc_type, exc, traceback):
        return self.connection.__exit__(exc_type, exc, traceback)


def libsql_connection_factory(url, token):
    origin = urlsplit(url or "")
    if (origin.scheme not in {"libsql", "https"} or not origin.hostname
            or origin.path not in {"", "/"} or origin.username or origin.password
            or origin.query or origin.fragment or not token):
        raise ValueError("Configure a secure libSQL database URL and its authentication token.")

    import libsql

    def connect():
        return NamedConnection(libsql.connect(database=url, auth_token=token))

    return connect
