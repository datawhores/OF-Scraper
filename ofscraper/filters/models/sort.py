import logging
import operator

import ofscraper.utils.settings as settings
from ofscraper.filters.models.flags import _regular_price

# --sort value -> model attribute; unknown values sort by name
SORT_ATTRS = {
    "name": "name",
    "last-seen": "final_last_seen",
    "expired": "final_expired",
    "subscribed": "final_subscribed",
    "current-price": "final_current_price",
    "promo-price": "final_promo_price",
    "renewal-price": "final_renewal_price",
    "regular-price": "final_regular_price",
}


def _sort_key(sort):
    if sort == "regular-price":
        # an unknown (None) regular price sorts as 0, as in the price filters
        return _regular_price
    return operator.attrgetter(SORT_ATTRS.get(sort, "name"))


def sort_models_helper(models):
    sort = settings.get_settings().sort
    reverse = settings.get_settings().desc
    logging.getLogger("shared").debug(
        f"sorting details  [name:{sort} direction:{reverse}]"
    )
    return sorted(models, reverse=reverse, key=_sort_key(sort))
