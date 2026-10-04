import time
import unittest
from unittest.mock import MagicMock
from uuid import uuid4

from app.automation import SubmissionError
from app.browser import BrowserSessions, ConnectedBrowser, IDLE_SECONDS, read_observer_code


class ConnectedBrowserTests(unittest.TestCase):
    def test_session_can_only_be_used_by_its_owner(self):
        sessions = BrowserSessions()
        owner = uuid4()
        page = MagicMock()
        page.is_closed.return_value = False
        session = ConnectedBrowser("test-session", owner, MagicMock(), page, None)
        sessions.sessions[session.token] = session
        self.assertIs(sessions.get(session.token, owner), session)
        with self.assertRaises(SubmissionError):
            sessions.get(session.token, uuid4())

    def test_authenticated_sessions_expire(self):
        sessions = BrowserSessions()
        owner = uuid4()
        page = MagicMock()
        page.is_closed.return_value = False
        session = ConnectedBrowser("expired-session", owner, MagicMock(), page, None, observer_code="RVBA")
        session.touched_at = time.monotonic() - IDLE_SECONDS - 1
        sessions.sessions[session.token] = session
        with self.assertRaises(SubmissionError):
            sessions.get(session.token, owner)

    def test_reads_observer_code_without_using_unrelated_profile_text(self):
        self.assertEqual(read_observer_code({"observer": {"obscode": "rvba"}}), "RVBA")
        self.assertIsNone(read_observer_code({"email": "person@example.com", "name": "Jane"}))
        self.assertIsNone(read_observer_code({"obscode": "none"}))


if __name__ == "__main__":
    unittest.main()
