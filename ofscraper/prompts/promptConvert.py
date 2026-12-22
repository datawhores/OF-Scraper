import functools
import inspect

from InquirerPy import get_style, inquirer
from InquirerPy.containers.instruction import InstructionWindow
from InquirerPy.containers.validation import ValidationFloat
from InquirerPy.separator import Separator
from prompt_toolkit.application import get_app
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import FloatContainer
from prompt_toolkit.shortcuts import PromptSession

import ofscraper.prompts.keybindings as keybindings
import ofscraper.prompts.prompt_strings as prompt_strings
import ofscraper.utils.interactive as interactive

# top_level is re-exported: menu.py uses it as promptClasses.top_level
from ofscraper.prompts.cancel import (  # noqa: F401
    PromptCancelled,
    cancel,
    cancel_scope,
    top_level,
)
from ofscraper.utils.live.clear import clear
from ofscraper.utils.live.empty import prompt_live


def wrapper(prompt_funct):
    @functools.wraps(prompt_funct)
    def inner(*args, **kwargs):
        # with no console the prompt can't open (#286)
        interactive.require_console(kwargs.get("message") or prompt_funct.__name__)
        # setup
        long_message = functools.partial(
            handle_skip_helper,
            kwargs.pop("long_message", None) or get_default_instructions(prompt_funct),
        )
        funct = kwargs.pop("call", None)
        kwargs["long_instruction"] = "\n".join(
            list(
                filter(
                    lambda x: len(x) > 0,
                    [
                        key_hint(prompt_funct, kwargs),
                        inspect.cleandoc(
                            f"{kwargs.pop('option_instruction', '')}".upper()
                        ),
                        inspect.cleandoc(
                            f"{kwargs.get('long_instruction', prompt_strings.KEY_BOARD)}".upper()
                        ),
                        "ESC: GO BACK (NO EFFECT AT TOP LEVEL)",
                        inspect.cleandoc(
                            f"{kwargs.pop('more_instruction', '') or kwargs.pop('more_instructions', '')}".upper()
                        ),
                    ],
                )
            )
        )
        kwargs["message"] = f"{kwargs.get('message')}" if kwargs.get("message") else ""

        altv_action = kwargs.pop("altv", None) or long_message
        altx_action = kwargs.pop("altx", None)
        altd_action = kwargs.pop("altd", None)
        additional_keys = kwargs.pop("additional_keys", {})
        # called with the prompt when Esc leaves it, before the cancel unwinds
        on_cancel = kwargs.pop("on_cancel", None)
        action = [None]
        with prompt_live():

            prompt_ = prompt_funct(*args, **kwargs)
            fix_validation_float(prompt_)
            clear_on_resize(prompt_)

            # Shorten terminal escape-sequence waits, preserving the default
            # timeoutlen for multi-key submit chords. A lone Esc may still wait
            # up to timeoutlen when an Alt binding shares its prefix.
            if hasattr(prompt_, "_session"):
                # PromptSession creates a different Application for TERM=dumb.
                # The message renders in the application actually reading keys.
                prompt_._session.message = functools.partial(
                    prompt_message, prompt_._session.message
                )
            else:
                escape_delay(prompt_.application)
            prompt_.register_kb("escape")(cancel)

            register_keys(prompt_, altx_action, altd_action, additional_keys, action)

            while True:
                funct() if funct else None
                clear()
                try:
                    out = prompt_.execute()
                except PromptCancelled:
                    if on_cancel is not None:
                        on_cancel(prompt_)
                    raise
                prompt_._default = get_default(prompt_funct, prompt_)
                select = action[0]
                action[0] = None
                with cancel_scope():
                    if select == "altx":
                        prompt_ = altx_action(prompt_)
                    elif select == "altv":
                        altv_action()
                    elif select == "altd":
                        altd_action(prompt_)
                    elif additional_keys.get(select):
                        prompt_ = additional_keys.get(select)(prompt_)
                    else:
                        break

        return out

    return inner


def fix_validation_float(prompt_):
    if hasattr(prompt_, "_session"):
        return
    layout = getattr(prompt_, "_layout", None)
    container = getattr(layout, "container", layout)
    if not isinstance(container, FloatContainer):
        return
    instruction = next(
        (
            child for child in container.content.get_children()
            if isinstance(child, InstructionWindow)
        ),
        None,
    )
    if instruction is None:
        return
    for float_ in container.floats:
        if isinstance(float_, ValidationFloat):
            window = instruction.content
            write_to_screen = window.write_to_screen

            # the loop returns right after this, so the closure only ever
            # sees this iteration's variables
            def draw_instruction(*args, **kwargs):
                write_to_screen(*args, **kwargs)  # noqa: B023
                # FloatContainer draws its content before positioning floats.
                if window.render_info is not None:  # noqa: B023
                    float_.bottom = window.render_info.window_height  # noqa: B023

            window.write_to_screen = draw_instruction
            return


def clear_on_resize(prompt_):
    app = getattr(getattr(prompt_, "_session", None), "app", None)
    if app is None:
        app = getattr(prompt_, "application", None)
    if app is None or getattr(app, "renderer", None) is None:
        return

    def on_resize():
        # Resizing re-wraps old lines, so the renderer's last height is stale.
        app.renderer.clear()
        app._redraw()

    app._on_resize = on_resize


# what a Mac's Option key types for our Alt shortcuts (US and similar layouts);
# most Mac terminals don't send it as Alt unless they're set to
_OPTION_TYPES = {"alt-x": "≈", "alt-d": "∂", "alt-v": "√", "alt-b": "∫"}


def _register_alt(prompt_, key):
    def register(funct):
        prompt_.register_kb(key)(funct)
        if key in _OPTION_TYPES:
            prompt_.register_kb(_OPTION_TYPES[key])(funct)
        return funct

    return register


def register_keys(prompt_, altx_action, altd_action, additional_keys, action):
    for key in (additional_keys).keys():
        extra_key_helper(prompt_, key, action)

    if altx_action:

        @_register_alt(prompt_, "alt-x")
        def _handle_alt_x(event):
            action[0] = "altx"
            event.app.exit()

        @prompt_.register_kb("c-b")
        def _handle_alt_x(event):
            action[0] = "altx"
            event.app.exit()

    if altd_action:

        @_register_alt(prompt_, "alt-d")
        def _handle_altd(event):
            action[0] = "altd"
            event.app.exit()

    @_register_alt(prompt_, "alt-v")
    def _handle_alt_v(event):
        action[0] = "altv"
        event.app.exit()

    @prompt_.register_kb("c-v")
    def _handle_alt_v(event):
        action[0] = "altv"
        event.app.exit()


def extra_key_helper(prompt_, key, action):
    @_register_alt(prompt_, key.lower())
    def _handle_alt(event):
        action[0] = key
        event.app.exit()


def get_default(funct, prompt):
    if funct.__name__ in {"getChecklistSelection", "getFuzzySelection", "checkbox"}:
        return prompt.selected_choices
    elif funct.__name__ in {"number_type"}:
        return prompt.value
    else:
        return prompt._session.default_buffer.text


def key_hint(funct, kwargs):
    """the keys to answer with, where Enter alone doesn't do it"""
    if funct.__name__ == "multiline_input_prompt":
        return prompt_strings.SUBMIT_HINT if kwargs.get("multiline") else ""
    if funct.__name__ == "checkbox" or (
        funct.__name__ == "getFuzzySelection" and kwargs.get("multiselect")
    ):
        return prompt_strings.SELECT_HINT
    return ""


def get_default_instructions(funct):
    if funct.__name__ == "getChecklistSelection":
        return prompt_strings.CHECKLISTINSTRUCTIONS
    elif funct.__name__ == "getFuzzySelection":
        return prompt_strings.FUZZY_INSTRUCTION
    elif funct.__name__ == "multiline_input_prompt":
        return prompt_strings.MULTI_LINE
    elif funct.__name__ == "input_prompt":
        # only Enter answers a text prompt; number prompts keep the select keys
        return prompt_strings.TEXT_INPUT
    elif funct.__name__ == "number_type":
        return prompt_strings.SINGLE_LINE

    elif funct.__name__ == "checkbox":
        return prompt_strings.FUZZY_INSTRUCTION


@wrapper
def getChecklistSelection(*args, **kwargs):
    prompt = inquirer.select(
        *args, keybindings=keybindings.select, mandatory=False, **kwargs
    )

    @prompt.register_kb("c-d")
    def _handle_toggle_all_false(event):
        for choice in prompt.content_control._filtered_choices:
            raw_choice = prompt.content_control.choices[choice["index"]]
            if isinstance(raw_choice["value"], Separator):
                continue
            raw_choice["enabled"] = False

    return prompt


@wrapper
def getFuzzySelection(*args, **kwargs):
    # scorer(search text, choice name) -> (score, matched indices or None),
    # in place of InquirerPy's fuzzy match
    scorer = kwargs.pop("scorer", None)
    prompt = inquirer.fuzzy(
        *args,
        marker="\u25c9 ",
        marker_pl="\u25cb ",
        style=get_style(
            {
                "questionmark": "fg:#e5c07b bg:#ffffff",
                "answermark": "#e5c07b",
                "answer": "#61afef",
                "input": "#98c379",
                "question": "",
                "answered_question": "",
                "instruction": "#abb2bf",
                "long_instruction": "#abb2bf",
                "pointer": "#61afef",
                "checkbox": "#98c379",
                "separator": "",
                "skipped": "#5c6370",
                "validator": "",
                "marker": "#e5c07b",
                "fuzzy_prompt": "#c678dd",
                "fuzzy_info": "#abb2bf",
                "fuzzy_border": "#4b5263",
                "fuzzy_match": "#c678dd bold",
                "spinner_pattern": "#e5c07b",
                "spinner_text": "",
            }
        ),
        keybindings=keybindings.fuzzy,
        mandatory=False,
        **kwargs,
    )
    if scorer is not None:
        prompt.content_control._scorer = scorer
    fix_list_keys(prompt)
    return prompt


@wrapper
def checkbox(*args, **kwargs):
    prompt = inquirer.checkbox(*args, keybindings=keybindings.fuzzy, **kwargs)
    fix_list_keys(prompt)
    return prompt


# the keys that move through or toggle the visible choices
_CHOICE_ACTIONS = ("down", "up", "toggle", "toggle-down", "toggle-up")


def fix_list_keys(prompt):
    """Work around InquirerPy 0.3.4 behaviour in the fuzzy and checkbox prompts.

    - "toggle-all-false" (Ctrl+D) inverted the choices: InquirerPy sets
      ``value if value else not enabled``, and False counts as no value.
    - "toggle-all" (Ctrl+A) flipped each choice, so it unselected the ones
      already selected. It now selects them all, or clears them all when
      they're all selected.
    - A fuzzy filter that matches nothing leaves no visible choices, and Down
      then divides by zero (Up and Tab fail the same way).

    InquirerPy looks the actions up in ``kb_func_lookup`` on every key press,
    so replacing them on the instance is enough.
    """
    lookup = prompt.kb_func_lookup
    lookup["toggle-all-false"] = [{"func": lambda event: _set_all(prompt, False)}]
    lookup["toggle-all-true"] = [{"func": lambda event: _set_all(prompt, True)}]
    lookup["toggle-all"] = [{"func": lambda event: _toggle_all(prompt)}]
    for action in _CHOICE_ACTIONS:
        lookup[action] = [
            {**method, "func": _skip_when_empty(prompt, method["func"])}
            for method in lookup.get(action, [])
        ]


def _visible_choices(prompt):
    control = prompt.content_control
    filtered = getattr(control, "_filtered_choices", None)
    if filtered is None:
        return control.choices
    return [control.choices[choice["index"]] for choice in filtered]


def _set_all(prompt, value):
    if getattr(prompt, "_multiselect", True) is False:
        return
    for choice in _visible_choices(prompt):
        if not isinstance(choice["value"], Separator):
            choice["enabled"] = value


def _toggle_all(prompt):
    """Select every visible choice, or clear them when all are selected.

    InquirerPy flips each choice instead, so the ones already selected came
    out unselected.
    """
    choices = [
        choice
        for choice in _visible_choices(prompt)
        if not isinstance(choice["value"], Separator)
    ]
    _set_all(prompt, not all(choice["enabled"] for choice in choices))


def _skip_when_empty(prompt, func):
    @functools.wraps(func)
    def inner(event, *args):
        if prompt.content_control.choice_count == 0:
            return
        return func(event, *args)

    return inner


@wrapper
def input_prompt(*args, secret=False, **kwargs):
    factory = inquirer.secret if secret else inquirer.text
    prompt = factory(
        *args, mandatory=False, keybindings=keybindings.input, **kwargs
    )
    return prompt


@wrapper
def multiline_input_prompt(*args, **kwargs):
    prompt = inquirer.text(
        *args, mandatory=False, keybindings=keybindings.multiline, **kwargs
    )

    return prompt


@wrapper
def file_type(*args, **kwargs):
    return inquirer.filepath(*args, keybindings=keybindings.file, **kwargs)


@wrapper
def number_type(*args, **kwargs):
    return inquirer.number(*args, keybindings=keybindings.number, **kwargs)


@wrapper
def confirm_prompt(*args, **kwargs):
    return inquirer.confirm(*args, **kwargs)


def getType(input_type):
    if input_type == "checkbox":
        return checkbox
    elif input_type == "list":
        return getChecklistSelection
    elif input_type == "fuzzy":
        return getFuzzySelection

    elif input_type == "input":
        return input_prompt
    elif input_type == "multiline":
        return multiline_input_prompt
    elif input_type == "confirm":
        return confirm_prompt
    elif input_type == "filepath":
        return file_type
    elif input_type == "number":
        return number_type


def batchConverterHelper(ele, kwargs):
    ele_type = ele.pop("type")
    ele_type = "multiline" if ele.get("multiline") else ele_type
    ele_type = "fuzzy" if ele.get("fuzzy") else ele_type
    name = ele.pop("name")
    kwargs = kwargs or {}
    return name, getType(ele_type)(**kwargs, **ele)


def batchConverter(*args, **kwargs):
    outDict = {}
    outDict.update(list(map(lambda x: batchConverterHelper(x, kwargs), args)))
    return outDict


def escape_delay(application):
    application.ttimeoutlen = 0.1


def prompt_message(message):
    escape_delay(get_app())
    return message() if callable(message) else message


def prompt(message=""):
    """The same Esc handling for help pages and press-enter prompts."""
    interactive.require_console(message or "Press enter to return")
    keys = KeyBindings()
    keys.add("escape")(cancel)
    session = PromptSession(key_bindings=keys)
    return session.prompt(functools.partial(prompt_message, f"{message} [Esc: go back]"))


def handle_skip_helper(message):
    print(message)
    prompt("")
