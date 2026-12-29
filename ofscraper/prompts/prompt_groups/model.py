r"""

 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/

"""

import inspect
import re
from typing import Union

import arrow
from InquirerPy.base import Choice
from InquirerPy.separator import Separator

import ofscraper.prompts.prompt_strings as prompt_strings
import ofscraper.prompts.prompt_validators as prompt_validators
import ofscraper.prompts.promptConvert as promptClasses
import ofscraper.prompts.utils.model_helpers as modelHelpers
import ofscraper.prompts.utils.prompt_helpers as prompt_helpers
import ofscraper.utils.console as console_
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings

models = None


def ticked_values(prompt):
    """The values of the ticked choices in a multiselect list prompt."""
    return [
        choice["value"]
        for choice in prompt.content_control.choices
        if isinstance(choice, dict) and choice.get("enabled")
    ]


def username_scorer(needle, row):
    """Search the creator picker by username only, as one piece of text.

    InquirerPy's fuzzy match took the letters anywhere in the row, in order,
    so "mee" matched an "m" in one name plus the "e"s of "subscribed date".
    Returns (score, indices of the matched characters), or indices None for
    no match. Names that match earlier come first.
    """
    needle = needle.strip().lower()
    if not needle:
        return 0, []
    name = re.search(r"^\s*[0-9]+: ([^ ]+)", row)
    start = name.group(1).lower().find(needle) if name else -1
    if start < 0:
        return float("-inf"), None
    first = name.start(1) + start
    return -start, list(range(first, first + len(needle)))


def model_selector(
    models: Union[dict | list], existing_models, on_cancel=None
) -> bool:
    """The creator picker. ``on_cancel`` gets the creators ticked when Esc
    leaves it."""
    choices = modelHelpers.model_selector_choices(models)
    selectedSet = set(map(lambda x: x.name, existing_models))
    for model in choices:
        name = re.search(r"^\s*[0-9]+: ([^ ]+)", model.name).group(1)
        if name in selectedSet:
            model.enabled = True

    p = promptClasses.getFuzzySelection(
        choices=choices,
        scorer=username_scorer,
        transformer=lambda result: ",".join(map(lambda x: x.split()[1], result)),
        multiselect=True,
        more_instruction=prompt_strings.MODEL_SELECT,
        long_message=prompt_strings.MODEL_FUZZY,
        altx=prompt_helpers.model_funct,
        altd=prompt_helpers.model_details,
        validate=prompt_validators.emptyListValidator(),
        additional_keys={"Alt-B": prompt_helpers.model_select_funct},
        prompt="Filter: ",
        message="Which models do you want to scrape\n:",
        info=True,
        on_cancel=(
            (lambda prompt: on_cancel(ticked_values(prompt))) if on_cancel else None
        ),
    )

    return p


_MODEL_FILTER_LABELS = {
    "Filter model list by subscription properties": "Filter by subscription (active/renewal/restricted)",
    "Filter model list by account activity": "Filter by activity (last seen)",
    "Filter model list based on promotion status": "Filter by promotions / free trial",
    "Filter model list based on status of prices": "Filter by price",
    "Change sorting of model list": "Change sorting",
    "Change to a different userlist/blacklist [May require rescan]": "Change userlist/blacklist (may rescan)",
    "Reset all filters": "Reset all filters",
    "Clear blacklist and switch to the 'main' userlist [May require rescan]": "Reset to 'main' list (may rescan)",
    "Rescan userlist": "Rescan userlist",
    "Go Back to model lists": "Back to model list",
}


def decide_filters_menu() -> int:
    name = "modelList"
    model_prompt_map = of_env.getattr("modelPrompt")
    modelChoice = [
        Choice(value=key, name=_MODEL_FILTER_LABELS.get(key, key))
        for key in model_prompt_map
    ]
    modelChoice.insert(4, Separator())
    modelChoice.insert(7, Separator())
    modelChoice.insert(11, Separator())
    questions = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": name,
                "message": "Model list filters & sorting",
                "choices": modelChoice,
            }
        ],
        altd=prompt_helpers.get_current_filters,
        more_instructions=prompt_strings.FILTER_DETAILS,
    )

    return model_prompt_map.get(questions[name])


def modify_subtype_prompt(args):
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "renewal",
                "default": (
                    True
                    if settings.get_settings().renewal
                    else False if settings.get_settings().renewal is False else None
                ),
                "message": "Filter account by whether it has a renewal date",
                "choices": [
                    Choice(True, "Renewal On"),
                    Choice(False, "Renewal Off"),
                    Choice(None, "Both"),
                ],
            },
            {
                "type": "list",
                "name": "expire",
                "default": (
                    True
                    if settings.get_settings().sub_status
                    else False if settings.get_settings().sub_status is False else None
                ),
                "message": "Filter accounts based on access to content via a subscription",
                "choices": [
                    Choice(True, "Active Only"),
                    Choice(False, "Expired Only"),
                    Choice(None, "Both"),
                ],
            },
            {
                "type": "list",
                "name": "restricted",
                "default": {True: "only", False: "skip"}.get(
                    settings.get_settings().restricted, "any"
                ),
                "message": "Filter accounts by whether you've restricted them on OnlyFans",
                "choices": [
                    Choice("only", "Restricted Only"),
                    Choice("skip", "Not Restricted"),
                    Choice("any", "Both"),
                ],
            },
        ]
    )

    args.renewal = answer["renewal"]
    args.sub_status = answer["expire"]
    args.restricted = answer["restricted"]
    return args


def modify_active_prompt(args):
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "last-seen",
                "default": settings.get_settings().last_seen,
                "message": "Filter by whether 'last seen' is visible",
                "choices": [
                    Choice(True, "Last seen is present"),
                    Choice(False, "Last seen is hidden"),
                    Choice(None, "Both"),
                ],
            },
            {
                "type": "input",
                "name": "last-seen-after",
                "message": "Filter accounts by last seen being after the given date",
                "option_instruction": """enter 0 to disable this filter
                Otherwise must be in date format
                """,
                "validate": prompt_validators.datevalidator(),
                "filter": lambda x: arrow.get(x or 0).float_timestamp,
                "default": (
                    arrow.get(settings.get_settings().last_seen_after).format(
                        of_env.getattr("PROMPT_DATE_FORMAT")
                    )
                    if settings.get_settings().last_seen_after
                    else ""
                ),
            },
            {
                "type": "input",
                "name": "last-seen-before",
                "message": "Filter accounts by last seen being before the given date",
                "option_instruction": """enter 0 to disable this filter
                Otherwise must be in date format""",
                "validate": prompt_validators.datevalidator(),
                "filter": lambda x: arrow.get(x or 0).float_timestamp,
                "default": (
                    arrow.get(settings.get_settings().last_seen_before).format(
                        of_env.getattr("PROMPT_DATE_FORMAT")
                    )
                    if settings.get_settings().last_seen_before
                    else ""
                ),
            },
        ],
        more_instructions=(
            "--last-seen filters by visibility of the 'last seen' value; "
            "--last-seen-after/--last-seen-before use the current time when 'last seen' is hidden."
        ),
    )

    args.last_seen = answer["last-seen"]
    args.last_seen_after = (
        answer["last-seen-after"] if answer["last-seen-after"] != 0 else None
    )
    args.last_seen_before = (
        answer["last-seen-before"] if answer["last-seen-before"] != 0 else None
    )
    return args


def modify_promo_prompt(args):
    console = console_.get_other_console()
    answer = {}
    if (
        args.current_price is not None
        or args.promo_price is not None
        or args.regular_price is not None
    ):
        console.print(
            inspect.cleandoc(
                """
                      [bold yellow]Please consider disabling price filters
                      or changing 'free trial' to 'Any Account' to prevent filtering model list to zero[/bold yellow]"""
            )
        )

    free_trial = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "free-trial",
                "default": (
                    True
                    if settings.get_settings().free_trial is True
                    else False if settings.get_settings().free_trial is False else None
                ),
                "message": "Filter by free trial status",
                "choices": [
                    Choice(True, "Free Trial only"),
                    Choice(False, "Paid and always free accounts"),
                    Choice(None, "Any Account"),
                ],
            },
        ]
    )
    if free_trial["free-trial"]:
        console.print(
            "[bold yellow]Setting both promo types to false is not allowed while 'Free Trial' is True.[/bold yellow]"
        )
        promo = promptClasses.batchConverter(
            *[
                {
                    "type": "list",
                    "name": "promo",
                    "message": "Which kind of promo(s) do you want to enable?",
                    "default": (
                        True
                        if settings.get_settings().promo
                        else False if settings.get_settings().promo is False else None
                    ),
                    "choices": [
                        Choice({"all_promo": True, "promo": True}, "Any Promo"),
                        Choice(
                            {"all_promo": None, "promo": True}, "Claimable Promo Only"
                        ),
                    ],
                },
            ]
        )["promo"]
    else:
        console.print(
            "[bold yellow]Free Trial is not True, so any promo status is allowed.[/bold yellow]"
        )

        promo_type = promptClasses.batchConverter(
            *[
                {
                    "type": "list",
                    "name": "promo",
                    "message": "Which promo type do you want to change?",
                    "choices": [
                        Choice("all_promo", "Any Promotions"),
                        Choice("promo", "Claimable Promotions"),
                    ],
                },
            ]
        )["promo"]
        promo = promptClasses.batchConverter(
            *[
                {
                    "type": "list",
                    "name": promo_type,
                    "message": f"Filter by {'Any Promotions' if promo_type == 'all_promo' else 'Claimable Promotions'}",
                    "default": (
                        True
                        if settings.get_settings()[promo_type]
                        else (
                            False
                            if settings.get_settings()[promo_type] is False
                            else None
                        )
                    ),
                    "choices": [
                        Choice(True, "Promotions Only"),
                        Choice(False, "No Promotions"),
                        Choice(None, "Both"),
                    ],
                },
            ]
        )

    answer.update(free_trial)
    args.free_trial = answer["free-trial"]
    args.update(promo)

    return args


def modify_prices_prompt(args):
    console = console_.get_other_console()
    if args.free_trial:
        console.print(
            "[bold yellow]Free trial is True: set Regular Price to Paid/Both "
            "and Current or Promo Price to Free/Both to avoid an empty list.[/bold yellow]"
        )
    elif args.free_trial is False:
        console.print(
            "[bold yellow]Free trial is False: set Regular Price to Free/Both, "
            "or Current and Promo Price to Paid/Both, to avoid an empty list.[/bold yellow]"
        )
    price_type = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "price",
                "message": "Which price do you want to modify?",
                "default": None,
                "choices": [
                    Choice("current_price", "Current Price"),
                    Choice("regular_price", "Regular Price"),
                    Choice("promo_price", "Promo Price"),
                    Choice("renewal_price", "Renewal Price"),
                ],
            },
        ],
        altd=prompt_helpers.price_info,
        more_instruction=prompt_strings.PRICE_DETAILS,
    )

    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "price",
                "message": f"Filter accounts by {price_type['price'].title().replace('_', ' ')}",
                "default": args[price_type["price"]],
                "choices": [
                    Choice("paid", "Paid Only"),
                    Choice("free", "Free Only"),
                    Choice(None, "Both"),
                ],
            },
        ],
        altd=prompt_helpers.price_info,
        more_instruction=prompt_strings.PRICE_DETAILS,
    )
    args[price_type["price"]] = answer["price"]
    return args


def modify_sort_prompt(args):
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": "type",
                "message": "Sort accounts by:",
                "default": args.sort,
                "choices": [
                    Choice("name", "Name"),
                    Choice("subscribed", "Subscribed Date"),
                    Choice("expired", "Expiration Date"),
                    Choice("last-seen", "Last Seen"),
                    Choice("current-price", "Current Price"),
                    Choice("promo-price", "Promotional Price"),
                    Choice("regular-price", "Regular Price"),
                    Choice("renewal-price", "Renewal Price"),
                ],
            },
            {
                "type": "list",
                "name": "order",
                "message": "Sort Direction",
                "choices": [
                    Choice(True, "Ascending"),
                    Choice(False, "Descending"),
                ],
                "default": args.desc is False,
            },
        ],
        altd=prompt_helpers.sort_info,
        more_instruction=prompt_strings.SORT_DETAILS,
    )

    args.sort = answer["type"]
    args.desc = answer["order"] is False
    return args


def modify_list_prompt(args):
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "input",
                "name": "user_list",
                "message": "Change User List",
                "default": ",".join(args.userlist or []),
                "multiline": True,
                "filter": lambda x: prompt_helpers.user_list(x),
                "option_instruction": prompt_helpers.get_list_details(True),
            },
            {
                "type": "input",
                "name": "black_list",
                "message": "Change Black List",
                "default": ",".join(args.blacklist or []),
                "multiline": True,
                "filter": lambda x: prompt_helpers.user_list(x),
                "option_instruction": prompt_helpers.get_list_details(False),
            },
        ],
    )
    args.userlist = list(answer["user_list"])
    args.blacklist = list(answer["black_list"])
    return args


def reset_username_prompt() -> bool:
    name = "reset username"
    answer = promptClasses.batchConverter(
        *[
            {
                "type": "list",
                "name": name,
                "message": "Reset username info?",
                "choices": [
                    Choice(None, "Print Selection"),
                    Separator(),
                    Choice("Selection", "Update selection"),
                    Choice("Selection_Strict", "Update selection (no fetch)"),
                    Choice("No", "No"),
                ],
                "default": "No",
            }
        ]
    )

    return answer[name]
