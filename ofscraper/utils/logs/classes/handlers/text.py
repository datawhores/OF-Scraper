import logging
import threading


def _write_if_attached(widget, msg):
    if widget.is_attached:
        widget.write(msg)


class TextHandler(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self._widget = None

    def emit(self, record):
        widget = self._widget
        # only while the widget is in a running app: once the app has exited,
        # writing to it raises (a log call must never raise)
        if widget is None or not widget.is_attached:
            return
        try:
            msg = self.format(record)
            fmt = getattr(widget, "format_log_record", None)
            payload = fmt(msg, record) if callable(fmt) else msg
            app = getattr(widget, "app", None)
            if (
                app is not None
                and getattr(app, "is_running", False)
                and getattr(app, "_thread_id", None)
                not in (None, threading.get_ident())
                and hasattr(app, "call_later")
            ):
                # Schedule without waiting for the UI thread: emit() holds
                # this handler's lock, so blocking via call_from_thread would
                # deadlock if the UI thread logs or waits on this thread.
                try:
                    app.call_later(_write_if_attached, widget, payload)
                except RuntimeError:
                    return
            else:
                widget.write(payload)
        except Exception:
            self.handleError(record)

    @property
    def widget(self):
        return self._widget

    @widget.setter
    def widget(self, widget):
        self._widget = widget
