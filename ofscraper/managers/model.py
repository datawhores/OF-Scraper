import logging
from typing import Dict, Iterable, List, Optional, Set, Union

import ofscraper.data.models.utils.retriver as retriver
import ofscraper.filters.models.date as date_
import ofscraper.filters.models.flags as flags
import ofscraper.filters.models.other as other
import ofscraper.filters.models.price as price
import ofscraper.filters.models.sort as sort
import ofscraper.filters.models.subtype as subtype
import ofscraper.main.close.exit_status as exit_status
import ofscraper.prompts.prompts as prompts
import ofscraper.utils.console as console
import ofscraper.utils.interactive as interactive
import ofscraper.utils.live.screens as progress_utils
import ofscraper.utils.live.updater as progress_updater
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
import ofscraper.utils.username_match as username_match
from ofscraper.classes.of.models import Model
from ofscraper.managers.utils.state import EActivity, StateManager, string_to_activity
from ofscraper.prompts.cancel import cancel_scope
from ofscraper.utils.args.mutators.user import resetUserFilters
from ofscraper.utils.context.run_async import run
from ofscraper.utils.markup import escape_text

log = logging.getLogger("shared")


class NoCreatorsFound(Exception):
    """The scan found no creators, and no one can be asked to rescan."""


class ModelManager:
    """
    Manages fetching, filtering, and caching of user Model objects.
    Delegates all processing state to a StateManager instance.
    """

    FILTER_ATTRIBUTES = (
        "promo_price_min",
        "promo_price_max",
        "regular_price_min",
        "regular_price_max",
        "current_price_min",
        "current_price_max",
        "renewal_price_min",
        "renewal_price_max",
        "last_seen_before",
        "last_seen_after",
        "expired_before",
        "expired_after",
        "subscribed_before",
        "subscribed_after",
        "userlist",
        "blacklist",
        "current_price",
        "renewal_price",
        "regular_price",
        "promo_price",
        "last_seen",
        "free_trial",
        "promo",
        "all_promo",
        "sub_status",
        "renewal",
        "restricted",
    )

    # on/off flags (--promo-only/--promo-skip and so on): False is a filter too
    TRISTATE_FILTERS = (
        "last_seen", "free_trial", "promo", "all_promo", "sub_status", "renewal", "restricted",
    )

    @staticmethod
    def built_in_lists(*kinds) -> set:
        """The --user-list names of the built-in lists of these kinds
        (``RESERVED``, ``ACTIVE``, ``EXPIRED``), as of_env sets them."""
        return {
            str(of_env.getattr(f"OFSCRAPER_{kind}_LIST{alt}")).lower()
            for kind in kinds
            for alt in ("", "_ALT")
        }

    @staticmethod
    def user_lists(s=None) -> set:
        """The --user-list names, lowercase."""
        s = s or settings.get_settings()
        return {str(x).strip().lower() for x in (getattr(s, "userlist", None) or []) if str(x).strip()}

    @classmethod
    def has_list_filters(cls, s=None) -> bool:
        """True when --user-list names more than all or active subscriptions,
        or --black-list is set."""
        s = s or settings.get_settings()
        return bool(cls.user_lists(s) - cls.built_in_lists("RESERVED", "ACTIVE")) or any(
            str(x).strip() for x in (getattr(s, "blacklist", None) or [])
        )

    # =========================================================================
    # 1. INITIALIZATION & BASE DATA ACCESS
    # =========================================================================

    def __init__(self, state_manager: StateManager = None) -> None:
        self.state: "StateManager" = state_manager or StateManager()
        self._all_subs_dict: Dict[str, "Model"] = {}
        self._last_fetched: Optional[List["Model"]] = None
        # creators ticked when Esc left the picker; they stand in for the last
        # selection until a run queues one
        self._ticked_on_cancel: List[str] = []
        # the creators picked on a daemon's first pass. With --refresh-users
        # each later pass matches them by name against the list it read again
        self._daemon_picked: List[str] = []

    @property
    def all_subs(self) -> List["Model"]:
        """Returns a list of all models currently held in the manager."""
        return list(self._all_subs_dict.values())

    @property
    def num_models(self) -> int:
        """Returns the total number of models held."""
        return len(self.all_subs)

    def get_model(self, username: str) -> Optional["Model"]:
        """Gets a model object from the global cache by username."""
        return self._all_subs_dict.get(username)

    def get_models(self, usernames: Set[str]) -> Dict[str, "Model"]:
        """Gets a dictionary of model objects for a given set of usernames."""
        return {
            name: self._all_subs_dict[name]
            for name in usernames
            if name in self._all_subs_dict
        }

    # =========================================================================
    # 2. PRIMARY ORCHESTRATORS (The Main Entry Points)
    # =========================================================================

    def prepare_scraper_activity(self) -> List["Model"]:
        """
        THE MAIN HIGHWAY ORCHESTRATOR:
        This is the main entry point for standard scraping operations.
        It orchestrates the Load -> Select/Prompt -> Queue pipeline.
        """
        # --- Step 1: Normalize Input ---
        actions = list(settings.get_settings().actions or [])
        if settings.get_settings().command == "metadata":
            actions.append("metadata")

        activities_to_process = self._get_activities(actions)
        final_selection = []

        # Load all base data into memory first (or force refresh when --refresh-users is set)
        self._load_subs_for_pass(log_refresh=True)

        # --- Step 2: Select Models Based on Mode ---
        if settings.get_args().daemon:
            # DAEMON MODE: Silent, no prompts.
            log.info("Daemon mode active. Calling select_models to get model list.")
            # an empty scan skips this pass; without this the empty list would
            # open the filter menu (#286)
            if self._all_subs_dict:
                final_selection = self._select_models_scraper()
        else:
            # INTERACTIVE MODE: Check if we have a leftover queue from a previous
            # run, or creators ticked before Esc left the picker
            existing_queued_users = [x.name for x in self._previous_selection()]
            requires_new_selection = True
            # "Yes Update Selection" opens the picker with nothing checked
            keep_previous = True

            if existing_queued_users and not self._refresh_users():
                prompt_choice = None
                while not prompt_choice:
                    prompt_choice = prompts.reset_username_prompt()
                    if prompt_choice == "No":
                        requires_new_selection = False
                    elif prompt_choice in {"Selection", "Selection_Strict"}:
                        settings.resetUserSelect()
                        keep_previous = False
                        if prompt_choice == "Selection":
                            self._fetch_all_subs(force_refetch=True)
                    else:
                        console.get_console().print(existing_queued_users)
                        prompts.press_enter_to_continue()

            if requires_new_selection:
                # Get a fresh selection. This leads down to the UI Menu.
                final_selection = self._select_models_scraper(
                    keep_previous=keep_previous
                )
            else:
                log.info(
                    f"Re-using the previous selection of {len(existing_queued_users)} models."
                )
                final_selection = self._previous_selection()

        # --- Step 3: Reset and Queue the Selection for All Specified Activities---
        # the queue now holds the selection, so the ticked list isn't needed
        self._ticked_on_cancel = []
        self.clear_scrape_queues()
        log.debug(
            f"Final selection contains {len(final_selection)} models. Queuing for all activities."
        )
        for act in activities_to_process:
            self.state.set_queue(act, [model.name for model in final_selection])

        return final_selection

    def select_models(self) -> List["Model"]:
        """The usual creator questions (filters, then the picker), without
        queueing anyone. The check table opened from the Action Menu (#425)
        uses it."""
        self._load_subs_for_pass()
        return self._select_models_scraper()

    @run
    async def add_models(
        self, usernames: List[str], activity: Union[EActivity, str]
    ) -> List[str]:
        """
        THE DIRECT INJECTION HIGHWAY:
        Used primarily by 'Check' modes and specific automated actions.
        It bypasses menus and filters entirely. It takes the provided usernames/IDs,
        fetches their data if missing, and forces them straight into the processing queue.
        """
        with progress_utils.TemporaryTaskState(
            progress_updater.activity, ["main", "overall", "user"]
        ):
            if not isinstance(usernames, list):
                usernames = [usernames]

            placeholder_prefix = of_env.getattr("DELETED_MODEL_PLACEHOLDER")
            username_set = set(usernames)

            new_usernames_to_fetch = set()
            placeholder_usernames = set()

            for name in username_set:
                if name in self._all_subs_dict:
                    continue
                if placeholder_prefix and name.startswith(placeholder_prefix):
                    placeholder_usernames.add(name)
                else:
                    new_usernames_to_fetch.add(name)

            if new_usernames_to_fetch:
                log.info(
                    f"Attempting to fetch new model data for: {list(new_usernames_to_fetch)}"
                )
                args = settings.get_args()
                original_usernames = args.usernames or []
                args.usernames = list(new_usernames_to_fetch)
                settings.update_args(args)
                try:
                    fetched_models = await retriver.get_models()
                finally:
                    args.usernames = original_usernames
                    settings.update_args(args)
                if fetched_models:
                    self._update_all_subs(fetched_models)

            if placeholder_usernames:
                log.info(
                    f"Creating placeholder models for: {', '.join(placeholder_usernames)}"
                )
                placeholder_models = [
                    Model({"username": name, "id": name})
                    for name in placeholder_usernames
                ]
                self._update_all_subs(placeholder_models)

            successfully_added = [
                name for name in username_set if name in self._all_subs_dict
            ]

            if successfully_added:
                activity = self._get_activity(activity)
                self.state.add_to_queue(activity, successfully_added)

            return successfully_added

    @run
    async def sync_models(
        self,
        all_main_models: bool = False,
    ) -> None:
        """
        Forces a background sync of models from the API without interacting with queues.
        """
        fetched_models = await retriver.get_models(
            all_main_models=all_main_models,
        )

        if fetched_models:
            self._update_all_subs(fetched_models)
            log.info(f"Synchronization complete. Updated {len(fetched_models)} models.")
        else:
            log.info("Synchronization complete. No new models found.")

    # =========================================================================
    # 3. INTERACTIVE UI & FILTERING
    # =========================================================================

    def filter_models(self, models: List["Model"]) -> List["Model"]:
        """Filter an explicit list of Model objects using active criteria without mutating self._all_subs_dict."""
        if not models:
            return []
        temp = ModelManager()
        temp._update_all_subs(list(models))
        return list(temp._filtered_models().values())

    @classmethod
    def has_active_filters(cls, s=None, lists=True) -> bool:
        """True when non-default userlist, blacklist, or model filters are
        configured; without ``lists``, only model filters count."""
        s = s or settings.get_settings()
        if lists and cls.has_list_filters(s):
            return True
        for attr in cls.FILTER_ATTRIBUTES:
            if attr in ("userlist", "blacklist"):
                continue
            if cls._filter_is_set(attr, getattr(s, attr, None)):
                return True
        return False

    @classmethod
    def _filter_is_set(cls, attr, value) -> bool:
        """True when ``value`` applies the filter ``attr``. A price bound of 0
        and an on/off flag set to False both count; ``0 == False``, so this
        checks identity and emptiness rather than membership in a falsy tuple."""
        if value is None:
            return False
        if attr in cls.TRISTATE_FILTERS:
            return True
        if value is False:
            return False
        if isinstance(value, (str, list, tuple, set, dict)):
            return len(value) > 0
        return True

    def _select_models_scraper(self, keep_previous: bool = True) -> List["Model"]:
        """
        SCRAPER-MODE ROUTER:
        Internal selection logic called exclusively by 'prepare_scraper_activity'
        for main scraper operations.

        This method handles the decision tree for standard scraper runs:
        1. CLI Arguments: If '--username' is provided, it filters the current cache for matches.
        2. Daemon Mode: If running in the background, it uses previous or provided selections.
        3. Interactive Prompt: If no explicit instructions exist, it launches the UI menu
           via 'retriver.get_selected_model'.

        Note: This is NOT used by 'add_models' (Check modes), which injects targets directly.

        ``keep_previous=False`` opens the picker without the previous run's
        creators checked. The queue itself is only replaced once the new
        selection is made.
        """
        usernames = settings.get_settings().usernames or []
        is_daemon = settings.get_settings().daemon

        # Guard Clause 1: Daemon mode with a specific list of users. The same
        # filters as an interactive run, but no prompt if they remove everyone (#285)
        if is_daemon and usernames:
            filtered_models = self._filtered_models()
            if "ALL" in usernames:
                if not filtered_models:
                    log.warning("The filters removed every creator, so none were selected.")
                return list(filtered_models.values())
            return self._select_by_usernames(
                filtered_models.values(), usernames, filtered=True
            )

        # --refresh-users without -u: the first pass opens the picker like any
        # daemon run, and later passes match the creators picked there by name
        # against the list this pass read again. A picked creator the list or
        # the filters leave out is skipped this pass only.
        if is_daemon and self._refresh_users() and self._daemon_picked:
            filtered_models = self._filtered_models()
            picked = [
                filtered_models[n] for n in self._daemon_picked if n in filtered_models
            ]
            if not picked:
                log.warning(
                    "None of the creators picked on the first pass are in the "
                    "refreshed creator list, so none were selected this pass."
                )
            return picked

        # Guard Clause 2: Daemon mode with an existing selection and no new instructions.
        existing_selection = self.get_scrape_selected_models()
        if is_daemon and existing_selection and not usernames:
            return list(existing_selection)

        # Nothing was loaded (e.g. -u named an unknown creator and the user
        # declined to rescan): don't trap them in the filter menu claiming
        # filters removed everyone.
        if not self._all_subs_dict:
            if usernames and "ALL" not in usernames:
                return self._select_by_usernames([], usernames, filtered=False)
            return []

        # Apply standard filters to the raw list before making decisions
        filtered_models = self._filter_and_prompt_for_selection()
        if not filtered_models:
            return []

        if "ALL" in usernames:
            return list(filtered_models.values())

        # This handles interactive mode when a specific username list is provided via CLI.
        if not is_daemon and usernames:
            return self._select_by_usernames(
                filtered_models.values(), usernames, filtered=True
            )

        # FINAL CASE: We must prompt for a selection.
        # This is where the interactive terminal UI menu is actually launched.
        selected = retriver.get_selected_model(
            list(filtered_models.values()),
            self._previous_selection() if keep_previous else [],
            on_cancel=self._remember_ticked,
        )
        self._ticked_on_cancel = []
        if is_daemon:
            self._daemon_picked = [m.name for m in selected or []]
        return selected

    def _previous_selection(self) -> List["Model"]:
        """What answering "No" to reselecting uses, and what the picker opens
        with ticked: the creators ticked when Esc last left the picker, else
        the last queued selection."""
        if self._ticked_on_cancel:
            models = self.get_models(self._ticked_on_cancel)
            return [models[n] for n in self._ticked_on_cancel if n in models]
        return list(self.get_scrape_selected_models())

    def _remember_ticked(self, models) -> None:
        """Esc left the picker: keep what was ticked, so it isn't lost. With
        nothing ticked the previous selection stays."""
        names = [m.name for m in models]
        if names:
            self._ticked_on_cancel = names
            log.info(
                f"Left the creator picker with {len(names)} ticked; they're kept"
                f" as the selection: {', '.join(names)}"
            )

    def _select_by_usernames(self, models, usernames, filtered=False) -> List["Model"]:
        """
        Models named by -u (username in any case, or account id).
        ``filtered`` says whether the filters (and --excluded-username) already ran.
        """
        selected, unmatched = username_match.select_models(list(models), usernames)
        if unmatched:
            reason = (
                "The name or id wasn't found, or a filter or --excluded-username removed it."
                if filtered
                else "No creator has that name or id."
            )
            log.warning(f"Not selected: {', '.join(map(str, unmatched))}. {reason}")
            # a name no creator has is a command-line mistake; one a filter
            # or --excluded-username removed was left out on purpose
            _, missing = username_match.select_models(self.all_subs, unmatched)
            if missing:
                exit_status.record(exit_status.USAGE)
        return selected

    def _filter_and_prompt_for_selection(self):
        """
        Applies active filters (like price, active status) to the loaded list.
        If the filters are too strict and remove everyone, it forces the user
        to adjust the filters before proceeding.
        """
        while True:
            if not self.all_subs:
                return {}
            filtered_models = self._filtered_models()
            if filtered_models:
                return filtered_models
            console.get_console().print(
                "[bold red]You have filtered the user list to zero.[/bold red]"
            )
            self.setfilter()

    def _filtered_models(self) -> Dict[str, "Model"]:
        """The models left after the filters, sorted, by name. Never prompts."""
        sorted_models = sort.sort_models_helper(self._apply_filters())
        return {model.name: self._all_subs_dict[model.name] for model in sorted_models}

    def setfilter(self):
        """Displays the interactive menu to modify filters."""
        prompt_actions = {
            "sort": prompts.modify_sort_prompt,
            "subtype": prompts.modify_subtype_prompt,
            "promo": prompts.modify_promo_prompt,
            "active": prompts.modify_active_prompt,
            "price": prompts.modify_prices_prompt,
            "list": prompts.modify_list_prompt,
        }
        while True:
            self._print_filter_settings()
            choice = prompts.decide_filters_menu()
            with cancel_scope():
                try:
                    if choice == "model_list":
                        break
                    original_args = settings.get_args()
                    new_args = settings.get_args(copy=True)

                    if choice in prompt_actions:
                        new_args = prompt_actions[choice](new_args)
                    elif choice == "reset_filters":
                        # reset the copy, or the list check below compares
                        # the live args with themselves and never re-fetches
                        new_args = resetUserFilters(new_args)
                    elif choice == "reset_list":
                        new_args.userlist = ["main"]
                        new_args.blacklist = [""]
                    elif choice == "rescan":
                        self._fetch_all_subs(force_refetch=True, reset=True)

                    if new_args:
                        user_list_changed = set(original_args.userlist or []) != set(
                            new_args.userlist or []
                        )
                        black_list_changed = set(original_args.blacklist or []) != set(
                            new_args.blacklist or []
                        )

                        settings.update_args(new_args)
                        if user_list_changed or black_list_changed:
                            console.get_console().print(
                                "[yellow]Lists changed, re-fetching models from API...[/yellow]"
                            )
                            self._fetch_all_subs(force_refetch=True, reset=True)

                # a failed action leaves the args as they were: the
                # copy is only committed above, once the action has run
                except Exception as e:
                    console.get_console().print(f"Exception in menu: {escape_text(e)}")

    def get_models_from_prompt(self):
        """
        Called when the user wants to adjust filters while INSIDE the selection menu.
        Returns the updated list of models so the UI menu can refresh its choices.
        """
        while True:
            self.setfilter()
            if not self.all_subs:
                return {}
            filtered_models = self._apply_filters()
            sorted_models = sort.sort_models_helper(filtered_models)
            if sorted_models:
                return {
                    model.name: self._all_subs_dict[model.name]
                    for model in sorted_models
                }
            else:
                console.get_console().print(
                    "[bold red]You have filtered the user list to zero.[/bold red]"
                )

    def _apply_filters(self) -> List["Model"]:
        """Runs the loaded models through the gauntlet of configured filters."""
        # --scrape-paid adds placeholders for deleted accounts; only the paid
        # pass can use them, so keep them out of the normal scrape
        placeholder = of_env.getattr("DELETED_MODEL_PLACEHOLDER")
        models = [m for m in self.all_subs if not str(m.name).startswith(placeholder)]
        models = subtype.subType(models)
        models = price.pricePaidFreeFilterHelper(models)
        models = flags.promoFilterHelper(models)
        models = date_.dateFilters(models)
        models = other.otherFilters(models)
        return models

    def _print_filter_settings(self):
        """Prints a readable summary of active filters to the console."""
        s = settings.get_settings()
        filter_attributes = ("sort", "desc", *self.FILTER_ATTRIBUTES)

        print("\n--- Active Filter Settings ---")
        found_active_filter = False

        for attr in filter_attributes:
            value = getattr(s, attr, None)
            is_empty = not self._filter_is_set(attr, value)
            if attr == "desc":
                is_empty = False
            if attr in {"blacklist", "userlist"} and isinstance(value, list):
                if not any(value):
                    is_empty = True

            if not is_empty:
                display_name = attr.replace("_", " ").title()
                print(f"{display_name}: {value}")
                found_active_filter = True

        if not found_active_filter:
            print("No active filters set.")
        print("----------------------------\n")

    # =========================================================================
    # 4. API FETCHING & CACHING (The Engine Room)
    # =========================================================================

    def _load_subs_for_pass(self, log_refresh: bool = False) -> None:
        """Load base subscriptions, or force a pass refresh when ``--refresh-users`` is set."""
        if self._refresh_users():
            if log_refresh:
                log.info("Refresh users active. Re-fetching subscriptions for this pass.")
            self._fetch_all_subs(force_refetch=True, reset=True, keep_on_empty=True)
        else:
            self._load_all_subs_if_needed()

    def _load_all_subs_if_needed(self) -> None:
        """
        THE INITIAL DATA LOADER:
        Ensures we have the raw data loaded into memory before we try to filter or select anything.
        """
        if not self._all_subs_dict:
            self._fetch_all_subs(force_refetch=True)
            return

    def _fetch_all_subs(
        self,
        force_refetch: bool = False,
        reset: bool = False,
        all_main_models: bool = False,
        keep_on_empty: bool = False,
    ) -> None:
        """Helper loop to handle empty API responses and offer retries.

        ``reset`` replaces the creators already held instead of adding to
        them. They're dropped before the scan, so a scan that finds nobody
        leaves an empty list: after --user-list or --black-list changed, the
        old list's creators must not stay. ``keep_on_empty`` (the
        --refresh-users rescan each pass makes) drops them only once the scan
        finds someone, so a failed interactive scan whose retry is declined
        keeps the list the session already had. In daemon mode, ``reset``
        still clears the list on an empty scan so the pass is skipped instead
        of scraping stale creators."""
        if self._all_subs_dict and not force_refetch and not reset:
            return
        self._last_fetched = None
        if reset and not keep_on_empty:
            self._all_subs_dict = {}

        while True:
            self._fetch_all_subs_async(all_main_models=all_main_models)
            if self._last_fetched:
                if reset:
                    self._all_subs_dict = {}
                self._update_all_subs(self._last_fetched)
                return
            console.get_console().print(
                "[bold red]No accounts found during last scan[/bold red]"
            )
            # no one is there to answer the retry prompt (#286)
            if settings.get_settings().daemon:
                # an empty scan can be a network error the fetch swallowed, so
                # don't end the daemon: the next pass scans again
                if reset:
                    self._all_subs_dict = {}
                log.error(
                    "No creators were found, so there's nothing to scrape this "
                    "pass. The daemon scans again on its next pass."
                )
                break
            if not interactive.is_interactive():
                raise NoCreatorsFound(
                    "No creators were found, so there's nothing to scrape. "
                    "Not offering a rescan: there's no interactive console."
                )
            if not prompts.retry_user_scan():
                break

    @run
    async def _fetch_all_subs_async(self, all_main_models: bool = False) -> None:
        """Connects to retriver.py to actually make the API calls."""
        self._last_fetched = await retriver.get_models(all_main_models=all_main_models)

    def _update_all_subs(self, models: List["Model"] | Dict[str, "Model"]) -> None:
        """Takes the fetched models and maps them into the main cache dictionary by username."""
        if isinstance(models, dict):
            self._all_subs_dict.update(models)
        elif isinstance(models, list):
            for ele in models:
                self._all_subs_dict[ele.name] = ele

    # =========================================================================
    # 5. STATE RETRIEVAL (Reading the Queues)
    # =========================================================================

    def get_all_selected_models(self) -> List["Model"]:
        return self._get_models_from_usernames(self.state.get_all_queued_usernames())

    def get_selected_models_activity(
        self, activity: Union[EActivity, str]
    ) -> List["Model"]:
        activity = self._get_activity(activity)
        all_usernames = self.state.get_queued_usernames(activity)
        models_dict = self.get_models(set(all_usernames))
        return [models_dict[name] for name in all_usernames if name in models_dict]

    def get_paid_selected_models(self) -> List["Model"]:
        return self._get_models_from_usernames(self.state.get_paid_queued_usernames())

    def get_scrape_selected_models(self) -> List["Model"]:
        return self._get_models_from_usernames(self.state.get_scrape_queued_usernames())

    def get_num_paid_selected_models(self) -> int:
        return len(self.get_paid_selected_models())

    def get_num_scrape_selected_models(self) -> int:
        return len(self.get_scrape_selected_models())

    def get_num_all_selected_models(self) -> int:
        return len(self.get_all_selected_models())

    def get_num_selected_models_activity(
        self, activity: Union[EActivity, str] = None
    ) -> int:
        activity = self._get_activity(activity)
        return len(self.get_selected_models_activity(activity))

    def get_processed(self, activity: Union[EActivity, str]) -> Set[str]:
        activity = self._get_activity(activity)
        return self.state.get_processed(activity)

    def get_unprocessed(self, activity: Union[EActivity, str]) -> Set[str]:
        activity = self._get_activity(activity)
        return self.state.get_unprocessed(activity)

    # =========================================================================
    # 6. STATE MUTATION (Managing the Queues)
    # =========================================================================

    def mark_as_processed(self, username: str, activity: Union[EActivity, str]):
        activity = self._get_activity(activity)
        if username in self.state._queues[activity]["queued"]:
            self.state.mark_as_processed(username, activity)

    def reset_paid_processed_status(self) -> None:
        self.state.reset_paid_processed_status()

    def reset_scrape_processed_status(self) -> None:
        self.state.reset_scrape_processed_status()

    def reset_processed_status(self, activity: Union[EActivity, str]) -> None:
        activity = self._get_activity(activity)
        self.state.reset_processed_status(activity)

    def reset_all_processed_status(self) -> None:
        self.state.reset_all_processed_status()

    def clear_queue(self, activity: Union[EActivity, str]) -> None:
        activity = self._get_activity(activity)
        self.state.clear_queue(activity)

    def clear_paid_queues(self) -> None:
        self.state.clear_paid_queues()

    def clear_scrape_queues(self) -> None:
        self.state.clear_scrape_queues()

    def clear_all_queues(self) -> None:
        self.state.clear_all_queues()

    # =========================================================================
    # 7. PRIVATE UTILITIES
    # =========================================================================

    def _refresh_users(self) -> bool:
        return bool(getattr(settings.get_settings(), "refresh_users", False))

    def _get_activities(self, activities):
        if not activities:
            return []
        activities_to_process = []
        input_list = activities if isinstance(activities, Iterable) else [activities]
        for item in input_list:
            if isinstance(item, str):
                activities_to_process.append(string_to_activity(item))
            elif isinstance(item, (EActivity.ScrapeActivity, EActivity.PaidActivity)):
                activities_to_process.append(item)
        return activities_to_process

    def _get_activity(self, activity):
        if isinstance(activity, str):
            return string_to_activity(activity)
        elif isinstance(activity, (EActivity.ScrapeActivity, EActivity.PaidActivity)):
            return activity

    def _get_models_from_usernames(self, usernames: List[str]) -> List["Model"]:
        """Private helper to fetch Model objects from a list of usernames, preserving order."""
        if not usernames:
            return []
        models_dict = self.get_models(set(usernames))
        return [models_dict[name] for name in usernames if name in models_dict]
