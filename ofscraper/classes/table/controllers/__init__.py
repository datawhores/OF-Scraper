"""State and rules behind the check table, kept apart from its widgets.

InputApp owns the screen: it reads the widgets, calls these, and redraws.
Nothing in this package queries or draws a widget, so each part can be
tested with plain rows.
"""
