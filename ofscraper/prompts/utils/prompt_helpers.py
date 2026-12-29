import inspect
import re

import pynumparser
from InquirerPy.base import Choice

import ofscraper.managers.manager as manager
import ofscraper.prompts.prompt_strings as prompt_strings
import ofscraper.prompts.promptConvert as promptConvert
import ofscraper.prompts.utils.model_helpers as modelHelpers
import ofscraper.utils.config.data as config_data
import ofscraper.utils.console as console
import ofscraper.utils.context.stdout as stdout
import ofscraper.utils.settings as settings
from ofscraper.prompts.promptConvert import prompt

_SEP = "=" * 60
_RULE = "-" * 60
_PRICE_DOCS_URL = "https://cloakedkeys.gitbook.io/ofsc/guides/using-the-scraper/batch-scraping-and-bot-actions/model-selection-sorting/price-filtering-sort"


def model_details(prompt_):
    selected = prompt_.content_control.selection["value"]
    console.get_other_console().print(
        inspect.cleandoc(
            f"""
        {_SEP}
        Name: [bold deep_sky_blue2]{selected.name}[/bold deep_sky_blue2]  |  ID: [bold deep_sky_blue2]{selected.id}[/bold deep_sky_blue2]
        Subscribed: [bold deep_sky_blue2]{selected.subscribed_string}[/bold deep_sky_blue2]  |  Renewed: [bold deep_sky_blue2]{selected.renewed_string}[/bold deep_sky_blue2]
        Expired: [bold deep_sky_blue2]{selected.expired_string}[/bold deep_sky_blue2]  |  Last seen: [bold deep_sky_blue2]{selected.last_seen_formatted}[/bold deep_sky_blue2]
        {_RULE}
        Original prices:
          Sub price:             [bold deep_sky_blue2]{selected.sub_price}[/bold deep_sky_blue2]  (current subscription)
          Regular price:         [bold deep_sky_blue2]{selected.regular_price}[/bold deep_sky_blue2]  (set by model)
          Claimable promo price: [bold deep_sky_blue2]{selected.lowest_promo_claim}[/bold deep_sky_blue2]  (lowest claimable promo)
          Any promo price:       [bold deep_sky_blue2]{selected.lowest_promo_all}[/bold deep_sky_blue2]  (lowest any promo)
        {_RULE}
        Final prices ([italic yellow]{_PRICE_DOCS_URL}[/italic yellow]):
          Current: [bold deep_sky_blue2]{selected.final_current_price}[/bold deep_sky_blue2]  (sub, lowest claimable promo, or regular)
          Promo:   [bold deep_sky_blue2]{selected.final_promo_price}[/bold deep_sky_blue2]  (lowest any promo or regular)
          Renewal: [bold deep_sky_blue2]{selected.final_renewal_price}[/bold deep_sky_blue2]  (lowest claimable promo or regular)
          Regular: [bold deep_sky_blue2]{selected.final_regular_price}[/bold deep_sky_blue2]  (regular price)
        {_SEP}
        Press Enter to return
        """
        )
    )
    prompt("")
    return prompt_


def _price_summary_lines(s):
    return (
        f"Final prices ([italic yellow]{_PRICE_DOCS_URL}[/italic yellow]):\n"
        f"  current_price: [bold deep_sky_blue2]{s.current_price or 'paid and free'}[/bold deep_sky_blue2]  (sub, lowest claimable promo, or regular)\n"
        f"  promo_price:   [bold deep_sky_blue2]{s.promo_price or 'paid and free'}[/bold deep_sky_blue2]  (lowest any promo or regular)\n"
        f"  regular_price: [bold deep_sky_blue2]{s.regular_price or 'paid and free'}[/bold deep_sky_blue2]  (regular price)\n"
        f"  renewal_price: [bold deep_sky_blue2]{s.renewal_price or 'paid and free'}[/bold deep_sky_blue2]  (lowest claimable promo or regular)"
    )


def price_info(prompt_):
    console.get_other_console().print(
        "\n".join(
            [
                _SEP,
                _price_summary_lines(settings.get_settings()),
                _SEP,
                "Press Enter to return",
            ]
        )
    )
    prompt("")
    return prompt_


def sort_info(prompt_):
    s = settings.get_settings()
    console.get_other_console().print(
        inspect.cleandoc(
            f"""
        {_SEP}
        Sort by:   [bold deep_sky_blue2]{s.sort}[/bold deep_sky_blue2]
        Direction: [bold deep_sky_blue2]{'desc' if s.desc else 'asc'}[/bold deep_sky_blue2]
        {_SEP}
        Press Enter to return
        """
        )
    )
    prompt("")
    return prompt_


def model_funct(prompt):
    while True:
        # _get_choices shows the filter menu, so keep stdout visible
        choices = _get_choices()
        if len(choices) == 0:
            console.get_other_console().print("Current filters returned zero models")
            continue
        with stdout.nostdout():
            selectedSet = set(
                map(
                    lambda x: re.search(r"^\s*[0-9]+: ([^ ]+)", x["name"]).group(1),
                    prompt.selected_choices or [],
                )
            )
            for model in choices:
                name = re.search(r"^\s*[0-9]+: ([^ ]+)", model.name).group(1)
                if name in selectedSet:
                    model.enabled = True
            prompt.content_control._raw_choices = choices
            prompt.content_control.choices = prompt.content_control._get_choices(
                prompt.content_control._raw_choices, prompt.content_control._default
            )
            prompt.content_control._format_choices()
            return prompt


def model_select_funct(prompt):
    toggle = promptConvert.getChecklistSelection(
        choices=[
            Choice(True, "Range Select"),
            Choice(False, "Range Deselect"),
        ]
    )

    # select new
    choices = _select_helper(prompt, toggle)
    prompt.content_control._raw_choices = choices
    prompt.content_control.choices = prompt.content_control._get_choices(
        prompt.content_control._raw_choices, prompt.content_control._default
    )
    prompt.content_control._format_choices()
    return prompt


def _select_helper(prompt, toggle=True):
    try:
        # number against the list that is on screen; _get_choices() would
        # send the user through the filter/sort menu again first
        choices = list(prompt.content_control._raw_choices)
        selectedSet = set(
            map(
                lambda x: re.search(r"^\s*[0-9]+: ([^ ]+)", x["name"]).group(1),
                prompt.selected_choices or [],
            )
        )

        changes = set(
            pynumparser.NumberSequence().parse(
                promptConvert.multiline_input_prompt(
                    message="Enter Num Sequences: ",
                    more_instruction="Example: 1-2,20-50 (inclusive)",
                )
            )
        )
        for model in choices:
            model.enabled = False
        if toggle:
            for count, model in enumerate(choices):
                name = re.search(r"^\s*[0-9]+: ([^ ]+)", model.name).group(1)
                if name in selectedSet or count + 1 in changes:
                    model.enabled = True
        elif not toggle:
            for count, model in enumerate(choices):
                name = re.search(r"^\s*[0-9]+: ([^ ]+)", model.name).group(1)
                if name in selectedSet and count + 1 not in changes:
                    model.enabled = True

    except Exception as E:
        raise E
    return choices


def _get_choices():
    models = manager.Manager.current_model_manager.get_models_from_prompt()
    return modelHelpers.model_selector_choices(models.values())


def user_list(model_str):
    model_list = re.split("(,|\n)", model_str)
    model_list = filter(lambda x: len(x) != 0, model_list)
    return model_list


def get_list_details(white=True):
    return (
        f"""
    {prompt_strings.LIST_PROMPT_INFO}
Default User Lists : {config_data.get_default_userlist() or 'No Default List Selected'}
    """
        if white
        else f"""{prompt_strings.LIST_PROMPT_INFO}
Default Black Lists : {config_data.get_default_blacklist() or 'No Default List Selected'}
    """
    )


def get_current_filters(prompt_):
    s = settings.get_settings()
    sub = "active" if s.sub_status else "expired" if s.sub_status is False else "expired and active"
    renew = "renew on" if s.renewal else "renew off" if s.renewal is False else "renew on/off"
    restricted = "restricted only" if s.restricted else "not restricted" if s.restricted is False else "restricted or not"
    promo = "promo on" if s.promo else "promo off" if s.promo is False else "promo off/on"
    all_promo = "all promo on" if s.all_promo else "all promo off" if s.all_promo is False else "all promo off/on"
    console.get_other_console().print(
        "\n".join(
            [
                _SEP,
                f"Subscription: [bold deep_sky_blue2]{sub}[/bold deep_sky_blue2]  |  Renew: [bold deep_sky_blue2]{renew}[/bold deep_sky_blue2]  |  Restricted: [bold deep_sky_blue2]{restricted}[/bold deep_sky_blue2]",
                f"User list:    [bold deep_sky_blue2]{s.userlist or 'none'}[/bold deep_sky_blue2]  |  Black list: [bold deep_sky_blue2]{s.blacklist or 'none'}[/bold deep_sky_blue2]",
                f"Promo:        [bold deep_sky_blue2]{promo}[/bold deep_sky_blue2]  |  All promo: [bold deep_sky_blue2]{all_promo}[/bold deep_sky_blue2]",
                f"Last seen:    [bold deep_sky_blue2]{s.last_seen}[/bold deep_sky_blue2]  |  Before: [bold deep_sky_blue2]{s.last_seen_before}[/bold deep_sky_blue2]  |  After: [bold deep_sky_blue2]{s.last_seen_after}[/bold deep_sky_blue2]",
                _RULE,
                _price_summary_lines(s),
                _RULE,
                f"Sort by: [bold deep_sky_blue2]{s.sort}[/bold deep_sky_blue2]  |  Direction: [bold deep_sky_blue2]{'desc' if s.desc else 'asc'}[/bold deep_sky_blue2]",
                _SEP,
                "Press Enter to return",
            ]
        )
    )
    prompt("")
    return prompt_
