"""Reusable modal dialogs (Confirm, Text Input, Choice Picker) for TUI screens."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option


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
            (("onlyfans", "profile"), "OnlyFans — save as profile default (site.json)"),
            (("fansly", "session"), "Fansly — this session only"),
            (("fansly", "profile"), "Fansly — save as profile default (site.json)"),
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
            yield Static(
                "Choose a site and whether to apply it for this session or save it to the active profile:",
                classes="ofsc_modal_message",
            )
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
