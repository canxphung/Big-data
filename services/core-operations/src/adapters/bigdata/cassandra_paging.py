"""Đọc nhiều partition theo ngày của Cassandra, mới nhất trước, có cursor (dùng chung cho readings/aggregates/alerts).

Các bảng của contract đều có `day` trong partition key và một cột thời gian clustering giảm dần. Một trang đi từ ngày
mới nhất trong khoảng lùi dần; mỗi ngày là một truy vấn đúng khóa phân vùng (không `ALLOW FILTERING`), lấy
`fetch_size` = số dòng còn thiếu. Bộ lọc phía ứng dụng (`keep`) chỉ bỏ dòng sau khi đọc, nên trang không bao giờ vượt
`limit` và cursor luôn trỏ đúng ranh giới trang của driver: lọc không làm sai phân trang. Trang có thể ít hơn `limit`
(vd. lọc bỏ nhiều) mà vẫn có `next_cursor`; client đọc tiếp tới khi `next_cursor` là null.

Cursor là chuỗi mờ (base64 JSON): ngày đang dở, paging state của driver và dấu vân tay tham số. Cursor của truy vấn khác
bị từ chối (`ValueError`), vì paging state chỉ có nghĩa với đúng câu truy vấn đã tạo ra nó.
"""
import base64
import binascii
import hashlib
import json
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.ports import DependencyUnavailable

logger = logging.getLogger(__name__)

MAX_QUERIES_PER_PAGE = 64  # chặn vòng lặp khi lọc bỏ nhiều hoặc driver trả trang rỗng liên tiếp
LARGE_FETCH = 5000  # dòng mỗi lượt khi đọc trọn một ngày (mặc định của driver)


def utc(value: datetime) -> datetime:
    """Driver trả timestamp naive theo UTC."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def check_range(start: datetime, end: datetime, max_range: timedelta, limit: int, max_limit: int) -> Tuple[datetime, datetime]:
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("from/to phải có timezone")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if end <= start:
        raise ValueError("to phải sau from")
    if end - start > max_range:
        raise ValueError(f"khoảng from–to tối đa {max_range.days} ngày")
    if not 1 <= limit <= max_limit:
        raise ValueError(f"limit phải trong [1, {max_limit}]")
    return start, end


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def encode_cursor(day: date, paging_state: Optional[bytes], print_: str) -> str:
    doc = {"d": day.isoformat(), "p": base64.b64encode(paging_state).decode() if paging_state else None, "f": print_}
    return base64.urlsafe_b64encode(json.dumps(doc, separators=(",", ":")).encode()).decode()


def decode_cursor(cursor: str, print_: str) -> Tuple[date, Optional[bytes]]:
    try:
        doc = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        day = date.fromisoformat(doc["d"])
        paging_state = base64.b64decode(doc["p"]) if doc.get("p") else None
    except (ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise ValueError("cursor không hợp lệ") from exc
    if doc.get("f") != print_:
        raise ValueError("cursor thuộc một truy vấn khác (các tham số phải giữ nguyên)")
    return day, paging_state


class DayPager:
    """`cql` có tham số theo thứ tự: các cột partition trước `day`, rồi `day`, cận dưới, cận trên (nửa mở)."""

    def __init__(self, session_provider: Callable[[], Any], cql: str):
        self._session_provider = session_provider
        self._cql = cql
        self._prepared = None
        self._prepared_for = None  # session đã prepare `_prepared`

    def page(self, key: Tuple, start: datetime, end: datetime, limit: int, cursor: Optional[str], print_: str,
             keep: Optional[Callable[[Dict[str, Any]], bool]] = None, parallel_days: int = 1,
             max_kept: Optional[Callable[[datetime, datetime], int]] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """Một trang. Hai tham số cuối chỉ để bớt lượt đi về tuần tự, không đổi nội dung các trang ghép lại.

        `parallel_days`: số ngày hỏi cùng lúc. Dùng cho dữ liệu thưa; dữ liệu dày thì trang đầy sau ngày đầu và các
        ngày hỏi trước bị bỏ. `max_kept(cận dưới, cận trên)`: số dòng nhiều nhất qua được `keep` trong khoảng đó. Ngày
        nào chắc chắn không vượt `limit` thì đọc bằng trang lớn: lấy đúng số dòng còn thiếu thì khi lọc giữ 1/4, mỗi
        lượt chỉ tiến được 1/4 trang.

        Ngày không còn vừa trang được trả nguyên cho trang sau (cursor đứng ở đầu ngày đó).
        """
        if cursor:
            day, paging_state = decode_cursor(cursor, print_)
        else:
            day, paging_state = (end - timedelta(microseconds=1)).date(), None
        first_day = start.date()
        rows: List[Dict[str, Any]] = []

        def bounds(of_day: date) -> Tuple[datetime, datetime]:
            day_start = datetime.combine(of_day, time.min, tzinfo=timezone.utc)
            return max(start, day_start), min(end, day_start + timedelta(days=1))

        try:
            session = self._session_provider()
            if self._prepared is None or self._prepared_for is not session:  # factory có thể đã tạo session mới
                self._prepared, self._prepared_for = session.prepare(self._cql), session

            def submit(of_day: date, state: Optional[bytes], fetch_size: int):
                bound = self._prepared.bind(tuple(key) + (of_day, *bounds(of_day)))
                bound.fetch_size = fetch_size
                return session.execute_async(bound, paging_state=state)

            def bounded(of_day: date) -> bool:
                return max_kept is not None and max_kept(*bounds(of_day)) <= limit

            ahead: Dict[date, Any] = {}  # ngày đã hỏi trước → future của trang đầu
            queries = 0
            while day >= first_day and len(rows) < limit and queries < MAX_QUERIES_PER_PAGE:
                before = len(rows)  # số dòng của các ngày mới hơn
                large = paging_state is None and bounded(day)
                if paging_state is None and day not in ahead:
                    ahead = {d: submit(d, None, LARGE_FETCH if bounded(d) else limit)
                             for d in self._batch(day, first_day, limit - before, parallel_days, max_kept, bounds)}
                while True:
                    future = ahead.pop(day, None) if paging_state is None else None
                    if future is None:
                        future = submit(day, paging_state, LARGE_FETCH if large else limit - len(rows))
                    result = future.result()
                    queries += 1
                    rows.extend(r for r in result.current_rows if keep is None or keep(r))
                    paging_state = result.paging_state
                    if len(rows) > limit:  # chỉ xảy ra khi before > 0: ngày đầu của trang luôn vừa
                        del rows[before:]
                        return rows, encode_cursor(day, None, print_)
                    if paging_state is None:
                        day -= timedelta(days=1)
                        break
                    if len(rows) >= limit or queries >= MAX_QUERIES_PER_PAGE:
                        break
        except DependencyUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - NoHostAvailable, timeout...: lỗi phụ thuộc, không phải "không có dữ liệu"
            logger.warning("Truy vấn Cassandra lỗi: %s", exc)
            raise DependencyUnavailable(f"Cassandra không trả lời: {exc}") from exc

        if paging_state is not None:
            return rows, encode_cursor(day, paging_state, print_)
        if day >= first_day:
            return rows, encode_cursor(day, None, print_)
        return rows, None

    @staticmethod
    def _batch(day: date, first_day: date, room: int, parallel_days: int, max_kept, bounds) -> List[date]:
        """Các ngày hỏi cùng lúc, kể từ `day` lùi về: luôn có `day`, và dừng khi biết chắc trang sẽ đầy."""
        days = [day]
        while len(days) < parallel_days and days[-1] > first_day:
            following = days[-1] - timedelta(days=1)
            if max_kept is not None and sum(max_kept(*bounds(d)) for d in days + [following]) > room:
                break
            days.append(following)
        return days
