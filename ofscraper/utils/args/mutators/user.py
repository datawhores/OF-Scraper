import ofscraper.utils.args.accessors.read as read_args


def resetUserFilters(args=None):
    args = args or read_args.retriveArgs()
    args.userlist = []
    args.blacklist = []
    args.renewal = None
    args.sub_status = None
    args.last_seen = None
    args.last_seen_after = None
    args.last_seen_before = None
    args.promo = None
    args.all_promo = None
    args.free_trial = None
    args.restricted = "any"  # None would mean OFSC_RESTRICTED_USERS
    args.regular_price = None
    args.renewal_price = None
    args.current_price = None
    args.promo_price = None
    for price in ("promo", "regular", "current", "renewal"):
        setattr(args, f"{price}_price_min", None)
        setattr(args, f"{price}_price_max", None)
    args.expired_after = None
    args.expired_before = None
    args.subscribed_after = None
    args.subscribed_before = None
    args.sort = "name"
    args.desc = False
    return args


def resetUserSelect():
    args = read_args.retriveArgs()
    # an empty list, like the CLI default; None broke "ALL" in usernames
    args.usernames = []
    return args
