import sys

import click

import ofscraper.utils.args.mutators.write as write_args
import ofscraper.utils.args.parse.commands.check as check
import ofscraper.utils.args.parse.commands.db as db
import ofscraper.utils.args.parse.commands.live_tui as live_tui
import ofscraper.utils.args.parse.commands.main as main
import ofscraper.utils.args.parse.commands.manual as manual
import ofscraper.utils.args.parse.commands.message as message
import ofscraper.utils.args.parse.commands.metadata as metadata
import ofscraper.utils.args.parse.commands.paid as paid
import ofscraper.utils.args.parse.commands.post as post
import ofscraper.utils.args.parse.commands.story as story

main.program.add_command(manual.manual, "manual")
main.program.add_command(check.check, "check")
main.program.add_command(message.message_check, "msg_check")
main.program.add_command(story.story_check, "story_check")
main.program.add_command(paid.paid_check, "paid_check")
main.program.add_command(post.post_check, "post_check")
main.program.add_command(metadata.metadata, "metadata")
main.program.add_command(db.db, "db")
main.program.add_command(live_tui.live_tui, "live_tui")


class AutoDotDict(dict):
    """A dict whose top-level keys can also be read and set as attributes.

    A missing key reads as None instead of raising AttributeError.
    """

    def __getattr__(self, attr):
        return self.get(attr)

    def __setattr__(self, attr, value):
        self[attr] = value


def parse_args():
    try:
        result = main.program(
            standalone_mode=False,
            prog_name="OF-Scraper",
            args=sys.argv[1:],
        )
        if result == 0:
            sys.exit()
        args, command = result
        args["command"] = command
        d = AutoDotDict(args)
        write_args.setArgs(d)
        return d
    except click.exceptions.ClickException as e:
        # with standalone_mode=False click raises usage errors instead of
        # printing them; print them the way click normally does
        e.show()
        sys.exit(e.exit_code)
    except SystemExit as e:
        if e.code != 0:
            raise
