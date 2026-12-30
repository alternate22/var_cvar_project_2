from contextlib import contextmanager

from var_cvar.database import get_connection


@contextmanager
def get_db_cursor(commit: bool = False):
    """Use the same PostgreSQL connection configuration as analytics and reports."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            yield conn, cur
        if commit:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
