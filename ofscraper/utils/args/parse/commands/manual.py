import cloup as click

from ofscraper.utils.args.callbacks.parse.string import StringSplitParse
from ofscraper.utils.args.parse.group_bundles.manual import manual_args


@manual_args
@click.pass_context
def manual(ctx, *args, **kwargs):
    # manual URL... is manual -u URL...
    urls = ctx.params.pop("urls", ())
    if urls:
        ctx.params["url"] = StringSplitParse(ctx, None, [*(ctx.params.get("url") or ()), *urls])
    return ctx.params, ctx.info_name
