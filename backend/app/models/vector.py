"""Minimal fixed-width pgvector binding; no separate client dependency needed."""

import json
import math

from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.types import UserDefinedType

DIMENSIONS = 1536


def validate_vector(value, dimensions=DIMENSIONS):
    if (
        not isinstance(value, list)
        or len(value) != dimensions
        or any(
            isinstance(x, bool)
            or not isinstance(x, (float, int))
            or not math.isfinite(x)
            or abs(x) > 1e10
            for x in value
        )
        or not any(value)
    ):
        raise ValueError("Invalid embedding vector")
    return [float(x) for x in value]


class Vector(UserDefinedType):
    cache_ok = True

    def __init__(self, dimensions=DIMENSIONS):
        self.dimensions = dimensions

    def get_col_spec(self, **kw):
        return f"public.vector({self.dimensions})"

    def bind_processor(self, dialect):
        return lambda value: (
            None
            if value is None
            else json.dumps(validate_vector(value, self.dimensions))
        )

    def result_processor(self, dialect, coltype):
        return lambda value: (
            None
            if value is None
            else (json.loads(value) if isinstance(value, str) else list(value))
        )


@compiles(Vector, "sqlite")
def sqlite_vector(type_, compiler, **kw):
    return "TEXT"  # Unit tests only; semantic ranking is verified on PostgreSQL.


# Let Alembic compare reflected pgvector columns without unknown-type warnings.
ischema_names["vector"] = Vector
