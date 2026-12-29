import cloup as click

from ofscraper.utils.args.parse.arguments.advanced_program import (
    auth_fail,
    client_id_option,
    config_set_option,
    dynamic_rules_option,
    key_mode_option,
    migrate_sqlite_to_postgres_option,
    no_api_cache_option,
    no_cache_option,
    private_key_option,
    update_profile_option,
)

advanced_options_desc = "Advanced Program Options"
advanced_options_help = "Advanced control of program behavior"
advanced_options_tuple = (
    no_cache_option,
    no_api_cache_option,
    key_mode_option,
    private_key_option,
    client_id_option,
    dynamic_rules_option,
    update_profile_option,
    auth_fail,
    config_set_option,
)
# Create the option group
advanced_options = click.option_group(
    advanced_options_desc, *advanced_options_tuple, help=advanced_options_help
)
# the main program's: --migrate-sqlite-to-postgres runs in place of a scrape
# and exits, so a subcommand doesn't take it
main_advanced_options = click.option_group(
    advanced_options_desc,
    *advanced_options_tuple,
    migrate_sqlite_to_postgres_option,
    help=advanced_options_help,
)
