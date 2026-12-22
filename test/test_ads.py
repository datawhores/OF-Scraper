"""block_ads: which messages count as promoting another creator."""

import pytest

from ofscraper.utils import ads


@pytest.mark.parametrize("text", [
    "go see @someone_else now",
    '<a href="https://onlyfans.com/someone_else?a=1&amp;b=2">her</a>',
    "https://onlyfans.com/someone_else",
    # &lt; is a written "<": what follows isn't a tag
    "I &lt;3 @someone_else &gt; everyone",
])
def test_another_creators_name_is_found(text):
    assert ads.names_another_creator(text, "me_myself")


@pytest.mark.parametrize("text", [
    "", None, "find me @me_myself", "wait for it @...", "@--- new ---",
    '<a href="https://onlyfans.com/me_myself">https://onlyfans.com/me_my...</a>',
    "mail me at name@example.com", "https://onlyfans.com/...",
])
def test_ones_own_name_or_none_isnt(text):
    assert not ads.names_another_creator(text, "me_myself")
