import html
import re
import unicodedata
from urllib.parse import unquote

# The most files an advertising message has: a free message with more is
# usually a set of the creator's own.
AD_MESSAGE_FILES = 3
# Tools that trade shares between creators take a post down after 24 hours.
AD_POST_SECONDS = 25 * 3600
_TAG = re.compile(r"(?<![\w.@])@([\w.-]{3,})")
# a creator's page on either site, or a post there: /name/..., /123/name
_PAGE = re.compile(r"https?://(?:www\.)?(?:onlyfans|fansly)\.com/(?:\d+/)?([\w.-]+)", re.I)
_HREF = re.compile(r"""href=["']([^"']+)""", re.I)
# the address shown for a link is often cut short ("onlyfans.com/some_na...")
_SHOWN_ADDRESS = re.compile(r">\s*https?://[^<]*</a>", re.I)
# links in a profile that mark an account made mostly to advertise others
_AD_NETWORK = re.compile(
    r"(?<![\w-])(?:(?:only|find|know|meet|see)mybesties|collegebesties|collegeclubb|myfriendss|meetmygirls|findmybabes)\.com(?![\w.-]*\w)",
    re.I,
)
# A network that isn't listed above shows when creators link to the same site as
# this many of those they advertise. Only the first few advertised are looked up.
NETWORK_MEMBERS = 2
NETWORK_LOOKUPS = 6
_SITE = re.compile(r"https?://(?:www\.)?((?:[\w-]+\.)+[a-z]{2,})", re.I)
# Sites that many unrelated creators link to
_COMMON_SITE = re.compile(
    r"(?:^|\.)(?:allmylinks|amazon|amzn|apple|beacons|bio|bit|bsky|campsite|carrd|cash|chaturbate|clips4sale|direct"
    r"|discord|discordapp|facebook|fancentro|fansly|fanvue|getallmylinks|getmysocial|goo|google|heylink|hoo|instagram"
    r"|kick|ko-fi|koji|link|linkin|linkr|linktr|lnk|loyalfans|manyvids|msha|myfreecams|mym|onlyfans|patreon|paypal"
    r"|pinterest|pornhub|reddit|redgifs|sextpanther|snapchat|snipfeed|solo|spotify|streamate|stripchat|t|taplink"
    r"|telegram|threads|throne|tiktok|tinyurl|tumblr|twitch|twitter|wishtender|x|xhamster|xvideos|youtu|youtube)"
    r"\.[a-z]{2,6}(?:\.[a-z]{2})?$"
)
# Promo wording that a creator may also use when selling their own content
# ("unlock it and get a bonus for free"), so not every post with it is an ad
PROMO_WORDS = (
    r"\bfree\s+vip\b"
    r"|\bshe\s+(?:said|swore|promised)\s+she(?:'d|\u2019d|\s+would)\s+never\s+"
    r"(?:make|start|join|create|open|get|do)\s+(?:an?\s+)?(?:of|onlyfans|fansly)\b"
    r"|\b(?:never\s+thought\s+she(?:'d|\u2019d|\s+would)|she\s+finally)\s+"
    r"(?:make|made|start|started|join|joined|create|created|open|opened|get|got)\s+"
    r"(?:an?\s+)?(?:of|onlyfans|fansly)\b"
    r"|\btip\s+\$\d+[^.\n]{0,80}\bwin\s+(?:a|an)\b|\bcock\s+rates?\b"
    r"|\bunlock\b[^.\n]{0,60}\bfor\s+free\b|\b(?:customs?|menu|dick|cock)\s+reviews?\b"
)
# Telling you to go to another creator; pictures say it as well
HER_WORDS = r"\b(?:dm|message|msg|text|follow|sub(?:scribe)?\s+to|check\s+out)\s+her\b"
# Wording that sends you to another creator without naming one
_AD_WORDS = re.compile(
    r"\b(?:her|their) (?:\w+ ){0,3}(?:vip|of|onlyfans)\b"
    r"|\b(?:her|their) (?:(?:new|own|free|brand|secret|vip|of|onlyfans) ){0,3}page\b(?! of\b)"
    r"|\b(?:bestie|roommate|friend|girl|she)\b[^.\n]{0,40}\b(?:new|first|secret|start(?:ed)?|made|launched|joined)\b"
    r"[^.\n]{0,20}\b(?:of\b(?! \w)|onlyfans\b)"
    r"|\bgo say hi to\b|\bnext \d{1,4} subs\b|\bfree vip\b"
    r"|" + HER_WORDS
)
# Any creator may write this about their own page. From an account in an ad
# network it's about the others.
_PROMOTER_WORDS = re.compile(r"\bwhen you sub\b|\bnew to (?:of|onlyfans)\b|\bher fans\b|\bfree (?:sub|access)\b")
_NOT_CREATORS = {
    "action", "chats", "lists", "live", "media", "messages", "my",
    "notifications", "post", "posts",
}


def other_creators(text, username) -> set:
    """The creators other than its own that a message tags or links to, in lower case."""
    text = str(text or "")
    # the tags go first: a written "<" is &lt; until then
    text = html.unescape(
        " ".join(_HREF.findall(text)) + " " + re.sub(r"<[^>]*>", " ", _SHOWN_ADDRESS.sub("></a>", text))
    )
    pages = [x for x in _PAGE.findall(text) if not x.isdigit() and x.lower() not in _NOT_CREATORS]
    names = {x.rstrip(".-").lower() for x in _TAG.findall(text) + pages}
    # "" is what's left of "@..."
    return names - {"", str(username or "").rstrip(".-").lower()}


def _plain(text) -> str:
    """A caption without its tags, in lower case."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", str(text or "")))
    return unicodedata.normalize("NFKC", text).lower()


def advertises_unnamed(text) -> bool:
    """Whether a caption sends you to another creator without naming one."""
    return _AD_WORDS.search(_plain(text)) is not None


def promo_wording(text) -> bool:
    """Whether a caption has wording that makes a free post with a few files an ad."""
    return re.search(PROMO_WORDS, _plain(text)) is not None


def promoter_wording(text) -> bool:
    """Whether a caption has wording that, from an ad network's account, advertises another creator."""
    return _PROMOTER_WORDS.search(_plain(text)) is not None


def links_to_ad_network(profile):
    """Whether a creator's bio or website links to a network of accounts that advertise each other."""
    return any(
        isinstance(text, str) and _AD_NETWORK.search(unquote(text)) is not None
        for text in (profile.get("about"), profile.get("website"))
    )


def own_sites(profile) -> set:
    """The sites a creator's bio or website links to, without those that anyone may link to."""
    website = str(profile.get("website") or "")
    text = f"{profile.get('about') or ''} {website if '://' in website else f'https://{website}'}"
    sites = {site.lower() for site in _SITE.findall(html.unescape(unquote(text)))}
    return {site for site in sites if not _COMMON_SITE.search(site)}


def get_ad_key_words():
    # "#ad" and "#ads" count only as whole tags, so "#adult" and "#adorable"
    # get through; the longer words still match as prefixes, as before
    # ("#advert", "#advertisement", "#sponsoredpost", "#promotions").
    # "user promo" counts after a mention ("@name promo") or at the start of
    # a line, not inside ordinary sentences ("every user promo code...").
    # "trial" was dropped as "discount" and "limited time" were:
    # creators end ordinary posts with "free trial" links to their own page.
    # Keep the pattern all lower-case: post_ads_filter matches a
    # lower-case pattern in any case, and any capital (as "AD" or "\B" were)
    # makes it case-sensitive, letting "#Ad" or "Giveaway" through.
    return (
        r"(#(?:ads?\b|advert|sponsored|promotion)|giveaway|@[\w.]+\s+promo"
        r"|(?:^|\n)[ \t]*user\s+promo|shoutout|endorsement)"
    )
