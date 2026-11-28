"""Strict programmed DB-API cursors: unexpected calls fail, no SQL is evaluated."""

import re
from dataclasses import dataclass, field
from types import SimpleNamespace


@dataclass
class Reply:
    pattern: str
    rows: list = field(default_factory=list)
    names: tuple | None = None
    sfqid: str | None = "query-123"
    error: Exception | None = None
    method: str = "execute"


class Connection:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.cursors = []
        self.closed = False

    def cursor(self):
        cursor = Cursor(self)
        self.cursors.append(cursor)
        return cursor

    def close(self):
        self.closed = True

    def assert_done(self, expected, *, returned=()):
        assert self.calls == expected
        assert not self.replies, self.replies
        assert not self.closed
        assert all(cursor in self.cursors for cursor in returned)
        assert all(cursor.closed or cursor in returned for cursor in self.cursors)


class Cursor:
    def __init__(self, connection):
        self.connection = connection
        self.closed = False
        self.sfqid = None
        self.description = None
        self.rows = []
        self.fetchmany_calls = []
        self.fetchmany_error = None
        self.close_error = None

    def _call(self, method, sql, params):
        assert not self.closed
        self.connection.calls.append((method, sql, params))
        assert self.connection.replies, f"Unexpected {method}: {sql}"
        reply = self.connection.replies.pop(0)
        assert method == reply.method
        assert re.fullmatch(reply.pattern, sql, flags=re.DOTALL), (reply.pattern, sql)
        if reply.error:
            raise reply.error
        self.rows = list(reply.rows)
        self.sfqid = reply.sfqid
        self.description = (
            None
            if reply.names is None
            else [SimpleNamespace(name=name, type_code=0) for name in reply.names]
        )

    def execute(self, sql, params=None):
        self._call("execute", sql, params)
        return self

    def describe(self, sql, params=None):
        self._call("describe", sql, params)
        return self.description

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def fetchmany(self, limit):
        self.fetchmany_calls.append(limit)
        if self.fetchmany_error:
            raise self.fetchmany_error
        rows, self.rows = self.rows[:limit], self.rows[limit:]
        return rows

    def close(self):
        self.closed = True
        if self.close_error:
            raise self.close_error
