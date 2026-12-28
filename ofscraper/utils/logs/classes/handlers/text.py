import logging
import threading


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
            app = getattr(widget, "app", None)
            if (
                app is not None
                and getattr(app, "is_running", False)
                and getattr(app, "_thread_id", None)
                not in (None, threading.get_ident())
                and hasattr(app, "call_from_thread")
            ):
                app.call_from_thread(widget.write, msg)
            else:
                widget.write(msg)
        except Exception:
            self.handleError(record)

    @property
    def widget(self):
        return self._widget

    @widget.setter
    def widget(self, widget):
        self._widget = widget
