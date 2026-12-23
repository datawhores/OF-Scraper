import html
import re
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
_AD_NETWORK = re.compile(r"(?<![\w-])(?:only|find)mybesties\.com(?![\w.-]*\w)", re.I)
_NOT_CREATORS = {
    "action", "chats", "lists", "live", "media", "messages", "my",
    "notifications", "post", "posts",
}


def names_another_creator(text, username):
    """Whether a message tags or links to a creator other than its own."""
    text = str(text or "")
    # the tags go first: a written "<" is &lt; until then
    text = html.unescape(
        " ".join(_HREF.findall(text)) + " " + re.sub(r"<[^>]*>", " ", _SHOWN_ADDRESS.sub("></a>", text))
    )
    pages = [x for x in _PAGE.findall(text) if not x.isdigit() and x.lower() not in _NOT_CREATORS]
    names = {x.rstrip(".-").lower() for x in _TAG.findall(text) + pages}
    # "" is what's left of "@..."
    return bool(names - {"", str(username or "").rstrip(".-").lower()})


def links_to_ad_network(profile):
    """Whether a creator's bio or website links to a network of accounts that advertise each other."""
    return any(
        isinstance(text, str) and _AD_NETWORK.search(unquote(text)) is not None
        for text in (profile.get("about"), profile.get("website"))
    )


def get_ad_key_words():
    # "#ad" and "#ads" count only as whole tags, so "#adult" and "#adorable"
    # get through; the longer words still match as prefixes, as before
    # ("#advert", "#advertisement", "#sponsoredpost", "#promotions").
    # "user promo" counts after a mention ("@name promo") or at the start of
    # a line, not inside ordinary sentences ("every user promo code...").
    # "trial" was dropped as "discount" and "limited time" were:
    # creators end ordinary posts with "free trial" links to their own page.
    # Keep the pattern all lower-case: post_neg_text_filter matches a
    # lower-case pattern in any case, and any capital (as "AD" or "\B" were)
    # makes it case-sensitive, letting "#Ad" or "Giveaway" through.
    return r"(#(?:ads?\b|advert|sponsored|promotion)|giveaway|@[\w.]+\s+promo|(?:^|\n)[ \t]*user\s+promo|shoutout|endorsement)"
