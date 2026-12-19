"""The PDF export keeps other people's markup and addresses out of the file."""

from __future__ import annotations

import http.server
import threading
from datetime import datetime
from types import SimpleNamespace

import pytest

from meeting_minutes.export.pdf import _build_html


def _meeting(*, markdown: str = "# Minutes", attendees: tuple[str, ...] = ("Alice",)):
    return SimpleNamespace(
        title="Roadmap",
        date=datetime(2026, 1, 1),
        duration="60 minutes",
        attendees=[SimpleNamespace(name=name) for name in attendees],
        minutes=SimpleNamespace(markdown_content=markdown),
        transcript=None,
    )


def test_attendee_name_cannot_add_markup():
    name = 'Bob<link rel="attachment" href="file:///etc/hosts">'
    html = _build_html(_meeting(attendees=("Alice", name)), with_transcript=False)

    assert "<link" not in html
    assert "Bob&lt;link rel=&quot;attachment&quot;" in html
    assert "Alice" in html


def test_duration_and_title_are_escaped():
    meeting = _meeting()
    meeting.duration = "<script>1</script>"
    meeting.title = "<b>bold</b>"
    html = _build_html(meeting, with_transcript=False)

    assert "<script>" not in html
    assert "<b>bold</b>" not in html


def test_raw_html_in_the_minutes_is_not_passed_through():
    html = _build_html(
        _meeting(markdown='Text <link rel="attachment" href="file:///etc/hosts"> more'),
        with_transcript=False,
    )
    assert "<link" not in html


def _require_weasyprint():
    try:
        import weasyprint  # type: ignore  # noqa: F401
    except (ImportError, OSError) as exc:
        pytest.skip(f"weasyprint unavailable ({exc.__class__.__name__})")


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:9/x.png", "https://example.org/x.eps", "file:///etc/hosts", "data:,x"]
)
def test_offline_fetcher_loads_nothing(url):
    _require_weasyprint()
    from meeting_minutes.export.pdf import _offline_fetcher

    with pytest.raises(ValueError):
        _offline_fetcher()(url)


def test_rendering_a_pdf_contacts_no_other_server():
    """An image address in the minutes is not fetched while the PDF is made."""
    _require_weasyprint()
    from meeting_minutes.export.pdf import render_pdf

    requests: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            requests.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):  # keep the test output clean
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        address = f"http://127.0.0.1:{server.server_address[1]}"
        pdf = render_pdf(
            _meeting(markdown=f"# Minutes\n\n![chart]({address}/beacon.png)\n\nText."),
        )
    finally:
        server.shutdown()
        server.server_close()

    assert pdf[:4] == b"%PDF"
    assert requests == []
