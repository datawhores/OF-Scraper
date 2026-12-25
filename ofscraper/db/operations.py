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

import asyncio
import logging

import ofscraper.classes.labels as labels
import ofscraper.db.operations_.wrapper as wrapper
import ofscraper.sites as sites
import ofscraper.utils.const as const
from ofscraper.db.backup import create_backup
from ofscraper.db.difference import ALL_FLAGS
from ofscraper.db.operations_.labels import (
    create_labels_table,
    make_label_table_changes,
)
from ofscraper.db.operations_.livestream_chat import create_livestream_chat_tables
from ofscraper.db.operations_.livestreams import create_livestreams_table
from ofscraper.db.operations_.media import create_media_table
from ofscraper.db.operations_.messages import (
    create_message_table,
    make_messages_table_changes,
)
from ofscraper.db.operations_.others import (
    create_others_table,
    create_products_table,
    create_schema_table,
    write_site_flag,
)
from ofscraper.db.operations_.posts import create_post_table, make_post_table_changes
from ofscraper.db.operations_.profile import (
    create_models_table,
    create_profile_table,
    write_models_table,
    write_profile_table,
)
from ofscraper.db.operations_.stories import (
    create_stories_table,
    make_stories_table_changes,
)
from ofscraper.db.transition import modify_tables, size_skip_labels_in_backups
from ofscraper.utils.context.run_async import run

log = logging.getLogger("shared")


@run
async def make_changes_to_content_tables(
    posts, model_id, username, skip_update=None, **kwargs
):
    # skip_update: True, or the ids of posts and messages whose rows
    # --metadata leaves alone
    await make_post_table_changes(
        filter(
            lambda x: x.responsetype.capitalize() in const.TIMELINE_POST_AREA_SET,
            posts,
        ),
        model_id=model_id,
        username=username,
        skip_update=skip_update,
    )
    await make_messages_table_changes(
        filter(lambda x: x.responsetype.capitalize() == "Messages", posts),
        model_id=model_id,
        username=username,
        skip_update=skip_update,
    )
    await make_stories_table_changes(
        filter(
            lambda x: x.responsetype.capitalize() in {"Stories", "Highlights"}, posts
        ),
        model_id=model_id,
        username=username,
    )
    await make_label_table_changes(
        filter(lambda x: isinstance(x, labels.Label), posts), model_id, username
    )


@run
async def create_tables(model_id=None, username=None, db_path=None, **kwargs):
    await create_models_table(model_id=model_id, username=username, db_path=db_path)
    await create_profile_table(model_id=model_id, username=username, db_path=db_path)
    await create_post_table(model_id=model_id, username=username, db_path=db_path)
    await create_message_table(model_id=model_id, username=username, db_path=db_path)
    await create_media_table(model_id=model_id, username=username, db_path=db_path)
    await create_products_table(model_id=model_id, username=username, db_path=db_path)
    await create_others_table(model_id=model_id, username=username, db_path=db_path)
    await create_stories_table(model_id=model_id, username=username, db_path=db_path)
    await create_labels_table(model_id=model_id, username=username, db_path=db_path)
    await create_livestreams_table(
        model_id=model_id, username=username, db_path=db_path
    )
    await create_livestream_chat_tables(
        model_id=model_id, username=username, db_path=db_path
    )
    await create_schema_table(model_id=model_id, username=username, db_path=db_path)


@run
async def table_init_create(model_id=None, username=None, **kwargs):
    engine = wrapper.backend_for({})
    if engine.born_current:
        # PostgreSQL: one set of tables for every creator, made once at the
        # current layout. No file to back up and no upgrade steps to run:
        # tables an earlier version made get the columns added since
        await asyncio.get_running_loop().run_in_executor(
            wrapper._DB_POOL, engine.create_tables, ALL_FLAGS
        )
    else:
        await _prepare_file(model_id, username)
    await write_profile_table(model_id=model_id, username=username)
    await write_models_table(model_id=model_id, username=username)
    # OnlyFans databases stay exactly as before; other sites are recorded
    if sites.is_fansly():
        await write_site_flag(sites.FANSLY, model_id=model_id, username=username)


async def _prepare_file(model_id, username):
    """Make the creator's SQLite file, or bring an older one up to date."""
    new_db = not wrapper.database_exists(model_id, username)
    await create_tables(model_id=model_id, username=username)
    # read before the periodic copy below can replace the backup that has them
    backup_labels = size_skip_labels_in_backups(model_id=model_id, username=username)
    if not new_db:
        create_backup(model_id, username)
    await modify_tables(
        model_id, username, new_db=new_db, backup_labels=backup_labels
    )
