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

import logging
import traceback

import ofscraper.managers.manager as manager
import ofscraper.utils.of_env.of_env as of_env

log = logging.getLogger("shared")


def get_individual_timeline_post(id, session=None):
    with session or manager.Manager.session.get_ofsession() as c:
        with c.requests(of_env.getattr("INDIVIDUAL_TIMELINE").format(id)) as r:
            log.trace(f"post raw individual {r.json()}")
            return r.json()


def process_posts_as_individual(post_ids, model_id):
    data = []
    for ele in post_ids:
        try:
            post = get_individual_timeline_post(ele)
            if post.get("error") or str(post.get("id")) != str(ele):
                continue
            # An individual lookup can return a post from any creator.
            author = (post.get("author") or {}).get("id")
            if author is None:
                log.warning(f"Skipping post {ele} because its creator is unknown")
            elif str(author) == str(model_id):
                data.append(post)
        except Exception as E:
            log.traceback_(E)
            log.traceback_(traceback.format_exc())
    return data
