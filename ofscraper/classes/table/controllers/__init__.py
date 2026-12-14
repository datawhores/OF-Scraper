"""State and rules behind the check table, kept apart from its widgets.

InputApp owns the screen: it calls these, and redraws. Nothing in this
package draws a widget; the filters read theirs through the widget lookup
the app passes in. So each part can be tested with plain rows and a stub.
"""
