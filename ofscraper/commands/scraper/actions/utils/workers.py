import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings

CAREFUL_DOWNLOADS = 2


def get_max_workers():
    if of_env.getattr("MAXFILE_SEMAPHORE"):
        return of_env.getattr("MAXFILE_SEMAPHORE")
    count = settings.get_settings().download_sems
    return min(count, CAREFUL_DOWNLOADS) if of_env.getkeys()["CAREFUL"] else count
