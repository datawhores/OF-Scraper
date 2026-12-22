"""Profile folder names shared by the CLI, menus and standalone health check."""


def profile_name_fixer(name):
    if not name:
        return None
    name = str(name)
    return name if name.endswith("_profile") else f"{name}_profile"
