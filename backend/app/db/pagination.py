from sqlalchemy import Select
from sqlalchemy.orm import Session


def paginate_query[T](
    session: Session,
    *,
    count_stmt: Select[int],
    rows_stmt: Select[T],
    page: int,
    page_size: int,
) -> tuple[list[T], int]:
    """Run count + bounded page query in a fixed number of queries."""
    total = int(session.execute(count_stmt).scalar_one())
    offset = (page - 1) * page_size
    if total == 0 or offset >= total:
        return [], total
    rows = list(session.execute(rows_stmt.limit(page_size).offset(offset)).unique().scalars().all())
    return rows, total
