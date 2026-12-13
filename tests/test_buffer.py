import re

import pytest

from sercap.buffer import NoMarkError, RingBuffer, strip_ansi


def test_strip_ansi_removes_sgr_sequences() -> None:
    assert strip_ansi("\x1b[31mERROR:\x1b[0m fault") == "ERROR: fault"
    assert strip_ansi("\x1b[1;32mPASS\x1b[0m") == "PASS"


def test_ring_buffer_eviction_reports_truncated_and_dropped_count() -> None:
    buf = RingBuffer(max_lines=3)
    for i in range(1, 6):
        buf.append("rx", f"line-{i}")
    assert buf.latest_seq == 5
    assert buf.oldest_seq == 3

    res = buf.read(since_seq=1, limit=10)
    assert res.truncated is True
    assert res.dropped_count == 1  # seq 2 was dropped after since_seq=1
    assert [e.seq for e in res.entries] == [3, 4, 5]
    assert res.next_seq == 5
    assert res.has_more is False


def test_read_default_tail_forward_pagination_and_tail_with_mark() -> None:
    buf = RingBuffer(max_lines=100)
    for i in range(1, 6):
        buf.append("rx", f"old-{i}")
    mark_entry = buf.mark("iter_1")
    for i in range(1, 6):
        buf.append("rx", f"new-{i}")

    # Default (no args): tail(limit)
    default_res = buf.read(limit=3)
    assert [e.text for e in default_res.entries] == ["new-3", "new-4", "new-5"]

    # Forward pagination since_mark
    page1 = buf.read(since_mark=True, limit=2)
    assert [e.text for e in page1.entries] == ["new-1", "new-2"]
    assert page1.has_more is True
    assert page1.next_seq == mark_entry.seq + 2
    assert page1.baseline_monotonic_ms == mark_entry.monotonic_ms

    page2 = buf.read(since_seq=page1.next_seq, limit=10)
    assert [e.text for e in page2.entries] == ["new-3", "new-4", "new-5"]
    assert page2.has_more is False

    # Reading beyond latest_seq returns empty cleanly
    empty = buf.read(since_seq=buf.latest_seq, limit=10)
    assert empty.entries == []
    assert empty.next_seq == buf.latest_seq
    assert empty.has_more is False

    # tail combined with since_mark
    tail_since = buf.read(since_mark=True, tail=2)
    assert [e.text for e in tail_since.entries] == ["new-4", "new-5"]


def test_since_mark_without_mark_raises_no_mark_error() -> None:
    buf = RingBuffer()
    buf.append("rx", "boot")
    with pytest.raises(NoMarkError):
        buf.read(since_mark=True)


def test_read_single_line_exceeding_max_chars_makes_forward_progress() -> None:
    # Review Focus #2: single oversized line must not stall pagination at 0 entries
    buf = RingBuffer()
    buf.append("rx", "A" * 200)
    buf.append("rx", "next")

    res = buf.read(since_seq=0, limit=10, max_chars=50)
    assert len(res.entries) == 1
    assert res.entries[0].seq == 1
    assert len(res.entries[0].text) <= 50
    assert res.next_seq == 1
    assert res.has_more is True


def test_search_with_ansi_strip_context_lines_and_invalid_regex() -> None:
    buf = RingBuffer()
    buf.append("rx", "boot ok")
    buf.append("rx", "\x1b[31mHardFault\x1b[0m pc=0x1234")
    buf.append("rx", "r0=0x0")

    res = buf.search(r"^HardFault", regex=True, context_lines=1)
    assert res.total_matches == 1
    assert [e.text for e in res.matches[0].before] == ["boot ok"]
    assert [e.text for e in res.matches[0].after] == ["r0=0x0"]

    with pytest.raises(re.error):
        buf.search("[unclosed", regex=True)
