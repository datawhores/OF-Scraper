import arrow

import ofscraper.utils.of_env.of_env as of_env

FORMAT = "YYYY-MM-DD"


class Model:
    def __init__(self, model):
        self._model = model

    """
    Pure properties
    Should Return original JSON value or None
    """

    # All media return from API dict
    @property
    def model(self):
        return self._model

    @property
    def name(self):
        return self._model["username"]

    @property
    def id(self):
        return self._model["id"]

    @property
    def avatar(self):
        return self._model.get("avatar")

    @property
    def header(self):
        return self._model.get("header")

    @property
    def sub_price(self):
        return self._model.get("currentSubscribePrice")

    @property
    def subscribed_data(self):
        if not self._model.get("subscribedByData"):
            return None
        return self._model.get("subscribedByData")

    @property
    def subscribed_expired_date(self):
        return self._model.get("subscribedByExpireDate")

    @property
    def regular_price(self):
        if not self.subscribed_data:
            return self.model.get("subscribePrice")
        return self.subscribed_data.get("regularPrice")

    @property
    def all_claimable_promo(self):
        return sorted(
            list(
                filter(
                    lambda x: x.get("canClaim") is True,
                    self._model.get("promotions") or [],
                )
            ),
            key=lambda x: x["price"],
        )

    @property
    def lowest_promo_claim(self):
        if len(self.all_claimable_promo) == 0:
            return None
        return self.all_claimable_promo[0]["price"]

    @property
    def all_promo(self):
        return sorted(
            self._model.get("promotions") or [],
            key=lambda x: x["price"],
        )

    @property
    def lowest_promo_all(self):
        if len(self.all_promo) == 0:
            return None
        return self.all_promo[0]["price"]

    @property
    def expired(self):
        if not self.subscribed_data:
            return self.subscribed_expired_date
        else:
            return self.subscribed_data.get("expiredAt") or self.subscribed_expired_date

    @property
    def final_expired(self):
        if not self.expired:
            return 0
        return arrow.get(self.expired).float_timestamp

    """
    Best values to retrive depends on how many times subscribed

    """

    @property
    def subscribed(self):
        if not self.subscribed_data:
            return None
        elif len(self.subscribed_data.get("subscribes", [])) == 0:
            return self.subscribed_data.get("subscribeAt")
        return self.subscribed_data.get("subscribes")[0].get("startDate")

    @property
    def renewed(self):
        if not self.subscribed_data:
            return None
        return self.subscribed_data.get("renewedAt")

    @property
    def subscription_ended(self):
        """When the subscription ended, or 0 while it runs, renews or is unknown."""
        ended = self.final_expired
        return 0 if self.renewed or ended > arrow.now().float_timestamp else ended

    """
    helper properties for filtering/sorting etc
    """

    # active subscription
    @property
    def active(self):
        # 1. Permanent Active States
        if self.subscribed_data and self.subscribed_data["status"] == "Set to Expire":
            return True
        elif self.renewed:
            return True
        # 2. Timestamp check with Grace Period
        # We pull the grace window (default 1 day) from the environment
        grace_days = of_env.getattr("EXPIRED_GRACE_DEFAULT")
        grace_seconds = grace_days * 86400
        if self.final_expired > 0:
            # If the current time is less than (expiration + grace period).
            # we treat it as active for filtering and scanning.
            return (arrow.now().float_timestamp - self.final_expired) <= grace_seconds
        fansly = self._model.get("fansly")
        if isinstance(fansly, dict) and fansly.get("subscribed"):
            return True
        return False

    @property
    def last_seen(self):
        return self._model.get("lastSeen")

    @property
    def last_post_date(self):
        return self._model.get("lastPostDate")

    @property
    def isRealPerformer(self):
        return self._model.get("isRealPerformer")

    @property
    def isRestricted(self):
        return self._model.get("isRestricted")

    @property
    def final_current_price(self):
        if self.sub_price is not None:
            return self.sub_price
        elif self.lowest_promo_claim is not None:
            return self.lowest_promo_claim
        elif self.regular_price is not None:
            return self.regular_price
        else:
            return 0

    @property
    def final_renewal_price(self):
        if self.lowest_promo_claim is not None:
            return self.lowest_promo_claim
        elif self.regular_price is not None:
            return self.regular_price
        else:
            return 0

    @property
    def final_regular_price(self):
        if self.subscribed_data:
            return self.subscribed_data.get("regularPrice")
        elif self.model:
            return self.model.get("subscribePrice")

    @property
    def final_promo_price(self):
        if self.lowest_promo_all is not None:
            return self.lowest_promo_all
        elif self.regular_price is not None:
            return self.regular_price
        return 0

    @property
    def last_seen_formatted(self):
        last_seen = self._model.get("lastSeen")
        if last_seen:
            return arrow.get(last_seen).format(FORMAT)

    @property
    def final_last_seen(self):
        last_seen = self._model.get("lastSeen")
        if not last_seen:
            return arrow.now().float_timestamp
        else:
            return arrow.get(last_seen).float_timestamp

    @property
    def renewed_string(self):
        if not self.renewed:
            return None
        return arrow.get(self.renewed).format(FORMAT)

    @property
    def subscribed_string(self):
        if not self.subscribed:
            return None
        return arrow.get(self.subscribed).format(FORMAT)

    @property
    def expired_string(self):
        if not self.expired:
            return None
        return arrow.get(self.expired).format(FORMAT)

    @property
    def final_subscribed(self):
        if self.subscribed:
            return arrow.get(self.subscribed).float_timestamp
        else:
            return 0
