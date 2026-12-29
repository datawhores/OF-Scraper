import cloup as click

from ofscraper.utils.const import DYNAMIC_ALIASES, DYNAMIC_OPTIONS, KEY_OPTIONS

no_cache_option = click.option(
    "-nc",
    "--no-cache",
    help="Disable cache and force a fresh sequential API scan",
    default=False,
    is_flag=True,
)  # Define individual options


no_api_cache_option = click.option(
    "-nca",
    "--no-api-cache",
    help="Force a fresh sequential API scan",
    default=False,
    is_flag=True,
)

key_mode_option = click.option(
    "-k",
    "--key-mode",
    help="Key mode for decrypting content (cdrm is deprecated: its service no longer works)",
    default=None,
    type=click.Choice(KEY_OPTIONS),
)


private_key_option = click.option(
    "-pk",
    "--private-key",
    "private_key",
    help="Private key path for manual key mode",
    default=None,
)

client_id_option = click.option(
    "-ci",
    "--client-id",
    "client_id",
    help="Client ID path for manual key mode",
    default=None,
)

migrate_sqlite_to_postgres_option = click.option(
    "--migrate-sqlite-to-postgres",
    "migrate_sqlite_to_postgres",
    help="Copy a user_data.db file (such as the one Merge Databases writes), or a folder of them, into the PostgreSQL database OFSC_DATABASE_URL names, then exit",
    default=None,
    type=click.Path(exists=True),
)

auth_fail = click.option(
    "-al",
    "--auth-fail",
    "--auth-quit",
    "auth_fail",
    help="Quit on authentication failure rather than prompting",
    default=False,
    is_flag=True,
)
dynamic_rules_option = click.option(
    "-dr",
    "--dynamic-rules",
    "--dynamic-rule",
    help="Dynamic signing rule source",
    default=None,
    # the same names config.json accepts, short names included (#232)
    type=click.Choice([*DYNAMIC_OPTIONS, *DYNAMIC_ALIASES], case_sensitive=False),
    callback=lambda ctx, param, value: value.lower() if value else None,
)

def _config_set(ctx, param, values):
    import ofscraper.utils.config.overrides as overrides

    try:
        return overrides.parse_all(values)
    except ValueError as e:
        raise click.BadParameter(str(e), ctx=ctx, param=param) from None


config_set_option = click.option(
    "--set",
    "config_set",
    help=(
        "Change one config.json setting for this run only, e.g. --set download_options.nfo=true;"
        " repeat for more. Lists are comma-separated, a type_options or creator_options entry is"
        " a JSON object. The file isn't changed. New settings are reached this way rather than"
        " with an option of their own."
    ),
    metavar="SECTION.KEY=VALUE",
    multiple=True,
    callback=_config_set,
)

update_profile_option = click.option(
    "-up",
    "--update-profile",
    help="Get up-to-date profile info instead of using cache",
    default=False,
    is_flag=True,
)
