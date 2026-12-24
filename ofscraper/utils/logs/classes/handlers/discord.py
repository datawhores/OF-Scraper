import logging
import queue
import threading
import time

import ofscraper.managers.sessionmanager.sessionmanager as sessionManager
import ofscraper.utils.config.data as data
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.managers.sessionmanager.sleepers import sleepers

log = logging.getLogger("shared")

# How long closing waits for the next message to be sent. Longer than the
# longest wait after a rate limit (OFSC_DISCORD_SESSION_SLEEP_MAX, 60 s), so
# only a Discord that doesn't answer runs into it.
CLOSE_WAIT = 90


class DiscordHandler(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.sess = sessionManager.sessionManager(
            total_timeout=of_env.getattr("DISCORD_TOTAL_TIMEOUT"),
            retries=of_env.getattr("DISCORD_NUM_TRIES"),
            wait_min=of_env.getattr("DISCORD_MIN_WAIT"),
            wait_max=of_env.getattr("DISCORD_MAX_WAIT"),
            forbidden_sleeper=sleepers.discord_forbidden_session_sleeper,
            rate_limit_sleeper=sleepers.discord_rate_limit_session_sleeper,
        )
        self.sess._set_session(async_=False)

        self._baseurl = data.get_discord()
        self._url = self._baseurl
        self.chunk_size = 1500
        self._failing = False
        self._last_sent = time.monotonic()

        # --- Threading and Queue Setup ---
        self.queue = queue.Queue()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def _worker(self):
        """The worker thread's main loop."""
        try:
            while True:
                record = self.queue.get()
                # A None record is the signal to terminate
                if record is None:
                    break
                self._send_to_discord(record)
                self._last_sent = time.monotonic()
                self.queue.task_done()
        finally:
            # here, not in close(): that can give up while a message is being sent
            self.sess._session.close()

    def emit(self, record):
        # a line whose text is sent with send_message() already (an alert)
        if getattr(record, "skip_discord", False):
            return
        log_entry = self.format(record)
        if not log_entry or not log_entry.strip():
            return

        # sent by the worker thread, so logging never waits on Discord
        self.queue.put(f"{log_entry}\n\n")

    def send_message(self, text):
        """Send text as one message whatever this handler's level, redacted
        like a log line (the run summary at --discord SUMMARY)."""
        record = logging.makeLogRecord({"msg": text, "levelno": logging.CRITICAL, "levelname": "CRITICAL"})
        message = self.format(record)
        if message and message.strip():
            self.queue.put(message)

    def sends_to(self, url):
        """Whether this handler still sends, and to this webhook."""
        return self._thread.is_alive() and self._baseurl == url

    def close(self) -> None:
        # Signal the worker thread to exit
        self.queue.put(None)
        # Wait for the worker thread to finish, as long as it gets on
        self._last_sent = time.monotonic()
        while self._thread.is_alive() and time.monotonic() - self._last_sent < CLOSE_WAIT:
            self._thread.join(timeout=0.2)
        super().close()

    def split_text_by_word_chunks(self, text):
        chunks = []
        start = 0
        length = len(text)
        if length <= self.chunk_size:
            return [text]
        while start < length:
            end = min(start + self.chunk_size, length)
            last_space = text.rfind(" ", start, end)
            if last_space == -1 or last_space <= start:
                chunks.append(text[start:end])
                start = end
            else:
                chunks.append(text[start:last_space])
                start = last_space + 1
        return chunks

    def _report(self, reason):
        """Say once that sending fails, until it works again. In the log, not
        print(): that breaks the live screen. Never sent to Discord itself."""
        if not self._failing:
            self._failing = True
            log.warning(f"Couldn't send log lines to Discord: {reason}", extra={"skip_discord": True})

    def _send_to_discord(self, log_message):
        if not self._url:
            return
        try:
            for chunk in self.split_text_by_word_chunks(log_message):
                if not bool(chunk):
                    continue
                try:
                    with self.sess.requests(
                        self._url,
                        method="post",
                        headers={"Content-type": "application/json"},
                        json={"content": chunk},
                    ) as response:
                        if response.status_code not in {200, 204}:
                            self._report(f"status {response.status_code}")
                        else:
                            self._failing = False
                except Exception as e:
                    # the type only: the text can hold the webhook's address
                    self._report(type(e).__name__)
        except Exception as e:
            self._report(type(e).__name__)
