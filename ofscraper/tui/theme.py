"""Shared Textual CSS and responsive breakpoints for OF-Scraper TUI screens."""

from __future__ import annotations

COMPACT_WIDTH = 80
COMPACT_HEIGHT = 24

SHARED_TUI_CSS = """
#ofsc_status_bar {
    height: auto;
    min-height: 1;
    width: 100%;
    layout: horizontal;
    padding: 0 1;
    background: $surface;
    border-bottom: solid $primary;
    color: $text;
}

#ofsc_status_bar.-compact {
    border-bottom: none;
    padding: 0 1;
}

.ofsc_status_seg {
    width: auto;
    height: 1;
    padding: 0 1 0 0;
}

.ofsc_status_spacer {
    width: 1fr;
    height: 1;
}

.ofsc_pill {
    width: auto;
    height: 1;
    padding: 0 1;
    text-style: bold;
}

.ofsc_pill_ok {
    background: $success 25%;
    color: $success;
}

.ofsc_pill_warn {
    background: $warning 25%;
    color: $warning;
}

.ofsc_pill_err {
    background: $error 25%;
    color: $error;
}

.ofsc_pill_muted {
    background: $panel;
    color: $text-muted;
}

.ofsc_modal_overlay {
    align: center middle;
    background: $background 60%;
}

.ofsc_modal_box {
    width: 64;
    max-width: 92%;
    height: auto;
    max-height: 85%;
    padding: 1 2;
    background: $surface;
    border: tall $primary;
    layout: vertical;
}

.ofsc_modal_title {
    height: auto;
    text-style: bold;
    color: $primary;
    margin-bottom: 1;
}

.ofsc_modal_message {
    height: auto;
    margin-bottom: 1;
}

.ofsc_modal_error {
    height: auto;
    color: $error;
    margin-top: 1;
}

.ofsc_modal_error.-hidden {
    display: none;
}

.ofsc_modal_list {
    height: auto;
    max-height: 12;
    margin-bottom: 1;
    border: solid $panel;
}

/* leaves room for the buttons in a 24-line terminal */
#pick_list {
    max-height: 30vh;
}

.ofsc_modal_actions {
    height: auto;
    width: 100%;
    layout: horizontal;
    align-horizontal: right;
    margin-top: 1;
}

.ofsc_modal_actions Button {
    margin-left: 1;
}
"""
