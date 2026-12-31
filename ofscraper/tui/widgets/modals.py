"""Reusable modal dialogs (Confirm, Text Input, Choice Picker) for TUI screens."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, SelectionList, Static
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

if TYPE_CHECKING:
    from ofscraper.tui.run_config import CreatorRow


class ConfirmModal(ModalScreen[bool]):
    """Yes/No confirmation dialog returning ``True`` or ``False``."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("n", "cancel", "No", show=False),
        Binding("y", "confirm", "Yes", show=False),
    ]

    def __init__(
        self,
        title: str,
        message: str,
        *,
        confirm_label: str = "Confirm",
        cancel_label: str = "Cancel",
        destructive: bool = False,
    ) -> None:
        super().__init__(classes="ofsc_modal_overlay")
        self._title = title
        self._message = message
        self._confirm_label = confirm_label
        self._cancel_label = cancel_label
        self._destructive = destructive

    def compose(self) -> ComposeResult:
        variant = "error" if self._destructive else "primary"
        with Vertical(classes="ofsc_modal_box"):
            yield Static(self._title, classes="ofsc_modal_title")
            yield Static(self._message, classes="ofsc_modal_message")
            with Horizontal(classes="ofsc_modal_actions"):
                yield Button(self._cancel_label, id="modal_cancel")
                yield Button(self._confirm_label, id="modal_confirm", variant=variant)

    def on_mount(self) -> None:
        self.query_one("#modal_confirm", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "modal_confirm":
            self.dismiss(True)
        elif event.button.id == "modal_cancel":
            self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class TextInputModal(ModalScreen[str | None]):
    """Single-line text prompt with optional inline validation."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(
        self,
        title: str,
        message: str = "",
        *,
        initial: str = "",
        placeholder: str = "",
        submit_label: str = "Save",
        cancel_label: str = "Cancel",
        validator: Callable[[str], str | None] | None = None,
    ) -> None:
        super().__init__(classes="ofsc_modal_overlay")
        self._title = title
        self._message = message
        self._initial = initial
        self._placeholder = placeholder
        self._submit_label = submit_label
        self._cancel_label = cancel_label
        self._validator = validator

    def compose(self) -> ComposeResult:
        with Vertical(classes="ofsc_modal_box"):
            yield Static(self._title, classes="ofsc_modal_title")
            if self._message:
                yield Static(self._message, classes="ofsc_modal_message")
            yield Input(value=self._initial, placeholder=self._placeholder, id="modal_input")
            yield Static("", id="modal_error", classes="ofsc_modal_error -hidden")
            with Horizontal(classes="ofsc_modal_actions"):
                yield Button(self._cancel_label, id="modal_cancel")
                yield Button(self._submit_label, id="modal_submit", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#modal_input", Input).focus()

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._try_submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "modal_submit":
            self._try_submit()
        elif event.button.id == "modal_cancel":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _try_submit(self) -> None:
        value = self.query_one("#modal_input", Input).value
        error_widget = self.query_one("#modal_error", Static)
        if self._validator is not None:
            error = self._validator(value)
            if error:
                error_widget.update(error)
                error_widget.remove_class("-hidden")
                return
        error_widget.update("")
        error_widget.add_class("-hidden")
        self.dismiss(value)


class ChoiceModal(ModalScreen[str | None]):
    """Selectable option list modal (used for Site, Profile, or Preset switching)."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(
        self,
        title: str,
        choices: Sequence[tuple[str, str]],
        *,
        message: str = "",
        current: str | None = None,
        cancel_label: str = "Cancel",
    ) -> None:
        super().__init__(classes="ofsc_modal_overlay")
        self._title = title
        self._message = message
        self._choices = list(choices)
        self._current = current
        self._cancel_label = cancel_label

    def compose(self) -> ComposeResult:
        options = [
            Option(
                f"{label} (current)" if value == self._current else label,
                id=value,
            )
            for value, label in self._choices
        ]
        with Vertical(classes="ofsc_modal_box"):
            yield Static(self._title, classes="ofsc_modal_title")
            if self._message:
                yield Static(self._message, classes="ofsc_modal_message")
            yield OptionList(*options, id="modal_choices", classes="ofsc_modal_list")
            with Horizontal(classes="ofsc_modal_actions"):
                yield Button(self._cancel_label, id="modal_cancel")

    def on_mount(self) -> None:
        option_list = self.query_one("#modal_choices", OptionList)
        if self._current is not None:
            for idx, (value, _label) in enumerate(self._choices):
                if value == self._current:
                    option_list.highlighted = idx
                    break
        option_list.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "modal_cancel":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class CreatorPickModal(ModalScreen[list[str] | None]):
    """Pick creators from a searchable list, or type names that aren't on it."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, title: str, creators: Sequence[CreatorRow] = (), *, watched=()) -> None:
        super().__init__(classes="ofsc_modal_overlay")
        self._title = title
        self._watched = {str(name).lower() for name in watched}
        self._creators: list[CreatorRow] = []
        self._picked: set[str] = set()
        self._shown: list[str] = []
        self._note = "Loading your creators..."
        self._sort_in(creators)

    def _sort_in(self, creators: Sequence[CreatorRow]) -> None:
        self._creators = sorted(
            creators,
            key=lambda r: (r.username.lower() in self._watched, not r.active, r.username.lower()),
        )

    def compose(self) -> ComposeResult:
        with Vertical(classes="ofsc_modal_box"):
            yield Static(self._title, classes="ofsc_modal_title")
            yield Input(placeholder="Search, or type a username", id="pick_search")
            yield SelectionList[str](id="pick_list", classes="ofsc_modal_list")
            yield Static("", id="pick_note", classes="ofsc_modal_message", markup=False)
            with Horizontal(classes="ofsc_modal_actions"):
                yield Button("Cancel", id="pick_cancel", compact=True)
                yield Button("Add", id="pick_add", variant="primary", compact=True)

    def on_mount(self) -> None:
        self._refresh_list()
        self.query_one("#pick_search", Input).focus()

    def set_creators(self, creators: Sequence[CreatorRow], note: str = "") -> None:
        """Show ``creators``; what's ticked and typed stays."""
        if creators:
            self._sort_in(creators)
        self._note = note
        if self.is_mounted and self.is_attached:
            self._refresh_list()

    def _typed(self) -> str:
        return self.query_one("#pick_search", Input).value.strip()

    def _matches(self) -> list[CreatorRow]:
        needle = self._typed().lstrip("@").lower()
        return [row for row in self._creators if needle in row.username.lower()]

    def _label(self, row: CreatorRow) -> Text:
        notes = [] if row.active else ["expired"]
        if row.username.lower() in self._watched:
            notes.append("already watched")
        label = Text(row.username)
        if notes:
            label.append(f"  {', '.join(notes)}", style="dim")
        return label

    def _refresh_list(self) -> None:
        rows = self._matches()
        options = self.query_one("#pick_list", SelectionList)
        at = options.highlighted
        before = self._shown[at] if at is not None else None
        self._shown = names = [row.username for row in rows]
        options.clear_options()
        options.add_options(
            Selection(self._label(row), row.username, row.username in self._picked) for row in rows
        )
        options.display = bool(rows)
        if rows:
            # without a highlighted row the first Space ticks nothing
            options.highlighted = names.index(before) if before in names else 0
        self._refresh_note(rows)

    def _refresh_note(self, rows: Sequence[CreatorRow]) -> None:
        if self._picked:
            note = f"{len(self._picked)} selected"
        elif self._typed() and not rows:
            note = "Not on your list. Press Enter to add what you typed."
        else:
            note = self._note or "Tick creators, then press Add."
        self.query_one("#pick_note", Static).update(note)

    def on_input_changed(self, _event: Input.Changed) -> None:
        self._refresh_list()

    def on_selection_list_selection_toggled(self, event: SelectionList.SelectionToggled) -> None:
        self._picked ^= {event.selection.value}
        self._refresh_note(self._matches())

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "pick_add":
            self._submit()
        elif event.button.id == "pick_cancel":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _submit(self) -> None:
        if self._picked:
            self.dismiss([row.username for row in self._creators if row.username in self._picked])
            return
        names = [n for n in (part.lstrip("@") for part in re.split(r"[,\s]+", self._typed())) if n]
        rows = self._matches()
        # part of a listed name isn't a name to add: tick it in the list
        exact = len(names) == 1 and any(r.username.lower() == names[0].lower() for r in rows)
        if names and (exact or not rows):
            self.dismiss(names)
        elif rows:
            self.query_one("#pick_list", SelectionList).focus()


class SiteSwitchModal(ModalScreen[tuple[str, str] | None]):
    """Site switcher modal returning ``(site_key, scope)`` where scope is ``'session'`` or ``'profile'``."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(
        self,
        *,
        current_site: str = "onlyfans",
        cancel_label: str = "Cancel",
    ) -> None:
        super().__init__(classes="ofsc_modal_overlay")
        self._current_site = current_site
        self._cancel_label = cancel_label
        self._choices: list[tuple[tuple[str, str], str]] = [
            (("onlyfans", "session"), "OnlyFans — this session only"),
            (("onlyfans", "profile"), "OnlyFans — save as profile default"),
            (("fansly", "session"), "Fansly — this session only"),
            (("fansly", "profile"), "Fansly — save as profile default"),
        ]

    def compose(self) -> ComposeResult:
        options = [
            Option(
                f"{label} (current)" if site_key == self._current_site and scope == "session" else label,
                id=f"{site_key}:{scope}",
            )
            for (site_key, scope), label in self._choices
        ]
        with Vertical(classes="ofsc_modal_box"):
            yield Static("Switch Active Site", classes="ofsc_modal_title")
            yield OptionList(*options, id="modal_choices", classes="ofsc_modal_list")
            with Horizontal(classes="ofsc_modal_actions"):
                yield Button(self._cancel_label, id="modal_cancel")

    def on_mount(self) -> None:
        option_list = self.query_one("#modal_choices", OptionList)
        for idx, ((site_key, scope), _label) in enumerate(self._choices):
            if site_key != self._current_site and scope == "session":
                option_list.highlighted = idx
                break
        option_list.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        raw = event.option.id or ""
        if ":" in raw:
            site_key, scope = raw.split(":", 1)
            self.dismiss((site_key, scope))
        else:
            self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "modal_cancel":
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)
