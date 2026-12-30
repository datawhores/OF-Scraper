import asyncio
import logging

import ofscraper.classes.of.models as models
import ofscraper.data.api.me as me
import ofscraper.data.api.subscriptions.individual as individual
import ofscraper.data.api.subscriptions.lists as lists
import ofscraper.data.api.subscriptions.subscriptions as subscriptions
import ofscraper.prompts.prompts as prompts
import ofscraper.sites as sites
import ofscraper.utils.me as me_util
import ofscraper.utils.settings as settings
import ofscraper.utils.username_match as username_match
from ofscraper.sites.fansly import scrape as fansly_scrape
from ofscraper.utils.live.updater import activity


async def get_models(all_main_models: bool = False) -> list:
    """
    Get user's subscriptions. Can be forced to fetch all models.
    """
    activity.update_task(description="Getting subscriptions")
    parsed_subscriptions = []

    if sites.is_fansly():
        found = await fansly_scrape.get_models(settings.get_settings().usernames, lists=True)
        return list(map(lambda x: models.Model(x), found))

    # if the anon flag is on force individual
    if settings.get_settings().anon:
        parsed_subscriptions = await get_via_individual()
    else:
        # actions for if anon flag is falses
        count = get_sub_count()
        if all_main_models:
            parsed_subscriptions = await get_via_main_list(count)
        # --- Existing logic for when all_main_models is False ---
        elif not bool(settings.get_settings().usernames):
            parsed_subscriptions = await get_via_list(count)
        elif "ALL" in settings.get_settings().usernames:
            parsed_subscriptions = await get_via_list(count)
        elif settings.get_settings().username_search == "individual":
            parsed_subscriptions = await get_via_individual()
        elif settings.get_settings().username_search == "list":
            parsed_subscriptions = await get_via_list(count)
        elif (sum(count) // 12) >= len(settings.get_settings().usernames):
            parsed_subscriptions = await get_via_individual()
        else:
            parsed_subscriptions = await get_via_list(count)

    # Log the final list of all retrieved usernames
    logging.getLogger("shared").debug(
        f"Final retrieved models ({len(parsed_subscriptions)}): {[model.name for model in parsed_subscriptions]}"
    )

    return parsed_subscriptions


async def get_via_main_list(count):
    out = []
    expected = sum(c for c in (count or ()) if isinstance(c, int) and c > 0)
    subscriptions.begin_progress(expected)
    try:
        active_subscriptions, expired_subscriptions = await asyncio.gather(
            subscriptions.get_all_subscriptions(count[0]),
            subscriptions.get_all_subscriptions(count[1], account="expired"),
        )
    finally:
        subscriptions.end_progress()
    out.extend(active_subscriptions)
    out.extend(expired_subscriptions)
    return await _exclude_list_members([models.Model(row) for row in out])


async def _exclude_list_members(found):
    # --anon has no login to read the lists with
    if settings.get_settings().anon:
        return found
    excluded = {str(user_id) for user_id in await lists.get_blacklist()}
    return [model for model in found if str(model.id) not in excluded]


async def get_via_list(count):
    out = []
    expected = 0
    if count and len(count) >= 2:
        if subscriptions.is_subscription_list_enabled("active") and isinstance(count[0], int):
            expected += max(0, count[0])
        if subscriptions.is_subscription_list_enabled("expired") and isinstance(count[1], int):
            expected += max(0, count[1])
    subscriptions.begin_progress(expected)
    try:
        active_subscriptions, expired_subscriptions, other_subscriptions = await asyncio.gather(
            subscriptions.get_subscriptions(count[0]),
            subscriptions.get_subscriptions(count[1], account="expired"),
            lists.get_otherlist(),
        )
    finally:
        subscriptions.end_progress()
    if count and len(count) >= 2:
        mismatches = []
        if (
            subscriptions.is_subscription_list_enabled("active")
            and len(active_subscriptions) != count[0]
        ):
            mismatches.append(f"{len(active_subscriptions)}/{count[0]} active")
        if (
            subscriptions.is_subscription_list_enabled("expired")
            and len(expired_subscriptions) != count[1]
        ):
            mismatches.append(f"{len(expired_subscriptions)}/{count[1]} expired")
        if mismatches:
            logging.getLogger("shared").info(
                "OF subscription counts may include deactivated accounts "
                f"(listed vs reported: {', '.join(mismatches)})"
            )

    out.extend(active_subscriptions)
    out.extend(expired_subscriptions)
    out.extend(other_subscriptions)
    models_objects = list(map(lambda x: models.Model(x), out))
    # -u names the list doesn't have, such as a creator's old name, are
    # looked up one by one (#662). One already listed gets the name instead.
    usernames = settings.get_settings().usernames
    if usernames and "ALL" not in usernames:
        _, missing = username_match.select_models(models_objects, usernames)
        if missing:
            listed = {m.id: m.model for m in models_objects}
            for ele in await individual.get_subscription(missing):
                if ele["id"] in listed:
                    listed[ele["id"]]["looked_up_as"] = ele["looked_up_as"]
                else:
                    models_objects.append(models.Model(ele))
    return await _exclude_list_members(models_objects)


async def get_via_individual():
    out = await individual.get_subscription()
    models_objects = list(map(lambda x: models.Model(x), out))

    if len(models_objects) == 0:
        # Log a warning instead of raising an Exception that kills the script
        logging.getLogger("shared").warning(
            "[bold red]No valid models found for the provided usernames. Skipping...[/bold red]"
        )
        return []
    models_objects = await _exclude_list_members(models_objects)
    for model in models_objects:
        logging.getLogger("shared").debug(f"Resolved target: [bold]{model.name}[/bold] (ID: {model.id})")
    return models_objects


def get_selected_model(
    parsed_subscriptions: list, existing_models: list, on_cancel=None
) -> tuple:
    """
    Prints user's subscriptions to console and accepts input from user corresponding
    to the model(s) whose content they would like to scrape. ``on_cancel`` gets
    the models ticked when Esc leaves the picker.
    """
    return prompts.model_selector(
        parsed_subscriptions, existing_models, on_cancel=on_cancel
    )


def get_sub_count():
    name, username = me_util.parse_user()
    subscribe_count = me.parse_subscriber_count()
    me_util.print_user(name, username)
    return subscribe_count
