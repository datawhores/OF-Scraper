from rich.progress import (
    BarColumn,
    DownloadColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.style import Style
from rich.table import Column

import ofscraper.utils.console as console_
from ofscraper.utils.live.classes.progress import (
    FileProgress,
    OverallFileProgress,
)
from ofscraper.utils.live.classes.transfercol import (
    OverallTransferSpeedColumn,
    TransferFileSpeedColumn,
)

# activity
activity_desc = Progress(
    TextColumn("[white]{task.description}[/white]"),
    refresh_per_second=2,
    transient=True,
)
activity_counter = Progress(
    TextColumn("[white]{task.description}[/white]"),
    BarColumn(table_column=Column(ratio=3), bar_width=None),
    MofNCompleteColumn(),
    refresh_per_second=2,
    transient=True,
)

# download progress
download_job_progress = FileProgress(
    TextColumn("[white]{task.description}[/white]"),
    BarColumn(bar_width=None),
    TaskProgressColumn(),
    TransferFileSpeedColumn(),
    DownloadColumn(),
    console=console_.get_shared_console(),
    refresh_per_second=1.5,
    auto_refresh=True,
    transient=True,
)
download_overall_progress = OverallFileProgress(
    TextColumn("[white]{task.description}[/white]"),
    BarColumn(bar_width=None),
    TaskProgressColumn(),
    OverallTransferSpeedColumn(),
    TimeElapsedColumn(),
    refresh_per_second=3,
    auto_refresh=True,
    transient=True,
)


metadata_overall_progress = OverallFileProgress(
    TextColumn("[white]{task.description}[/white]"),
    BarColumn(bar_width=None),
    TaskProgressColumn(),
    TimeElapsedColumn(),
    refresh_per_second=3,
    auto_refresh=True,
    transient=True,
)


# user progress
userlist_overall_progress = Progress(
    SpinnerColumn(style=Style(color="blue")),
    TextColumn("[white]{task.description}[/white]"),
    refresh_per_second=5,
    transient=True,
)
userlist_job_progress = Progress("[white]{task.description}[/white]")


# like progress

like_overall_progress = Progress(
    SpinnerColumn(style=Style(color="blue")),
    TextColumn("[white]{task.description}[/white]"),
    BarColumn(table_column=Column(ratio=2), bar_width=None),
    MofNCompleteColumn(),
    refresh_per_second=5,
    transient=True,
)
# api
api_job_progress = Progress(
    "[white]{task.description}[/white]",
    console=console_.get_shared_console(),
    refresh_per_second=5,
    transient=True,
)
api_overall_progress = Progress(
    SpinnerColumn(style=Style(color="blue")),
    TextColumn("[white]{task.description}[/white]"),
    console=console_.get_shared_console(),
    refresh_per_second=5,
    transient=True,
)
