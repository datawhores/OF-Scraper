"""Behavioral tests for Post.all_media caching and PostCollection media_id indexing."""

import ofscraper.__main__  # noqa: F401
import ofscraper.classes.of.posts as posts_mod
import ofscraper.managers.postcollection as postcollection_mod


def _post(post_id, media_items):
    return posts_mod.Post(
        {"id": post_id, "media": media_items},
        model_id=1,
        username="a_creator",
    )


def test_post_all_media_caches_instances_and_returns_shallow_copy():
    post = _post(
        100,
        [
            {
                "id": 1,
                "type": "photo",
                "canView": True,
                "files": {"full": {"url": "https://cdn2.onlyfans.com/1.jpg"}},
            },
            {"id": 2, "type": "video", "canView": False},
        ],
    )
    first = post.all_media
    second = post.all_media
    assert first == second
    assert first[0] is second[0]
    assert first[1] is second[1]
    assert first is not second

    # Mutating the returned list must not corrupt the cached list
    first.clear()
    assert len(post.all_media) == 2

    # Post.media reuses the cached viewable Media instances
    viewable = post.media
    assert len(viewable) == 1
    assert viewable[0] is second[0]


def test_postcollection_media_id_index_and_invalidation():
    col = postcollection_mod.PostCollection(model_id=1, username="a_creator")
    post1 = _post(
        100,
        [
            {"id": 10, "type": "photo", "canView": True},
            {"id": 11, "type": "photo", "canView": True},
        ],
    )
    col.add_post(post1)

    assert col.find_all_media_with_id(10) == [post1.all_media[0]]
    assert col.times_media_id_found(10) == 1
    assert col.find_media_item(10) is post1.all_media[0]
    assert col.find_media_item(10, post_id=100) is post1.all_media[0]
    assert col.find_media_item(10, post_id=999) is None
    assert col.posts_with_media_id(10) == [100]
    assert col._media_by_id is not None

    # Adding a second post containing the same media_id invalidates the index
    post2 = _post(101, [{"id": 10, "type": "photo", "canView": True}])
    col.add_post(post2)
    assert col._media_by_id is None
    assert col.times_media_id_found(10) == 2
    assert set(col.posts_with_media_id(10)) == {100, 101}
    assert col.find_media_item(10, post_id=101) is post2.all_media[0]

    # Overwriting an existing post invalidates the index
    post1_updated = _post(100, [{"id": 12, "type": "photo", "canView": True}])
    col.add_post(post1_updated, overwrite=True)
    assert col._media_by_id is None
    assert col.times_media_id_found(10) == 1
    assert col.posts_with_media_id(10) == [101]
    assert col.times_media_id_found(11) == 0
    assert col.posts_with_media_id(12) == [100]
